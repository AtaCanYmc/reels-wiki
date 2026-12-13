from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

from reels_wiki.core.config import Config
from reels_wiki.core.models import AtomicNoteSynthesis, QueueItem, RawReelArtifact
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.pipeline.extractor import save_artifact
from reels_wiki.pipeline.runner import process_queue
from reels_wiki.storage.sqlite_queue import QUEUE_DB_REL, SQLiteQueueStore


def test_lossless_jsonl_migration_preserves_order_and_ignores_corrupt_lines(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True)
    jsonl = inbox / "reels-queue.jsonl"

    first = QueueItem(
        shortcode="MIG00000001",
        url="https://www.instagram.com/reel/MIG00000001/",
        source="ig_export",
        status="pending",
        enqueued_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    first_done = first.model_copy(
        update={
            "status": "processed",
            "note_path": "ideas/first.md",
            "updated_at": "2026-01-01T01:00:00+00:00",
            "attempts": 1,
        }
    )
    second = QueueItem(
        shortcode="MIG00000002",
        url="https://www.instagram.com/reel/MIG00000002/",
        source="telegram",
        status="failed",
        error="timeout",
        attempts=2,
        enqueued_at="2026-01-02T00:00:00+00:00",
        updated_at="2026-01-02T00:05:00+00:00",
    )
    jsonl.write_text(
        first.model_dump_json() + "\n"
        + "{corrupt truncated json line\n"
        + first_done.model_dump_json() + "\n"
        + second.model_dump_json() + "\n",
        encoding="utf-8",
    )

    qm = QueueManager(tmp_path)
    # Trigger automatic migration via enqueue of a 3rd item
    res = qm.enqueue("https://www.instagram.com/reel/MIG00000003/", source="cli")
    assert res["result"] == "enqueued"
    assert (tmp_path / QUEUE_DB_REL).is_file()

    all_items = qm.read_queue()
    assert list(all_items.keys()) == ["MIG00000001", "MIG00000002", "MIG00000003"]
    assert all_items["MIG00000001"].status == "processed"
    assert all_items["MIG00000001"].enqueued_at == "2026-01-01T00:00:00+00:00"
    assert all_items["MIG00000001"].note_path == "ideas/first.md"
    assert all_items["MIG00000002"].status == "failed"
    assert all_items["MIG00000002"].attempts == 2

    events = qm.store.list_events("MIG00000001")
    assert any(ev["event_type"] == "migrated" for ev in events)


def test_worker_lease_acquisition_contention_and_expiration(tmp_path: Path) -> None:
    store = SQLiteQueueStore(tmp_path)
    item = QueueItem(shortcode="LEASE000001", url="https://www.instagram.com/reel/LEASE000001/")
    store.upsert_job(item, max_attempts=3)

    t0 = "2026-12-14T10:00:00+00:00"
    assert store.acquire_lease("LEASE000001", "worker-a", ttl_seconds=60, now_iso=t0) is True
    # Competing worker cannot steal an active lease
    assert store.acquire_lease("LEASE000001", "worker-b", ttl_seconds=60, now_iso="2026-12-14T10:00:30+00:00") is False

    # Before expiration, reclaim does nothing
    rec_early = store.reclaim_expired_leases(now_iso="2026-12-14T10:00:30+00:00")
    assert rec_early["requeued"] == 0 and rec_early["dead_lettered"] == 0

    # After expiration, reclaim resets to pending and records lease_expired event
    rec_late = store.reclaim_expired_leases(now_iso="2026-12-14T10:02:00+00:00")
    assert rec_late["requeued"] == 1 and rec_late["dead_lettered"] == 0
    assert store.get_item("LEASE000001").status == "pending"  # type: ignore[union-attr]
    event_types = [ev["event_type"] for ev in store.list_events("LEASE000001")]
    assert "leased" in event_types and "lease_expired" in event_types


def test_retry_exhaustion_transitions_to_dead_letter(tmp_path: Path) -> None:
    store = SQLiteQueueStore(tmp_path)
    store.upsert_job(
        QueueItem(shortcode="DLQ00000001", url="https://www.instagram.com/reel/DLQ00000001/"),
        max_attempts=2,
    )
    store.update_status("DLQ00000001", "failed", error="err1", count_attempt=True, dead_letter_on_exhaustion=True)
    assert store.get_item("DLQ00000001").status == "failed"  # type: ignore[union-attr]

    # 2nd attempt hits max_attempts=2 -> dead_letter
    updated = store.update_status("DLQ00000001", "failed", error="err2", count_attempt=True, dead_letter_on_exhaustion=True)
    assert updated.status == "dead_letter"
    assert [i.shortcode for i in store.dead_letter_items()] == ["DLQ00000001"]
    assert any(ev["event_type"] == "dead_letter" for ev in store.list_events("DLQ00000001"))


def test_e2e_crash_recovery_through_process_queue(tmp_path: Path) -> None:
    (tmp_path / "ideas").mkdir()
    cfg = Config(vault_path=tmp_path, allowed_folders=["ideas"], default_folder="ideas")
    qm = QueueManager(tmp_path)
    sc = "CRASH000001"
    url = f"https://www.instagram.com/reel/{sc}/"
    qm.enqueue(url, source="cli")
    save_artifact(tmp_path, RawReelArtifact(shortcode=sc, url=url, caption="Crash recovery test caption"))

    # Simulate crashed worker leaving job stuck in processing with an expired lease
    assert qm.store.acquire_lease(sc, "crashed-worker", ttl_seconds=10, now_iso="2020-01-01T00:00:00+00:00") is True

    syn = AtomicNoteSynthesis(
        should_keep=True,
        target_folder="ideas",
        slug="crash-recovery-note",
        title="Crash Recovery Note",
        tags=["reliability"],
        for_future_agent=["Recovered after stale lease."],
        core_insight="SQLite leases allow safe recovery after abrupt worker crashes.",
        actionable_next_step="Verify recovered notes exist in vault.",
        related_wikilinks=[],
    )
    with patch("reels_wiki.pipeline.runner.synthesize", return_value=syn):
        summary = process_queue(cfg, limit=5)

    assert summary["recovered_stale"] == 1
    assert summary["processed"] == 1
    assert qm.get_item(sc).status == "processed"  # type: ignore[union-attr]
    assert (tmp_path / "ideas" / "crash-recovery-note.md").is_file()


def test_export_jsonl_and_concurrent_writes(tmp_path: Path) -> None:
    qm = QueueManager(tmp_path)
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            sc = f"CONC{idx:07d}"
            qm.enqueue(f"https://www.instagram.com/reel/{sc}/", source="thread")
            qm.update_status(sc, "processed", note_path=f"ideas/{sc}.md")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert errors == []
    assert len(qm.read_queue()) == 20
    assert qm.stats()["processed"] == 20

    export_path = tmp_path / "export.jsonl"
    exported = qm.export_jsonl(export_path)
    assert exported == 20
    assert len(export_path.read_text(encoding="utf-8").splitlines()) == 20
