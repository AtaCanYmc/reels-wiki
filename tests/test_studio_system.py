"""Studio S0: security headers, static Studio assets and read-only /v1/system diagnostics."""
from __future__ import annotations

import http.client
import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from reels_wiki.core.config import Config
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.interfaces import studio_api
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.library.store import LibraryStore

TOKEN = "studio-test-token-123"
FAKE_GROQ = "gsk_FAKEFAKEFAKEFAKE1234567890"
FAKE_GEMINI = "AIzaFAKEFAKEFAKEFAKE12345"
SYSTEM_ROUTES = ("/v1/system/health", "/v1/system/health?deep=1", "/v1/system/config", "/v1/system/providers",
                 "/v1/system/storage", "/v1/system/logs")


def _request(port: int, path: str, *, token: str | None = TOKEN, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        conn.request("GET", path, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read().decode("utf-8")
    finally:
        conn.close()


@pytest.fixture()
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[int, Path]]:
    monkeypatch.setenv("GROQ_API_KEY", FAKE_GROQ)
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    cfg = Config(vault_path=tmp_path, groq_api_key=FAKE_GROQ, gemini_api_key=FAKE_GEMINI, telegram_allowed_chat_id=4242)
    srv = make_http_server(cfg, port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv.server_address[1], tmp_path
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


def test_security_headers_on_json_dashboard_and_studio(server: tuple[int, Path]) -> None:
    port, _ = server
    cases = (("/health", None), ("/stats", TOKEN), ("/nope", TOKEN), ("/", None), ("/studio", None), ("/v1/system/storage", TOKEN))
    for path, token in cases:
        status, headers, _ = _request(port, path, token=token)
        assert status in (200, 404), path
        assert headers["x-content-type-options"] == "nosniff", path
        assert headers["x-frame-options"] == "DENY", path
        assert headers["referrer-policy"] == "no-referrer", path
        assert "frame-ancestors 'none'" in headers["content-security-policy"], path
    _, json_headers, _ = _request(port, "/stats")
    assert json_headers["content-security-policy"].startswith("default-src 'none'")
    assert json_headers["cache-control"] == "no-store"


def test_studio_assets_served_with_strict_csp(server: tuple[int, Path]) -> None:
    port, _ = server
    for path, ctype in (("/studio", "text/html"), ("/studio/", "text/html"), ("/studio/index.html", "text/html"),
                        ("/studio/app.js", "text/javascript"), ("/studio/styles.css", "text/css")):
        status, headers, body = _request(port, path, token=None)
        assert status == 200, path
        assert headers["content-type"].startswith(ctype), path
        csp = headers["content-security-policy"]
        assert "script-src 'self';" in csp and "unsafe-inline" not in csp
        assert body
    _, _, html = _request(port, "/studio", token=None)
    assert "<script>" not in html and "onclick" not in html  # nothing inline, so the CSP holds
    _, _, js = _request(port, "/studio/app.js", token=None)
    assert "innerHTML" not in js


@pytest.mark.parametrize("path", ["/studio/../config.yaml", "/studio/%2e%2e/http_server.py", "/studio/http_server.py", "/studio/x.js"])
def test_studio_asset_allowlist(server: tuple[int, Path], path: str) -> None:
    status, _, _ = _request(server[0], path, token=None)
    assert status == 404


@pytest.mark.parametrize("path", SYSTEM_ROUTES)
def test_system_routes_need_token(server: tuple[int, Path], path: str) -> None:
    assert _request(server[0], path, token=None)[0] == 401
    assert _request(server[0], path, token="wrong-token-xyz")[0] == 401


def test_system_routes_never_return_secrets(server: tuple[int, Path]) -> None:
    port, _ = server
    logging.getLogger("reels_wiki.test").warning("upstream said api_key=%s and %s", FAKE_GROQ, FAKE_GEMINI)
    for path in SYSTEM_ROUTES:
        status, _, raw = _request(port, path)
        assert status == 200, (path, raw)
        for secret in (FAKE_GROQ, FAKE_GEMINI, TOKEN, "4242"):
            assert secret not in raw, (path, secret)
        assert json.loads(raw)["api_version"] == 1


def test_config_reports_secrets_as_booleans(server: tuple[int, Path]) -> None:
    _, _, raw = _request(server[0], "/v1/system/config")
    data = json.loads(raw)
    assert data["secrets"]["groq_api_key"] == {"set": True}
    assert data["secrets"]["gemini_api_key"] == {"set": True}
    assert data["secrets"]["telegram_allowed_chat_id"] == {"set": True}
    for key in ("groq_api_key", "gemini_api_key", "telegram_bot_token", "telegram_allowed_chat_id"):
        assert key not in data["config"]
    assert "ollama_api_key" not in data["config"]["synthesis"]


def test_health_on_empty_library_creates_nothing(server: tuple[int, Path]) -> None:
    port, root = server
    _, _, raw = _request(port, "/v1/system/health?deep=1")
    data = json.loads(raw)
    assert data["queue"] == {**data["queue"], "exists": False, "ok": True}
    assert data["library"]["exists"] is False
    assert data["reconcile"]["skipped"]
    assert any("synthesis.contract" in h for h in data["hints"])
    assert any("library.enabled" in h for h in data["hints"])
    assert not (root / "sources" / ".reels_queue.sqlite").exists()
    assert not (root / "sources" / "library.sqlite").exists()


def test_health_and_storage_on_populated_library(server: tuple[int, Path]) -> None:
    port, root = server
    QueueManager(root).enqueue("https://www.instagram.com/reel/ABCDEFGHIJK/")
    LibraryStore(root).counts()  # creates and migrates the library
    _, _, raw = _request(port, "/v1/system/health?deep=1")
    data = json.loads(raw)
    assert data["queue"]["ok"] and data["queue"]["jobs_by_status"] == {"pending": 1}
    assert data["queue"]["schema_versions"] == [1, 2]
    lib = data["library"]
    assert lib["ok"] and lib["pending_migrations"] == 0 and lib["foreign_key_problems"] == 0
    assert lib["counts"]["sources"] == 0
    assert data["reconcile"]["ok"] is True
    _, _, raw = _request(port, "/v1/system/storage")
    storage = json.loads(raw)
    assert storage["queue_db"]["exists"] and storage["queue_db"]["bytes"] > 0
    assert storage["library_db"]["exists"]
    assert storage["artifacts"]["files"] == 0


def test_health_reports_unreadable_database(server: tuple[int, Path]) -> None:
    port, root = server
    db = root / "sources" / "library.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(b"not a database at all, just bytes" * 10)
    _, _, raw = _request(port, "/v1/system/health")
    lib = json.loads(raw)["library"]
    assert lib["ok"] is False and "error" in lib


def test_providers_report_readiness_without_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    cfg = Config.model_validate({"vault_path": tmp_path, "synthesis": {"provider": "ollama"},
                                 "extraction": {"whisper_provider": "local", "enable_vision_fallback": False}})
    data = studio_api.system_providers(cfg)
    names = {p["name"]: p for p in data["synthesis"]}
    assert names["ollama"]["role"] == "primary" and names["ollama"]["ready"]
    assert names["groq"]["key_set"] is False and names["groq"]["ready"] is False
    assert data["vision"]["ready"] is False
    assert data["paid_calls_possible"] is False


def test_log_buffer_redacts_filters_and_pages() -> None:
    buf = studio_api.LogBuffer(capacity=3)
    logger = logging.getLogger("reels_wiki.studio-buffer-test")
    logger.addHandler(buf)
    logger.setLevel(logging.DEBUG)
    try:
        logger.debug("one")
        logger.info("token=%s", "abcdefghijkl")
        logger.warning("auth %s %s", "Bear" + "er", "abcdefghijkl" + "mnop")  # built at runtime: a fake value, kept out of scanners
        logger.error("four %s", FAKE_GROQ)
    finally:
        logger.removeHandler(buf)
    rows = buf.read()
    assert [r["seq"] for r in rows] == [2, 3, 4]  # capacity keeps the newest three
    assert all("abcdefghijkl" not in r["message"] and FAKE_GROQ not in r["message"] for r in rows)
    assert [r["level"] for r in buf.read(min_level=logging.WARNING)] == ["WARNING", "ERROR"]
    assert [r["seq"] for r in buf.read(since=3)] == [4]


def test_logs_route_rejects_unknown_level(server: tuple[int, Path]) -> None:
    status, _, raw = _request(server[0], "/v1/system/logs?level=LOUD")
    assert status == 400 and "unknown log level" in raw
    assert _request(server[0], "/v1/system/logs?since=x")[0] == 400


def test_unknown_system_route_is_404(server: tuple[int, Path]) -> None:
    assert _request(server[0], "/v1/system/secrets")[0] == 404


def test_read_only_connection_does_not_create_files(tmp_path: Path) -> None:
    with pytest.raises(sqlite3.Error):
        studio_api._ro_connect(tmp_path / "missing.sqlite").execute("SELECT 1")
    assert not (tmp_path / "missing.sqlite").exists()
