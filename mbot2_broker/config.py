"""Load typed settings from the framework's JSON configuration."""

import asyncio
import json
import re
import socket
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from jsonschema import Draft202012Validator

from .endpoints import advertised_host, check_address
from .protocol import REGISTRY
from .school import Room, normalized, select_room

RESOURCES = Path(__file__).parent / "resources"
SCHEMA = json.loads((RESOURCES / "application_config_schema.json").read_text())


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
    def url(self) -> str:
        return f"{'wss' if self.ssl else 'ws'}://{self.authority}"

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


@dataclass(frozen=True)
class DashboardConfig:
    host: str = "127.0.0.1"
    port: int = 8767
    advertised: str = "http://127.0.0.1:8767"
    ssl: ssl.SSLContext | None = None
    allow_insecure_lan: bool = False

    @classmethod
    def parse(cls, data: dict[str, Any]) -> "DashboardConfig":
        host = data.get("host", "127.0.0.1")
        address = ip_address(host)
        port = int(data.get("port", 8767))
        secure = "certificate" in data or "private_key" in data
        scheme = "https" if secure else "http"
        authority = Endpoint(host, port, None).authority
        endpoint = data.get("advertised_endpoint", f"{scheme}://{authority}")
        # Restrict the URL passed to the OS browser to a single HTTP(S) authority.
        if not re.fullmatch(r"https?://(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[1-9][0-9]*)?/?", endpoint):
            raise ValueError("Expected a dashboard HTTP(S) origin without path or credentials")
        url = urlsplit(endpoint)
        if not url.hostname or url.scheme != scheme or (url.port or (443 if secure else 80)) != port:
            raise ValueError("Dashboard URL must match listener scheme and port")
        try:
            target = ip_address(url.hostname)
        except ValueError:
            if url.hostname != "localhost" and not re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*", url.hostname
            ):
                raise ValueError("Invalid dashboard hostname") from None
            local = url.hostname == "localhost"
            if not local and not secure:
                raise ValueError("Unencrypted LAN dashboard links require a private IP address")
        else:
            local = target.is_loopback
            if not local:
                check_address(target, not secure)
        if address.is_loopback != local:
            raise ValueError("Dashboard advertisement and binding must have the same scope")
        if not local and not secure:
            if not data.get("allow_insecure_lan"):
                raise ValueError("Remote dashboard needs HTTPS or explicit allow_insecure_lan")
            if not address.is_unspecified:
                check_address(address, True)
        context = None
        if secure:
            if not ("certificate" in data and "private_key" in data):
                raise ValueError("Dashboard TLS needs a certificate and private key")
            context = certificate_context(data["certificate"], data["private_key"], url.hostname)
        return cls(host, port, endpoint.rstrip("/"), context, data.get("allow_insecure_lan", False))


@dataclass(frozen=True)
class Config:
    browser: Endpoint
    bridge: Endpoint
    origins: tuple[str, ...]
    advertised: str
    mode: str
    level: str = "INFO"
    dashboard: DashboardConfig = DashboardConfig()
    room: Room | None = None
    classroom_status: str = "Standalone"
    max_sessions: int = 40
    reconnect_timeout_seconds: int = 60
    lifetime_seconds: int = 28800
    idle_timeout_seconds: int = 3600
    token_lifetime_seconds: int = 120
    failed_attempts_per_minute: int = 120
    connections_per_listener: int = 64
    registrations_per_listener: int = 64
    max_message_bytes: int = 262144
    queue_size: int = 16
    timeout_seconds: int = 10

    async def check_advertisement(self) -> None:
        """Recheck every DNS answer before issuing credentials, including renewals."""
        url = urlsplit(self.advertised)
        assert url.hostname
        try:
            ip_address(url.hostname)
            return  # Literal already checked at configuration time.
        except ValueError:
            pass
        try:
            async with asyncio.timeout(self.timeout_seconds):
                answers = await asyncio.get_running_loop().getaddrinfo(
                    url.hostname, url.port, type=socket.SOCK_STREAM
                )
        except OSError:
            raise ValueError("Cannot resolve advertised bridge host") from None
        if not answers:
            raise ValueError("No addresses for advertised bridge host")
        for *_, address in answers:
            if len(address) == 4 and address[3]:
                raise ValueError("Scoped bridge addresses are forbidden")
            check_address(ip_address(address[0]), self.room is not None or url.scheme == "ws")
        if self.room and normalized(self.room.address) not in {
            normalized(str(item[4][0])) for item in answers
        }:
            raise ValueError("School DNS no longer includes the selected room address")

    @classmethod
    def parse(cls, data: dict[str, Any], room_override: str | None = None) -> "Config":
        error = next(Draft202012Validator(SCHEMA, registry=REGISTRY).iter_errors(data), None)
        if error:
            raise ValueError(f"Invalid configuration at {error.json_path} ({error.validator})")
        browser, bridge = (data["endpoints"][key] for key in ("browser", "bridge"))
        if browser["host"] not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Browser host must be 127.0.0.1, ::1 or localhost")
        for origin in browser["allowed_origins"]:
            validate_origin(origin)
        host = advertised_host(bridge["advertised_endpoint"])
        tls = data["tls"]
        mode = tls["mode"]
        scheme = "ws" if mode == "disabled" else "wss"
        if urlsplit(bridge["advertised_endpoint"]).scheme != scheme:
            raise ValueError(f"{mode} mode requires an advertised {scheme}:// endpoint")
        schools = data.get("schools", [])
        if schools and not ip_address(bridge["host"]).is_loopback:
            raise ValueError("Schools require an explicit loopback-only fallback bridge")
        room = select_room(schools, mode, room_override)
        if room:
            host = advertised_host(room.endpoint)
            bridge = dict(bridge, advertised_endpoint=room.endpoint)
            bridge.update(host=room.address, port=urlsplit(room.endpoint).port)
        if mode == "proxy" and ("certificate" in tls or "private_key" in tls):
            raise ValueError("Configure bridge keys on the TLS proxy")
        if mode in ("development", "proxy") and not ip_address(bridge["host"]).is_loopback:
            raise ValueError("Plaintext bridge must bind to loopback")
        if mode == "disabled":
            interface = ip_address(bridge["host"])
            if not (interface.is_loopback or interface.is_unspecified):
                check_address(interface, plaintext=True)
        if browser["port"] == bridge["port"] and (
            bridge["host"] == browser["host"] or bridge["host"] in ("::", "0.0.0.0")
        ):
            raise ValueError("Listener addresses conflict")
        local = remote = None
        if mode in ("direct", "proxy"):
            try:
                local = certificate_context(
                    tls["browser_certificate"], tls["browser_private_key"], browser["host"]
                )
                if mode == "direct":
                    remote = certificate_context(tls["certificate"], tls["private_key"], host)
            except KeyError as exc:
                raise ValueError(f"Missing TLS setting {exc}") from None
        elif len(tls) != 1:
            raise ValueError(f"{mode} mode cannot use TLS keys")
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
            dashboard=DashboardConfig.parse(data.get("dashboard", {})),
            room=room,
            classroom_status=(
                room.label if room else ("Standalone · no matching room" if schools else "Standalone")
            ),
            **options,
        )
        if config.connections_per_listener < config.max_sessions:
            raise ValueError("Provide at least one connection per session on each listener")
        if room and config.dashboard.port == config.bridge.port:
            dashboard_ip = normalized(config.dashboard.host)
            if dashboard_ip.is_unspecified or dashboard_ip == normalized(room.address):
                raise ValueError("Dashboard and selected classroom listener addresses conflict")
        return config
