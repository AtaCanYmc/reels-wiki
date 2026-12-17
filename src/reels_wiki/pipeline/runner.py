"""Orchestration shared by the CLI, MCP server and Telegram bot: queue -> extract -> synthesize -> write."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable

from filelock import FileLock, Timeout

from ..core.config import Config
from ..core.egress import offline_guard
from ..core.exporter import NoteContext, get_exporter
from ..core.models import AtomicNoteSynthesis, QueueItem, RawReelArtifact
from ..ingestion.queue_manager import QueueManager
from .extractor import ExtractionError, artifact_path, extract_reel, load_artifact, save_artifact
from .lease import LeaseKeeper, LeaseLost, classify_error, worker_id
from .library_sync import commit_artifact
from .synthesizer import synthesize

Progress = Callable[[dict], None]


NOTE_EXPORTER = "obsidian"
LIBRARY_ONLY_EXPORTER = "none"


def _exporter_name(cfg: Config) -> str:
    """Notes go to the vault when one is configured; without one the library is the only output (step 12)."""
    return NOTE_EXPORTER if cfg.has_vault else LIBRARY_ONLY_EXPORTER


def _library_only(cfg: Config) -> bool:
    return not cfg.has_vault


def _ctx(cfg: Config) -> NoteContext:
    """Folders, tags and note names the synthesizer works with, from the note exporter (AR-6)."""
    return get_exporter(_exporter_name(cfg)).context(cfg)


def write_synthesis(queue: QueueManager, ctx: NoteContext, artifact: RawReelArtifact, syn: AtomicNoteSynthesis,
                    *, cfg: Config | None = None, **kwargs: Any) -> dict:
    """Write the note through the note exporter. Kept under this name so existing callers and test patches work."""
    name = _exporter_name(cfg) if cfg is not None else NOTE_EXPORTER
    return get_exporter(name).write(queue, ctx, artifact, syn, **kwargs)


def _acquire_process_lock(vault_path: Path) -> FileLock | None:
    lock = FileLock(str(vault_path / "inbox" / ".reels-process.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return None
    return lock


def _keeper(cfg: Config, queue: QueueManager) -> LeaseKeeper | None:
    if not cfg.queue.fencing:
        return None
    return LeaseKeeper(queue, ttl_seconds=cfg.queue.lease_ttl_seconds, interval_seconds=cfg.queue.heartbeat_seconds)


def _start(cfg: Config, queue: QueueManager, sc: str, keeper: LeaseKeeper | None) -> str | None | bool:
    """Mark ``sc`` as processing. Fenced: claim and register the token (``False`` if another lease holds it)."""
    if keeper is None:
        queue.update_status(sc, "processing", count_attempt=True)
        return None
    token = queue.claim(sc, worker_id(), ttl_seconds=cfg.queue.lease_ttl_seconds)
    if token is None:
        return False
    keeper.add(sc, token)
    return token


def _busy(sc: str) -> dict:
    return {"status": "failed", "shortcode": sc, "error": "job is leased by another worker; left untouched", "downloaded": False}


def _record_failure(queue: QueueManager, sc: str, exc: BaseException, token: str | None, downloaded: bool) -> dict:
    """Record a per-item failure. Fenced: retryable errors are rescheduled; a lost lease writes nothing."""
    message = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, LeaseLost):
        return {"status": "failed", "shortcode": sc, "error": f"lease lost, result discarded: {message}"[:500],
                "downloaded": downloaded, "lease_lost": True}
    try:
        if token is None:
            queue.update_status(sc, "failed", error=message)
        else:
            queue.update_status(sc, "failed", error=message, lease_token=token, error_class=classify_error(exc))
    except LeaseLost:
        return {"status": "failed", "shortcode": sc, "error": f"lease lost, result discarded: {message}"[:500],
                "downloaded": downloaded, "lease_lost": True}
    return {"status": "failed", "shortcode": sc, "error": message[:500], "downloaded": downloaded}


def _checkpoint(keeper: LeaseKeeper | None, sc: str) -> None:
    if keeper is not None:
        keeper.check(sc)


def _write(cfg: Config, queue: QueueManager, item: QueueItem, artifact: RawReelArtifact, syn, token: str | None,
           downloaded: bool, keeper: LeaseKeeper | None) -> dict:
    sc = item.shortcode
    if artifact.synthesis_metrics is not None:
        _checkpoint(keeper, sc)
        save_artifact(cfg.library_root, artifact, write_version=cfg.artifacts.write_version)
    library_warning = _library_commit(cfg, artifact, token, keeper)
    _checkpoint(keeper, sc)
    result = write_synthesis(
        queue,
        _ctx(cfg),
        artifact,
        syn,
        overwrite_path=item.note_path,
        template_path=cfg.template_path,
        enable_backlinks=cfg.enable_backlinks,
        lease_token=token,
        cfg=cfg,
    )
    result["warnings"] = artifact.warnings + ([library_warning] if library_warning else [])
    result["steps"] = artifact.steps_used
    result["downloaded"] = downloaded
    if artifact.synthesis_metrics is not None:
        result["synthesis_metrics"] = artifact.synthesis_metrics.model_dump()
    return result


def _library_commit(cfg: Config, artifact: RawReelArtifact, token: str | None, keeper: LeaseKeeper | None) -> str | None:
    """Record the artifact (and any knowledge result) in the library.

    With a vault this is a dual-write behind ``library.enabled``: the library is derived data, so a failure is a
    warning and ``reels-sync library doctor --repair`` re-imports what is missing (Q-4). Without a vault the
    library is the only output, so it is always written and a failure fails the job."""
    library_only = _library_only(cfg)
    if not (cfg.library.enabled or library_only):
        return None
    _checkpoint(keeper, artifact.shortcode)
    try:
        commit_artifact(cfg.library_root, artifact, job_shortcode=artifact.shortcode, lease_token=token, pricing=cfg.pricing)
    except Exception as exc:  # noqa: BLE001
        if library_only:
            raise  # without a vault the library is the only output, so the job fails and is retried
        return f"library commit failed, run 'reels-sync library doctor --repair': {type(exc).__name__}: {str(exc)[:200]}"
    return None


def process_item(
    cfg: Config,
    queue: QueueManager,
    item: QueueItem,
    *,
    re_extract: bool = False,
    reuse_artifact_only: bool = False,
    keeper: LeaseKeeper | None = None,
) -> dict:
    """Process one queue item end-to-end. Never raises: failures are recorded as ``failed`` in the queue.

    With ``queue.fencing`` on, the job is claimed under a fencing token, the lease is kept alive by
    ``keeper`` and every write is checked against the token first.
    """
    own_keeper = keeper is None and cfg.queue.fencing
    if own_keeper:
        keeper = _keeper(cfg, queue)
        assert keeper is not None
        keeper.start()
    sc = item.shortcode
    downloaded = False
    token: str | None = None
    try:
        started = _start(cfg, queue, sc, keeper)
        if started is False:
            return _busy(sc)
        token = started if isinstance(started, str) else None
        artifact = None if re_extract else load_artifact(cfg.library_root, sc)
        if artifact is None:
            if reuse_artifact_only:
                raise ExtractionError(f"No stored artifact for {sc} (sources/reels/{sc}.json); cannot reprocess offline")
            artifact = extract_reel(item.url, sc, cfg)
            _checkpoint(keeper, sc)
            save_artifact(cfg.library_root, artifact, write_version=cfg.artifacts.write_version)
            downloaded = True
        syn = synthesize(artifact, _ctx(cfg), cfg)
        return _write(cfg, queue, item, artifact, syn, token, downloaded, keeper)
    except Exception as exc:  # noqa: BLE001 - one bad reel must not stop the batch
        return _record_failure(queue, sc, exc, token, downloaded)
    finally:
        if keeper is not None:
            keeper.remove(sc)
        if own_keeper and keeper is not None:
            keeper.stop()


def _tally(summary: dict, result: dict, on_event: Progress | None) -> None:
    summary[{"processed": "processed", "skipped": "skipped"}.get(result["status"], "failed")] += 1
    summary["results"].append(result)
    if on_event:
        on_event(result)


def _run_items(
    cfg: Config,
    queue: QueueManager,
    items: list[QueueItem],
    summary: dict,
    *,
    re_extract: bool,
    workers: int,
    on_event: Progress | None,
    keeper: LeaseKeeper | None,
) -> dict:
    if workers <= 1 or len(items) <= 1:
        for n, item in enumerate(items):
            result = process_item(cfg, queue, item, re_extract=re_extract, keeper=keeper)
            _tally(summary, result, on_event)
            if result.get("downloaded") and n < len(items) - 1 and cfg.delay_seconds:
                time.sleep(cfg.delay_seconds)
        return summary

    # Stage 1 (serial): respect per-host delay_seconds on extraction.
    extracted: list[tuple[QueueItem, RawReelArtifact, bool, str | None]] = []
    last_downloaded = False
    for item in items:
        if last_downloaded and cfg.delay_seconds:
            time.sleep(cfg.delay_seconds)
        last_downloaded = False
        sc = item.shortcode
        token: str | None = None
        downloaded = False
        try:
            started = _start(cfg, queue, sc, keeper)
            if started is False:
                _tally(summary, _busy(sc), on_event)
                continue
            token = started if isinstance(started, str) else None
            artifact = None if re_extract else load_artifact(cfg.library_root, sc)
            if artifact is None:
                artifact = extract_reel(item.url, sc, cfg)
                _checkpoint(keeper, sc)
                save_artifact(cfg.library_root, artifact, write_version=cfg.artifacts.write_version)
                downloaded = True
                last_downloaded = True
            extracted.append((item, artifact, downloaded, token))
        except Exception as exc:  # noqa: BLE001
            if keeper is not None:
                keeper.remove(sc)
            _tally(summary, _record_failure(queue, sc, exc, token, downloaded), on_event)

    # Stage 2 (concurrent): run synthesis in bounded worker pool; keep vault writes serial below.
    ctx = _ctx(cfg)
    with ThreadPoolExecutor(max_workers=max(workers, 1)) as pool:
        futures = [(item, artifact, dl, tok, pool.submit(synthesize, artifact, ctx, cfg)) for item, artifact, dl, tok in extracted]
        for item, artifact, dl, tok, fut in futures:
            sc = item.shortcode
            try:
                result = _write(cfg, queue, item, artifact, fut.result(), tok, dl, keeper)
            except Exception as exc:  # noqa: BLE001
                result = _record_failure(queue, sc, exc, tok, dl)
            finally:
                if keeper is not None:
                    keeper.remove(sc)
            _tally(summary, result, on_event)
    return summary


def _network_scope(cfg: Config):
    """Mock mode runs under the offline guard: any non-loopback connection fails the job instead of costing money."""
    return offline_guard() if cfg.mock.enabled else nullcontext()


def process_queue(
    cfg: Config,
    *,
    limit: int | None = None,
    retry_failed: bool = False,
    re_extract: bool = False,
    dry_run: bool = False,
    workers: int = 1,
    on_event: Progress | None = None,
) -> dict:
    """Process pending items (and optionally failed ones). Only one processor may run per vault at a time."""
    queue = QueueManager(cfg.library_root)
    queue._ensure_dirs()
    lock = _acquire_process_lock(cfg.library_root)
    if lock is None:
        return {"error": "another reels-sync process is already running for this vault", "processed": 0}
    try:
        recovered = queue.reset_stale_processing()
        items = queue.pending(retry_failed=retry_failed)
        if limit is not None:
            items = items[: max(limit, 0)]
        summary: dict = {"selected": len(items), "recovered_stale": recovered, "processed": 0, "skipped": 0,
                         "failed": 0, "results": [], "dry_run": dry_run}
        if dry_run:
            summary["results"] = [{"shortcode": i.shortcode, "url": i.url, "status": i.status} for i in items]
            return summary

        keeper = _keeper(cfg, queue)
        if keeper is not None:
            keeper.start()
        try:
            with _network_scope(cfg):
                return _run_items(cfg, queue, items, summary, re_extract=re_extract, workers=workers,
                                  on_event=on_event, keeper=keeper)
        finally:
            if keeper is not None:
                keeper.stop()
    finally:
        lock.release()


def reprocess(cfg: Config, shortcodes: list[str] | None = None, *, all_items: bool = False, on_event: Progress | None = None) -> dict:
    """Re-synthesize from stored ``sources/reels/*.json`` artifacts: no downloads, no transcription cost."""
    queue = QueueManager(cfg.library_root)
    queue._ensure_dirs()
    lock = _acquire_process_lock(cfg.library_root)
    if lock is None:
        return {
            "error": "another reels-sync process is already running for this vault",
            "selected": 0,
            "processed": 0,
            "skipped": 0,
            "failed": 0,
            "results": [],
        }
    try:
        known = queue.read_queue()
        if all_items:
            targets = [sc for sc in known if artifact_path(cfg.library_root, sc).is_file()]
        else:
            targets = list(shortcodes or [])
        summary: dict = {"selected": len(targets), "processed": 0, "skipped": 0, "failed": 0, "results": []}
        keeper = _keeper(cfg, queue)
        if keeper is not None:
            keeper.start()
        try:
            with _network_scope(cfg):
                _reprocess_targets(cfg, queue, known, targets, summary, keeper, on_event)
        finally:
            if keeper is not None:
                keeper.stop()
        return summary
    finally:
        lock.release()


def _reprocess_targets(cfg: Config, queue: QueueManager, known: dict[str, QueueItem], targets: list[str], summary: dict,
                       keeper: LeaseKeeper | None, on_event: Progress | None) -> None:
    for sc in targets:
        item = known.get(sc)
        if item is None:
            result = {"status": "failed", "shortcode": sc, "error": "unknown shortcode (not in the queue)"}
        else:
            # Fenced mode: reprocess claims the job like process does (decision D11).
            result = process_item(cfg, queue, item, reuse_artifact_only=True, keeper=keeper)
        _tally(summary, result, on_event)
