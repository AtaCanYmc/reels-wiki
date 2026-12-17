"""Studio S4: guarded write routes (capture, background tasks, epoch-checked requeue)."""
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
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.interfaces import sandbox
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.interfaces.task_runner import TaskBusy, TaskRunner
from reels_wiki.storage.sqlite_queue import RequeueRefused, SQLiteQueueStore

TOKEN = "writes-test-token-123"
URL_A = "https://www.instagram.com/reel/AAAAAAAAAAA/"
CODE_A = "AAAAAAAAAAA"


def _call(port: int, method: str, path: str, body: dict | None = None, *, token: str | None = TOKEN,
          origin: str | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if origin is not None:
        headers["Origin"] = origin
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


def _serve(cfg: Config) -> Iterator[int]:
    srv = make_http_server(cfg, port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def write_server(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    cfg = Config.model_validate({"vault_path": tmp_path, "queue": {"fencing": True}, "http": {"write_api": True}})
    for port in _serve(cfg):
        yield port, tmp_path


@pytest.fixture()
def readonly_server(tmp_path: Path) -> Iterator[int]:
    cfg = Config.model_validate({"vault_path": tmp_path})
    yield from _serve(cfg)


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


def test_write_routes_refused_without_write_api(readonly_server: int) -> None:
    for path, body in (("/v1/captures", {"url": URL_A}), ("/v1/tasks", {"kind": "process"}),
                       (f"/v1/queue/jobs/{CODE_A}/requeue", {"expected_epoch": 0})):
        status, data = _call(readonly_server, "POST", path, body)
        assert status == 403 and data["error"] == "write API disabled", path
    status, data = _call(readonly_server, "GET", "/v1/tasks")
    assert status == 200 and data["write_api"] is False


def test_write_routes_need_token_and_local_origin(write_server: tuple[int, Path]) -> None:
    port, _root = write_server
    assert _call(port, "POST", "/v1/captures", {"url": URL_A}, token=None)[0] == 401
    assert _call(port, "POST", "/v1/captures", {"url": URL_A}, token="wrong")[0] == 401
    # An extension origin passes the v0 Origin check but never reaches a write route.
    status, data = _call(port, "POST", "/v1/captures", {"url": URL_A}, origin="chrome-extension://abcdef")
    assert status == 403 and "loopback" in data["error"]
    assert _call(port, "POST", "/v1/captures", {"url": URL_A}, origin="app://obsidian.md")[0] == 403
    assert _call(port, "POST", "/v1/captures", {"url": URL_A}, origin="null")[0] == 403
    assert _call(port, "POST", "/v1/captures", {"url": URL_A}, origin="https://evil.example")[0] == 403
    assert _call(port, "POST", "/v1/nope", {})[0] == 404
    status, data = _call(port, "POST", "/v1/captures", {"url": URL_A, "dry_run": True}, origin=f"http://127.0.0.1:{port}")
    assert status == 200 and data["result"] == "enqueued" and data["dry_run"] is True


def test_dry_run_capture_writes_nothing(write_server: tuple[int, Path]) -> None:
    port, root = write_server
    before = _snapshot(root)
    status, data = _call(port, "POST", "/v1/captures", {"url": URL_A, "dry_run": True})
    assert status == 200 and data["result"] == "enqueued" and data["shortcode"] == CODE_A
    assert _snapshot(root) == before == {}
    assert not (root / "sources").exists()

    status, data = _call(port, "POST", "/v1/captures", {"url": URL_A})
    assert status == 200 and data["result"] == "enqueued" and data["dry_run"] is False
    events_before = SQLiteQueueStore(root).list_events(CODE_A)
    before = _snapshot(root)
    status, data = _call(port, "POST", "/v1/captures", {"url": "https://instagram.com/reels/AAAAAAAAAAA", "dry_run": True})
    assert status == 200 and data["result"] == "duplicate" and data["status"] == "pending"
    assert _snapshot(root) == before
    assert SQLiteQueueStore(root).list_events(CODE_A) == events_before

    status, data = _call(port, "POST", "/v1/captures", {"url": URL_A})
    assert status == 200 and data["result"] == "duplicate"
    status, data = _call(port, "POST", "/v1/captures", {"url": "https://example.com/x", "dry_run": True})
    assert status == 400 and data["result"] == "invalid"
    assert _call(port, "POST", "/v1/captures", {"dry_run": True})[0] == 400


def _failed_job(root: Path) -> int:
    QueueManager(root).enqueue(URL_A)
    store = SQLiteQueueStore(root)
    token = store.claim(CODE_A, "host:1", ttl_seconds=120)
    store.update_status(CODE_A, "failed", error="ValueError: bad", lease_token=token, error_class="permanent")
    view = store.get_job_view(CODE_A)
    assert view is not None and view["status"] == "failed"
    return int(view["lease_epoch"])


def test_requeue_store_rules(tmp_path: Path) -> None:
    store = SQLiteQueueStore(tmp_path)
    with pytest.raises(RequeueRefused) as missing:
        QueueManager(tmp_path).requeue(CODE_A, expected_epoch=0)
    assert missing.value.reason == "not_found"
    epoch = _failed_job(tmp_path)
    with pytest.raises(RequeueRefused) as stale:
        store.requeue(CODE_A, expected_epoch=epoch - 1)
    assert stale.value.reason == "stale_epoch" and stale.value.lease_epoch == epoch

    item = QueueManager(tmp_path).requeue(CODE_A, expected_epoch=epoch)
    assert item.status == "pending" and item.attempts == 1  # attempts are kept by default
    view = store.get_job_view(CODE_A)
    assert view is not None and view["lease_epoch"] == epoch and view["attempts"] == 1
    assert store.list_events(CODE_A)[-1]["event_type"] == "requeued"
    assert json.loads((tmp_path / "sources" / ".reels_index.json").read_text())[CODE_A]["status"] == "pending"
    with pytest.raises(RequeueRefused) as not_failed:
        store.requeue(CODE_A, expected_epoch=epoch)
    assert not_failed.value.reason == "not_requeueable"

    # A live lease wins over everything, even when the caller's epoch is current.
    store.claim(CODE_A, "host:2", ttl_seconds=120)
    live = store.get_job_view(CODE_A)
    assert live is not None
    with pytest.raises(RequeueRefused) as leased:
        store.requeue(CODE_A, expected_epoch=int(live["lease_epoch"]))
    assert leased.value.reason == "lease_live"


def test_requeue_route(write_server: tuple[int, Path]) -> None:
    port, root = write_server
    epoch = _failed_job(root)
    path = f"/v1/queue/jobs/{CODE_A}/requeue"
    status, data = _call(port, "POST", path, {"expected_epoch": epoch + 5})
    assert status == 409 and data["reason"] == "stale_epoch" and data["lease_epoch"] == epoch
    assert _call(port, "POST", path, {})[0] == 400
    assert _call(port, "POST", path, {"expected_epoch": "x"})[0] == 400
    assert _call(port, "POST", "/v1/queue/jobs/UNKNOWNCODE/requeue", {"expected_epoch": 0})[0] == 404
    status, data = _call(port, "POST", path, {"expected_epoch": epoch, "reset_attempts": True})
    assert status == 200 and data["result"] == "requeued"
    job = data["job"]
    assert job["status"] == "pending" and job["attempts"] == 0 and "lease_token" not in job
    status, data = _call(port, "POST", path, {"expected_epoch": epoch})
    assert status == 409 and data["reason"] == "not_requeueable"


def test_task_runner_runs_one_task_at_a_time(tmp_path: Path) -> None:
    gate = threading.Event()

    def slow(cfg: Config, on_event: Any, **kw: Any) -> dict:
        on_event({"shortcode": "x", "status": "processed", "error": "api_key=sk_live_SECRETSECRET"})
        gate.wait(5)
        return {"processed": 1, "skipped": 0, "failed": 0}

    runner = TaskRunner(Config.model_validate({"vault_path": tmp_path}), runners={"process": slow, "reprocess": slow})
    first = runner.submit("process", {"limit": 1})
    assert first["status"] == "running"
    with pytest.raises(TaskBusy):
        runner.submit("reprocess", {"all": True})
    with pytest.raises(ValueError):
        runner.submit("delete", {})
    with pytest.raises(ValueError):
        runner.submit("process", {"limit": -1})
    with pytest.raises(ValueError):
        runner.submit("reprocess", {})
    gate.set()
    assert runner.wait(first["task_id"], timeout=5)
    done = runner.get(first["task_id"])
    assert done is not None and done["status"] == "succeeded" and done["result"]["processed"] == 1
    assert "SECRETSECRET" not in json.dumps(done)
    assert runner.list()["running"] is None
    second = runner.submit("reprocess", {"shortcode": "abc"})
    assert runner.wait(second["task_id"], timeout=5)


def _wait_task(port: int, task_id: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status, data = _call(port, "GET", f"/v1/tasks/{task_id}")
        assert status == 200
        if data["task"]["status"] != "running":
            return data["task"]
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def test_failed_mock_job_is_requeued_and_processed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    cfg = sandbox.sandbox_config(sandbox.prepare_sandbox(tmp_path / "sb"))
    assert cfg.http.write_api is True
    url = "https://www.instagram.com/reel/MOCKtrRedis/"
    import reels_wiki.extractors.fixture as fixture

    real = fixture.fixture_artifact

    def broken(*a: Any, **k: Any) -> Any:
        raise ValueError("fixture unavailable")

    monkeypatch.setattr(fixture, "fixture_artifact", broken)
    for port in _serve(cfg):
        status, data = _call(port, "POST", "/v1/captures", {"url": url})
        assert status == 200 and data["result"] == "enqueued"
        status, data = _call(port, "POST", "/v1/tasks", {"kind": "process"})
        assert status == 202
        task = _wait_task(port, data["task"]["task_id"])
        assert task["status"] == "succeeded" and task["result"]["failed"] == 1
        assert task["events"][0]["shortcode"] == "MOCKtrRedis" and task["events"][0]["status"] == "failed"

        status, data = _call(port, "GET", "/v1/queue/jobs/MOCKtrRedis")
        job = data["job"]
        assert job["status"] == "failed", job
        monkeypatch.setattr(fixture, "fixture_artifact", real)
        status, data = _call(port, "POST", "/v1/queue/jobs/MOCKtrRedis/requeue", {"expected_epoch": job["lease_epoch"]})
        assert status == 200 and data["job"]["attempts"] == job["attempts"]

        status, data = _call(port, "POST", "/v1/tasks", {"kind": "process"})
        task = _wait_task(port, data["task"]["task_id"])
        assert task["result"]["processed"] == 1, task
        status, data = _call(port, "GET", "/v1/tasks")
        assert status == 200 and data["running"] is None and len(data["tasks"]) == 2
        status, data = _call(port, "POST", "/v1/tasks", {"kind": "reprocess", "shortcode": "MOCKtrRedis"})
        assert status == 202
        assert _wait_task(port, data["task"]["task_id"])["result"]["processed"] == 1
        assert _call(port, "GET", "/v1/tasks/task_missing")[0] == 404


def test_task_route_rejects_bad_input_and_second_task(tmp_path: Path) -> None:
    cfg = Config.model_validate({"vault_path": tmp_path, "http": {"write_api": True}})
    srv = make_http_server(cfg, port=0, token=TOKEN)
    gate = threading.Event()

    def blocking(cfg: Config, on_event: Any, **kw: Any) -> dict:
        gate.wait(5)
        return {"processed": 0, "skipped": 0, "failed": 0}

    assert srv.task_runner is not None
    srv.task_runner._runners = {"process": blocking, "reprocess": blocking}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        assert _call(port, "POST", "/v1/tasks", {"kind": "rm"})[0] == 400
        assert _call(port, "POST", "/v1/tasks", {"kind": "reprocess"})[0] == 400
        status, first = _call(port, "POST", "/v1/tasks", {"kind": "process"})
        assert status == 202
        status, data = _call(port, "POST", "/v1/tasks", {"kind": "process"})
        assert status == 409 and data["running"] == first["task"]["task_id"]
        gate.set()
        assert _wait_task(port, first["task"]["task_id"])["status"] == "succeeded"
    finally:
        gate.set()
        srv.shutdown()
        srv.server_close()
