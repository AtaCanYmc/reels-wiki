from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path

import pytest

from reels_wiki.core.config import Config
from reels_wiki.core.utils import redact_secrets
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.interfaces.http_server import make_http_server


def _raw_request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict | None = None,
) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    finally:
        conn.close()


def test_loopback_generates_default_auth_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REELS_WIKI_HTTP_TOKEN", raising=False)
    server = make_http_server(Config(vault_path=tmp_path), port=0)
    assert server.auth_token and len(server.auth_token) >= 32
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status_unauth, _, _ = _raw_request(port, "GET", "/stats")
        assert status_unauth == 401

        status_ok, _, raw = _raw_request(
            port,
            "GET",
            "/stats",
            headers={"Authorization": f"Bearer {server.auth_token}"},
        )
        assert status_ok == 200
        assert json.loads(raw)["total"] == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_dns_rebinding_host_header_rejected(tmp_path: Path) -> None:
    server = make_http_server(Config(vault_path=tmp_path), port=0, token="sec-tok")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, raw = _raw_request(
            port,
            "GET",
            "/health",
            headers={"Host": "evil.attacker.com:8765"},
        )
        assert status == 403
        assert json.loads(raw)["error"] == "Forbidden host"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cors_origin_allowlist_and_rejection(tmp_path: Path) -> None:
    server = make_http_server(Config(vault_path=tmp_path), port=0, token="sec-tok")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Disallowed browser origin on POST must be rejected and never receive wildcard ACAO
        status_bad, hdrs_bad, _ = _raw_request(
            port,
            "POST",
            "/ingest",
            headers={"Origin": "https://evil.example", "Authorization": "Bearer sec-tok"},
            body={"url": "https://www.instagram.com/reel/DAbCdEfGhIj/"},
        )
        assert status_bad == 403
        assert hdrs_bad.get("access-control-allow-origin") is None

        # Allowed extension origin succeeds and echoes exact origin + Vary: Origin
        ext_origin = "chrome-extension://abcdefghijklmnop"
        status_ok, hdrs_ok, raw_ok = _raw_request(
            port,
            "POST",
            "/ingest",
            headers={"Origin": ext_origin, "Authorization": "Bearer sec-tok"},
            body={"url": "https://www.instagram.com/reel/DAbCdEfGhIj/"},
        )
        assert status_ok == 200
        assert hdrs_ok.get("access-control-allow-origin") == ext_origin
        assert hdrs_ok.get("vary") == "Origin"
        assert json.loads(raw_ok)["result"] == "enqueued"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_secret_redaction_and_queue_error_masking(tmp_path: Path) -> None:
    sample = "Failed with gsk_1234567890abcdef and AIzaSyD1234567890abc and Bearer supersecrettoken"
    redacted = redact_secrets(sample)
    assert "gsk_1234567890abcdef" not in redacted
    assert "AIzaSyD1234567890abc" not in redacted
    assert "supersecrettoken" not in redacted

    qm = QueueManager(tmp_path)
    qm.enqueue("https://www.instagram.com/reel/DAbCdEfGhIj/", source="cli")
    qm.update_status("DAbCdEfGhIj", "failed", error=sample)

    server = make_http_server(Config(vault_path=tmp_path), port=0, token="sec-tok")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, raw = _raw_request(
            port,
            "GET",
            "/queue?limit=5",
            headers={"Authorization": "Bearer sec-tok"},
        )
        assert status == 200
        err = json.loads(raw)["items"][0]["error"]
        assert "gsk_1234567890abcdef" not in err
        assert "AIzaSyD1234567890abc" not in err
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cors_origin_rejects_malformed_and_crlf_extension_origins(tmp_path: Path) -> None:
    server = make_http_server(Config(vault_path=tmp_path), port=0, token="sec-tok")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Malformed extension origin with extra path/characters must be rejected
        status_bad, hdrs_bad, _ = _raw_request(
            port,
            "OPTIONS",
            "/ingest",
            headers={"Origin": "chrome-extension://abcdefghijklmnop/evil"},
        )
        assert status_bad == 403
        assert hdrs_bad.get("access-control-allow-origin") is None

        # Folded Origin header (obs-fold) containing CRLF must not be echoed or split response headers
        raw_req = (
            f"OPTIONS /ingest HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Origin: chrome-extension://abcdefghijklmnop\r\n"
            " X-Injected: evil\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(raw_req)
            chunks: list[bytes] = []
            while chunk := sock.recv(4096):
                chunks.append(chunk)
        raw_resp = b"".join(chunks).decode("iso-8859-1")
        assert raw_resp.startswith("HTTP/1.0 403 ")
        assert "X-Injected:" not in raw_resp
        assert "Access-Control-Allow-Origin:" not in raw_resp
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
