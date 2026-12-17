"""Studio S7: scripted faults and simulated lease expiry, only inside a mock sandbox."""
from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from reels_wiki.core.config import Config
from reels_wiki.extractors import fixture
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.interfaces import sandbox, studio_api
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.pipeline.runner import process_queue
from reels_wiki.storage.sqlite_queue import LeaseLost, SQLiteQueueStore

TOKEN = "fault-test-token-123"
SC = "MOCKtrRedis"
URL = f"https://www.instagram.com/reel/{SC}/"


def _call(port: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    fixture.clear_faults()
    yield
    fixture.clear_faults()


@pytest.fixture()
def sb_cfg(tmp_path: Path) -> Config:
    cfg = sandbox.sandbox_config(sandbox.prepare_sandbox(tmp_path / "sb"))
    QueueManager(cfg.library_root).enqueue(URL)
    return cfg


def _serve(cfg: Config) -> Iterator[int]:
    srv = make_http_server(cfg, port=0, token=TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def port(sb_cfg: Config) -> Iterator[int]:
    yield from _serve(sb_cfg)


def _job(cfg: Config) -> dict[str, Any]:
    job = SQLiteQueueStore(cfg.library_root).get_job_view(SC)
    assert job is not None
    return job


def test_scripted_retryable_failure_retries_then_dead_letters(sb_cfg: Config, port: int) -> None:
    max_attempts = _job(sb_cfg)["max_attempts"]
    status, data = _call(port, "POST", "/v1/sandbox/faults", {"shortcode": SC, "outcome": "retryable", "times": max_attempts})
    assert status == 200 and len(data["faults"][SC]) == max_attempts
    for attempt in range(1, max_attempts):
        assert process_queue(cfg=sb_cfg)["failed"] == 1
        job = _job(sb_cfg)
        assert job["status"] == "pending" and job["attempts"] == attempt and job["last_error_class"] == "retryable"
        assert job["next_attempt_at"] and job["retry_in_seconds"] > 0
        assert process_queue(cfg=sb_cfg)["selected"] == 0  # not due yet
        status, data = _call(port, "POST", f"/v1/sandbox/jobs/{SC}/retry-now", {})
        assert status == 200 and data["job"]["retry_in_seconds"] <= 0
    assert process_queue(cfg=sb_cfg)["failed"] == 1
    job = _job(sb_cfg)
    assert job["status"] == "dead_letter" and job["attempts"] == max_attempts
    events = [e["event_type"] for e in SQLiteQueueStore(sb_cfg.library_root).list_events(SC)]
    retries = max_attempts - 1
    assert events.count("retry_scheduled") == retries and events.count("retry_due") == retries and events[-1] == "dead_letter"
    assert _call(port, "POST", f"/v1/sandbox/jobs/{SC}/retry-now", {})[0] == 409
    assert _call(port, "GET", "/v1/sandbox/faults")[1]["faults"] == {}


def test_scripted_permanent_failure_stays_failed(sb_cfg: Config, port: int) -> None:
    _call(port, "POST", "/v1/sandbox/faults", {"shortcode": SC, "outcome": "permanent"})
    assert process_queue(cfg=sb_cfg)["failed"] == 1
    job = _job(sb_cfg)
    assert job["status"] == "failed" and job["last_error_class"] == "permanent" and job["next_attempt_at"] is None
    assert "scripted permanent" in job["error"]


def test_expired_lease_is_reclaimed_and_the_old_token_loses(sb_cfg: Config, port: int) -> None:
    # A slow extraction holds the lease while the background task runs.
    status, _ = _call(port, "POST", "/v1/sandbox/faults", {"shortcode": SC, "outcome": "slow", "delay_ms": 1500})
    assert status == 200
    status, data = _call(port, "POST", "/v1/tasks", {"kind": "process"})
    assert status == 202
    task_id = data["task"]["task_id"]
    deadline = time.monotonic() + 10
    while _job(sb_cfg)["status"] != "processing":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    held = _job(sb_cfg)
    status, data = _call(port, "POST", f"/v1/sandbox/leases/{SC}/expire", {})
    assert status == 200 and data["reclaimed"] >= 1 and data["job"]["status"] == "pending"
    assert data["clock"] > held["lease_expires_at"]
    while True:
        task = _call(port, "GET", f"/v1/tasks/{task_id}")[1]["task"]
        if task["status"] != "running":
            break
        time.sleep(0.05)
    result = task["events"][0]
    assert result["status"] == "failed" and "lease lost" in result["error"]
    job = _job(sb_cfg)
    assert job["status"] == "pending" and job["attempts"] == 1  # the lost worker wrote nothing
    events = [e["event_type"] for e in SQLiteQueueStore(sb_cfg.library_root).list_events(SC)]
    assert "lease_expired" in events
    assert process_queue(cfg=sb_cfg)["processed"] == 1


def test_old_token_write_raises_lease_lost(sb_cfg: Config) -> None:
    store = SQLiteQueueStore(sb_cfg.library_root)
    token = store.claim(SC, "host:1", ttl_seconds=120)
    assert token is not None
    found = studio_api.sandbox_expire_lease(sb_cfg, SC)
    assert found is not None and found["job"]["status"] == "pending"
    with pytest.raises(LeaseLost):
        store.update_status(SC, "processed", lease_token=token)
    with pytest.raises(studio_api.SandboxRefused):
        studio_api.sandbox_expire_lease(sb_cfg, SC)  # no lease to expire any more
    assert studio_api.sandbox_expire_lease(sb_cfg, "UNKNOWNJOB0") is None


def test_fault_input_is_validated(port: int) -> None:
    for body in ({"shortcode": SC, "outcome": "explode"}, {"shortcode": SC, "outcome": "slow"},
                 {"shortcode": SC, "outcome": "retryable", "times": 0}, {"shortcode": SC, "outcome": "retryable", "times": "2"},
                 {"outcome": "retryable"}):
        assert _call(port, "POST", "/v1/sandbox/faults", body)[0] == 400, body
    assert _call(port, "POST", "/v1/sandbox/faults", {"shortcode": SC, "outcome": "permanent", "times": 2})[0] == 200
    status, data = _call(port, "POST", "/v1/sandbox/faults", {"clear": True})
    assert status == 200 and data["faults"] == {}
    assert _call(port, "POST", "/v1/sandbox/leases/UNKNOWNJOB0/expire", {})[0] == 404
    assert _call(port, "POST", "/v1/sandbox/nothing", {})[0] == 404


@pytest.mark.parametrize("variant", ["no_marker", "no_mock"])
def test_sandbox_routes_do_not_exist_outside_a_mock_sandbox(tmp_path: Path, variant: str) -> None:
    if variant == "no_marker":
        cfg = Config.model_validate({"vault_path": tmp_path, "mock": {"enabled": True}, "http": {"write_api": True}})
    else:
        root = sandbox.prepare_sandbox(tmp_path / "sb")
        cfg = sandbox.sandbox_config(root).model_copy(update={"mock": Config.model_validate({"vault_path": root}).mock})
    assert studio_api.sandbox_enabled(cfg) is False
    for p in _serve(cfg):
        assert _call(p, "GET", "/v1/sandbox/faults")[0] == 404
        assert _call(p, "POST", "/v1/sandbox/faults", {"shortcode": SC, "outcome": "permanent"})[0] == 404
        assert _call(p, "POST", f"/v1/sandbox/leases/{SC}/expire", {})[0] == 404
        assert _call(p, "GET", "/v1/system/health")[1]["settings"]["sandbox_tools"] is False
    assert fixture.scripted_faults() == {}
