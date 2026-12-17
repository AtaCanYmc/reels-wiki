"""Developer Studio: read-only system diagnostics and the static Studio page (Studio S0).

Everything here reads; nothing writes to the queue, the library or the vault. The queue and library
databases are opened read-only (``mode=ro``), so a diagnostics call never creates a database or runs a
migration. Secrets are never returned: the config view replaces each secret with ``{"set": bool}`` and
every string in a response passes through :func:`redact_secrets` before it is sent.
"""
from __future__ import annotations

import collections
import json
import logging
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path
from typing import Any

from ..core.config import Config
from ..core.utils import redact_secrets
from ..library.store import LIBRARY_DB_REL, _migrations
from ..providers import DEFAULT_PROVIDERS
from ..storage.sqlite_queue import LATEST_SCHEMA_VERSION, QUEUE_DB_REL, SQLiteQueueStore

STUDIO_ASSETS: dict[str, str] = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "ai.js": "text/javascript; charset=utf-8",
    "config.js": "text/javascript; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
}
STUDIO_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
LOG_CAPACITY = 1000

# Top-level and nested config fields that hold secrets. They are removed from the config view and
# reported only as {"set": true|false}.
_SECRET_FIELDS: dict[str, str | None] = {
    "groq_api_key": "GROQ_API_KEY",
    "gemini_api_key": "GEMINI_API_KEY",
    "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
}
_PRIVATE_FIELDS = ("telegram_allowed_chat_id",)


# ---------------------------------------------------------------------------------------------- assets
def studio_asset(name: str) -> tuple[bytes, str] | None:
    """Return ``(body, content type)`` for an allowlisted Studio file, else ``None``. No path is ever joined
    from the request beyond this fixed allowlist, so traversal is impossible."""
    ctype = STUDIO_ASSETS.get(name)
    if ctype is None:
        return None
    return resources.files("reels_wiki.interfaces").joinpath("studio").joinpath(name).read_bytes(), ctype


# ---------------------------------------------------------------------------------------------- redaction
def redact_tree(value: Any) -> Any:
    """Apply :func:`redact_secrets` to every string in a JSON-like structure."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: redact_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_tree(v) for v in value]
    return value


# ---------------------------------------------------------------------------------------------- logs
class LogBuffer(logging.Handler):
    """Keeps the last ``capacity`` log records of the ``reels_wiki`` logger, redacted, in memory only."""

    def __init__(self, capacity: int = LOG_CAPACITY):
        super().__init__(level=logging.DEBUG)
        self._records: collections.deque[dict[str, Any]] = collections.deque(maxlen=capacity)
        self._seq = 0
        self._mu = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if record.exc_info:
                message = f"{message}\n{logging.Formatter().formatException(record.exc_info)}"
            entry = {
                "time": datetime.fromtimestamp(record.created, timezone.utc).replace(microsecond=0).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "message": redact_secrets(message)[:2000],
            }
        except Exception:  # noqa: BLE001 - a logging handler must never raise
            return
        with self._mu:
            self._seq += 1
            self._records.append({"seq": self._seq, **entry})

    def read(self, *, since: int = 0, min_level: int = logging.DEBUG, limit: int = 200) -> list[dict[str, Any]]:
        with self._mu:
            rows = [r for r in self._records if r["seq"] > since and logging.getLevelName(r["level"]) >= min_level]
        return rows[-max(1, min(limit, LOG_CAPACITY)):]


_LOG_BUFFER: LogBuffer | None = None
_LOG_MU = threading.Lock()


def install_log_buffer() -> LogBuffer:
    """Attach one process-wide buffer to the ``reels_wiki`` logger (idempotent). Logger levels are not changed."""
    global _LOG_BUFFER
    with _LOG_MU:
        if _LOG_BUFFER is None:
            _LOG_BUFFER = LogBuffer()
            logging.getLogger("reels_wiki").addHandler(_LOG_BUFFER)
        return _LOG_BUFFER


def system_logs(*, since: int = 0, level: str = "DEBUG", limit: int = 200) -> dict[str, Any]:
    buf = install_log_buffer()
    lvl = logging.getLevelName(level.upper())
    if not isinstance(lvl, int):
        raise ValueError(f"unknown log level {level!r}")
    effective = logging.getLevelName(logging.getLogger("reels_wiki").getEffectiveLevel())
    records = buf.read(since=since, min_level=lvl, limit=limit)
    return {"effective_level": effective, "count": len(records), "records": records}


# ---------------------------------------------------------------------------------------------- databases
def _ro_connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)


def _queue_health(root: Path) -> dict[str, Any]:
    path = root / QUEUE_DB_REL
    out: dict[str, Any] = {"path": str(path), "exists": path.is_file(), "latest_schema": LATEST_SCHEMA_VERSION}
    if not out["exists"]:
        return {**out, "ok": True, "note": "no queue database yet; it is created on the first enqueue"}
    try:
        with closing(_ro_connect(path)) as conn:
            versions = [int(r[0]) for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
            by_status = dict(conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
            integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.Error as exc:
        return {**out, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    current = max(versions, default=0)
    return {
        **out,
        "ok": integrity == "ok" and current <= LATEST_SCHEMA_VERSION,
        "schema_versions": versions,
        "integrity": integrity,
        "jobs_by_status": by_status,
    }


_LIBRARY_COUNT_TABLES = ("sources", "captures", "processing_runs", "artifacts", "evidence", "knowledge_items", "reviews")


def _library_health(cfg: Config) -> dict[str, Any]:
    root = cfg.library_root
    path = root / LIBRARY_DB_REL
    latest = max((v for v, _n, _s in _migrations()), default=0)
    enabled = bool(cfg.library.enabled or not cfg.has_vault)
    out: dict[str, Any] = {"path": str(path), "exists": path.is_file(), "enabled": enabled, "latest_schema": latest}
    if not out["exists"]:
        return {**out, "ok": True, "note": "no library database yet"}
    try:
        with closing(_ro_connect(path)) as conn:
            versions = [int(r[0]) for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
            counts = {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in _LIBRARY_COUNT_TABLES}
            fk = conn.execute("PRAGMA foreign_key_check").fetchall()
            integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.Error as exc:
        return {**out, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    current = max(versions, default=0)
    return {
        **out,
        "ok": integrity == "ok" and not fk and current <= latest,
        "schema_versions": versions,
        "pending_migrations": max(latest - current, 0),
        "integrity": integrity,
        "foreign_key_problems": len(fk),
        "counts": counts,
    }


def _is_sandbox(root: Path) -> bool:
    from .sandbox import is_sandbox

    return is_sandbox(root)


def _settings_hints(cfg: Config) -> list[str]:
    hints = []
    if cfg.mock.enabled:
        hints.append("Mock mode is on: fixture artifacts and the mock provider are used; no network and no paid calls.")
    if not cfg.http.write_api:
        hints.append("http.write_api is false: capture, background tasks and requeue are read-only in the Studio.")
    if cfg.has_vault and not cfg.library.enabled:
        hints.append("library.enabled is false: processing writes notes to the vault but nothing to library.sqlite.")
    if cfg.synthesis.contract != "knowledge":
        hints.append("synthesis.contract is 'atomic': no knowledge items are extracted, so Knowledge Review stays empty.")
    if not cfg.queue.fencing:
        hints.append("queue.fencing is false: jobs carry no lease token, epoch or heartbeat.")
    if cfg.artifacts.write_version != 3:
        hints.append("artifacts.write_version is 2: new artifacts have no run or per-segment provenance until they are imported.")
    if not cfg.extraction.timed_segments:
        hints.append("extraction.timed_segments is false: transcript evidence has no per-segment times.")
    return hints


def system_health(cfg: Config, *, deep: bool = False) -> dict[str, Any]:
    """Doctor checks, both databases (read-only) and, with ``deep``, the queue/artifact/library reconcile report."""
    from .cli import run_doctor  # same layer; imported lazily to keep the server import light

    doctor = run_doctor(cfg)
    queue = _queue_health(cfg.library_root)
    library = _library_health(cfg)
    out: dict[str, Any] = {
        "ok": bool(doctor.get("ok") and queue["ok"] and library["ok"]),
        "doctor": doctor,
        "queue": queue,
        "library": library,
        "settings": {
            "has_vault": cfg.has_vault,
            "library_root": str(cfg.library_root),
            "queue_fencing": cfg.queue.fencing,
            "synthesis_contract": cfg.synthesis.contract,
            "artifact_write_version": cfg.artifacts.write_version,
            "extraction_mode": cfg.extraction.mode,
            "mock_enabled": cfg.mock.enabled,
            "sandbox": _is_sandbox(cfg.library_root),
            "write_api": cfg.http.write_api,
            "sandbox_tools": sandbox_enabled(cfg),
        },
        "hints": _settings_hints(cfg),
    }
    if deep:
        if library["exists"]:
            from ..pipeline.library_sync import reconcile

            out["reconcile"] = reconcile(cfg.library_root, repair=False)
        else:
            out["reconcile"] = {"ok": True, "skipped": "no library database"}
    return out


# ---------------------------------------------------------------------------------------------- config
def _secret_set(cfg: Config, field: str, env: str | None) -> bool:
    return bool(getattr(cfg, field, None) or (env and os.getenv(env)))


def system_config(cfg: Config) -> dict[str, Any]:
    """The effective config with every secret replaced by ``{"set": bool}``."""
    data = cfg.model_dump(mode="json", exclude=set(_SECRET_FIELDS) | set(_PRIVATE_FIELDS))
    synthesis = data.get("synthesis") or {}
    ollama_key = synthesis.pop("ollama_api_key", None)
    secrets = {name: {"set": _secret_set(cfg, name, env)} for name, env in _SECRET_FIELDS.items()}
    secrets["synthesis.ollama_api_key"] = {"set": bool(ollama_key and ollama_key != "ollama")}
    secrets["telegram_allowed_chat_id"] = {"set": cfg.telegram_allowed_chat_id is not None}
    secrets["REELS_WIKI_HTTP_TOKEN"] = {"set": bool(os.getenv("REELS_WIKI_HTTP_TOKEN"))}
    return {
        "config": data,
        "derived": {"library_root": str(cfg.library_root), "has_vault": cfg.has_vault},
        "secrets": secrets,
    }


# ---------------------------------------------------------------------------------------------- providers
def _importable(module: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def system_providers(cfg: Config) -> dict[str, Any]:
    """Which synthesis, transcription and vision providers are configured and whether they can run."""
    groq = _secret_set(cfg, "groq_api_key", "GROQ_API_KEY")
    gemini = _secret_set(cfg, "gemini_api_key", "GEMINI_API_KEY")
    syn = cfg.synthesis
    models: dict[str, str] = {"groq": syn.groq_model, "gemini": syn.gemini_model, "ollama": syn.ollama_model}
    ready: dict[str, bool] = {
        "groq": groq and _importable("groq"),
        "gemini": gemini and _importable("google.genai"),
        "ollama": True,
    }
    roles: dict[str, str] = {syn.provider: "primary"}
    if syn.fallback_provider:
        roles.setdefault(syn.fallback_provider, "fallback")
    synthesis = []
    for name in DEFAULT_PROVIDERS.list_names():
        synthesis.append({
            "name": name,
            "role": roles.get(name),
            "model": models.get(name),
            "key_set": {"groq": groq, "gemini": gemini}.get(name),
            "ready": ready.get(name, True),
            "base_url": syn.ollama_base_url if name == "ollama" else None,
        })
    ext = cfg.extraction
    whisper_ready = (groq and _importable("groq")) if ext.whisper_provider == "groq" else _importable("faster_whisper")
    mock = {"enabled": cfg.mock.enabled, "fixtures_path": str(cfg.mock.fixtures_path) if cfg.mock.fixtures_path else None}
    if cfg.mock.enabled:
        return {
            "mock": mock,
            "synthesis": [{"name": "mock", "role": "primary", "model": None, "key_set": None, "ready": True, "base_url": None}],
            "transcription": {"enabled": False, "provider": "fixture", "model": None, "ready": True},
            "vision": {"enabled": False, "provider": "fixture", "model": None, "frames": 0, "ready": True},
            "paid_calls_possible": False,
        }
    from ..providers.router import routing_status

    routing = routing_status(cfg)
    routed_paid = any(not e.get("local") and e.get("ready") for r in routing.values() for e in r["chain"])
    return {
        "mock": mock,
        "routing": routing,
        "synthesis": synthesis,
        "transcription": {
            "enabled": ext.enable_whisper_fallback,
            "provider": ext.whisper_provider,
            "model": ext.groq_whisper_model if ext.whisper_provider == "groq" else ext.local_whisper_model,
            "ready": bool(whisper_ready),
        },
        "vision": {
            "enabled": ext.enable_vision_fallback,
            "provider": "gemini",
            "model": ext.vision_model,
            "frames": ext.vision_frames,
            "ready": bool(gemini and _importable("google.genai")),
        },
        "paid_calls_possible": bool(
            routed_paid
            or (syn.provider in ("groq", "gemini") and ready[syn.provider])
            or (ext.enable_whisper_fallback and ext.whisper_provider == "groq" and groq)
            or (ext.enable_vision_fallback and gemini)
        ),
    }


# ---------------------------------------------------------------------------------------------- storage
def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _db_sizes(path: Path) -> dict[str, Any]:
    wal = path.with_name(path.name + "-wal")
    return {
        "path": str(path),
        "exists": path.is_file(),
        "bytes": _file_size(path),
        "wal_bytes": _file_size(wal),
        "backups": sorted(p.name for p in path.parent.glob(path.name + ".bak-v*")) if path.parent.is_dir() else [],
    }


def _dir_files(path: Path, pattern: str) -> dict[str, Any]:
    if not path.is_dir():
        return {"path": str(path), "files": 0, "bytes": 0}
    files = [p for p in path.glob(pattern) if p.is_file()]
    return {"path": str(path), "files": len(files), "bytes": sum(_file_size(p) for p in files)}


def system_storage(cfg: Config) -> dict[str, Any]:
    root = cfg.library_root
    reels = root / "sources" / "reels"
    return {
        "library_root": str(root),
        "queue_db": _db_sizes(root / QUEUE_DB_REL),
        "library_db": _db_sizes(root / LIBRARY_DB_REL),
        "artifacts": _dir_files(reels, "*.json"),
        "artifact_backups": _dir_files(reels / ".versions", "*.json"),
        "queue_log": {"path": str(root / "inbox" / "reels-queue.jsonl"), "bytes": _file_size(root / "inbox" / "reels-queue.jsonl")},
        "vault_embeddings_db": _db_sizes(root / "sources" / ".embeddings.sqlite"),
    }


# ---------------------------------------------------------------------------------------------- queue (S1)
QUEUE_STATUSES = ("pending", "processing", "processed", "skipped", "failed", "dead_letter")
MAX_JOBS_PAGE = 200


def queue_jobs(cfg: Config, *, status: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Jobs with their lease state. Raises ``ValueError`` for an unknown status."""
    if status and status not in QUEUE_STATUSES:
        raise ValueError(f"unknown status {status!r}; expected one of {', '.join(QUEUE_STATUSES)}")
    lim = max(1, min(limit, MAX_JOBS_PAGE))
    data = SQLiteQueueStore(cfg.library_root).list_jobs(status=status or None, limit=lim, offset=max(offset, 0))
    return {
        "fencing": cfg.queue.fencing,
        "lease_ttl_seconds": cfg.queue.lease_ttl_seconds,
        "heartbeat_seconds": cfg.queue.heartbeat_seconds,
        "status": status,
        "limit": lim,
        "offset": max(offset, 0),
        "count": len(data["jobs"]),
        **data,
    }


def queue_job(cfg: Config, shortcode: str) -> dict[str, Any] | None:
    job = SQLiteQueueStore(cfg.library_root).get_job_view(shortcode)
    return None if job is None else {"job": job}


def queue_job_events(cfg: Config, shortcode: str, *, limit: int = 200) -> dict[str, Any] | None:
    store = SQLiteQueueStore(cfg.library_root)
    if store.get_job_view(shortcode) is None:
        return None
    events = store.recent_events(shortcode, limit=max(1, min(limit, 1000)))
    return {"shortcode": shortcode, "count": len(events), "events": events}


# ---------------------------------------------------------------------------------------------- capture and requeue (S4)
CAPTURE_SOURCE = "studio"


def _known_job(root: Path, shortcode: str) -> dict[str, Any] | None:
    """Look a shortcode up without writing anything: the index cache that ``enqueue()`` dedupes against, else SQLite read-only."""
    index_path = root / "sources" / ".reels_index.json"
    if index_path.is_file():
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            index = None
        if isinstance(index, dict):
            entry = index.get(shortcode)
            return {"status": entry.get("status"), "note_path": entry.get("note_path")} if isinstance(entry, dict) else None
    db = root / QUEUE_DB_REL
    if not db.is_file():
        return None
    try:
        with closing(_ro_connect(db)) as conn:
            row = conn.execute("SELECT status, note_path FROM jobs WHERE shortcode = ?", (shortcode,)).fetchone()
    except sqlite3.Error:
        return None
    return {"status": row[0], "note_path": row[1]} if row else None


def capture(cfg: Config, url: str, *, source: str = CAPTURE_SOURCE, dry_run: bool = False) -> dict[str, Any]:
    """Enqueue one URL (``invalid``, ``duplicate`` or ``enqueued``). ``dry_run`` answers the same question and writes nothing."""
    from ..ingestion.queue_manager import enqueue, normalize_url, parse_media_url

    url = url.strip()
    if not dry_run:
        return {"dry_run": False, **enqueue(url=url, source=source, vault=cfg.library_root)}
    parsed = parse_media_url(url)
    if not parsed:
        return {"dry_run": True, "ok": False, "result": "invalid", "url": url, "shortcode": None,
                "message": "Not a recognizable Instagram, YouTube Shorts, or TikTok URL"}
    platform, kind, shortcode = parsed
    known = _known_job(cfg.library_root, shortcode)
    base = {"dry_run": True, "ok": True, "shortcode": shortcode, "url": normalize_url(shortcode), "platform": platform,
            "kind": kind}
    if known:
        return {**base, "result": "duplicate", **known, "message": f"Already known (status: {known.get('status')})"}
    return {**base, "result": "enqueued", "status": None, "message": "Would be queued"}


def queue_requeue(cfg: Config, shortcode: str, *, expected_epoch: int, reset_attempts: bool = False) -> dict[str, Any]:
    """Epoch-checked requeue; raises ``RequeueRefused`` when nothing changed."""
    from ..ingestion.queue_manager import QueueManager

    QueueManager(cfg.library_root).requeue(shortcode, expected_epoch=expected_epoch, reset_attempts=reset_attempts)
    return {"result": "requeued", "job": SQLiteQueueStore(cfg.library_root).get_job_view(shortcode)}


# ---------------------------------------------------------------------------------------------- retrieval gate (S6)
_EVAL_LOCK = threading.Lock()


class EvalBusy(RuntimeError):
    """Another retrieval evaluation is running."""


def run_retrieval_eval() -> dict[str, Any]:
    """Run the frozen retrieval gate (lexical) on a temporary index and compare it with the bundled baseline.

    Reads nothing from and writes nothing to the user's library. One run at a time; raises ``EvalBusy`` otherwise.
    """
    from ..library import evaluation

    if not _EVAL_LOCK.acquire(blocking=False):
        raise EvalBusy("a retrieval evaluation is already running")
    try:
        report = evaluation.evaluate(methods=("lexical",))
        baseline = evaluation.load_baseline()
    finally:
        _EVAL_LOCK.release()
    problems = evaluation.regressions(report, baseline)
    return {
        "report": report,
        "baseline": {"file": evaluation.DEFAULT_BASELINE.name, "corpus_fingerprint": baseline.get("corpus_fingerprint"),
                     "methods": {m: {"overall": v["overall"], "by_lang": v["by_lang"]} for m, v in baseline["methods"].items()}},
        "regressions": problems,
        "passed": not problems,
        "tolerance": evaluation.TOLERANCE,
        "vector": {"available": False, "reason": "vector search is on hold (LB-5, D5, D6)"},
    }


# ---------------------------------------------------------------------------------------------- sandbox faults (S7)
class SandboxRefused(RuntimeError):
    """A sandbox action that cannot apply to the job's current state (HTTP 409)."""


def sandbox_enabled(cfg: Config) -> bool:
    """Fault and lease injection exist only in mock mode over a folder marked by ``studio --mock``."""
    return bool(cfg.mock.enabled and _is_sandbox(cfg.library_root))


def sandbox_faults() -> dict[str, Any]:
    from ..extractors.fixture import FAULT_OUTCOMES, scripted_faults

    return {"outcomes": list(FAULT_OUTCOMES), "faults": scripted_faults()}


def sandbox_script_fault(data: dict[str, Any]) -> dict[str, Any]:
    """``{shortcode, outcome, times, delay_ms}`` scripts outcomes; ``{clear: true}`` removes all. Raises ``ValueError``."""
    from ..extractors.fixture import clear_faults, script_fault

    if data.get("clear") is True:
        clear_faults()
        return sandbox_faults()
    sc, outcome = data.get("shortcode"), data.get("outcome")
    times, delay = data.get("times", 1), data.get("delay_ms", 0)
    if not isinstance(sc, str) or not isinstance(outcome, str):
        raise ValueError("send 'shortcode' and 'outcome', or 'clear': true")
    if isinstance(times, bool) or not isinstance(times, int) or isinstance(delay, bool) or not isinstance(delay, int):
        raise ValueError("'times' and 'delay_ms' must be integers")
    script_fault(sc.strip(), outcome, times=times, delay_ms=delay)
    return sandbox_faults()


def _plus_seconds(iso: str, seconds: int) -> str:
    return (datetime.fromisoformat(iso) + timedelta(seconds=seconds)).isoformat()


def sandbox_expire_lease(cfg: Config, shortcode: str) -> dict[str, Any] | None:
    """Simulate the job's lease running out: reclaim with an injected clock one second past its expiry.

    Uses the same ``reclaim_expired_leases(now_iso)`` as a crashed-worker recovery, so the job goes back to
    ``pending`` (or ``dead_letter`` if exhausted, as on the next run) and the worker's token stops working; its
    heartbeat and its next write then fail with ``LeaseLost``. Lease timings and the process lock are untouched.
    """
    from ..ingestion.queue_manager import QueueManager

    store = SQLiteQueueStore(cfg.library_root)
    job = store.get_job_view(shortcode)
    if job is None:
        return None
    if job["status"] != "processing" or not job.get("lease_expires_at"):
        raise SandboxRefused(f"job {shortcode} holds no lease (status {job['status']})")
    clock = _plus_seconds(str(job["lease_expires_at"]), 1)
    reclaimed = QueueManager(cfg.library_root).reset_stale_processing(now_iso=clock)
    after = store.get_job_view(shortcode)
    if after is None or after["status"] == "processing":
        raise SandboxRefused(f"the lease of {shortcode} was renewed in the meantime; try again")
    return {"shortcode": shortcode, "clock": clock, "reclaimed": reclaimed, "job": after}


def sandbox_retry_now(cfg: Config, shortcode: str) -> dict[str, Any] | None:
    store = SQLiteQueueStore(cfg.library_root)
    if store.get_job_view(shortcode) is None:
        return None
    if not store.make_retry_due(shortcode):
        raise SandboxRefused(f"job {shortcode} is not waiting for a retry")
    return {"shortcode": shortcode, "job": store.get_job_view(shortcode)}


__all__ = [
    "SandboxRefused",
    "sandbox_enabled",
    "sandbox_expire_lease",
    "sandbox_faults",
    "sandbox_retry_now",
    "sandbox_script_fault",
    "EvalBusy",
    "run_retrieval_eval",
    "CAPTURE_SOURCE",
    "capture",
    "queue_requeue",
    "QUEUE_STATUSES",
    "queue_job",
    "queue_job_events",
    "queue_jobs",
    "STUDIO_ASSETS",
    "STUDIO_CSP",
    "LogBuffer",
    "install_log_buffer",
    "redact_tree",
    "studio_asset",
    "system_config",
    "system_health",
    "system_logs",
    "system_providers",
    "system_storage",
]
