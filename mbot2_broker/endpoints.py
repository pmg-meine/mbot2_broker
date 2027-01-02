"""Shared WebSocket endpoint checks for pairing and school profiles."""

from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import urlsplit

from .protocol import SCHEMAS

LAN = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
UNSUITABLE = tuple(map(ip_network, ("0.0.0.0/8", "240.0.0.0/4", "::/96")))


def check_address(address: IPv4Address | IPv6Address, plaintext: bool) -> None:
    if isinstance(address, IPv6Address):
        if address.scope_id is not None:
            raise ValueError("Scoped bridge addresses are forbidden")
        address = address.ipv4_mapped or address
    if (
        address.is_loopback
        or address.is_multicast
        or address.is_link_local
        or any(address in network for network in UNSUITABLE)
    ):
        raise ValueError("Bridge advertisement requires a reachable unicast address")
    if plaintext and not any(address in network for network in LAN):
        raise ValueError("Unencrypted bridge requires private IPv4 or unique local IPv6")


def advertised_host(endpoint: str) -> str:
    if not SCHEMAS["bridgeEndpoint"].is_valid(endpoint):
        raise ValueError("Expected ws://host:port or wss://host:port without a path")
    url = urlsplit(endpoint)
    host = url.hostname
    assert host
    try:
        address = ip_address(host)
    except ValueError:
        if len(host) > 253 or not host.split(".")[-1][0].isalpha():
            raise ValueError("Invalid advertised hostname") from None
    else:
        check_address(address, url.scheme == "ws")
    return host
