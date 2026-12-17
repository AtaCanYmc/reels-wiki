"""Lexical library search over FTS5 (LB-3).

Items are ranked by ``bm25(items_fts, <weights from meta>)``. Evidence hits roll up to the items that cite
them and are returned as the reason for the match; sources whose evidence matches but which have no
knowledge items yet (the default ``atomic`` contract) are returned as source hits, so search is useful
before any item exists. Queries are normalized like the index (``core.text.normalize_search``); tokens are
quoted and joined with AND; when AND fills fewer than ``limit`` places, OR matches fill the rest,
ranked below every AND match.

Vectors and fusion are not here: the retrieval gate (LB-4) decides whether they ever become the default.
"""
from __future__ import annotations

import time
from contextlib import closing
from dataclasses import asdict, dataclass, field
from typing import Any

from ..core.text import SEARCH_NORMALIZATION_VERSION, normalize_search, search_tokens
from .store import TITLE_ROW, LibraryStore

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
    mode: str  # "and", "and+or", "or" or "empty"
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
        "SELECT f.evidence_id, f.source_id, COALESCE(e.modality, 'title'), e.start_ms, e.end_ms, "
        "COALESCE(e.text, s.title, ''), bm25(evidence_fts) AS rank "
        "FROM evidence_fts f LEFT JOIN evidence e ON e.evidence_id = f.evidence_id "
        "LEFT JOIN sources s ON s.source_id = f.source_id AND f.evidence_id = 'title' "
        "WHERE evidence_fts MATCH ? ORDER BY rank LIMIT ?",
        (match, CANDIDATES),
    ).fetchall()
    sources: dict[str, SearchHit] = {}
    for eid, sid, modality, start, end, text, rank in ev_rows:
        hit = EvidenceHit(eid, modality, start, end, text, -float(rank))
        if eid == TITLE_ROW:
            has_items = conn.execute(
                "SELECT 1 FROM knowledge_items WHERE source_id = ? AND lifecycle != 'superseded' LIMIT 1", (sid,)
            ).fetchone()
            if has_items:
                continue
            if sid not in sources:
                sources[sid] = SearchHit("source", sid, sid, text, "", hit.score, None)
            else:
                sources[sid].score = max(sources[sid].score, hit.score)
            continue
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
        s.text = s.evidence[0].excerpt if s.evidence else ""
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
        if len(hits) < limit and len(tokens) > 1:
            # Fill the remaining places with partial matches, always ranked below every full match.
            # On the retrieval seed corpus (src/reels_wiki/library/retrieval_eval) this raised lexical nDCG@10 from 0.927 to 0.941.
            seen = {(h.kind, h.id) for h in hits}
            floor = min((h.score for h in hits), default=0.0)
            extra = [h for h in _run(conn, fts_query(tokens, "OR"), limit, include_rejected) if (h.kind, h.id) not in seen]
            if extra:
                mode = "or" if not hits else "and+or"
                top = max(h.score for h in extra)
                for h in extra:
                    h.score = floor - 1.0 - (top - h.score) if hits else h.score
                hits = (hits + extra)[:limit]
    return SearchResult(query, tokens, mode, hits, round((time.perf_counter() - started) * 1000, 2))


ITEM_FIELDS = ("title", "statement", "entities", "tags", "details")
TOKENIZER = "unicode61 remove_diacritics 2"


def explain(store: LibraryStore, query: str) -> dict[str, Any]:
    """How ``search()`` reads a query: normalization, tokens, FTS match strings, bm25 weights and per-token match counts."""
    tokens = search_tokens(query)
    out: dict[str, Any] = {
        "query": query, "normalized": normalize_search(query), "tokens": tokens,
        "match_and": fts_query(tokens, "AND") if tokens else "", "match_or": fts_query(tokens, "OR") if len(tokens) > 1 else "",
        "normalization_version": SEARCH_NORMALIZATION_VERSION, "tokenizer": TOKENIZER,
        "item_weights": dict(zip(ITEM_FIELDS, _DEFAULT_WEIGHTS)), "fts_policy_version": None, "per_token": [],
        "and_matches": {"items": 0, "evidence": 0}, "candidates_per_index": CANDIDATES,
        "vector": {"available": False, "reason": "vector search is on hold (LB-5, D5, D6); only lexical FTS5 runs"},
    }
    if not tokens or not store.exists():
        return out
    with closing(store._connect()) as conn:
        out["item_weights"] = dict(zip(ITEM_FIELDS, _weights(conn)))
        row = conn.execute("SELECT value FROM meta WHERE key='fts_policy_version'").fetchone()
        out["fts_policy_version"] = row[0] if row else None

        def count(table: str, match: str) -> int:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {table} MATCH ?", (match,)).fetchone()[0])

        out["per_token"] = [{"token": t, "items": count("items_fts", fts_query([t], "AND")),
                             "evidence": count("evidence_fts", fts_query([t], "AND"))} for t in tokens]
        out["and_matches"] = {"items": count("items_fts", out["match_and"]), "evidence": count("evidence_fts", out["match_and"])}
    return out


__all__ = ["ITEM_FIELDS", "SearchHit", "SearchResult", "explain", "fts_query", "search"]
