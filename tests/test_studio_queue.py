"""Studio S1: read-only Queue Inspector routes over the fenced SQLite queue."""
from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from reels_wiki.core.config import Config
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.storage.sqlite_queue import SQLiteQueueStore, lease_token_fingerprint

TOKEN = "queue-test-token-123"
URLS = [f"https://www.instagram.com/reel/{c * 11}/" for c in "ABCDE"]
CODES = [c * 11 for c in "ABCDE"]


def _get(port: int, path: str, token: str | None = TOKEN) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}"} if token else {})
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, json.loads(raw)
    finally:
        conn.close()


def _iso(delta_s: int = 0) -> str:
    return (datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=delta_s)).isoformat()


@pytest.fixture()
def queue_server(tmp_path: Path) -> Iterator[tuple[int, Path, dict[str, str]]]:
    qm = QueueManager(tmp_path)
    for url in URLS:
        qm.enqueue(url)
    store = SQLiteQueueStore(tmp_path)
    tokens = {
        "live": store.claim(CODES[0], "host:1", ttl_seconds=120),
        "expired": store.claim(CODES[1], "host:2", ttl_seconds=10, now_iso=_iso(-3600)),
    }
    retry_token = store.claim(CODES[2], "host:3", ttl_seconds=120)
    store.update_status(CODES[2], "failed", error="TimeoutError: slow api_key=sk_live_SECRET123", lease_token=retry_token,
                        error_class="retryable")
    store.update_status(CODES[3], "processed", note_path="Notes/x.md")
    tokens["retry"] = retry_token
    cfg = Config.model_validate({"vault_path": tmp_path, "queue": {"fencing": True}})
    srv = make_http_server(cfg, port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv.server_address[1], tmp_path, {k: v for k, v in tokens.items() if v}
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


def test_jobs_list_shows_lease_state(queue_server: tuple[int, Path, dict[str, str]]) -> None:
    port, _, tokens = queue_server
    status, data = _get(port, "/v1/queue/jobs")
    assert status == 200 and data["api_version"] == 1
    assert data["fencing"] is True and data["lease_ttl_seconds"] == 120 and data["heartbeat_seconds"] == 40
    assert data["total"] == 5 and data["counts"] == {"processing": 2, "pending": 2, "processed": 1}
    jobs = {j["shortcode"]: j for j in data["jobs"]}
    live = jobs[CODES[0]]
    assert live["lease_live"] is True and live["lease_epoch"] == 1 and live["lease_owner"] == "host:1"
    assert live["lease_token_fp"] == lease_token_fingerprint(tokens["live"])
    assert 100 <= live["lease_seconds_left"] <= 120 and live["heartbeat_age_seconds"] <= 5
    expired = jobs[CODES[1]]
    assert expired["status"] == "processing" and expired["lease_live"] is False and expired["lease_seconds_left"] < 0
    retry = jobs[CODES[2]]
    assert retry["status"] == "pending" and retry["last_error_class"] == "retryable"
    assert retry["retry_in_seconds"] > 0 and retry["lease_token_fp"] is None and retry["lease_epoch"] == 1
    assert "sk_live_SECRET123" not in retry["error"]
    assert jobs[CODES[3]]["lease_seconds_left"] is None


def test_raw_lease_tokens_never_leave_the_server(queue_server: tuple[int, Path, dict[str, str]]) -> None:
    port, _, tokens = queue_server
    paths = ["/v1/queue/jobs", "/queue?limit=50"]
    for code in CODES:
        paths += [f"/v1/queue/jobs/{code}", f"/v1/queue/jobs/{code}/events"]
    for path in paths:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", path, headers={"Authorization": f"Bearer {TOKEN}"})
        raw = conn.getresponse().read().decode("utf-8")
        conn.close()
        for tok in tokens.values():
            assert tok not in raw, path
        assert "lease_token\"" not in raw, path


def test_status_filter_pagination_and_validation(queue_server: tuple[int, Path, dict[str, str]]) -> None:
    port = queue_server[0]
    _, data = _get(port, "/v1/queue/jobs?status=processing")
    assert data["total"] == 2 and {j["status"] for j in data["jobs"]} == {"processing"}
    _, page1 = _get(port, "/v1/queue/jobs?limit=2&offset=0")
    _, page2 = _get(port, "/v1/queue/jobs?limit=2&offset=2")
    _, page3 = _get(port, "/v1/queue/jobs?limit=2&offset=4")
    seen = [j["shortcode"] for p in (page1, page2, page3) for j in p["jobs"]]
    assert sorted(seen) == sorted(CODES) and page3["count"] == 1
    assert _get(port, "/v1/queue/jobs?status=bogus")[0] == 400
    assert _get(port, "/v1/queue/jobs?limit=x")[0] == 400
    _, big = _get(port, "/v1/queue/jobs?limit=100000")
    assert big["limit"] == 200


def test_job_detail_and_events(queue_server: tuple[int, Path, dict[str, str]]) -> None:
    port = queue_server[0]
    status, data = _get(port, f"/v1/queue/jobs/{CODES[2]}")
    assert status == 200 and data["job"]["shortcode"] == CODES[2]
    status, ev = _get(port, f"/v1/queue/jobs/{CODES[2]}/events")
    assert status == 200
    assert [e["event_type"] for e in ev["events"]] == ["enqueued", "claimed", "retry_scheduled"]
    assert ev["events"][0]["id"] < ev["events"][-1]["id"]
    _, last = _get(port, f"/v1/queue/jobs/{CODES[2]}/events?limit=1")
    assert [e["event_type"] for e in last["events"]] == ["retry_scheduled"]


@pytest.mark.parametrize("path", ["/v1/queue/jobs/NOPE", "/v1/queue/jobs/NOPE/events", f"/v1/queue/jobs/{CODES[0]}/other",
                                  "/v1/queue/jobs/"])
def test_unknown_jobs_and_routes_404(queue_server: tuple[int, Path, dict[str, str]], path: str) -> None:
    assert _get(queue_server[0], path)[0] == 404


def test_queue_routes_need_token(queue_server: tuple[int, Path, dict[str, str]]) -> None:
    for path in ("/v1/queue/jobs", f"/v1/queue/jobs/{CODES[0]}", f"/v1/queue/jobs/{CODES[0]}/events"):
        assert _get(queue_server[0], path, token=None)[0] == 401


def test_v0_queue_route_shape_unchanged(queue_server: tuple[int, Path, dict[str, str]]) -> None:
    _, data = _get(queue_server[0], "/queue?limit=50")
    keys = set(data["items"][0])
    assert keys == {"schema_version", "shortcode", "url", "source", "status", "enqueued_at", "updated_at", "note_path",
                    "skip_reason", "error", "attempts"}


def test_empty_library_has_no_queue_and_creates_none(tmp_path: Path) -> None:
    store = SQLiteQueueStore(tmp_path)
    assert store.list_jobs() == {"total": 0, "counts": {}, "jobs": []}
    assert store.get_job_view("X") is None and store.recent_events("X") == []
    assert not store.db_path.exists()


def test_fingerprint_is_stable_and_short() -> None:
    assert lease_token_fingerprint(None) is None
    fp = lease_token_fingerprint("abc")
    assert fp == lease_token_fingerprint("abc") and len(fp or "") == 8 and fp != "abc"
