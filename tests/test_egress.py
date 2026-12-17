"""SE-1 (RW-207): remote-metadata URLs must not reach private, loopback or link-local addresses."""
from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from reels_wiki.core.egress import EgressBlocked, check_url, is_public_address, safe_get
from reels_wiki.pipeline import extractor

PUBLIC = "93.184.216.34"


def resolver_for(table: dict[str, list[str]]):
    def resolve(host: str, _port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host {host}")
        return table[host]

    return resolve


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254", "0.0.0.0", "::1", "fe80::1",
     "fc00::1", "::ffff:127.0.0.1", "224.0.0.1", "100.64.0.1"],
)
def test_non_public_addresses_are_refused(address: str) -> None:
    assert not is_public_address(address)
    with pytest.raises(EgressBlocked):
        check_url("https://cdn.example/x.vtt", resolver=resolver_for({"cdn.example": [address]}))


def test_public_address_is_allowed() -> None:
    assert is_public_address(PUBLIC)
    check_url("https://cdn.example/x.vtt", resolver=resolver_for({"cdn.example": [PUBLIC]}))


def test_any_private_answer_among_several_is_refused() -> None:
    with pytest.raises(EgressBlocked):
        check_url("https://cdn.example/x", resolver=resolver_for({"cdn.example": [PUBLIC, "10.0.0.1"]}))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://cdn.example/x", "gopher://x", "http:///nohost"])
def test_bad_schemes_and_hostless_urls_are_refused(url: str) -> None:
    with pytest.raises(EgressBlocked):
        check_url(url, resolver=resolver_for({}))


def test_literal_ip_urls_are_checked_too() -> None:
    with pytest.raises(EgressBlocked):
        check_url("http://169.254.169.254/latest/meta-data/", resolver=lambda h, p: [h])


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_redirect_to_a_private_host_is_refused_at_the_hop() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.host == "cdn.example":
            return httpx.Response(302, headers={"location": "http://internal.example/secret"})
        return httpx.Response(200, content=b"secret")

    resolve = resolver_for({"cdn.example": [PUBLIC], "internal.example": ["10.1.2.3"]})
    with pytest.raises(EgressBlocked):
        safe_get("https://cdn.example/sub.vtt", client=_client(handler), resolver=resolve)
    assert seen == ["https://cdn.example/sub.vtt"]


def test_public_redirect_chain_is_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(301, headers={"location": "/b"})
        return httpx.Response(200, content=b"WEBVTT")

    body = safe_get("https://cdn.example/a", client=_client(handler), resolver=resolver_for({"cdn.example": [PUBLIC]}))
    assert body == b"WEBVTT"


def test_redirect_loop_is_capped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/again"})

    with pytest.raises(EgressBlocked, match="redirects"):
        safe_get("https://cdn.example/a", client=_client(handler), resolver=resolver_for({"cdn.example": [PUBLIC]}), max_redirects=3)


def test_oversized_body_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 2048)

    with pytest.raises(EgressBlocked, match="larger"):
        safe_get("https://cdn.example/a", client=_client(handler), resolver=resolver_for({"cdn.example": [PUBLIC]}), max_bytes=1024)


def test_http_errors_still_raise() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    with pytest.raises(httpx.HTTPStatusError):
        safe_get("https://cdn.example/a", client=_client(handler), resolver=resolver_for({"cdn.example": [PUBLIC]}))


def test_extractor_skips_subtitles_and_images_on_blocked_hosts() -> None:
    info = {"subtitles": {"en": [{"ext": "vtt", "url": "http://169.254.169.254/sub.vtt"}]}}
    with patch("reels_wiki.core.egress.httpx.Client") as client:
        assert extractor._fetch_subtitles(info) == ""
        assert extractor._download_images(["http://127.0.0.1:8080/img.jpg"], outdir=None) == []  # type: ignore[arg-type]
    client.return_value.stream.assert_not_called()
