"""Versioned read API over the library (AR-7), shared by the HTTP ``/v1`` routes and the MCP read tools.

Every response carries ``api_version``. Version 1 is additive-only: fields may be added, never renamed or
removed; a breaking change means version 2 next to it. Nothing here writes.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Any

from ..core.utils import lease_token_fingerprint, redact_secrets
from .items import _deep_link, items_for, rejections_for_run, reviews_for
from .search import explain, search
from .store import LibraryStore

API_VERSION = 1
MAX_LIMIT = 100


def _clamp(limit: int | None, default: int) -> int:
    return max(1, min(int(limit if limit is not None else default), MAX_LIMIT))


def _wrap(**payload: Any) -> dict[str, Any]:
    return {"api_version": API_VERSION, **payload}


def search_library(store: LibraryStore, query: str, *, limit: int | None = 10, include_rejected: bool = False) -> dict[str, Any]:
    found = search(store, query, limit=_clamp(limit, 10), include_rejected=include_rejected)
    return _wrap(**found.to_dict(), count=len(found.hits))


def explain_search(store: LibraryStore, query: str) -> dict[str, Any]:
    return _wrap(**explain(store, query))


def list_sources(store: LibraryStore, *, limit: int | None = 20, offset: int = 0) -> dict[str, Any]:
    if not store.exists():
        return _wrap(count=0, total=0, sources=[])
    lim, off = _clamp(limit, 20), max(0, int(offset))
    cols = ("source_id", "platform", "canonical_url", "creator", "title", "published_at", "duration_ms", "updated_at")
    with closing(store._connect()) as conn:
        total = int(conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0])
        rows = conn.execute(
            f"SELECT {', '.join(cols)}, (SELECT COUNT(*) FROM knowledge_items k WHERE k.source_id = s.source_id "
            "AND k.lifecycle != 'superseded') FROM sources s ORDER BY updated_at DESC, source_id LIMIT ? OFFSET ?",
            (lim, off),
        ).fetchall()
    sources = [{**dict(zip(cols, r[:-1])), "item_count": int(r[-1])} for r in rows]
    return _wrap(count=len(sources), total=total, offset=off, sources=sources)


def get_source(store: LibraryStore, source_id: str) -> dict[str, Any] | None:
    """The source, its current artifact, its evidence in order and its active items with citations."""
    if not store.exists():
        return None
    cols = ("source_id", "platform", "native_id", "canonical_url", "creator", "title", "published_at", "duration_ms",
            "created_at", "updated_at")
    with closing(store._connect()) as conn:
        row = conn.execute(f"SELECT {', '.join(cols)} FROM sources WHERE source_id = ?", (source_id,)).fetchone()
    if row is None:
        return None
    return _wrap(
        source=dict(zip(cols, row)),
        artifact=store.current_artifact(source_id),
        evidence=store.evidence_for(source_id),
        items=items_for(store, source_id),
    )


def get_item(store: LibraryStore, item_id: str) -> dict[str, Any] | None:
    if not store.exists():
        return None
    with closing(store._connect()) as conn:
        row = conn.execute("SELECT source_id FROM knowledge_items WHERE item_id = ?", (item_id,)).fetchone()
    if row is None:
        return None
    for item in items_for(store, row[0], include_inactive=True):
        if item["item_id"] == item_id:
            return _wrap(item=item)
    return None


# Knowledge Review (Studio S5).
REVIEW_STATUSES = ("unreviewed", "accepted", "edited", "rejected")
LIFECYCLES = ("active", "superseded", "needs_review")


def list_items(store: LibraryStore, *, review_status: str | None = None, lifecycle: str | None = None,
               source_id: str | None = None, limit: int | None = 50, offset: int = 0) -> dict[str, Any]:
    """Items for review with overrides applied, newest change first, plus counts per review status and lifecycle.

    Raises ``ValueError`` for an unknown filter value.
    """
    if review_status and review_status not in REVIEW_STATUSES:
        raise ValueError(f"unknown review_status {review_status!r}; expected one of {', '.join(REVIEW_STATUSES)}")
    if lifecycle and lifecycle not in LIFECYCLES:
        raise ValueError(f"unknown lifecycle {lifecycle!r}; expected one of {', '.join(LIFECYCLES)}")
    empty = {"by_review_status": dict.fromkeys(REVIEW_STATUSES, 0), "by_lifecycle": dict.fromkeys(LIFECYCLES, 0)}
    if not store.exists():
        return _wrap(count=0, total=0, offset=0, items=[], **empty)
    lim, off = _clamp(limit, 50), max(0, int(offset))
    where, args = [], []
    for col, val in (("k.review_status", review_status), ("k.lifecycle", lifecycle), ("k.source_id", source_id)):
        if val:
            where.append(f"{col} = ?")
            args.append(val)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with closing(store._connect()) as conn:
        total = int(conn.execute(f"SELECT COUNT(*) FROM knowledge_items k{clause}", args).fetchone()[0])
        by_status = {**empty["by_review_status"], **dict(conn.execute(
            "SELECT review_status, COUNT(*) FROM knowledge_items GROUP BY review_status").fetchall())}
        by_life = {**empty["by_lifecycle"], **dict(conn.execute(
            "SELECT lifecycle, COUNT(*) FROM knowledge_items GROUP BY lifecycle").fetchall())}
        rows = conn.execute(
            "SELECT k.item_id, k.source_id, k.kind, k.assertion, COALESCE(o.title, k.title), COALESCE(o.statement, k.statement), "
            "COALESCE(o.kind, k.kind), k.confidence, k.review_status, k.lifecycle, k.superseded_by, k.updated_at, "
            "s.title, s.platform, (o.item_id IS NOT NULL), "
            "(SELECT COUNT(*) FROM item_evidence ie WHERE ie.item_id = k.item_id) "
            f"FROM knowledge_items k JOIN sources s ON s.source_id = k.source_id LEFT JOIN item_overrides o ON o.item_id = k.item_id"
            f"{clause} ORDER BY k.updated_at DESC, k.item_id LIMIT ? OFFSET ?",
            (*args, lim, off),
        ).fetchall()
    items = [
        {"item_id": r[0], "source_id": r[1], "original_kind": r[2], "assertion": r[3], "title": r[4], "statement": r[5],
         "kind": r[6], "confidence": r[7], "review_status": r[8], "lifecycle": r[9], "superseded_by": r[10],
         "updated_at": r[11], "source_title": r[12], "platform": r[13], "edited": bool(r[14]), "citation_count": int(r[15])}
        for r in rows
    ]
    return _wrap(count=len(items), total=total, offset=off, items=items, by_review_status=by_status, by_lifecycle=by_life)


def item_reviews(store: LibraryStore, item_id: str, *, limit: int | None = 100) -> dict[str, Any] | None:
    if not store.exists():
        return None
    with closing(store._connect()) as conn:
        if conn.execute("SELECT 1 FROM knowledge_items WHERE item_id = ?", (item_id,)).fetchone() is None:
            return None
    reviews = reviews_for(store, item_id, limit=_clamp(limit, 100))
    return _wrap(item_id=item_id, count=len(reviews), reviews=reviews)


# Runs and evidence tracing (Studio S2). The run's lease token is a fencing secret: only its fingerprint is returned.
_RUN_COLS = ("run_id", "source_id", "capture_id", "parent_run_id", "kind", "status", "pipeline_version", "extraction_mode",
             "contract_version", "config_sha256", "job_shortcode", "lease_token", "stages_json", "tokens_in", "tokens_out",
             "cost_micros", "duration_ms", "error", "started_at", "finished_at")
_EVIDENCE_COLS = ("evidence_id", "source_id", "first_artifact_id", "run_id", "modality", "start_ms", "end_ms", "timing_source",
                  "frame_pts_ms", "frame_sha256", "text", "language", "confidence", "speaker", "producer", "model", "model_revision",
                  "parent_ids", "legacy_id")


def _run_row(conn: sqlite3.Connection, row: tuple[Any, ...]) -> dict[str, Any]:
    run = dict(zip(_RUN_COLS, row))
    run["lease_token_fp"] = lease_token_fingerprint(run.pop("lease_token"))
    if run["error"]:
        run["error"] = redact_secrets(str(run["error"]))
    try:
        run["stages"] = json.loads(run.pop("stages_json") or "[]")
    except ValueError:
        run["stages"] = []
    rid = run["run_id"]
    run["artifact_count"] = int(conn.execute("SELECT COUNT(*) FROM artifacts WHERE run_id=?", (rid,)).fetchone()[0])
    run["evidence_count"] = int(conn.execute("SELECT COUNT(*) FROM evidence WHERE run_id=?", (rid,)).fetchone()[0])
    run["item_count"] = int(conn.execute("SELECT COUNT(*) FROM knowledge_items WHERE run_id=?", (rid,)).fetchone()[0])
    run["rejection_count"] = int(conn.execute("SELECT COUNT(*) FROM extraction_rejections WHERE run_id=?", (rid,)).fetchone()[0])
    return run


def list_runs(store: LibraryStore, source_id: str) -> dict[str, Any] | None:
    """Processing runs of one source, newest first; ``None`` for an unknown source."""
    if not store.exists():
        return None
    with closing(store._connect()) as conn:
        if conn.execute("SELECT 1 FROM sources WHERE source_id=?", (source_id,)).fetchone() is None:
            return None
        rows = conn.execute(
            f"SELECT {', '.join(_RUN_COLS)} FROM processing_runs WHERE source_id=? ORDER BY started_at DESC, run_id",
            (source_id,),
        ).fetchall()
        runs = [_run_row(conn, r) for r in rows]
    return _wrap(source_id=source_id, count=len(runs), runs=runs)


def get_run(store: LibraryStore, run_id: str) -> dict[str, Any] | None:
    """One run with what it produced: artifacts, items and validation rejections."""
    if not store.exists():
        return None
    with closing(store._connect()) as conn:
        row = conn.execute(f"SELECT {', '.join(_RUN_COLS)} FROM processing_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        run = _run_row(conn, row)
        artifacts = [
            dict(zip(("artifact_id", "schema_version", "storage_path", "is_current", "created_at"), r))
            for r in conn.execute(
                "SELECT artifact_id, schema_version, storage_path, is_current, created_at FROM artifacts "
                "WHERE run_id=? ORDER BY created_at",
                (run_id,),
            )
        ]
        items = [
            dict(zip(("item_id", "kind", "title", "review_status", "lifecycle"), r))
            for r in conn.execute(
                "SELECT item_id, kind, title, review_status, lifecycle FROM knowledge_items WHERE run_id=? ORDER BY created_at, item_id",
                (run_id,),
            )
        ]
        children = [r[0] for r in conn.execute("SELECT run_id FROM processing_runs WHERE parent_run_id=? ORDER BY started_at", (run_id,))]
    for art in artifacts:
        art["is_current"] = bool(art["is_current"])
    return _wrap(run=run, artifacts=artifacts, items=items, child_run_ids=children, rejections=rejections_for_run(store, run_id))


def get_evidence(store: LibraryStore, evidence_id: str) -> dict[str, Any] | None:
    """One evidence segment traced to its source, captures, artifacts, run and the items that cite it."""
    if not store.exists():
        return None
    with closing(store._connect()) as conn:
        row = conn.execute(f"SELECT {', '.join(_EVIDENCE_COLS)} FROM evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
        if row is None:
            return None
        ev = dict(zip(_EVIDENCE_COLS, row))
        try:
            ev["parent_ids"] = json.loads(ev["parent_ids"] or "[]")
        except ValueError:
            ev["parent_ids"] = []
        sid = ev["source_id"]
        src_cols = ("source_id", "platform", "native_id", "canonical_url", "creator", "title", "duration_ms")
        source = dict(zip(src_cols, conn.execute(f"SELECT {', '.join(src_cols)} FROM sources WHERE source_id=?", (sid,)).fetchone()))
        cap_cols = ("capture_id", "client", "captured_at", "raw_url", "job_shortcode")
        captures = [
            dict(zip(cap_cols, r))
            for r in conn.execute(f"SELECT {', '.join(cap_cols)} FROM captures WHERE source_id=? ORDER BY captured_at", (sid,))
        ]
        artifacts = [
            {"artifact_id": r[0], "run_id": r[1], "schema_version": r[2], "is_current": bool(r[3]), "segment_order": r[4],
             "storage_path": r[5]}
            for r in conn.execute(
                "SELECT a.artifact_id, a.run_id, a.schema_version, a.is_current, ae.segment_order, a.storage_path "
                "FROM artifact_evidence ae "
                "JOIN artifacts a ON a.artifact_id=ae.artifact_id WHERE ae.evidence_id=? ORDER BY a.created_at",
                (evidence_id,),
            )
        ]
        run_row = conn.execute(f"SELECT {', '.join(_RUN_COLS)} FROM processing_runs WHERE run_id=?", (ev["run_id"],)).fetchone()
        run = _run_row(conn, run_row) if run_row else None
        cited_by = [
            dict(zip(("item_id", "title", "role", "review_status", "lifecycle"), r))
            for r in conn.execute(
                "SELECT k.item_id, k.title, ie.role, k.review_status, k.lifecycle FROM item_evidence ie "
                "JOIN knowledge_items k ON k.item_id=ie.item_id WHERE ie.evidence_id=? ORDER BY k.created_at",
                (evidence_id,),
            )
        ]
    ev["deep_link"] = _deep_link(source["platform"], source["native_id"], source["canonical_url"], ev["start_ms"])
    return _wrap(evidence=ev, source=source, captures=captures, artifacts=artifacts, run=run, cited_by=cited_by)


_SUMMARY_STAGES = ("fixture", "metadata", "subtitles", "whisper", "vision", "synthesize")


def _run_engine(kind: str, mode: str | None, stages: list[Any]) -> tuple[str, bool]:
    """What did the work: the extraction mode for extract runs, ``provider:model`` for synthesis. Mock runs
    (fixture extraction, mock provider) are flagged so the Studio can set them beside real ones."""
    dicts = [s for s in stages if isinstance(s, dict)]
    names = [str(s.get("stage") if isinstance(s, dict) else s) for s in stages]
    if kind == "extract":
        mock = "fixture" in names
        return ("mock fixture" if mock else (mode or "unknown")), mock
    first = dicts[0] if dicts else {}
    provider, model = first.get("provider"), first.get("model")
    engine = ":".join(str(x) for x in (provider, model) if x) or "unknown"
    return engine, provider == "mock"


def run_metrics(store: LibraryStore, *, limit: int | None = 2000) -> dict[str, Any]:
    """Studio S8: the latest ``limit`` runs grouped by kind and engine, with mean wall time, mean time per stage,
    token totals and cost. Runs without a recorded duration (older runs, backfill) count toward ``runs`` only."""
    lim = max(1, min(int(limit if limit is not None else 2000), 10000))
    if not store.exists():
        return _wrap(runs_scanned=0, groups=[])
    with closing(store._connect()) as conn:
        rows = conn.execute(
            "SELECT kind, extraction_mode, stages_json, tokens_in, tokens_out, cost_micros, duration_ms, status "
            "FROM processing_runs ORDER BY started_at DESC, run_id LIMIT ?",
            (lim,),
        ).fetchall()
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for kind, mode, stages_json, t_in, t_out, cost, dur, status in rows:
        try:
            stages = json.loads(stages_json or "[]")
        except ValueError:
            stages = []
        engine, mock = _run_engine(kind, mode, stages if isinstance(stages, list) else [])
        g = groups.setdefault((kind, engine), {
            "kind": kind, "engine": engine, "mock": mock, "runs": 0, "failed": 0, "timed_runs": 0, "_dur": [],
            "tokens_in": 0, "tokens_out": 0, "cost_micros": 0, "_stage": {},
        })
        g["runs"] += 1
        g["failed"] += int(status != "committed")
        g["tokens_in"] += int(t_in or 0)
        g["tokens_out"] += int(t_out or 0)
        g["cost_micros"] += int(cost or 0)
        if dur is not None:
            g["timed_runs"] += 1
            g["_dur"].append(int(dur))
        for st in stages if isinstance(stages, list) else []:
            if isinstance(st, dict) and isinstance(st.get("ms"), int):
                key = str(st.get("stage", "")).split(":", 1)[0]
                g["_stage"].setdefault(key, []).append(st["ms"])
    out = []
    for g in groups.values():
        durs = sorted(g.pop("_dur"))
        per_stage = g.pop("_stage")
        g["avg_duration_ms"] = round(sum(durs) / len(durs)) if durs else None
        g["p50_duration_ms"] = durs[len(durs) // 2] if durs else None
        g["max_duration_ms"] = durs[-1] if durs else None
        g["avg_stage_ms"] = {k: round(sum(v) / len(v)) for k, v in sorted(
            per_stage.items(), key=lambda kv: _SUMMARY_STAGES.index(kv[0]) if kv[0] in _SUMMARY_STAGES else 99)}
        g["avg_cost_micros"] = round(g["cost_micros"] / g["runs"]) if g["runs"] else 0
        out.append(g)
    out.sort(key=lambda g: (g["kind"], not g["mock"], g["engine"]))
    return _wrap(runs_scanned=len(rows), groups=out)


__all__ = [
    "API_VERSION", "LIFECYCLES", "REVIEW_STATUSES", "explain_search", "get_evidence", "get_item", "get_run", "get_source",
    "item_reviews", "list_items", "list_runs", "list_sources", "run_metrics", "search_library",
]
