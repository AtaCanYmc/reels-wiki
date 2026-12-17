"""Lexical library search over FTS5 (LB-3).

Items are ranked by ``bm25(items_fts, <weights from meta>)``. Evidence hits roll up to the items that cite
them and are returned as the reason for the match; sources whose evidence matches but which have no
knowledge items yet (the default ``atomic`` contract) are returned as source hits, so search is useful
before any item exists. Queries are normalized like the index (``core.text.normalize_search``); tokens are
quoted and joined with AND, and the query is retried with OR when AND finds nothing.

Vectors and fusion are not here: the retrieval gate (LB-4) decides whether they ever become the default.
"""
from __future__ import annotations

import time
from contextlib import closing
from dataclasses import asdict, dataclass, field
from typing import Any

from ..core.text import search_tokens
from .store import LibraryStore

CANDIDATES = 50
_DEFAULT_WEIGHTS = (4.0, 5.0, 2.0, 2.0, 1.0)


@dataclass
class EvidenceHit:
    evidence_id: str
    modality: str
    start_ms: int | None
    end_ms: int | None
    excerpt: str
    score: float


@dataclass
class SearchHit:
    kind: str  # "item" or "source"
    id: str
    source_id: str
    title: str
    text: str
    score: float  # higher is better (negated bm25)
    review_status: str | None = None
    evidence: list[EvidenceHit] = field(default_factory=list)


@dataclass
class SearchResult:
    query: str
    tokens: list[str]
    mode: str  # "and", "or" or "empty"
    hits: list[SearchHit]
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def fts_query(tokens: list[str], op: str) -> str:
    return f" {op} ".join('"' + t.replace('"', '""') + '"' for t in tokens)


def _weights(conn: Any) -> tuple[float, ...]:
    row = conn.execute("SELECT value FROM meta WHERE key='fts_item_weights'").fetchone()
    try:
        parsed = tuple(float(x) for x in row[0].split(",")) if row else _DEFAULT_WEIGHTS
    except ValueError:
        parsed = _DEFAULT_WEIGHTS
    return parsed if len(parsed) == 5 else _DEFAULT_WEIGHTS


def _run(conn: Any, match: str, limit: int, include_rejected: bool) -> list[SearchHit]:
    w = _weights(conn)
    status_filter = "" if include_rejected else " AND k.review_status != 'rejected'"
    items: dict[str, SearchHit] = {}
    for iid, sid, title, statement, status, rank in conn.execute(
        f"SELECT k.item_id, k.source_id, COALESCE(o.title, k.title), COALESCE(o.statement, k.statement), k.review_status, "
        f"bm25(items_fts, 0, {w[0]}, {w[1]}, {w[2]}, {w[3]}, {w[4]}) AS rank "
        "FROM items_fts JOIN knowledge_items k ON k.item_id = items_fts.item_id "
        "LEFT JOIN item_overrides o ON o.item_id = k.item_id "
        f"WHERE items_fts MATCH ? AND k.lifecycle != 'superseded'{status_filter} ORDER BY rank LIMIT ?",
        (match, CANDIDATES),
    ):
        items[iid] = SearchHit("item", iid, sid, title, statement, -float(rank), status)

    ev_rows = conn.execute(
        "SELECT f.evidence_id, f.source_id, e.modality, e.start_ms, e.end_ms, e.text, bm25(evidence_fts) AS rank "
        "FROM evidence_fts f JOIN evidence e ON e.evidence_id = f.evidence_id "
        "WHERE evidence_fts MATCH ? ORDER BY rank LIMIT ?",
        (match, CANDIDATES),
    ).fetchall()
    sources: dict[str, SearchHit] = {}
    for eid, sid, modality, start, end, text, rank in ev_rows:
        hit = EvidenceHit(eid, modality, start, end, text, -float(rank))
        citing = conn.execute(
            "SELECT k.item_id, k.source_id, COALESCE(o.title, k.title), COALESCE(o.statement, k.statement), k.review_status "
            "FROM item_evidence ie JOIN knowledge_items k ON k.item_id = ie.item_id "
            "LEFT JOIN item_overrides o ON o.item_id = k.item_id "
            f"WHERE ie.evidence_id = ? AND k.lifecycle != 'superseded'{status_filter}",
            (eid,),
        ).fetchall()
        if citing:
            for iid, isid, title, statement, status in citing:
                if iid not in items:
                    # evidence-only match: rank below direct item matches of similar strength
                    items[iid] = SearchHit("item", iid, isid, title, statement, hit.score / 2, status)
                items[iid].evidence.append(hit)
            continue
        has_items = conn.execute(
            "SELECT 1 FROM knowledge_items WHERE source_id = ? AND lifecycle != 'superseded' LIMIT 1", (sid,)
        ).fetchone()
        if has_items:
            continue  # the source has items, but none cites this evidence: not a reason to show the source
        if sid not in sources:
            row = conn.execute("SELECT COALESCE(title, ''), COALESCE(creator, '') FROM sources WHERE source_id = ?", (sid,)).fetchone()
            sources[sid] = SearchHit("source", sid, sid, row[0] if row else "", "", hit.score, None)
        src = sources[sid]
        src.evidence.append(hit)
        src.score = max(src.score, hit.score)
    for s in sources.values():
        s.text = s.evidence[0].excerpt
    hits = sorted([*items.values(), *sources.values()], key=lambda h: (-h.score, h.id))
    return hits[:limit]


def search(store: LibraryStore, query: str, *, limit: int = 10, include_rejected: bool = False) -> SearchResult:
    started = time.perf_counter()
    tokens = search_tokens(query)
    if not tokens or not store.exists():
        return SearchResult(query, tokens, "empty", [], 0.0)
    with closing(store._connect()) as conn:
        mode = "and"
        hits = _run(conn, fts_query(tokens, "AND"), limit, include_rejected)
        if not hits and len(tokens) > 1:
            mode = "or"
            hits = _run(conn, fts_query(tokens, "OR"), limit, include_rejected)
    return SearchResult(query, tokens, mode, hits, round((time.perf_counter() - started) * 1000, 2))


__all__ = ["SearchHit", "SearchResult", "fts_query", "search"]
