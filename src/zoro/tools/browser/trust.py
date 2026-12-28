"""Production browser destination policy. Every address must be globally routable unicast.

This is deliberately independent of action approvals and of the eval fixture proxy.
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlsplit

from zoro.tools.base import ToolError
from zoro.tools.browser.page_state import validate_url

_BLOCKED = "Destination rejected by browser network trust policy"


@dataclass(frozen=True)
class Destination:
    host: str
    port: int
    address: str
    family: int


def _origin(url: str, *, explicit_port: bool = False) -> tuple[str, str, int]:
    validate_url(url)
    parts = urlsplit(url)
    host = parts.hostname
    assert host is not None  # validate_url checked this.
    if "\\" in url or "%" in host or any(c.isspace() for c in url):
        raise ToolError("invalid_url", "Use an unambiguous HTTP(S) URL")
    try:
        host = host.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ToolError("invalid_url", "Use an unambiguous HTTP(S) URL") from exc
    if not host or parts.port == 0 or (explicit_port and parts.port is None):
        raise ToolError("invalid_url", "Use an HTTP(S) URL with a valid host and port")
    return parts.scheme, host, parts.port or (443 if parts.scheme == "https" else 80)


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # is_global alone admits IPv4/IPv6 multicast (224.0.0.0/4, ff00::/8) and
    # translation/reserved ranges that report global True (for example NAT64
    # 64:ff9b::/96). Those are never globally routable unicast destinations.
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


class DestinationTrust:
    """Exact-origin overrides are operator configuration, never tool/model arguments."""

    def __init__(self, trusted_destinations: tuple[str, ...] = ()) -> None:
        trusted = set()
        for url in trusted_destinations:
            try:
                origin = _origin(url, explicit_port=True)
                parts = urlsplit(url)
                if parts.path not in {"", "/"} or parts.query or parts.fragment:
                    raise ValueError
            except (ToolError, ValueError) as exc:
                raise ValueError(
                    "Trusted destinations must be exact HTTP(S) origins with ports"
                ) from exc
            trusted.add(origin)
        self._trusted = frozenset(trusted)

    async def _lookup(self, host: str, port: int) -> list[tuple[int, str]]:
        answers = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM),
            timeout=3.0,
        )
        return [(int(family), cast(str, sockaddr[0])) for family, _, _, _, sockaddr in answers]

    async def check(self, url: str) -> Destination:
        scheme, host, port = _origin(url)
        trusted = (scheme, host, port) in self._trusted
        if not trusted and (host == "localhost" or host.endswith(".localhost")):
            raise ToolError("network_trust_blocked", _BLOCKED)
        try:
            addresses = await self._lookup(host, port)
            if not addresses or (not trusted and not all(_public(ip) for _, ip in addresses)):
                raise ToolError("network_trust_blocked", _BLOCKED)
        except (OSError, TimeoutError, ValueError) as exc:
            raise ToolError("network_trust_blocked", _BLOCKED) from exc
        family, address = addresses[0]
        return Destination(host, port, address, family)
