"""Knowledge items in the library (KN-1): recording validated extractions, reprocessing rules and reviews.

Rules (reconciliation doc, "Knowledge extraction contract"):

* Items whose deterministic id is unchanged are updated in place: new ``run_id``, same review state.
* Earlier items of the source that the new run did not produce become ``superseded`` unless pinned.
  Pinned means ``review_status`` is ``accepted``, ``edited`` or ``rejected``; pinned items are never
  superseded or deleted automatically.
* A new item of the same kind whose evidence overlaps a pinned item's by Jaccard 0.5 or more is created
  with ``lifecycle = needs_review`` and linked to that pinned item through ``superseded_by``.
* User edits live in ``item_overrides`` and are applied on read; reprocessing never writes that table.
* Each review action appends a ``reviews`` row with before and after values.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from typing import Any, Literal, get_args

from ..core.knowledge import ItemKind, KnowledgeResult, ValidatedItem, entity_id
from ..core.models import SynthesisMetrics
from ..core.text import normalize_for_id
from .store import LibraryError, LibraryStore, _now, index_item

PINNED = ("accepted", "edited", "rejected")
OVERLAP_THRESHOLD = 0.5
ReviewAction = Literal["accept", "reject", "edit", "restore"]
_EDITABLE = ("title", "statement", "details", "kind", "tags")
_KINDS = frozenset(get_args(ItemKind))
_MAX_TEXT = {"title": 300, "statement": 2000, "details": 4000}
MAX_TAGS = 20


class StaleItem(LibraryError):
    """A review was based on an item version that has changed since it was read (optimistic concurrency, Studio S5)."""

    def __init__(self, item_id: str, revision: str, updated_at: str):
        super().__init__(f"item {item_id} changed since it was read (now revision {revision}, updated {updated_at})")
        self.revision = revision
        self.updated_at = updated_at
_ITEM_COLS = (
    "item_id", "source_id", "run_id", "contract_version", "kind", "assertion", "title", "statement", "details",
    "confidence", "review_status", "lifecycle", "superseded_by", "created_at", "updated_at",
)


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _item_evidence(conn: sqlite3.Connection, item_id: str) -> set[str]:
    return {r[0] for r in conn.execute("SELECT evidence_id FROM item_evidence WHERE item_id=?", (item_id,))}


def record_knowledge(
    store: LibraryStore,
    result: KnowledgeResult,
    *,
    job_shortcode: str | None = None,
    lease_token: str | None = None,
    metrics: SynthesisMetrics | None = None,
    kind: Literal["synthesize", "reprocess"] = "synthesize",
    duration_ms: int | None = None,
    cost_micros: int = 0,
) -> dict[str, Any]:
    """Store one validated extraction as a new run. The source and its evidence must already be imported.

    ``duration_ms`` and ``cost_micros`` (Studio S8) are the synthesis wall time and its priced token cost."""
    now = _now()
    run_id = "run_" + uuid.uuid4().hex
    summary: dict[str, Any] = {"run_id": run_id, "created": 0, "updated": 0, "superseded": 0, "needs_review": 0, "rejections": 0}
    with store.transaction() as conn:
        cur = conn.execute("SELECT run_id FROM artifacts WHERE source_id=? AND is_current=1", (result.source_id,)).fetchone()
        if cur is None:
            raise LibraryError(f"source {result.source_id} has no artifact in the library; import it first")
        stages = [{
            "stage": "synthesize", "keep": result.keep, "needs_review": result.needs_review, "skip_reason": result.skip_reason,
            "provider": metrics.provider if metrics else None, "model": metrics.model if metrics else None,
            "retries": metrics.retries if metrics else 0, **({"ms": duration_ms} if duration_ms is not None else {}),
            # BYOK telemetry: model latency, call count, tokens and the redacted errors of models that failed before.
            **({"task": metrics.task, "model_latency_ms": metrics.latency_ms, "calls": metrics.calls,
                "tokens_in": metrics.prompt_tokens, "tokens_out": metrics.completion_tokens,
                **({"errors": metrics.errors[:5]} if metrics.errors else {})} if metrics and metrics.task else {}),
        }]
        conn.execute(
            "INSERT INTO processing_runs (run_id, source_id, parent_run_id, kind, status, pipeline_version, contract_version, "
            "job_shortcode, lease_token, stages_json, tokens_in, tokens_out, cost_micros, duration_ms, started_at, finished_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id, result.source_id, cur[0], kind, "committed", _pipeline_version(), result.contract_version,
                job_shortcode, lease_token, json.dumps(stages),
                metrics.prompt_tokens if metrics else 0, metrics.completion_tokens if metrics else 0,
                cost_micros, duration_ms, now, now,
            ),
        )
        known_evidence = {r[0] for r in conn.execute("SELECT evidence_id FROM evidence WHERE source_id=?", (result.source_id,))}
        existing = {
            r[0]: {"review_status": r[1], "lifecycle": r[2], "kind": r[3]}
            for r in conn.execute(
                "SELECT item_id, review_status, lifecycle, kind FROM knowledge_items WHERE source_id=?", (result.source_id,)
            )
        }
        pinned = {iid: _item_evidence(conn, iid) for iid, row in existing.items() if row["review_status"] in PINNED}
        produced: set[str] = set()
        for item in result.items:
            missing = [e for e in item.evidence_ids if e not in known_evidence]
            if missing:
                raise LibraryError(f"item {item.item_id} cites evidence that is not stored: {missing[:3]}")
            produced.add(item.item_id)
            if item.item_id in existing:
                lifecycle = existing[item.item_id]["lifecycle"]
                if lifecycle == "superseded" or item.lifecycle == "needs_review":
                    lifecycle = item.lifecycle
                conn.execute(
                    "UPDATE knowledge_items SET run_id=?, lifecycle=?, assertion=?, title=?, details=?, confidence=?, updated_at=? "
                    "WHERE item_id=?",
                    (run_id, lifecycle, item.assertion, item.title, item.details, item.confidence, now, item.item_id),
                )
                summary["updated"] += 1
            else:
                lifecycle, linked = item.lifecycle, None
                for pid, ev in pinned.items():
                    if existing[pid]["kind"] == item.kind and _jaccard(ev, set(item.evidence_ids)) >= OVERLAP_THRESHOLD:
                        lifecycle, linked = "needs_review", pid
                        break
                conn.execute(
                    "INSERT INTO knowledge_items (item_id, source_id, run_id, contract_version, kind, assertion, title, statement, "
                    "details, confidence, lifecycle, superseded_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        item.item_id, result.source_id, run_id, result.contract_version, item.kind, item.assertion, item.title,
                        item.statement, item.details, item.confidence, lifecycle, linked, now, now,
                    ),
                )
                summary["created"] += 1
            if item.lifecycle == "needs_review" or (item.item_id not in existing and lifecycle == "needs_review"):
                summary["needs_review"] += 1
            _replace_links(conn, item, now)
            index_item(conn, item.item_id)
        for iid, row in existing.items():
            if iid in produced or row["review_status"] in PINNED or row["lifecycle"] == "superseded":
                continue
            conn.execute("UPDATE knowledge_items SET lifecycle='superseded', updated_at=? WHERE item_id=?", (now, iid))
            summary["superseded"] += 1
        for rej in result.rejections:
            conn.execute(
                "INSERT INTO extraction_rejections (run_id, candidate_index, reason, detail, payload_json, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (run_id, rej.candidate_index, rej.reason, f"chunk {rej.chunk_index}: {rej.detail}"[:500],
                 json.dumps(rej.payload, ensure_ascii=False, sort_keys=True), now),
            )
            summary["rejections"] += 1
    return summary


def _replace_links(conn: sqlite3.Connection, item: ValidatedItem, now: str) -> None:
    conn.execute("DELETE FROM item_evidence WHERE item_id=?", (item.item_id,))
    conn.executemany(
        "INSERT INTO item_evidence (item_id, evidence_id, role, ordinal) VALUES (?,?, 'supports', ?)",
        [(item.item_id, eid, n) for n, eid in enumerate(item.evidence_ids)],
    )
    conn.execute("DELETE FROM item_tags WHERE item_id=?", (item.item_id,))
    conn.executemany("INSERT OR IGNORE INTO item_tags (item_id, tag) VALUES (?,?)", [(item.item_id, t) for t in item.tags])
    conn.execute("DELETE FROM item_entities WHERE item_id=?", (item.item_id,))
    for ent in item.entities:
        eid = entity_id(ent.type, ent.name)
        conn.execute(
            "INSERT OR IGNORE INTO entities (entity_id, type, canonical_name, normalized_name, created_at) VALUES (?,?,?,?,?)",
            (eid, ent.type, ent.name.strip(), normalize_for_id(ent.name), now),
        )
        conn.execute("INSERT OR IGNORE INTO item_entities (item_id, entity_id) VALUES (?,?)", (item.item_id, eid))


def _pipeline_version() -> str:
    from .. import __version__

    return __version__


def _row(conn: sqlite3.Connection, item_id: str) -> dict[str, Any]:
    row = conn.execute(f"SELECT {', '.join(_ITEM_COLS)} FROM knowledge_items WHERE item_id=?", (item_id,)).fetchone()
    if row is None:
        raise LibraryError(f"unknown item {item_id}")
    return dict(zip(_ITEM_COLS, row))


def _overrides(conn: sqlite3.Connection, item_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT title, statement, details, kind, tags_json FROM item_overrides WHERE item_id=?", (item_id,)).fetchone()
    if row is None:
        return {}
    out = {k: v for k, v in zip(("title", "statement", "details", "kind"), row[:4]) if v is not None}
    if row[4] is not None:
        out["tags"] = json.loads(row[4])
    return out


def _revision(state: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def item_revision(conn: sqlite3.Connection, item_id: str) -> str:
    """A short hash of the item row and its overrides. Any review or reprocess that changes the item changes it."""
    return _revision({**_row(conn, item_id), "overrides": _overrides(conn, item_id)})


def _validate_edits(edits: dict[str, Any]) -> None:
    for field in ("title", "statement", "details"):
        if field not in edits:
            continue
        value = edits[field]
        if field == "details" and value is None:
            continue
        if not isinstance(value, str) or (field != "details" and not value.strip()):
            raise ValueError(f"'{field}' must be a non-empty string" if field != "details" else "'details' must be a string or null")
        if len(value) > _MAX_TEXT[field]:
            raise ValueError(f"'{field}' is longer than {_MAX_TEXT[field]} characters")
    if "kind" in edits and edits["kind"] not in _KINDS:
        raise ValueError(f"'kind' must be one of {', '.join(sorted(_KINDS))}")
    if "tags" in edits:
        tags = edits["tags"]
        if not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags) or len(tags) > MAX_TAGS:
            raise ValueError(f"'tags' must be a list of at most {MAX_TAGS} non-empty strings")


def review_item(
    store: LibraryStore,
    item_id: str,
    action: ReviewAction,
    edits: dict[str, Any] | None = None,
    *,
    expected_revision: str | None = None,
    expected_updated_at: str | None = None,
) -> dict[str, Any]:
    """Apply a user review. ``edit`` stores overrides (applied on read); ``restore`` clears them.

    With ``expected_revision`` (or ``expected_updated_at``) the review is refused with :class:`StaleItem` when the item
    changed after the caller read it, so two tabs or a reprocess in between never get silently overwritten.
    """
    edits = edits or {}
    if action not in ("accept", "reject", "edit", "restore"):
        raise ValueError(f"unknown action {action!r}; expected accept, reject, edit or restore")
    unknown = set(edits) - set(_EDITABLE)
    if unknown:
        raise ValueError(f"cannot edit {sorted(unknown)}; editable fields: {', '.join(_EDITABLE)}")
    if action != "edit" and edits:
        raise ValueError("edits are only allowed with action 'edit'")
    if action == "edit" and not edits:
        raise ValueError("action 'edit' needs at least one field to change")
    _validate_edits(edits)
    status = {"accept": "accepted", "reject": "rejected", "edit": "edited", "restore": "unreviewed"}[action]
    now = _now()
    with store.transaction() as conn:
        before = {**_row(conn, item_id), "overrides": _overrides(conn, item_id)}
        current = _revision(before)
        if (expected_revision is not None and expected_revision != current) or (
            expected_updated_at is not None and expected_updated_at != before["updated_at"]
        ):
            raise StaleItem(item_id, current, before["updated_at"])
        if action == "edit":
            merged = {**before["overrides"], **edits}
            conn.execute(
                "INSERT INTO item_overrides (item_id, title, statement, details, kind, tags_json, updated_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET title=excluded.title, statement=excluded.statement, details=excluded.details, "
                "kind=excluded.kind, tags_json=excluded.tags_json, updated_at=excluded.updated_at",
                (item_id, merged.get("title"), merged.get("statement"), merged.get("details"), merged.get("kind"),
                 json.dumps(merged["tags"]) if "tags" in merged else None, now),
            )
        elif action == "restore":
            conn.execute("DELETE FROM item_overrides WHERE item_id=?", (item_id,))
        lifecycle = "active" if before["lifecycle"] == "needs_review" and action in ("accept", "edit") else before["lifecycle"]
        conn.execute(
            "UPDATE knowledge_items SET review_status=?, lifecycle=?, updated_at=? WHERE item_id=?", (status, lifecycle, now, item_id)
        )
        index_item(conn, item_id)
        after = {**_row(conn, item_id), "overrides": _overrides(conn, item_id)}
        review_id = "rev_" + hashlib.sha256(f"{item_id}\x1f{now}\x1f{uuid.uuid4().hex}".encode()).hexdigest()[:32]
        conn.execute(
            "INSERT INTO reviews (review_id, target_type, target_id, source_id, action, before_json, after_json, actor, created_at) "
            "VALUES (?, 'item', ?, ?, ?, ?, ?, 'user', ?)",
            (review_id, item_id, before["source_id"], action, json.dumps(before, sort_keys=True), json.dumps(after, sort_keys=True), now),
        )
        after["revision"] = _revision(after)
    return after


def reviews_for(store: LibraryStore, item_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
    """The item's review history, newest first, with the before and after state of each action."""
    with closing(store._connect()) as conn:
        rows = conn.execute(
            "SELECT review_id, action, actor, before_json, after_json, created_at FROM reviews "
            "WHERE target_type='item' AND target_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (item_id, max(1, limit)),
        ).fetchall()
    return [
        {"review_id": r[0], "action": r[1], "actor": r[2], "before": json.loads(r[3]) if r[3] else None,
         "after": json.loads(r[4]) if r[4] else None, "created_at": r[5]}
        for r in rows
    ]


def _row_only(item: dict[str, Any]) -> dict[str, Any]:
    return {k: item[k] for k in _ITEM_COLS}


def _deep_link(platform: str, native_id: str, url: str | None, start_ms: int | None) -> str | None:
    if start_ms is None:
        return None
    if platform == "youtube":
        return f"https://www.youtube.com/watch?v={native_id}&t={start_ms // 1000}"
    return None  # Instagram and TikTok have no time deep links; the time is shown instead


def items_for(store: LibraryStore, source_id: str, *, include_inactive: bool = False) -> list[dict[str, Any]]:
    """Items with overrides applied and citations resolved from stored evidence (text, times, deep links)."""
    with closing(store._connect()) as conn:
        src = conn.execute("SELECT platform, native_id, canonical_url FROM sources WHERE source_id=?", (source_id,)).fetchone()
        if src is None:
            return []
        where = "" if include_inactive else " AND lifecycle != 'superseded'"
        sql = f"SELECT item_id FROM knowledge_items WHERE source_id=?{where} ORDER BY created_at, item_id"
        ids = [r[0] for r in conn.execute(sql, (source_id,))]
        out = []
        for iid in ids:
            item = _row(conn, iid)
            item["tags"] = [r[0] for r in conn.execute("SELECT tag FROM item_tags WHERE item_id=? ORDER BY tag", (iid,))]
            item["entities"] = [
                {"entity_id": r[0], "type": r[1], "name": r[2]}
                for r in conn.execute(
                    "SELECT e.entity_id, e.type, e.canonical_name FROM item_entities ie JOIN entities e ON e.entity_id=ie.entity_id "
                    "WHERE ie.item_id=? ORDER BY e.canonical_name", (iid,))
            ]
            overrides = _overrides(conn, iid)
            item["revision"] = _revision({**_row_only(item), "overrides": overrides})
            item["original"] = {k: item[k] for k in ("title", "statement", "details", "kind", "tags")}
            item.update(overrides)
            item["edited_fields"] = sorted(overrides)
            item["citations"] = [
                {"evidence_id": r[0], "modality": r[1], "start_ms": r[2], "end_ms": r[3], "excerpt": r[4],
                 "deep_link": _deep_link(src[0], src[1], src[2], r[2])}
                for r in conn.execute(
                    "SELECT e.evidence_id, e.modality, e.start_ms, e.end_ms, e.text FROM item_evidence ie "
                    "JOIN evidence e ON e.evidence_id=ie.evidence_id WHERE ie.item_id=? ORDER BY ie.ordinal", (iid,))
            ]
            out.append(item)
    return out


def rejections_for_run(store: LibraryStore, run_id: str) -> list[dict[str, Any]]:
    with closing(store._connect()) as conn:
        return [
            {"candidate_index": r[0], "reason": r[1], "detail": r[2], "payload": json.loads(r[3])}
            for r in conn.execute(
                "SELECT candidate_index, reason, detail, payload_json FROM extraction_rejections WHERE run_id=? ORDER BY rejection_id",
                (run_id,),
            )
        ]


__all__ = [
    "MAX_TAGS", "OVERLAP_THRESHOLD", "PINNED", "StaleItem", "item_revision", "items_for", "record_knowledge",
    "rejections_for_run", "review_item", "reviews_for",
]
