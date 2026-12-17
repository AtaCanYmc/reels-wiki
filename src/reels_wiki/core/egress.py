"""Egress guard for URLs that come from remote metadata (RW-207, SE-1).

Subtitle and image URLs are taken from ``yt-dlp`` output, which the media platform controls. Before
each request, and again on every redirect hop, the host is resolved and the request is refused when any
address is not globally routable (loopback, private, shared/CGNAT, link-local, reserved, unspecified) or is multicast. Response bodies are
capped in size.

Residual risk: the HTTP client resolves the name again when it connects, so a DNS answer that changes
between the check and the connection (rebinding) is not covered. Pinning the checked address would
need a custom transport and is left for the HTTP hardening work in RW-207.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Callable
from urllib.parse import urljoin, urlparse

import httpx

DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5

Resolver = Callable[[str, int], list[str]]


class EgressBlocked(httpx.HTTPError):
    """A request was refused because its target is not a public internet address, or broke a limit."""


def _system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # is_global excludes private, shared (100.64/10, carrier-grade NAT), loopback, link-local and reserved ranges.
    return ip.is_global and not ip.is_multicast


def check_url(url: str, *, resolver: Resolver = _system_resolver) -> None:
    """Raise :class:`EgressBlocked` unless ``url`` is http(s) and every address of its host is public."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise EgressBlocked(f"refused non-http(s) URL scheme: {parsed.scheme!r}")
    host = parsed.hostname
    if not host:
        raise EgressBlocked("refused URL without a host")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addresses = resolver(host, port)
    except (OSError, UnicodeError) as exc:
        raise EgressBlocked(f"could not resolve {host}: {exc}") from exc
    if not addresses:
        raise EgressBlocked(f"{host} resolved to no address")
    blocked = [a for a in addresses if not is_public_address(a)]
    if blocked:
        raise EgressBlocked(f"refused {host}: resolves to non-public address {blocked[0]}")


def safe_get(
    url: str,
    *,
    timeout: float = 20.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    client: httpx.Client | None = None,
    resolver: Resolver = _system_resolver,
) -> bytes:
    """GET ``url`` with the egress check on every hop and a body size cap. Raises ``httpx.HTTPError``."""
    own = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        current = url
        for _hop in range(max_redirects + 1):
            check_url(current, resolver=resolver)
            with http.stream("GET", current, timeout=timeout, follow_redirects=False) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise EgressBlocked("redirect without a Location header")
                    current = urljoin(current, location)
                    continue
                resp.raise_for_status()
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise EgressBlocked(f"response larger than {max_bytes} bytes")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise EgressBlocked(f"response larger than {max_bytes} bytes")
                return bytes(body)
        raise EgressBlocked(f"more than {max_redirects} redirects")
    finally:
        if own:
            http.close()
