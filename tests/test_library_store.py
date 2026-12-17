"""LB-1 library schema, LB-2 backfill and Q-4 queue/library reconciliation."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from reels_wiki.core.config import Config, LibraryConfig, QueueConfig
from reels_wiki.core.models import AtomicNoteSynthesis, RawReelArtifact
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.library.store import LibraryError, LibraryStore
from reels_wiki.pipeline.extractor import artifact_path, save_artifact
from reels_wiki.pipeline.library_sync import backfill, commit_artifact, reconcile
from reels_wiki.pipeline.runner import process_item

FIX = Path(__file__).parent / "fixtures" / "artifacts"
SC = "DAbCdEfGhIj"
SID = f"ig:{SC}"


def _v2() -> RawReelArtifact:
    return RawReelArtifact.model_validate_json((FIX / "v2_main.json").read_text(encoding="utf-8"))


def _store_with_v2(root: Path) -> LibraryStore:
    store = LibraryStore(root)
    store.import_artifact(_v2(), storage_path=f"sources/reels/{SC}.json", job_shortcode=SC)
    return store


# ---------------------------------------------------------------------- LB-1 schema
def test_schema_applies_with_foreign_keys_on(tmp_path: Path) -> None:
    store = LibraryStore(tmp_path)
    assert store.schema_version() == 1
    with closing(sqlite3.connect(store.db_path)) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"sources", "captures", "processing_runs", "artifacts", "evidence", "artifact_evidence", "knowledge_items",
            "item_evidence", "entities", "relations", "reviews", "extraction_rejections"} <= names


def test_import_records_full_provenance_and_is_idempotent(tmp_path: Path) -> None:
    store = _store_with_v2(tmp_path)
    first = store.counts()
    assert first["sources"] == 1 and first["artifacts"] == 1 and first["evidence"] == 4 and first["artifact_evidence"] == 4

    again = store.import_artifact(_v2(), storage_path=f"sources/reels/{SC}.json", job_shortcode=SC)
    assert again["artifact_created"] is False and again["evidence_created"] == 0
    assert store.counts() == first

    rows = store.evidence_for(SID)
    assert [r["modality"] for r in rows] == ["caption", "transcript", "transcript", "visual"]
    assert [(r["start_ms"], r["end_ms"]) for r in rows] == [(None, None), (0, 2480), (2480, 5120), (None, None)]
    current = store.current_artifact(SID)
    assert current is not None
    assert all(r["artifact_id"] == current["artifact_id"] == r["first_artifact_id"] for r in rows)
    assert all(r["run_id"] == current["run_id"] for r in rows)
    assert store.foreign_key_problems() == []


def test_new_artifact_version_becomes_current_and_shares_unchanged_evidence(tmp_path: Path) -> None:
    store = _store_with_v2(tmp_path)
    old = store.current_artifact(SID)
    changed = _v2()
    changed.evidence[3] = changed.evidence[3].model_copy(update={"text": "redis-cli --latency-history"})
    store.import_artifact(changed, storage_path=f"sources/reels/{SC}.json")
    new = store.current_artifact(SID)
    assert new is not None and old is not None and new["artifact_id"] != old["artifact_id"]
    counts = store.counts()
    assert counts["artifacts"] == 2 and counts["evidence"] == 5  # three segments shared, one new
    with closing(sqlite3.connect(store.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM artifacts WHERE source_id=? AND is_current=1", (SID,)).fetchone()[0] == 1


def test_hard_delete_removes_everything_derived(tmp_path: Path) -> None:
    store = _store_with_v2(tmp_path)
    store.record_capture(SID, client="telegram", captured_at="2026-11-24T09:00:00+00:00", raw_url="u", job_shortcode=SC)
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO reviews (review_id, target_type, target_id, source_id, action, actor, created_at) "
            "VALUES ('r1','item','x',?,'accept','user','t')",
            (SID,),
        )
        conn.commit()
    deleted = store.delete_source(SID)
    assert deleted["evidence"] == 4 and deleted["captures"] == 1 and deleted["reviews"] == 1
    assert all(v == 0 for v in store.counts().values())
    assert store.foreign_key_problems() == []


def test_relation_endpoints_are_checked(tmp_path: Path) -> None:
    store = _store_with_v2(tmp_path)
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError, match="does not exist"):
            conn.execute(
                "INSERT INTO relations (relation_id, subject_type, subject_id, predicate, object_type, object_id, origin, created_at) "
                "VALUES ('rel1','source',?,'related_to','entity','missing','user','t')",
                (SID,),
            )


def test_changed_migration_is_refused(tmp_path: Path) -> None:
    store = _store_with_v2(tmp_path)
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("UPDATE schema_migrations SET checksum='tampered' WHERE version=1")
        conn.commit()
    with pytest.raises(LibraryError, match="changed after it was applied"):
        LibraryStore(tmp_path).counts()  # the schema is checked when a store first connects


def test_newer_library_is_refused(tmp_path: Path) -> None:
    store = _store_with_v2(tmp_path)
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("INSERT INTO schema_migrations VALUES (99, 't', 'x')")
        conn.commit()
    with pytest.raises(LibraryError, match="newer"):
        LibraryStore(tmp_path).counts()


# ---------------------------------------------------------------------- LB-2 backfill
def _seed_vault(root: Path, n: int = 3) -> list[str]:
    q = QueueManager(root)
    codes = []
    for i in range(n):
        code = f"AAAAAAAAAA{i}"
        q.enqueue(f"https://www.instagram.com/reel/{code}/", source="telegram")
        art = _v2().model_copy(update={"shortcode": code, "url": f"https://www.instagram.com/reel/{code}/"})
        save_artifact(root, art)
        q.update_status(code, "processed", note_path=f"ideas/n{i}.md")
        codes.append(code)
    (root / "ideas").mkdir(exist_ok=True)
    for i, code in enumerate(codes):
        (root / "ideas" / f"n{i}.md").write_text(f"---\nshortcode: {code}\ntitle: n{i}\n---\nbody\n", encoding="utf-8")
    (root / "ideas" / "orphan.md").write_text("---\nshortcode: ZZZZZZZZZZZ\n---\nx\n", encoding="utf-8")
    (root / "ideas" / "handwritten.md").write_text("# my own note\n", encoding="utf-8")
    return codes


def test_backfill_twice_changes_nothing_the_second_time(tmp_path: Path) -> None:
    _seed_vault(tmp_path)
    first = backfill(tmp_path, vault=tmp_path)
    assert first["artifacts_imported"] == 3 and first["captures_seen"] == 3
    assert first["notes_mapped"] == 3 and first["unmapped_notes"] == ["ideas/orphan.md"]
    counts = LibraryStore(tmp_path).counts()
    second = backfill(tmp_path, vault=tmp_path)
    assert second["artifacts_imported"] == 0 and second["evidence_created"] == 0
    assert LibraryStore(tmp_path).counts() == counts
    assert counts["captures"] == 3


def test_backfill_dry_run_writes_nothing(tmp_path: Path) -> None:
    _seed_vault(tmp_path, n=2)
    report = backfill(tmp_path, dry_run=True)
    assert report["artifacts_seen"] == 2
    assert not LibraryStore(tmp_path).exists()


def test_backfill_reports_unreadable_artifacts(tmp_path: Path) -> None:
    _seed_vault(tmp_path, n=1)
    artifact_path(tmp_path, "BROKEN00000").write_text("{not json", encoding="utf-8")
    report = backfill(tmp_path)
    assert [u["path"] for u in report["unreadable_artifacts"]] == ["sources/reels/BROKEN00000.json"]


def test_backfill_of_1000_artifacts_is_fast(tmp_path: Path) -> None:
    reels = tmp_path / "sources" / "reels"
    reels.mkdir(parents=True)
    base = (FIX / "v2_main.json").read_text(encoding="utf-8")
    for i in range(1000):
        code = f"B{i:010d}"
        (reels / f"{code}.json").write_text(base.replace(SC, code), encoding="utf-8")
    start = time.monotonic()
    report = backfill(tmp_path)
    assert report["artifacts_imported"] == 1000
    assert time.monotonic() - start < 60


# ---------------------------------------------------------------------- Q-4 reconciliation
def test_crash_between_artifact_and_library_is_repaired(tmp_path: Path) -> None:
    _seed_vault(tmp_path, n=2)
    backfill(tmp_path)
    # crash injection: a new artifact version hits the disk, the library commit never happens
    changed = _v2().model_copy(update={"shortcode": "AAAAAAAAAA0", "url": "https://www.instagram.com/reel/AAAAAAAAAA0/",
                                       "caption": "updated caption"})
    save_artifact(tmp_path, changed)
    # and an artifact that was never imported at all
    save_artifact(tmp_path, _v2().model_copy(update={"shortcode": "CCCCCCCCCCC", "url": "https://www.instagram.com/reel/CCCCCCCCCCC/"}))

    found = reconcile(tmp_path)
    kinds = sorted((i["kind"], i.get("shortcode")) for i in found["issues"])
    assert ("artifact_not_in_library", "AAAAAAAAAA0") in kinds
    assert ("artifact_not_in_library", "CCCCCCCCCCC") in kinds
    assert found["ok"] is False

    fixed = reconcile(tmp_path, repair=True)
    assert fixed["repaired"] == 2
    again = reconcile(tmp_path, repair=True)
    assert again["repaired"] == 0
    assert [i["kind"] for i in again["issues"]] == ["source_without_job"]  # CCCCCCCCCCC was never queued: reported only


def test_reconcile_reports_processed_jobs_without_artifacts(tmp_path: Path) -> None:
    codes = _seed_vault(tmp_path, n=1)
    artifact_path(tmp_path, codes[0]).unlink()
    report = reconcile(tmp_path)
    assert {"kind": "processed_without_artifact", "shortcode": codes[0]} in report["issues"]


def test_runner_dual_writes_when_enabled(tmp_path: Path) -> None:
    cfg = Config(vault_path=tmp_path, library=LibraryConfig(enabled=True), queue=QueueConfig(fencing=True))
    q = QueueManager(tmp_path)
    q.enqueue(f"https://www.instagram.com/reel/{SC}/", source="cli")
    syn = AtomicNoteSynthesis(should_keep=False, skip_reason="noise", title="t", slug="t", target_folder="ideas",
                              core_insight="c", actionable_next_step="s")
    with (
        patch("reels_wiki.pipeline.runner.extract_reel", return_value=_v2()),
        patch("reels_wiki.pipeline.runner._ctx"),
        patch("reels_wiki.pipeline.runner.synthesize", return_value=syn),
    ):
        res = process_item(cfg, q, q.pending()[0])
    assert res["status"] == "skipped"
    store = LibraryStore(tmp_path)
    assert store.counts()["evidence"] == 4
    with closing(sqlite3.connect(store.db_path)) as conn:
        token = conn.execute("SELECT lease_token FROM processing_runs").fetchone()[0]
    assert token  # the run records the fencing token that authorized the commit
    assert reconcile(tmp_path)["ok"] is True


def test_library_failure_is_a_warning_not_a_failed_job(tmp_path: Path) -> None:
    cfg = Config(vault_path=tmp_path, library=LibraryConfig(enabled=True))
    q = QueueManager(tmp_path)
    q.enqueue(f"https://www.instagram.com/reel/{SC}/", source="cli")
    syn = AtomicNoteSynthesis(should_keep=False, skip_reason="noise", title="t", slug="t", target_folder="ideas",
                              core_insight="c", actionable_next_step="s")
    with (
        patch("reels_wiki.pipeline.runner.extract_reel", return_value=_v2()),
        patch("reels_wiki.pipeline.runner._ctx"),
        patch("reels_wiki.pipeline.runner.synthesize", return_value=syn),
        patch("reels_wiki.pipeline.runner.commit_artifact", side_effect=sqlite3.OperationalError("disk I/O error")),
    ):
        res = process_item(cfg, q, q.pending()[0])
    assert res["status"] == "skipped"
    assert any("library doctor --repair" in w for w in res["warnings"])
    assert reconcile(tmp_path, repair=True)["repaired"] == 1


def test_commit_artifact_uses_relative_storage_path(tmp_path: Path) -> None:
    save_artifact(tmp_path, _v2())
    commit_artifact(tmp_path, _v2())
    current = LibraryStore(tmp_path).current_artifact(SID)
    assert current is not None and current["storage_path"] == f"sources/reels/{SC}.json"
    assert json.loads(artifact_path(tmp_path, SC).read_text(encoding="utf-8"))["shortcode"] == SC


def test_cli_library_import_and_doctor(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from reels_wiki.interfaces import cli

    for var in ("REELS_WIKI_VAULT", "REELS_WIKI_LIBRARY", "REELS_WIKI_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    _seed_vault(tmp_path, n=2)
    assert cli.main(["--json", "--vault", str(tmp_path), "library", "import"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["artifacts_imported"] == 2 and report["notes_mapped"] == 2
    assert cli.main(["--json", "--vault", str(tmp_path), "library", "doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
