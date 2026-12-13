from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

from reels_wiki.vault.search import INDEX_DB_REL, index_vault, search_vault


def test_embedding_cache_invalidates_on_model_change(tmp_path: Path) -> None:
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "redis.md").write_text("---\ntitle: Redis Caching\n---\nUse TTL jitter.\n", encoding="utf-8")

    with patch("reels_wiki.vault.search.embed_text", return_value=[1.0, 0.0]) as mock_embed:
        r1 = index_vault(tmp_path, backend="ollama", embed_model="model-a")
        assert r1["embedded"] == 1
        assert mock_embed.call_count == 1

        # Same model + unchanged content -> cache hit
        r2 = index_vault(tmp_path, backend="ollama", embed_model="model-a")
        assert r2["embedded"] == 0
        assert mock_embed.call_count == 1

    with patch("reels_wiki.vault.search.embed_text", return_value=[0.0, 1.0]) as mock_embed_b:
        # Switching model must invalidate cached vector and re-embed
        r3 = index_vault(tmp_path, backend="ollama", embed_model="model-b")
        assert r3["invalidated"] == 1
        assert r3["embedded"] == 1
        assert mock_embed_b.call_count == 1


def test_stale_embedding_cleared_when_reembed_fails_after_edit(tmp_path: Path) -> None:
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    note = ideas / "docker.md"
    note.write_text("---\ntitle: Docker Tips\n---\nMulti-stage builds.\n", encoding="utf-8")

    with patch("reels_wiki.vault.search.embed_text", return_value=[1.0, 0.0]):
        index_vault(tmp_path, backend="ollama", embed_model="model-a")

    # Edit note content, then simulate embedding backend failure (returns None)
    note.write_text("---\ntitle: Docker Tips\n---\nCompletely new content about Kubernetes.\n", encoding="utf-8")
    with patch("reels_wiki.vault.search.embed_text", return_value=None):
        res = index_vault(tmp_path, backend="ollama", embed_model="model-a")
        assert res["invalidated"] == 1
        assert res["embedded"] == 0

    conn = sqlite3.connect(tmp_path / INDEX_DB_REL)
    try:
        emb, backend, model = conn.execute(
            "SELECT embedding, embed_backend, embed_model FROM notes WHERE path = 'ideas/docker.md'"
        ).fetchone()
    finally:
        conn.close()
    assert emb is None
    assert backend is None
    assert model is None


def test_legacy_sqlite_schema_auto_migrates_and_searches(tmp_path: Path) -> None:
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    (ideas / "postgres.md").write_text("---\ntitle: Postgres Indexes\n---\nGIN and B-Tree.\n", encoding="utf-8")

    db_path = tmp_path / INDEX_DB_REL
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE notes (path TEXT PRIMARY KEY, mtime REAL NOT NULL, title TEXT NOT NULL, "
            "content TEXT NOT NULL, embedding TEXT)"
        )
        conn.execute(
            "INSERT INTO notes VALUES ('ideas/postgres.md', 0.0, 'Old', 'Old body', '[0.5, 0.5]')"
        )
        conn.commit()
    finally:
        conn.close()

    found = search_vault(tmp_path, "Postgres Indexes")
    assert found["count"] == 1
    assert found["matches"][0]["path"] == "ideas/postgres.md"
