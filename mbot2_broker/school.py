"""School profile v1. Only a validated, single-school payload can reach the QR encoder."""

import io
import json
import socket
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Any
from urllib.parse import urlsplit

import psutil

from .endpoints import advertised_host, check_address

Address = IPv4Address | IPv6Address


@dataclass(frozen=True)
class Room:
    school_id: str
    school_name: str
    id: str
    name: str
    endpoint: str
    address: str
    profile: bytes = field(repr=False)

    @property
    def key(self) -> str:
        return f"{self.school_id}/{self.id}"

    @property
    def label(self) -> str:
        return f"{self.school_name} · {self.name} ({self.key})"

    def qr_png(self, pixels: int = 650) -> bytes:
        import qrcode

        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
        qr.add_data(self.profile, optimize=0)
        qr.make(fit=True)
        qr.box_size = max(1, pixels // (qr.modules_count + 8))
        output = io.BytesIO()
        qr.make_image(fill_color="black", back_color="white").save(output)
        return output.getvalue()


class AmbiguousRooms(ValueError):
    def __init__(self, rooms: list[Room]):
        self.rooms = rooms
        super().__init__("Multiple local rooms. Select --room from " + ", ".join(r.key for r in rooms))


def normalized(host: str) -> Address:
    ip = ip_address(host)
    return (ip.ipv4_mapped or ip) if isinstance(ip, IPv6Address) else ip


def destinations(host: str) -> set[Address]:
    try:
        addresses = {normalized(host)}
    except ValueError:
        answers = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        if not answers or any(len(addr) == 4 and addr[3] for *_, addr in answers):
            raise ValueError("Expected unscoped LAN addresses for every school endpoint")
        addresses = {normalized(str(addr[0])) for *_, addr in answers}
    for ip in addresses:
        check_address(ip, plaintext=True)
    return addresses


def local_addresses() -> set[Address]:
    addresses = set()
    for entries in psutil.net_if_addrs().values():
        for entry in entries:
            if entry.family in (socket.AF_INET, socket.AF_INET6):
                ip = normalized(entry.address.split("%")[0])
                if not ip.is_loopback and not ip.is_unspecified:
                    addresses.add(ip)
    return addresses


def select_room(schools: list[dict[str, Any]], mode: str, override: str | None) -> Room | None:
    """Check all profiles, including inactive rooms, before choosing a local listener."""
    if schools and mode not in ("disabled", "direct"):
        raise ValueError("School listeners require direct TLS or explicitly disabled TLS")
    local = local_addresses() if schools else set()
    school_ids: set[str] = set()
    matches: list[Room] = []
    for school in schools:
        if school["id"] in school_ids or type(school["version"]) is not int:
            raise ValueError("Duplicate school ID or invalid school version")
        school_ids.add(school["id"])
        if any(len(s.encode()) > 32 for s in school["wifi_ssids"]):
            raise ValueError("Expected SSIDs of at most 32 UTF-8 bytes")
        payload = json.dumps(school, separators=(",", ":"), ensure_ascii=False).encode()
        if len(payload) > 2048:
            raise ValueError("School QR exceeds 2048 UTF-8 bytes")
        ids: set[str] = set()
        authorities: set[tuple[str, int]] = set()
        endpoints: set[tuple[Address, int]] = set()
        for room in school["classrooms"]:
            endpoint = room["broker"]
            host = advertised_host(endpoint)
            url = urlsplit(endpoint)
            assert url.port
            if url.scheme != ("ws" if mode == "disabled" else "wss"):
                raise ValueError("School endpoint must match the configured TLS mode")
            addresses = destinations(host)
            targets = {(ip, url.port) for ip in addresses}
            if room["id"] in ids or (host, url.port) in authorities or endpoints.intersection(targets):
                raise ValueError("Duplicate room ID or broker endpoint")
            ids.add(room["id"])
            authorities.add((host, url.port))
            endpoints.update(targets)
            assigned = addresses & local
            if len(assigned) > 1:
                raise ValueError("Use one local IP per room endpoint")
            if assigned:
                matches.append(
                    Room(
                        school["id"],
                        school["name"],
                        room["id"],
                        room["name"],
                        endpoint,
                        str(assigned.pop()),
                        payload,
                    )
                )
    if override is not None:
        for match in matches:
            if match.key == override:
                return match
        raise ValueError("--room must identify a locally matched school-id/room-id")
    if len(matches) > 1:
        raise AmbiguousRooms(matches)
    return matches[0] if matches else None
