"""Load typed settings from the framework's JSON configuration."""

import json
import re
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from jsonschema import Draft202012Validator

RESOURCES = Path(__file__).parent / "resources"
SCHEMA = json.loads((RESOURCES / "application_config_schema.json").read_text())
PAIRING = json.loads((RESOURCES.parent / "schemas/broker/pairing-v1.json").read_text())


def advertised_host(endpoint: str) -> str:
    if not Draft202012Validator(PAIRING["properties"]["endpoint"]).is_valid(endpoint):
        raise ValueError("Expected wss://host:port without a path")
    host = urlsplit(endpoint).hostname
    assert host
    try:
        address = ip_address(host)
    except ValueError:
        if len(host) > 253 or host.endswith(".localhost") or not host.split(".")[-1][0].isalpha():
            raise ValueError("Invalid advertised hostname") from None
        return host
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if (
        address.is_loopback
        or address.is_multicast
        or address.is_unspecified
        or address.is_link_local
        or (address.version == 4 and (address.is_reserved or int(address) < (1 << 24)))
    ):
        raise ValueError("Bridge advertisement requires a reachable unicast address")
    return host


def validate_origin(origin: str) -> None:
    url = urlsplit(origin)
    if not re.fullmatch(r"https?://(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[1-9][0-9]*)?", origin):
        raise ValueError("Expected exact HTTP(S) browser origin")
    if url.port == (443 if url.scheme == "https" else 80):
        raise ValueError("Omit default ports in browser origins")
    if url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Use HTTPS for non-local browser origins")


def certificate_context(cert: str, key: str, host: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key, password=lambda: b"")
    leaf = x509.load_pem_x509_certificate(Path(cert).read_bytes())
    now = datetime.now(timezone.utc)
    if not leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc:
        raise ValueError("Certificate outside validity period")
    try:
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        raise ValueError("Missing subject alternative name") from None
    try:
        match = ip_address(host) in names.get_values_for_type(x509.IPAddress)
    except ValueError:
        match = host in [name.lower() for name in names.get_values_for_type(x509.DNSName)]
    if not match:
        raise ValueError(f"Certificate requires an exact SAN for {host}")
    return context


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    ssl: ssl.SSLContext | None

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


@dataclass(frozen=True)
class Config:
    browser: Endpoint
    bridge: Endpoint
    origins: tuple[str, ...]
    advertised: str
    mode: str
    level: str = "INFO"
    max_sessions: int = 40
    reconnect_timeout_seconds: int = 60
    lifetime_seconds: int = 28800
    idle_timeout_seconds: int = 3600
    token_lifetime_seconds: int = 120
    failed_attempts_per_minute: int = 120
    connections_per_listener: int = 64
    max_message_bytes: int = 262144
    queue_size: int = 16
    timeout_seconds: int = 10

    @classmethod
    def parse(cls, data: dict[str, Any]) -> "Config":
        error = next(Draft202012Validator(SCHEMA).iter_errors(data), None)
        if error:
            raise ValueError(f"Invalid configuration at {error.json_path} ({error.validator})")
        browser, bridge = (data["endpoints"][key] for key in ("browser", "bridge"))
        if not ip_address(browser["host"]).is_loopback:
            raise ValueError("Browser must bind to loopback")
        for origin in browser["allowed_origins"]:
            validate_origin(origin)
        host = advertised_host(bridge["advertised_endpoint"])
        tls = data["tls"]
        mode = tls["mode"]
        if mode == "proxy" and ("certificate" in tls or "private_key" in tls):
            raise ValueError("Configure bridge keys on the TLS proxy")
        if mode != "direct" and not ip_address(bridge["host"]).is_loopback:
            raise ValueError("Plaintext bridge must bind to loopback")
        if browser["port"] == bridge["port"] and (
            bridge["host"] == browser["host"] or bridge["host"] in ("::", "0.0.0.0")
        ):
            raise ValueError("Listener addresses conflict")
        local = remote = None
        if mode != "development":
            try:
                local = certificate_context(
                    tls["browser_certificate"], tls["browser_private_key"], browser["host"]
                )
                if mode == "direct":
                    remote = certificate_context(tls["certificate"], tls["private_key"], host)
            except KeyError as exc:
                raise ValueError(f"Missing TLS setting {exc}") from None
        elif len(tls) != 1:
            raise ValueError("Development mode cannot use TLS keys")
        options = {
            k: int(v) for group in ("pairing", "sessions", "limits") for k, v in data.get(group, {}).items()
        }
        config = cls(
            Endpoint(browser["host"], int(browser["port"]), local),
            Endpoint(bridge["host"], int(bridge["port"]), remote),
            tuple(browser["allowed_origins"]),
            bridge["advertised_endpoint"],
            mode,
            data.get("logging", {}).get("level", "INFO"),
            **options,
        )
        if config.connections_per_listener < config.max_sessions:
            raise ValueError("Provide at least one connection per session on each listener")
        return config
