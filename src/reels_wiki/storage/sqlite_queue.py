"""Transactional SQLite Queue Engine V2 with WAL, worker leases, dead-letter queue, and event history."""
from __future__ import annotations

import random
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from ..core.models import QueueItem, QueueStatus, utcnow_iso
from ..core.utils import atomic_write_text, lease_token_fingerprint

QUEUE_DB_REL = "sources/.reels_queue.sqlite"
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_LEASE_TTL_SECONDS = 300
SCHEMA_VERSION = 1
# Version 2 is additive: older code selects columns by name, so it keeps working on a v2 file.
SCHEMA_VERSION_FENCING = 2
LATEST_SCHEMA_VERSION = SCHEMA_VERSION_FENCING
_V2_COLUMNS: tuple[tuple[str, str], ...] = (
    ("lease_token", "TEXT"),
    ("lease_epoch", "INTEGER NOT NULL DEFAULT 0"),
    ("heartbeat_at", "TEXT"),
    ("next_attempt_at", "TEXT"),
    ("last_error_class", "TEXT CHECK (last_error_class IN ('retryable','permanent'))"),
)
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 3600


class LeaseLost(RuntimeError):
    """A write was refused because the caller's fencing token no longer owns the job."""


REQUEUEABLE_STATUSES = ("failed", "dead_letter")


class RequeueRefused(RuntimeError):
    """``requeue()`` changed nothing. ``reason`` is ``not_found``, ``not_requeueable``, ``lease_live`` or ``stale_epoch``."""

    def __init__(self, reason: str, message: str, *, status: str | None = None, lease_epoch: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.lease_epoch = lease_epoch


def retry_delay_seconds(attempts: int, *, rng: random.Random | None = None) -> int:
    """Backoff for retryable errors: min(1 h, 30 s * 2^(attempts-1)) * uniform(0.5, 1.5)."""
    base = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * (2 ** max(attempts - 1, 0)))
    return max(1, int(base * (rng or random).uniform(0.5, 1.5)))


def _future_iso(seconds: int, now_iso: str | None = None) -> str:
    base = datetime.fromisoformat(now_iso) if now_iso else datetime.now(timezone.utc).replace(microsecond=0)
    return (base + timedelta(seconds=seconds)).replace(microsecond=0).isoformat()


def _row_to_item(row: tuple[Any, ...]) -> QueueItem:
    return QueueItem(
        shortcode=row[0],
        url=row[1],
        source=row[2],
        status=row[3],
        enqueued_at=row[4],
        updated_at=row[5],
        note_path=row[6],
        skip_reason=row[7],
        error=row[8],
        attempts=int(row[9] or 0),
    )


_JOB_VIEW_COLUMNS = (
    "shortcode", "url", "source", "status", "enqueued_at", "updated_at", "note_path", "skip_reason", "error",
    "attempts", "max_attempts", "lease_owner", "lease_token", "lease_epoch", "lease_expires_at", "heartbeat_at",
    "next_attempt_at", "last_error_class", "seq",
)


def _seconds_between(start_iso: str | None, end_iso: str | None) -> int | None:
    if not start_iso or not end_iso:
        return None
    try:
        return int((datetime.fromisoformat(end_iso) - datetime.fromisoformat(start_iso)).total_seconds())
    except ValueError:
        return None


def _job_view(row: tuple[Any, ...], now_iso: str) -> dict[str, Any]:
    view = dict(zip(_JOB_VIEW_COLUMNS, row))
    token = view.pop("lease_token")
    view["lease_token_fp"] = lease_token_fingerprint(token)
    view["lease_epoch"] = int(view["lease_epoch"] or 0)
    live = view["status"] == "processing" and bool(view["lease_expires_at"]) and str(view["lease_expires_at"]) > now_iso
    view["lease_live"] = live
    view["lease_seconds_left"] = _seconds_between(now_iso, view["lease_expires_at"]) if view["status"] == "processing" else None
    view["heartbeat_age_seconds"] = _seconds_between(view["heartbeat_at"], now_iso) if view["status"] == "processing" else None
    view["retry_in_seconds"] = _seconds_between(now_iso, view["next_attempt_at"])
    return view


class SQLiteQueueStore:
    """Durable SQLite-backed queue store for one vault (WAL + leases + dead-letter + event history)."""

    def __init__(self, vault: Path | str):
        self.vault = Path(vault).expanduser()
        self.db_path = self.vault / QUEUE_DB_REL

    def exists(self) -> bool:
        return self.db_path.is_file()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        self._ensure_schema(conn)
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        if SCHEMA_VERSION not in applied:
            self._apply_v1(conn)
        if SCHEMA_VERSION_FENCING not in applied:
            self._apply_v2(conn, had_v1=SCHEMA_VERSION in applied)

    def backup_path(self, version: int) -> Path:
        return self.db_path.with_name(f"{self.db_path.name}.bak-v{version}")

    def _apply_v2(self, conn: sqlite3.Connection, *, had_v1: bool) -> None:
        """Additive migration: fencing token, heartbeat, retry scheduling. Backs up a v1 file first."""
        if had_v1:
            backup = self.backup_path(SCHEMA_VERSION)
            if not backup.exists():
                with closing(sqlite3.connect(backup)) as dst:
                    conn.backup(dst)
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            for name, ddl in _V2_COLUMNS:
                if name not in existing:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {ddl}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_next_attempt ON jobs(status, next_attempt_at)")
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION_FENCING, utcnow_iso()),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def schema_versions(self) -> list[int]:
        if not self.exists():
            return []
        with closing(self._connect()) as conn:
            return [int(r[0]) for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]

    def _apply_v1(self, conn: sqlite3.Connection) -> None:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS jobs ("
                "shortcode TEXT PRIMARY KEY, "
                "url TEXT NOT NULL, "
                "source TEXT NOT NULL, "
                "status TEXT NOT NULL, "
                "enqueued_at TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, "
                "note_path TEXT, "
                "skip_reason TEXT, "
                "error TEXT, "
                "attempts INTEGER NOT NULL DEFAULT 0, "
                "max_attempts INTEGER NOT NULL DEFAULT 5, "
                "lease_owner TEXT, "
                "lease_expires_at TEXT, "
                "seq INTEGER NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS job_events ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "shortcode TEXT NOT NULL, "
                "event_type TEXT NOT NULL, "
                "status TEXT NOT NULL, "
                "detail TEXT, "
                "created_at TEXT NOT NULL)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status_seq ON jobs(status, seq)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_job_events_shortcode ON job_events(shortcode, id)")
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, utcnow_iso()),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def _next_seq(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM jobs").fetchone()
        return int(row[0]) + 1 if row else 1

    def _record_event(
        self,
        conn: sqlite3.Connection,
        shortcode: str,
        event_type: str,
        status: str,
        detail: str | None = None,
        created_at: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO job_events (shortcode, event_type, status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
            (shortcode, event_type, status, detail, created_at or utcnow_iso()),
        )

    def migrate_from_jsonl(self, queue_path: Path) -> int:
        """Losslessly import legacy ``inbox/reels-queue.jsonl`` snapshots into SQLite."""
        if not queue_path.is_file():
            return 0
        items: dict[str, QueueItem] = {}
        with open(queue_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = QueueItem.model_validate_json(line)
                except ValueError:
                    continue
                prev = items.get(item.shortcode)
                if prev is not None:
                    item.enqueued_at = prev.enqueued_at
                items[item.shortcode] = item
        if not items:
            return 0

        migrated = 0
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                seq = self._next_seq(conn)
                for item in items.values():
                    exists = conn.execute("SELECT 1 FROM jobs WHERE shortcode = ?", (item.shortcode,)).fetchone()
                    if exists is not None:
                        continue
                    conn.execute(
                        "INSERT INTO jobs (shortcode, url, source, status, enqueued_at, updated_at, "
                        "note_path, skip_reason, error, attempts, max_attempts, lease_owner, lease_expires_at, seq) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)",
                        (
                            item.shortcode,
                            item.url,
                            item.source,
                            item.status,
                            item.enqueued_at,
                            item.updated_at,
                            item.note_path,
                            item.skip_reason,
                            item.error,
                            item.attempts,
                            DEFAULT_MAX_ATTEMPTS,
                            seq,
                        ),
                    )
                    self._record_event(conn, item.shortcode, "migrated", item.status, "imported from reels-queue.jsonl")
                    seq += 1
                    migrated += 1
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return migrated

    def upsert_job(
        self,
        item: QueueItem,
        *,
        event_type: str = "enqueued",
        detail: str | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> QueueItem:
        """Insert or update a job atomically and append an audit event."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT enqueued_at, seq, max_attempts FROM jobs WHERE shortcode = ?",
                    (item.shortcode,),
                ).fetchone()
                if existing is not None:
                    enqueued_at = str(existing[0])
                    seq = int(existing[1])
                    eff_max = int(existing[2])
                else:
                    enqueued_at = item.enqueued_at
                    seq = self._next_seq(conn)
                    eff_max = max_attempts

                stored = item.model_copy(update={"enqueued_at": enqueued_at})
                conn.execute(
                    "INSERT INTO jobs (shortcode, url, source, status, enqueued_at, updated_at, "
                    "note_path, skip_reason, error, attempts, max_attempts, lease_owner, lease_expires_at, seq) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?) "
                    "ON CONFLICT(shortcode) DO UPDATE SET url=excluded.url, source=excluded.source, "
                    "status=excluded.status, updated_at=excluded.updated_at, note_path=excluded.note_path, "
                    "skip_reason=excluded.skip_reason, error=excluded.error, attempts=excluded.attempts, "
                    "lease_owner=NULL, lease_expires_at=NULL, lease_token=NULL, heartbeat_at=NULL, "
                    "next_attempt_at=NULL",
                    (
                        stored.shortcode,
                        stored.url,
                        stored.source,
                        stored.status,
                        stored.enqueued_at,
                        stored.updated_at,
                        stored.note_path,
                        stored.skip_reason,
                        stored.error,
                        stored.attempts,
                        eff_max,
                        seq,
                    ),
                )
                self._record_event(conn, stored.shortcode, event_type, stored.status, detail)
                conn.execute("COMMIT")
                return stored
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def update_status(
        self,
        shortcode: str,
        status: QueueStatus,
        *,
        note_path: str | None = None,
        skip_reason: str | None = None,
        error: str | None = None,
        count_attempt: bool = False,
        dead_letter_on_exhaustion: bool = False,
        worker_id: str | None = None,
        lease_ttl_seconds: int | None = None,
        lease_token: str | None = None,
        error_class: Literal["retryable", "permanent"] | None = None,
    ) -> QueueItem:
        """Atomically transition job status with optional lease and dead-letter enforcement.

        With ``lease_token`` the write is fenced: it only applies while the job is ``processing`` under
        that token, otherwise :class:`LeaseLost` is raised and nothing changes. A ``failed`` transition
        with ``error_class="retryable"`` is rescheduled as ``pending`` with a jittered ``next_attempt_at``
        until ``max_attempts`` is reached, then dead-lettered.
        """
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT shortcode, url, source, status, enqueued_at, updated_at, "
                    "note_path, skip_reason, error, attempts, max_attempts, lease_token FROM jobs WHERE shortcode = ?",
                    (shortcode,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"Unknown shortcode: {shortcode}")
                if lease_token is not None and (row[3] != "processing" or row[11] != lease_token):
                    raise LeaseLost(f"{shortcode}: lease token no longer owns the job (status={row[3]})")
                current = _row_to_item(row[:10])
                max_attempts = int(row[10] or DEFAULT_MAX_ATTEMPTS)
                new_attempts = current.attempts + (1 if count_attempt else 0)
                new_status: QueueStatus = status
                event_type = "status_change"
                next_attempt_at: str | None = None
                if status == "failed" and error_class == "retryable":
                    if new_attempts >= max_attempts:
                        new_status = "dead_letter"
                        event_type = "dead_letter"
                    else:
                        new_status = "pending"
                        event_type = "retry_scheduled"
                        next_attempt_at = _future_iso(retry_delay_seconds(new_attempts))
                elif status == "failed" and dead_letter_on_exhaustion and new_attempts >= max_attempts:
                    new_status = "dead_letter"
                    event_type = "dead_letter"

                now_iso = utcnow_iso()
                lease_owner = worker_id if (new_status == "processing" and lease_ttl_seconds is not None) else None
                lease_exp = (
                    _future_iso(lease_ttl_seconds, now_iso)
                    if (new_status == "processing" and lease_ttl_seconds is not None)
                    else None
                )
                trimmed_error = (error or None) and error[:500]
                eff_note_path = note_path if note_path is not None else current.note_path

                conn.execute(
                    "UPDATE jobs SET status=?, updated_at=?, note_path=?, skip_reason=?, error=?, "
                    "attempts=?, lease_owner=?, lease_expires_at=?, lease_token=NULL, heartbeat_at=NULL, "
                    "next_attempt_at=?, last_error_class=? WHERE shortcode=?",
                    (
                        new_status,
                        now_iso,
                        eff_note_path,
                        skip_reason,
                        trimmed_error,
                        new_attempts,
                        lease_owner,
                        lease_exp,
                        next_attempt_at,
                        error_class,
                        shortcode,
                    ),
                )
                detail = trimmed_error or skip_reason
                if next_attempt_at:
                    detail = f"{detail or ''} (retry at {next_attempt_at})".strip()
                self._record_event(conn, shortcode, event_type, new_status, detail, now_iso)
                conn.execute("COMMIT")
                return current.model_copy(
                    update={
                        "status": new_status,
                        "updated_at": now_iso,
                        "note_path": eff_note_path,
                        "skip_reason": skip_reason,
                        "error": trimmed_error,
                        "attempts": new_attempts,
                    }
                )
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def claim(
        self,
        shortcode: str,
        worker_id: str,
        *,
        ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
        count_attempt: bool = True,
        now_iso: str | None = None,
    ) -> str | None:
        """Claim a job for processing and return a fresh fencing token, or ``None`` if another live lease holds it.

        Any status can be claimed (``reprocess`` claims ``processed`` jobs too) unless the job is
        ``processing`` under an unexpired token. A claim always issues a new token, so every write made
        under an older token is refused from then on.
        """
        now = now_iso or utcnow_iso()
        expires = _future_iso(ttl_seconds, now)
        token = secrets.token_hex(16)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT status, lease_token, lease_expires_at FROM jobs WHERE shortcode = ?",
                    (shortcode,),
                ).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    raise KeyError(f"Unknown shortcode: {shortcode}")
                cur_status, cur_token, cur_exp = row
                if cur_status == "processing" and cur_token and cur_exp and str(cur_exp) > now:
                    conn.execute("ROLLBACK")
                    return None
                conn.execute(
                    "UPDATE jobs SET status='processing', updated_at=?, attempts=attempts+?, lease_owner=?, "
                    "lease_token=?, lease_epoch=lease_epoch+1, lease_expires_at=?, heartbeat_at=?, "
                    "next_attempt_at=NULL WHERE shortcode=?",
                    (now, 1 if count_attempt else 0, worker_id, token, expires, now, shortcode),
                )
                detail = f"worker={worker_id}" + (" (took over expired lease)" if cur_status == "processing" else "")
                self._record_event(conn, shortcode, "claimed", "processing", detail, now)
                conn.execute("COMMIT")
                return token
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def heartbeat(
        self,
        shortcode: str,
        lease_token: str,
        *,
        ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
        now_iso: str | None = None,
    ) -> bool:
        """Extend a lease. Returns ``False`` when the token no longer owns the job (the lease is lost)."""
        now = now_iso or utcnow_iso()
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE jobs SET lease_expires_at=?, heartbeat_at=? "
                "WHERE shortcode=? AND lease_token=? AND status='processing'",
                (_future_iso(ttl_seconds, now), now, shortcode, lease_token),
            )
            return cur.rowcount == 1

    def lease_token(self, shortcode: str) -> str | None:
        if not self.exists():
            return None
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT lease_token FROM jobs WHERE shortcode = ?", (shortcode,)).fetchone()
        return str(row[0]) if row and row[0] else None

    def acquire_lease(
        self,
        shortcode: str,
        worker_id: str,
        *,
        ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
        now_iso: str | None = None,
    ) -> bool:
        """Atomically claim a job with a time-bounded worker lease. Returns False if already leased."""
        now = now_iso or utcnow_iso()
        expires = _future_iso(ttl_seconds, now)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT status, lease_owner, lease_expires_at, attempts FROM jobs WHERE shortcode = ?",
                    (shortcode,),
                ).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    return False
                cur_status, cur_owner, cur_exp, attempts = row
                if cur_status == "processing" and cur_exp and str(cur_exp) > now and cur_owner != worker_id:
                    conn.execute("ROLLBACK")
                    return False
                if cur_status not in ("pending", "failed", "processing"):
                    conn.execute("ROLLBACK")
                    return False
                conn.execute(
                    "UPDATE jobs SET status='processing', updated_at=?, attempts=?, lease_owner=?, lease_expires_at=? "
                    "WHERE shortcode=?",
                    (now, int(attempts or 0) + 1, worker_id, expires, shortcode),
                )
                self._record_event(conn, shortcode, "leased", "processing", f"worker={worker_id}", now)
                conn.execute("COMMIT")
                return True
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def reclaim_expired_leases(
        self,
        now_iso: str | None = None,
        *,
        dead_letter_exhausted: bool = True,
    ) -> dict[str, Any]:
        """Reset stale/expired ``processing`` jobs to ``pending`` or ``dead_letter``."""
        if not self.exists():
            return {"requeued": 0, "dead_lettered": 0, "items": []}
        now = now_iso or utcnow_iso()
        requeued = 0
        dead_lettered = 0
        recovered: list[QueueItem] = []
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT shortcode, url, source, status, enqueued_at, updated_at, "
                    "note_path, skip_reason, error, attempts, max_attempts FROM jobs "
                    "WHERE status = 'processing' AND (lease_expires_at IS NULL OR lease_expires_at <= ?) "
                    "ORDER BY seq ASC",
                    (now,),
                ).fetchall()
                for row in rows:
                    item = _row_to_item(row[:10])
                    max_attempts = int(row[10] or DEFAULT_MAX_ATTEMPTS)
                    if dead_letter_exhausted and item.attempts >= max_attempts:
                        new_status: QueueStatus = "dead_letter"
                        event_type = "dead_letter"
                        detail = f"exhausted {item.attempts}/{max_attempts} attempts"
                        dead_lettered += 1
                    else:
                        new_status = "pending"
                        event_type = "lease_expired"
                        detail = "reclaimed stale processing lease"
                        requeued += 1
                    conn.execute(
                        "UPDATE jobs SET status=?, updated_at=?, lease_owner=NULL, lease_expires_at=NULL, "
                        "lease_token=NULL, heartbeat_at=NULL WHERE shortcode=?",
                        (new_status, now, item.shortcode),
                    )
                    self._record_event(conn, item.shortcode, event_type, new_status, detail, now)
                    recovered.append(item.model_copy(update={"status": new_status, "updated_at": now}))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return {"requeued": requeued, "dead_lettered": dead_lettered, "items": recovered}

    def requeue(
        self,
        shortcode: str,
        *,
        expected_epoch: int,
        reset_attempts: bool = False,
        now_iso: str | None = None,
    ) -> QueueItem:
        """Move a ``failed`` or ``dead_letter`` job back to ``pending`` (Studio S4).

        One ``BEGIN IMMEDIATE`` transaction: refused while any live lease holds the job, and refused unless
        ``expected_epoch`` equals the job's ``lease_epoch``, so a requeue based on a stale view never races
        a worker that claimed the job in between. Attempts are kept (the history stays visible) unless
        ``reset_attempts`` is set. The lease epoch is never decreased. Writes a ``requeued`` event.
        """
        now = now_iso or utcnow_iso()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT shortcode, url, source, status, enqueued_at, updated_at, note_path, skip_reason, error, "
                    "attempts, lease_token, lease_expires_at, lease_epoch FROM jobs WHERE shortcode = ?",
                    (shortcode,),
                ).fetchone()
                if row is None:
                    raise RequeueRefused("not_found", f"Unknown shortcode: {shortcode}")
                status, token, expires, epoch = str(row[3]), row[10], row[11], int(row[12] or 0)
                if token and expires and str(expires) > now:
                    raise RequeueRefused("lease_live", "a worker holds a live lease on this job",
                                         status=status, lease_epoch=epoch)
                if status not in REQUEUEABLE_STATUSES:
                    raise RequeueRefused("not_requeueable", f"only failed or dead_letter jobs can be requeued (status={status})",
                                         status=status, lease_epoch=epoch)
                if int(expected_epoch) != epoch:
                    raise RequeueRefused("stale_epoch", f"lease epoch is {epoch}, expected {expected_epoch}",
                                         status=status, lease_epoch=epoch)
                current = _row_to_item(row[:10])
                attempts = 0 if reset_attempts else current.attempts
                conn.execute(
                    "UPDATE jobs SET status='pending', updated_at=?, attempts=?, lease_owner=NULL, lease_token=NULL, "
                    "lease_expires_at=NULL, heartbeat_at=NULL, next_attempt_at=NULL WHERE shortcode=?",
                    (now, attempts, shortcode),
                )
                kept = f"reset from {current.attempts}" if reset_attempts else f"kept at {attempts}"
                detail = f"from {status} at epoch {epoch}; attempts {kept}"
                self._record_event(conn, shortcode, "requeued", "pending", detail, now)
                conn.execute("COMMIT")
                return current.model_copy(update={"status": "pending", "updated_at": now, "attempts": attempts})
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def make_retry_due(self, shortcode: str, *, now_iso: str | None = None) -> bool:
        """Sandbox helper (Studio S7): a ``pending`` job waiting for its retry time becomes due now.

        Only ``next_attempt_at`` moves; attempts, epoch and history stay. Returns ``False`` when the job is not
        waiting for a retry. Writes a ``retry_due`` event.
        """
        now = now_iso or utcnow_iso()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE jobs SET next_attempt_at=? WHERE shortcode=? AND status='pending' AND next_attempt_at > ?",
                    (now, shortcode, now),
                )
                if cur.rowcount != 1:
                    conn.execute("ROLLBACK")
                    return False
                self._record_event(conn, shortcode, "retry_due", "pending", "sandbox: retry made due now", now)
                conn.execute("COMMIT")
                return True
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_item(self, shortcode: str) -> QueueItem | None:
        if not self.exists():
            return None
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT shortcode, url, source, status, enqueued_at, updated_at, "
                "note_path, skip_reason, error, attempts FROM jobs WHERE shortcode = ?",
                (shortcode,),
            ).fetchone()
        return _row_to_item(row) if row is not None else None

    def read_all(self) -> dict[str, QueueItem]:
        if not self.exists():
            return {}
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT shortcode, url, source, status, enqueued_at, updated_at, "
                "note_path, skip_reason, error, attempts FROM jobs ORDER BY seq ASC"
            ).fetchall()
        return {row[0]: _row_to_item(row) for row in rows}

    def pending(self, *, retry_failed: bool = False, now_iso: str | None = None) -> list[QueueItem]:
        """Jobs ready to run, in enqueue order. Jobs scheduled for a later retry are left out until due."""
        if not self.exists():
            return []
        statuses = ("pending", "failed") if retry_failed else ("pending",)
        placeholders = ",".join("?" for _ in statuses)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT shortcode, url, source, status, enqueued_at, updated_at, "
                f"note_path, skip_reason, error, attempts FROM jobs "
                f"WHERE status IN ({placeholders}) AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                f"ORDER BY seq ASC",
                (*statuses, now_iso or utcnow_iso()),
            ).fetchall()
        return [_row_to_item(row) for row in rows]

    def dead_letter_items(self) -> list[QueueItem]:
        if not self.exists():
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT shortcode, url, source, status, enqueued_at, updated_at, "
                "note_path, skip_reason, error, attempts FROM jobs "
                "WHERE status = 'dead_letter' ORDER BY seq ASC"
            ).fetchall()
        return [_row_to_item(row) for row in rows]

    def list_jobs(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Read-only job views with lease state, newest change first (Studio S1).

        The fencing token itself is never returned: a view carries ``lease_token_fp``, the first 8 hex
        characters of its SHA-256, which is enough to tell two leases apart and useless for writing.
        """
        if not self.exists():
            return {"total": 0, "counts": {}, "jobs": []}
        where, args = ("WHERE status = ?", [status]) if status else ("", [])
        with closing(self._connect()) as conn:
            counts = dict(conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
            total = int(conn.execute(f"SELECT COUNT(*) FROM jobs {where}", args).fetchone()[0])
            rows = conn.execute(
                f"SELECT {', '.join(_JOB_VIEW_COLUMNS)} FROM jobs {where} ORDER BY updated_at DESC, seq DESC LIMIT ? OFFSET ?",
                (*args, max(limit, 0), max(offset, 0)),
            ).fetchall()
        now = now_iso or utcnow_iso()
        return {"total": total, "counts": counts, "jobs": [_job_view(r, now) for r in rows]}

    def get_job_view(self, shortcode: str, *, now_iso: str | None = None) -> dict[str, Any] | None:
        if not self.exists():
            return None
        with closing(self._connect()) as conn:
            row = conn.execute(f"SELECT {', '.join(_JOB_VIEW_COLUMNS)} FROM jobs WHERE shortcode = ?", (shortcode,)).fetchone()
        return _job_view(row, now_iso or utcnow_iso()) if row else None

    def recent_events(self, shortcode: str, limit: int = 200) -> list[dict[str, Any]]:
        """The newest ``limit`` events of one job, oldest first."""
        if not self.exists():
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, shortcode, event_type, status, detail, created_at FROM job_events "
                "WHERE shortcode = ? ORDER BY id DESC LIMIT ?",
                (shortcode, max(limit, 1)),
            ).fetchall()
        keys = ("id", "shortcode", "event_type", "status", "detail", "created_at")
        return [dict(zip(keys, r)) for r in reversed(rows)]

    def list_events(self, shortcode: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if not self.exists():
            return []
        with closing(self._connect()) as conn:
            if shortcode:
                rows = conn.execute(
                    "SELECT id, shortcode, event_type, status, detail, created_at FROM job_events "
                    "WHERE shortcode = ? ORDER BY id ASC LIMIT ?",
                    (shortcode, max(limit, 1)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, shortcode, event_type, status, detail, created_at FROM job_events "
                    "ORDER BY id ASC LIMIT ?",
                    (max(limit, 1),),
                ).fetchall()
        return [
            {
                "id": r[0],
                "shortcode": r[1],
                "event_type": r[2],
                "status": r[3],
                "detail": r[4],
                "created_at": r[5],
            }
            for r in rows
        ]

    def export_jsonl(self, target_path: Path) -> int:
        """Export current SQLite jobs to portable JSONL format atomically."""
        items = list(self.read_all().values())
        payload = "".join(item.model_dump_json() + "\n" for item in items)
        atomic_write_text(target_path, payload)
        return len(items)
