"""Versioned read API over the library (AR-7), shared by the HTTP ``/v1`` routes and the MCP read tools.

Every response carries ``api_version``. Version 1 is additive-only: fields may be added, never renamed or
removed; a breaking change means version 2 next to it. Nothing here writes.
"""
from __future__ import annotations

from contextlib import closing
from typing import Any

from .items import items_for
from .search import search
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


__all__ = ["API_VERSION", "get_item", "get_source", "list_sources", "search_library"]
