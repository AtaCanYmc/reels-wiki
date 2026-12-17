"""Orchestration between the queue, stored artifacts and the library (LB-2 backfill, Q-4 reconciliation).

The queue and the library are separate SQLite files (decision D1), so a crash can leave them out of
step. Every library write is idempotent, so ``reconcile`` can always repair by re-importing.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import frontmatter

from ..core.artifact_v3 import source_id_for, upgrade_artifact_v3
from ..core.config import ModelPrice, run_cost_micros
from ..core.models import RawReelArtifact, SynthesisMetrics
from ..ingestion.queue_manager import QueueManager
from ..library.items import record_knowledge
from ..library.store import LibraryStore, canonical_json_sha256
from .extractor import artifact_path

_CLIENT_FOR_QUEUE_SOURCE = {
    "telegram": "telegram",
    "extension": "extension",
    "chrome": "extension",
    "http": "http",
    "mcp": "mcp",
    "ig_export": "ig_export",
    "obsidian": "obsidian",
}
_SKIP_NOTE_DIRS = {"sources", "inbox", ".obsidian", ".trash"}


def _artifact_files(root: Path) -> list[Path]:
    reels = Path(root) / "sources" / "reels"
    return sorted(reels.glob("*.json")) if reels.is_dir() else []


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def commit_artifact(
    root: Path, artifact: RawReelArtifact, *, job_shortcode: str | None = None, lease_token: str | None = None,
    pricing: dict[str, ModelPrice] | None = None,
) -> dict[str, Any]:
    """Dual-write hook used by the runner after the artifact file is saved. A validated knowledge extraction
    attached by ``synthesize`` (``synthesis.contract: knowledge``) is recorded as a new run of the source,
    with its wall time and its cost under ``pricing`` (Studio S8; zero without a matching price)."""
    store = LibraryStore(root)
    res = store.import_artifact(
        artifact,
        storage_path=_rel(root, artifact_path(root, artifact.shortcode)),
        job_shortcode=job_shortcode or artifact.shortcode,
        lease_token=lease_token,
    )
    if artifact.knowledge is not None:
        res["knowledge"] = record_knowledge(
            store, artifact.knowledge, job_shortcode=job_shortcode or artifact.shortcode,
            lease_token=lease_token, metrics=artifact.synthesis_metrics,
            duration_ms=artifact.stage_ms.get("synthesize"), cost_micros=_cost(artifact.synthesis_metrics, pricing),
        )
    return res



def _cost(metrics: SynthesisMetrics | None, pricing: dict[str, ModelPrice] | None) -> int:
    if metrics is None or not pricing:
        return 0
    return run_cost_micros(pricing, metrics.provider, metrics.model, metrics.prompt_tokens, metrics.completion_tokens)


_BACKFILL_BATCH = 200


def backfill(root: Path, *, vault: Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Import stored artifacts and queue captures into the library; map vault notes to sources.

    Idempotent: a second run creates nothing. Artifacts that fail to parse and notes that map to no
    source are listed, never dropped silently.
    """
    root = Path(root)
    store = LibraryStore(root)
    report: dict[str, Any] = {
        "artifacts_seen": 0, "artifacts_imported": 0, "evidence_created": 0, "captures_seen": 0,
        "unreadable_artifacts": [], "notes_mapped": 0, "unmapped_notes": [], "dry_run": dry_run,
    }
    imported_codes: set[str] = set()
    batch: list[tuple[RawReelArtifact, str]] = []

    def flush() -> None:
        if not batch:
            return
        with store.transaction() as conn:  # one commit per batch keeps large backfills fast on slow disks
            for art, rel in batch:
                res = store.import_artifact(art, storage_path=rel, job_shortcode=art.shortcode, conn=conn)
                report["artifacts_imported"] += int(res["artifact_created"])
                report["evidence_created"] += int(res["evidence_created"])
        batch.clear()

    for path in _artifact_files(root):
        report["artifacts_seen"] += 1
        try:
            art = RawReelArtifact.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report["unreadable_artifacts"].append({"path": _rel(root, path), "error": str(exc)[:200]})
            continue
        imported_codes.add(art.shortcode)
        if dry_run:
            continue
        batch.append((art, _rel(root, path)))
        if len(batch) >= _BACKFILL_BATCH:
            flush()
    flush()

    queue = QueueManager(root)
    for item in queue.read_queue().values():
        if item.shortcode not in imported_codes:
            continue  # sources are created from artifacts; captures without one wait for processing
        report["captures_seen"] += 1
        if not dry_run:
            store.record_capture(
                source_id_for(item.shortcode),
                client=_CLIENT_FOR_QUEUE_SOURCE.get(item.source, "cli" if item.source in ("manual", "cli", "demo") else "import"),
                captured_at=item.enqueued_at,
                raw_url=item.url,
                job_shortcode=item.shortcode,
            )

    if vault is not None:
        known = imported_codes | (store.legacy_shortcodes() if store.exists() else set())
        for note in sorted(Path(vault).rglob("*.md")):
            rel = note.relative_to(vault)
            if rel.parts and rel.parts[0] in _SKIP_NOTE_DIRS:
                continue
            try:
                code = frontmatter.load(note).metadata.get("shortcode")
            except Exception:  # noqa: BLE001 - a malformed note is reported, not fatal
                code = None
            if not code:
                continue  # not a reels-wiki note
            if str(code) in known:
                report["notes_mapped"] += 1
            else:
                report["unmapped_notes"].append(rel.as_posix())
    return report


def reconcile(root: Path, *, repair: bool = False) -> dict[str, Any]:
    """Find where the queue, the artifact files and the library disagree (Q-4); optionally repair.

    Repairable: an artifact file whose content is not the library's current artifact (a crash between
    saving the file and committing the library). Reported only: processed jobs without an artifact file,
    library sources without a queue job, and foreign-key problems.
    """
    root = Path(root)
    store = LibraryStore(root)
    issues: list[dict[str, Any]] = []
    repaired = 0
    jobs = QueueManager(root).read_queue()
    for path in _artifact_files(root):
        try:
            art = RawReelArtifact.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            issues.append({"kind": "unreadable_artifact", "path": _rel(root, path)})
            continue
        current = store.current_artifact(source_id_for(art.shortcode))
        if current is None or current["json_sha256"] != canonical_json_sha256(upgrade_artifact_v3(art)):
            issue = {"kind": "artifact_not_in_library", "shortcode": art.shortcode, "repaired": False}
            if repair:
                commit_artifact(root, art)
                issue["repaired"] = True
                repaired += 1
            issues.append(issue)
    for code, item in jobs.items():
        if item.status == "processed" and not artifact_path(root, code).is_file():
            issues.append({"kind": "processed_without_artifact", "shortcode": code})
    for code in sorted(store.legacy_shortcodes() - set(jobs)):
        issues.append({"kind": "source_without_job", "shortcode": code})
    for problem in store.foreign_key_problems():
        issues.append({"kind": "foreign_key", "detail": json.dumps(problem)})
    open_issues = [i for i in issues if not i.get("repaired")]
    return {"ok": not open_issues, "issues": issues, "repaired": repaired, "open": len(open_issues)}
