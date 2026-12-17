"""Local knowledge library: ``<library_root>/sources/library.sqlite`` (AR-5, LB-1).

The library is derived data. It can be deleted and rebuilt from the stored artifacts and the queue
(``reels-sync library import``), so every write here is idempotent and keyed by deterministic ids.
It lives in its own file, separate from the queue (decision D1); the two are linked by ``job_shortcode``
and the lease token, and ``reels-sync library doctor`` reconciles them.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Any, Iterator

from ..core.artifact_v3 import upgrade_artifact_v3
from ..core.models import ARTIFACT_SCHEMA_V3, RawReelArtifact
from ..core.text import SEARCH_NORMALIZATION_VERSION, normalize_for_id, normalize_search

LIBRARY_DB_REL = "sources/library.sqlite"
_PLATFORMS = {"ig": "instagram", "yt": "youtube", "tt": "tiktok", "file": "local"}
_CLIENTS = {"extension", "telegram", "ig_export", "cli", "mcp", "http", "obsidian", "import"}


class LibraryError(RuntimeError):
    """The library file is unusable (for example a migration checksum does not match)."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _migrations() -> list[tuple[int, str, str]]:
    """``(version, name, sql)`` for every bundled migration, in order."""
    out = []
    for entry in resources.files("reels_wiki.library").joinpath("migrations").iterdir():
        name = entry.name
        if name.endswith(".sql") and name[:4].isdigit():
            out.append((int(name[:4]), name, entry.read_text(encoding="utf-8")))
    return sorted(out)


def canonical_json_sha256(artifact: RawReelArtifact) -> str:
    data = artifact.model_dump(mode="json", exclude={"synthesis_metrics", "warnings"})
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()



_EXTRACT_STAGES = ("fixture", "metadata", "subtitles", "whisper", "vision")


def _timed_stages(steps: list[str], stage_ms: dict[str, int]) -> tuple[list[dict[str, Any]], int | None]:
    """Studio S8: each step as ``{"stage", "ms"}`` with the stage's wall time. A stage that ran but added nothing
    (no subtitles found, a failed whisper or vision call) is listed with ``"used": false`` so its time still shows.
    Artifacts imported without timings (backfill, reprocess of a stored artifact) get names only and no duration."""
    out: list[dict[str, Any]] = []
    seen = set()
    for step in steps:
        key = step.split(":", 1)[0]
        seen.add(key)
        out.append({"stage": step, "ms": stage_ms[key]} if key in stage_ms else {"stage": step})
    out += [{"stage": k, "ms": stage_ms[k], "used": False} for k in _EXTRACT_STAGES if k in stage_ms and k not in seen]
    timed = [stage_ms[k] for k in _EXTRACT_STAGES if k in stage_ms]
    return out, (sum(timed) if timed else None)

class LibraryStore:
    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser()
        self.db_path = self.root / LIBRARY_DB_REL
        self._migrated = False

    def exists(self) -> bool:
        return self.db_path.is_file()

    # ------------------------------------------------------------------ connection and migrations
    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        if not self._migrated:
            self._migrate(conn)
            self._ensure_search_index(conn)
            self._migrated = True
        return conn

    def backup_path(self, version: int) -> Path:
        return self.db_path.with_name(f"{self.db_path.name}.bak-v{version}")

    def _migrate(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, "
            "checksum TEXT NOT NULL)"
        )
        applied = {int(v): c for v, c in conn.execute("SELECT version, checksum FROM schema_migrations")}
        bundled = _migrations()
        for version, name, sql in bundled:
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            if version in applied:
                if applied[version] != checksum:
                    raise LibraryError(f"library migration {name} was changed after it was applied")
                continue
            current = max(applied, default=0)
            if current:
                backup = self.backup_path(current)
                if not backup.exists():
                    with closing(sqlite3.connect(backup)) as dst:
                        conn.backup(dst)
            # executescript commits first; the migration itself runs in one explicit transaction
            conn.executescript(
                f"BEGIN IMMEDIATE;\n{sql}\n"
                f"INSERT INTO schema_migrations (version, applied_at, checksum) VALUES ({version}, '{_now()}', '{checksum}');\n"
                f"INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', '{version}');\n"
                "COMMIT;"
            )
            applied[version] = checksum
        newest = max((v for v, _n, _s in bundled), default=0)
        if applied and max(applied) > newest:
            raise LibraryError(f"library schema {max(applied)} is newer than this reels-wiki ({newest}); upgrade reels-wiki")

    def _ensure_search_index(self, conn: sqlite3.Connection) -> None:
        row = conn.execute("SELECT value FROM meta WHERE key='normalization_version'").fetchone()
        if row is not None and row[0] == str(SEARCH_NORMALIZATION_VERSION):
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            rebuild_search_index(conn)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('normalization_version', ?)", (str(SEARCH_NORMALIZATION_VERSION),)
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def schema_version(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0] or 0)

    # ------------------------------------------------------------------ writes
    def upsert_source(self, conn: sqlite3.Connection, artifact: RawReelArtifact, now: str) -> str:
        sid = artifact.source_id or ""
        prefix, _, native = sid.partition(":")
        platform = _PLATFORMS.get(prefix, "other")
        conn.execute(
            "INSERT INTO sources (source_id, platform, native_id, canonical_url, legacy_shortcode, creator, title, "
            "published_at, duration_ms, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source_id) DO UPDATE SET canonical_url=excluded.canonical_url, creator=excluded.creator, "
            "title=excluded.title, published_at=excluded.published_at, duration_ms=excluded.duration_ms, "
            "updated_at=excluded.updated_at",
            (
                sid, platform, native, artifact.url, artifact.shortcode, artifact.creator, artifact.title,
                artifact.upload_date, int(artifact.duration * 1000) if artifact.duration else None, now, now,
            ),
        )
        index_source_title(conn, sid, artifact.title)
        return sid

    def record_capture(
        self, source_id: str, *, client: str, captured_at: str, raw_url: str, job_shortcode: str | None = None
    ) -> str:
        """Idempotent: the same source, client and time is one capture."""
        client = client if client in _CLIENTS else "import"
        capture_id = "cap_" + hashlib.sha256(f"{source_id}\x1f{client}\x1f{captured_at}".encode()).hexdigest()[:26]
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO captures (capture_id, source_id, client, captured_at, raw_url, job_shortcode) "
                "VALUES (?,?,?,?,?,?)",
                (capture_id, source_id, client, captured_at, raw_url, job_shortcode),
            )
        return capture_id

    def import_artifact(
        self,
        artifact: RawReelArtifact,
        *,
        storage_path: str,
        job_shortcode: str | None = None,
        lease_token: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """Record an artifact, its run and its evidence in one transaction. Re-importing changes nothing.

        The artifact becomes the source's current artifact. Evidence rows are shared across artifact
        versions (content-addressed ids), linked through ``artifact_evidence``. With ``conn`` (an open
        ``transaction()``), the import runs in a savepoint of that transaction, so a batch commits once;
        foreign keys are enforced by SQLite when the outer transaction commits.
        """
        if conn is not None:
            conn.execute("SAVEPOINT import_artifact")
            try:
                result = self._import(conn, artifact, storage_path, job_shortcode, lease_token)
            except BaseException:
                conn.execute("ROLLBACK TO import_artifact")
                conn.execute("RELEASE import_artifact")
                raise
            conn.execute("RELEASE import_artifact")
            return result
        with self.transaction() as own:
            return self._import(own, artifact, storage_path, job_shortcode, lease_token)

    def _import(
        self,
        conn: sqlite3.Connection,
        artifact: RawReelArtifact,
        storage_path: str,
        job_shortcode: str | None,
        lease_token: str | None,
    ) -> dict[str, Any]:
        v3 = upgrade_artifact_v3(artifact)
        assert v3.source_id and v3.run
        now = _now()
        json_sha = canonical_json_sha256(v3)
        artifact_id = "art_" + hashlib.sha256(f"{v3.source_id}\x1f{ARTIFACT_SCHEMA_V3}\x1f{json_sha}".encode()).hexdigest()[:32]
        changes = {"artifact_created": False, "evidence_created": 0}
        sid = self.upsert_source(conn, v3, now)
        stages, duration_ms = _timed_stages(v3.run.stages, artifact.stage_ms)
        conn.execute(
            "INSERT OR IGNORE INTO processing_runs (run_id, source_id, kind, status, pipeline_version, extraction_mode, "
            "config_sha256, job_shortcode, lease_token, stages_json, duration_ms, started_at, finished_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                v3.run.run_id, sid, v3.run.kind, "committed", v3.run.pipeline_version, v3.run.extraction_mode,
                v3.run.config_sha256, job_shortcode, lease_token, json.dumps(stages), duration_ms, v3.extracted_at, now,
            ),
        )
        cur = conn.execute(
            "INSERT OR IGNORE INTO artifacts (artifact_id, source_id, run_id, schema_version, storage_path, json_sha256, "
            "is_current, created_at) VALUES (?,?,?,?,?,?,0,?)",
            (artifact_id, sid, v3.run.run_id, artifact.schema_version, storage_path, json_sha, now),
        )
        changes["artifact_created"] = cur.rowcount == 1
        current = conn.execute("SELECT artifact_id FROM artifacts WHERE source_id=? AND is_current=1", (sid,)).fetchone()
        if not current or current[0] != artifact_id:
            conn.execute("UPDATE artifacts SET is_current=0 WHERE source_id=? AND is_current=1", (sid,))
            conn.execute("UPDATE artifacts SET is_current=1 WHERE artifact_id=?", (artifact_id,))
        for order, seg in enumerate(v3.evidence):
            cur = conn.execute(
                "INSERT OR IGNORE INTO evidence (evidence_id, source_id, first_artifact_id, run_id, modality, start_ms, "
                "end_ms, timing_source, frame_pts_ms, text, search_text, language, confidence, speaker, producer, model, "
                "model_revision, parent_ids, legacy_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    seg.id, sid, artifact_id, v3.run.run_id, seg.modality, seg.start_ms if seg.timing_source != "none" else None,
                    seg.end_ms if seg.timing_source != "none" else None, seg.timing_source, seg.frame_pts_ms, seg.text,
                    normalize_for_id(seg.text), seg.language, seg.confidence, seg.speaker,
                    seg.producer or _default_producer(seg.modality), seg.model, seg.model_revision,
                    json.dumps(seg.parent_ids), seg.legacy_id,
                ),
            )
            changes["evidence_created"] += cur.rowcount
            if cur.rowcount:
                index_evidence(conn, seg.id, sid, seg.text)
            conn.execute(
                "INSERT OR IGNORE INTO artifact_evidence (artifact_id, evidence_id, segment_order) VALUES (?,?,?)",
                (artifact_id, seg.id, order),
            )
        return {"source_id": v3.source_id, "artifact_id": artifact_id, **changes}

    def delete_source(self, source_id: str) -> dict[str, int]:
        """Hard delete (decision D9): the source and everything derived from it, reviews included."""
        with self.transaction() as conn:
            counts = {
                table: int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE source_id=?", (source_id,)).fetchone()[0])
                for table in ("captures", "processing_runs", "artifacts", "evidence", "knowledge_items", "reviews")
            }
            conn.execute(
                "DELETE FROM items_fts WHERE item_id IN (SELECT item_id FROM knowledge_items WHERE source_id=?)", (source_id,)
            )
            conn.execute("DELETE FROM evidence_fts WHERE source_id=?", (source_id,))
            conn.execute("DELETE FROM sources WHERE source_id=?", (source_id,))
        return counts

    # ------------------------------------------------------------------ reads
    def counts(self) -> dict[str, int]:
        tables = ("sources", "captures", "processing_runs", "artifacts", "evidence", "artifact_evidence", "knowledge_items")
        with closing(self._connect()) as conn:
            return {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables}

    def current_artifact(self, source_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT artifact_id, run_id, schema_version, storage_path, json_sha256 FROM artifacts "
                "WHERE source_id=? AND is_current=1",
                (source_id,),
            ).fetchone()
        if row is None:
            return None
        return dict(zip(("artifact_id", "run_id", "schema_version", "storage_path", "json_sha256"), row))

    def evidence_for(self, source_id: str) -> list[dict[str, Any]]:
        """Evidence of the source's current artifact, in artifact order, with full provenance."""
        cols = ("evidence_id", "modality", "start_ms", "end_ms", "timing_source", "text", "run_id", "first_artifact_id", "artifact_id",
                "frame_pts_ms", "producer", "model", "language", "confidence")
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT e.evidence_id, e.modality, e.start_ms, e.end_ms, e.timing_source, e.text, e.run_id, "
                "e.first_artifact_id, a.artifact_id, e.frame_pts_ms, e.producer, e.model, e.language, e.confidence "
                "FROM artifacts a JOIN artifact_evidence ae ON ae.artifact_id=a.artifact_id "
                "JOIN evidence e ON e.evidence_id=ae.evidence_id WHERE a.source_id=? AND a.is_current=1 ORDER BY ae.segment_order",
                (source_id,),
            ).fetchall()
        return [dict(zip(cols, r)) for r in rows]

    def legacy_shortcodes(self) -> set[str]:
        if not self.exists():
            return set()
        with closing(self._connect()) as conn:
            return {r[0] for r in conn.execute("SELECT legacy_shortcode FROM sources WHERE legacy_shortcode IS NOT NULL")}

    def foreign_key_problems(self) -> list[tuple[Any, ...]]:
        with closing(self._connect()) as conn:
            return [tuple(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]


def index_evidence(conn: sqlite3.Connection, evidence_id: str, source_id: str, text: str) -> None:
    conn.execute("DELETE FROM evidence_fts WHERE evidence_id=?", (evidence_id,))
    conn.execute("INSERT INTO evidence_fts (evidence_id, source_id, body) VALUES (?,?,?)", (evidence_id, source_id, normalize_search(text)))


TITLE_ROW = "title"  # evidence_fts rows with this evidence_id hold a source's title, not stored evidence


def index_source_title(conn: sqlite3.Connection, source_id: str, title: str | None) -> None:
    """Titles are metadata, not evidence; they are searchable so a title-only match still finds the source."""
    conn.execute("DELETE FROM evidence_fts WHERE source_id=? AND evidence_id=?", (source_id, TITLE_ROW))
    if title and title.strip():
        conn.execute(
            "INSERT INTO evidence_fts (evidence_id, source_id, body) VALUES (?,?,?)", (TITLE_ROW, source_id, normalize_search(title))
        )


def index_item(conn: sqlite3.Connection, item_id: str) -> None:
    """(Re)index one item with user overrides applied, so edited text is what search finds."""
    conn.execute("DELETE FROM items_fts WHERE item_id=?", (item_id,))
    row = conn.execute("SELECT title, statement, details FROM knowledge_items WHERE item_id=?", (item_id,)).fetchone()
    if row is None:
        return
    title, statement, details = row
    tags = [r[0] for r in conn.execute("SELECT tag FROM item_tags WHERE item_id=?", (item_id,))]
    ov = conn.execute("SELECT title, statement, details, tags_json FROM item_overrides WHERE item_id=?", (item_id,)).fetchone()
    if ov is not None:
        title, statement, details = ov[0] or title, ov[1] or statement, ov[2] if ov[2] is not None else details
        tags = json.loads(ov[3]) if ov[3] is not None else tags
    entities = [
        r[0] for r in conn.execute(
            "SELECT e.canonical_name FROM item_entities ie JOIN entities e ON e.entity_id=ie.entity_id WHERE ie.item_id=?", (item_id,)
        )
    ]
    conn.execute(
        "INSERT INTO items_fts (item_id, title, statement, entities, tags, details) VALUES (?,?,?,?,?,?)",
        (item_id, normalize_search(title), normalize_search(statement), normalize_search(" ".join(entities)),
         normalize_search(" ".join(tags)), normalize_search(details or "")),
    )


def rebuild_search_index(conn: sqlite3.Connection) -> dict[str, int]:
    conn.execute("DELETE FROM evidence_fts")
    conn.execute("DELETE FROM items_fts")
    ev = conn.execute("SELECT evidence_id, source_id, text FROM evidence").fetchall()
    for eid, sid, text in ev:
        index_evidence(conn, eid, sid, text)
    for sid, title in conn.execute("SELECT source_id, title FROM sources").fetchall():
        index_source_title(conn, sid, title)
    items = [r[0] for r in conn.execute("SELECT item_id FROM knowledge_items")]
    for iid in items:
        index_item(conn, iid)
    return {"evidence": len(ev), "items": len(items)}


def _default_producer(modality: str | None) -> str:
    return {"caption": "metadata", "metadata": "metadata", "subtitle": "subtitles", "visual": "vision"}.get(modality or "", "legacy")


__all__ = [
    "LIBRARY_DB_REL", "LibraryError", "LibraryStore", "canonical_json_sha256", "index_evidence", "index_item", "rebuild_search_index",
]
