"""Queue schema v2, fenced leases (RW-201) and retry scheduling (RW-202)."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from reels_wiki.core.config import Config, QueueConfig
from reels_wiki.core.models import AtomicNoteSynthesis, QueueItem, RawReelArtifact, SynthesisMetrics
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.pipeline.extractor import ExtractionError
from reels_wiki.pipeline.lease import LeaseKeeper, classify_error
from reels_wiki.pipeline.runner import process_item, process_queue, reprocess
from reels_wiki.storage.sqlite_queue import (
    RETRY_MAX_SECONDS,
    LeaseLost,
    SQLiteQueueStore,
    retry_delay_seconds,
)
from reels_wiki.vault.writer import write_synthesis

SC = "DAbCdEfGhIj"
URL = f"https://www.instagram.com/reel/{SC}/"

V1_JOBS_DDL = (
    "CREATE TABLE jobs (shortcode TEXT PRIMARY KEY, url TEXT NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL, "
    "enqueued_at TEXT NOT NULL, updated_at TEXT NOT NULL, note_path TEXT, skip_reason TEXT, error TEXT, "
    "attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5, lease_owner TEXT, "
    "lease_expires_at TEXT, seq INTEGER NOT NULL)"
)


def _make_v1_db(vault: Path, rows: int) -> Path:
    db = vault / "sources" / ".reels_queue.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        conn.execute(V1_JOBS_DDL)
        conn.execute(
            "CREATE TABLE job_events (id INTEGER PRIMARY KEY AUTOINCREMENT, shortcode TEXT NOT NULL, "
            "event_type TEXT NOT NULL, status TEXT NOT NULL, detail TEXT, created_at TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO schema_migrations VALUES (1, '2026-01-01T00:00:00+00:00')")
        conn.executemany(
            "INSERT INTO jobs (shortcode, url, source, status, enqueued_at, updated_at, attempts, seq) "
            "VALUES (?, ?, 'cli', ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', ?, ?)",
            [(f"sc{i:08d}", f"https://example.invalid/{i}", ("pending", "processed", "failed")[i % 3], i % 4, i + 1)
             for i in range(rows)],
        )
        conn.commit()
    return db


def _cfg(vault: Path, **queue: object) -> Config:
    return Config(vault_path=vault, queue=QueueConfig(fencing=True, **queue))  # type: ignore[arg-type]


def _queue_with_job(vault: Path) -> QueueManager:
    q = QueueManager(vault)
    q.enqueue(URL, source="cli")
    return q


def _steal(vault: Path, sc: str = SC) -> str:
    """Expire the current lease and claim the job as another worker. Returns the thief's token."""
    store = SQLiteQueueStore(vault)
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("UPDATE jobs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE shortcode=?", (sc,))
        conn.commit()
    token = store.claim(sc, "thief", ttl_seconds=120)
    assert token is not None
    return token


def _artifact(sc: str = SC, url: str = URL) -> RawReelArtifact:
    return RawReelArtifact(shortcode=sc, url=url, caption="A" * 200, steps_used=["metadata"])


def _syn(keep: bool = True) -> AtomicNoteSynthesis:
    return AtomicNoteSynthesis(
        should_keep=keep,
        skip_reason=None if keep else "noise",
        title="Test Note",
        slug="test-note",
        target_folder="ideas",
        core_insight="Insight",
        actionable_next_step="Step",
    )


def _fake_writer(queue, ctx, artifact, syn, **kwargs):
    queue.update_status(artifact.shortcode, "processed", note_path="ideas/test-note.md", lease_token=kwargs.get("lease_token"))
    return {"status": "processed", "shortcode": artifact.shortcode, "note_path": "ideas/test-note.md"}


# ---------------------------------------------------------------------- Q-1 schema v2
def test_v1_file_migrates_additively_with_backup_and_no_row_loss(tmp_path: Path) -> None:
    db = _make_v1_db(tmp_path, rows=10_000)
    store = SQLiteQueueStore(tmp_path)

    items = store.read_all()

    assert len(items) == 10_000
    assert items["sc00000004"].status == "processed" and items["sc00000004"].attempts == 0
    assert store.schema_versions() == [1, 2]
    backup = store.backup_path(1)
    assert backup.is_file()
    with closing(sqlite3.connect(backup)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 10_000
        assert "lease_token" not in {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    with closing(sqlite3.connect(db)) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    assert {"lease_token", "lease_epoch", "heartbeat_at", "next_attempt_at", "last_error_class"} <= cols


def test_v2_migration_is_idempotent(tmp_path: Path) -> None:
    _make_v1_db(tmp_path, rows=3)
    first = SQLiteQueueStore(tmp_path)
    first.read_all()
    backup_mtime = first.backup_path(1).stat().st_mtime_ns

    again = SQLiteQueueStore(tmp_path)
    assert again.schema_versions() == [1, 2]
    assert len(again.read_all()) == 3
    assert again.backup_path(1).stat().st_mtime_ns == backup_mtime


def test_fresh_queue_has_no_backup(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    assert q.store.schema_versions() == [1, 2]
    assert not q.store.backup_path(1).exists()


def test_v1_statements_still_work_on_a_v2_file(tmp_path: Path) -> None:
    """Rollback path: code from 0.1.5 uses these exact column lists and must keep working."""
    q = _queue_with_job(tmp_path)
    with closing(sqlite3.connect(q.store.db_path)) as conn:
        conn.execute(
            "INSERT INTO jobs (shortcode, url, source, status, enqueued_at, updated_at, "
            "note_path, skip_reason, error, attempts, max_attempts, lease_owner, lease_expires_at, seq) "
            "VALUES ('old1', 'u', 'cli', 'pending', 't', 't', NULL, NULL, NULL, 0, 5, NULL, NULL, 99)"
        )
        conn.execute(
            "UPDATE jobs SET status=?, updated_at=?, note_path=?, skip_reason=?, error=?, "
            "attempts=?, lease_owner=?, lease_expires_at=? WHERE shortcode=?",
            ("processed", "t2", "n.md", None, None, 1, None, None, SC),
        )
        conn.commit()
        assert conn.execute("SELECT version FROM schema_migrations WHERE version = 1").fetchone() is not None
    assert q.store.get_item("old1") is not None
    assert q.store.get_item(SC).status == "processed"  # type: ignore[union-attr]


# ---------------------------------------------------------------------- Q-2 claim, heartbeat, fenced writes
def test_claim_is_exclusive_while_the_lease_is_live(tmp_path: Path) -> None:
    store = _queue_with_job(tmp_path).store
    token = store.claim(SC, "w1", ttl_seconds=120)
    assert token is not None
    assert store.claim(SC, "w2", ttl_seconds=120) is None
    assert store.heartbeat(SC, token, ttl_seconds=120) is True


def test_expired_lease_is_taken_over_and_every_stale_write_is_refused(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    old = q.store.claim(SC, "w1", ttl_seconds=120)
    assert old is not None
    new = _steal(tmp_path)
    assert new != old

    assert q.store.heartbeat(SC, old, ttl_seconds=120) is False
    for status, kwargs in (
        ("processed", {"note_path": "x.md"}),
        ("skipped", {"skip_reason": "noise"}),
        ("failed", {"error": "boom"}),
        ("failed", {"error": "boom", "error_class": "retryable"}),
    ):
        with pytest.raises(LeaseLost):
            q.update_status(SC, status, lease_token=old, **kwargs)  # type: ignore[arg-type]

    item = q.store.get_item(SC)
    assert item is not None and item.status == "processing"
    assert q.store.lease_token(SC) == new
    q.update_status(SC, "processed", note_path="ok.md", lease_token=new)
    assert q.store.get_item(SC).status == "processed"  # type: ignore[union-attr]
    assert q.store.lease_token(SC) is None


def test_concurrent_claims_never_hand_out_two_live_tokens(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    for round_no in range(300):  # 300 rounds x 4 racing workers = 1,200 contested claims
        winners: list[str] = []
        barrier = threading.Barrier(4)

        def worker(n: int) -> None:
            barrier.wait()
            tok = SQLiteQueueStore(tmp_path).claim(SC, f"w{n}", ttl_seconds=120)
            if tok:
                winners.append(tok)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(winners) == 1, f"round {round_no}: {len(winners)} winners"
        q.update_status(SC, "pending", lease_token=winners[0])


def test_reclaim_clears_the_token_so_the_old_worker_cannot_finish(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    token = q.store.claim(SC, "w1", ttl_seconds=120)
    assert token is not None
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(microsecond=0).isoformat()
    assert q.reset_stale_processing(now_iso=future) == 1
    with pytest.raises(LeaseLost):
        q.update_status(SC, "processed", note_path="x.md", lease_token=token)
    assert q.store.get_item(SC).status == "pending"  # type: ignore[union-attr]


def test_lease_keeper_extends_and_detects_loss(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    token = q.store.claim(SC, "w1", ttl_seconds=120)
    assert token is not None
    keeper = LeaseKeeper(q, ttl_seconds=120, interval_seconds=40)
    keeper.add(SC, token)
    keeper.beat_once()
    keeper.check(SC)
    _steal(tmp_path)
    keeper.beat_once()
    with pytest.raises(LeaseLost):
        keeper.check(SC)


def test_writer_status_writes_are_fenced(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    old = q.store.claim(SC, "w1", ttl_seconds=120)
    _steal(tmp_path)
    with pytest.raises(LeaseLost):
        write_synthesis(q, None, _artifact(), _syn(keep=False), lease_token=old)  # type: ignore[arg-type]
    assert q.store.get_item(SC).status == "processing"  # type: ignore[union-attr]


def test_process_item_fenced_happy_path_passes_the_token(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = _queue_with_job(tmp_path)
    item = q.pending()[0]
    with (
        patch("reels_wiki.pipeline.runner.extract_reel", return_value=_artifact()),
        patch("reels_wiki.pipeline.runner.save_artifact"),
        patch("reels_wiki.pipeline.runner._ctx"),
        patch("reels_wiki.pipeline.runner.synthesize", return_value=_syn()),
        patch("reels_wiki.pipeline.runner.write_synthesis", side_effect=_fake_writer) as writer,
    ):
        res = process_item(cfg, q, item)
    assert res["status"] == "processed"
    assert writer.call_args.kwargs["lease_token"]
    final = q.store.get_item(SC)
    assert final is not None and final.status == "processed" and final.attempts == 1
    assert [e["event_type"] for e in q.store.list_events(SC)][-2:] == ["claimed", "status_change"]


def test_lease_lost_during_extraction_skips_the_artifact_write(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = _queue_with_job(tmp_path)

    def extract(*_a, **_k):
        _steal(tmp_path)
        return _artifact()

    with (
        patch("reels_wiki.pipeline.runner.extract_reel", side_effect=extract),
        patch("reels_wiki.pipeline.runner.save_artifact") as save,
        patch("reels_wiki.pipeline.runner.write_synthesis") as writer,
    ):
        res = process_item(cfg, q, q.pending()[0])
    assert res.get("lease_lost") is True
    save.assert_not_called()
    writer.assert_not_called()
    assert q.store.get_item(SC).status == "processing"  # type: ignore[union-attr]


def test_lease_lost_during_synthesis_skips_metrics_and_note_writes(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = _queue_with_job(tmp_path)
    art = _artifact()

    def synth(artifact, *_a, **_k):
        _steal(tmp_path)
        artifact.synthesis_metrics = SynthesisMetrics(provider="groq")
        return _syn()

    with (
        patch("reels_wiki.pipeline.runner.load_artifact", return_value=art),
        patch("reels_wiki.pipeline.runner._ctx"),
        patch("reels_wiki.pipeline.runner.save_artifact") as save,
        patch("reels_wiki.pipeline.runner.synthesize", side_effect=synth),
        patch("reels_wiki.pipeline.runner.write_synthesis") as writer,
    ):
        res = process_item(cfg, q, q.pending()[0])
    assert res.get("lease_lost") is True
    save.assert_not_called()
    writer.assert_not_called()


def test_failure_after_lease_loss_is_not_recorded(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = _queue_with_job(tmp_path)

    def extract(*_a, **_k):
        _steal(tmp_path)
        raise ExtractionError("yt-dlp blocked")

    with patch("reels_wiki.pipeline.runner.extract_reel", side_effect=extract):
        res = process_item(cfg, q, q.pending()[0])
    assert res.get("lease_lost") is True
    item = q.store.get_item(SC)
    assert item is not None and item.status == "processing" and item.error is None


def test_busy_job_is_left_untouched(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = _queue_with_job(tmp_path)
    item = q.pending()[0]
    other = q.store.claim(SC, "other", ttl_seconds=120)
    with patch("reels_wiki.pipeline.runner.extract_reel") as extract:
        res = process_item(cfg, q, item)
    assert "leased by another worker" in res["error"]
    extract.assert_not_called()
    assert q.store.lease_token(SC) == other


def test_parallel_workers_path_is_fenced(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = QueueManager(tmp_path)
    q.enqueue(URL, source="cli")
    q.enqueue("https://www.instagram.com/reel/XyZ987LmNoP/", source="cli")

    def synth(artifact, *_a, **_k):
        if artifact.shortcode == SC:
            _steal(tmp_path, SC)
        return _syn()

    with (
        patch("reels_wiki.pipeline.runner.load_artifact", side_effect=lambda _v, sc: _artifact(sc, f"https://x/{sc}")),
        patch("reels_wiki.pipeline.runner._ctx"),
        patch("reels_wiki.pipeline.runner.synthesize", side_effect=synth),
        patch("reels_wiki.pipeline.runner.write_synthesis", side_effect=_fake_writer),
    ):
        res = process_queue(cfg, workers=2)
    by_sc = {r["shortcode"]: r for r in res["results"]}
    assert by_sc[SC].get("lease_lost") is True
    assert by_sc["XyZ987LmNoP"]["status"] == "processed"
    assert q.store.get_item(SC).status == "processing"  # type: ignore[union-attr]


def test_reprocess_claims_the_job(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = _queue_with_job(tmp_path)
    q.update_status(SC, "processed", note_path="ideas/test-note.md")
    with (
        patch("reels_wiki.pipeline.runner.load_artifact", return_value=_artifact()),
        patch("reels_wiki.pipeline.runner._ctx"),
        patch("reels_wiki.pipeline.runner.synthesize", return_value=_syn()),
        patch("reels_wiki.pipeline.runner.write_synthesis", side_effect=_fake_writer),
    ):
        res = reprocess(cfg, [SC])
    assert res["processed"] == 1
    assert "claimed" in [e["event_type"] for e in q.store.list_events(SC)]


def test_fencing_off_keeps_the_legacy_behavior(tmp_path: Path) -> None:
    cfg = Config(vault_path=tmp_path)
    q = _queue_with_job(tmp_path)
    with patch("reels_wiki.pipeline.runner.extract_reel", side_effect=httpx.ConnectTimeout("slow")):
        res = process_item(cfg, q, q.pending()[0])
    assert res["status"] == "failed"
    item = q.store.get_item(SC)
    assert item is not None and item.status == "failed"
    assert "claimed" not in [e["event_type"] for e in q.store.list_events(SC)]


# ---------------------------------------------------------------------- Q-3 retry policy
@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (TimeoutError("t"), "retryable"),
        (ConnectionResetError("r"), "retryable"),
        (httpx.ConnectTimeout("t"), "retryable"),
        (type("RateLimited", (Exception,), {"status_code": 429})(), "retryable"),
        (type("Upstream", (Exception,), {"status_code": 503})(), "retryable"),
        (type("NotFound", (Exception,), {"status_code": 404})(), "permanent"),
        (ExtractionError("private video"), "permanent"),
        (ValueError("bad json"), "permanent"),
    ],
)
def test_classify_error(exc: BaseException, expected: str) -> None:
    assert classify_error(exc) == expected


def test_classify_error_follows_the_cause_chain() -> None:
    try:
        try:
            raise httpx.ReadTimeout("slow")
        except httpx.ReadTimeout as inner:
            raise ExtractionError("download failed") from inner
    except ExtractionError as outer:
        assert classify_error(outer) == "retryable"


def test_retry_delay_stays_within_jitter_bounds() -> None:
    for attempts in range(1, 12):
        base = min(RETRY_MAX_SECONDS, 30 * 2 ** (attempts - 1))
        for _ in range(50):
            assert base * 0.5 - 1 <= retry_delay_seconds(attempts) <= base * 1.5


def test_retryable_failure_is_rescheduled_then_dead_lettered(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    for attempt in range(1, 5):
        tok = q.store.claim(SC, "w", ttl_seconds=120)
        assert tok is not None
        item = q.update_status(SC, "failed", error="timeout", lease_token=tok, error_class="retryable")
        assert item.status == "pending" and item.attempts == attempt
        assert q.pending() == []  # not due yet
        later = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0).isoformat()
        assert [i.shortcode for i in q.store.pending(now_iso=later)] == [SC]
    tok = q.store.claim(SC, "w", ttl_seconds=120)
    assert tok is not None
    final = q.update_status(SC, "failed", error="timeout", lease_token=tok, error_class="retryable")
    assert final.status == "dead_letter" and final.attempts == 5


def test_permanent_failure_stays_failed_and_is_never_auto_retried(tmp_path: Path) -> None:
    q = _queue_with_job(tmp_path)
    tok = q.store.claim(SC, "w", ttl_seconds=120)
    item = q.update_status(SC, "failed", error="private", lease_token=tok, error_class="permanent")
    assert item.status == "failed"
    assert q.pending() == []
    assert [i.shortcode for i in q.pending(retry_failed=True)] == [SC]


def test_runner_reschedules_retryable_errors(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    q = _queue_with_job(tmp_path)
    with patch("reels_wiki.pipeline.runner.extract_reel", side_effect=httpx.ConnectTimeout("slow")):
        res = process_item(cfg, q, q.pending()[0])
    assert res["status"] == "failed"
    item = q.store.get_item(SC)
    assert item is not None and item.status == "pending"
    assert any(e["event_type"] == "retry_scheduled" for e in q.store.list_events(SC))


def test_queue_config_rejects_heartbeat_too_close_to_ttl() -> None:
    with pytest.raises(ValueError):
        QueueConfig(lease_ttl_seconds=60, heartbeat_seconds=40)
    assert QueueConfig().lease_ttl_seconds == 120 and QueueConfig().heartbeat_seconds == 40


def test_queue_item_model_unchanged() -> None:
    assert set(QueueItem.model_fields) == {
        "schema_version", "shortcode", "url", "source", "status", "enqueued_at", "updated_at",
        "note_path", "skip_reason", "error", "attempts",
    }
