"""LB-3: FTS5 lexical search over library items and evidence, Turkish normalization, index upkeep."""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from reels_wiki.core.knowledge import KnowledgeResult
from reels_wiki.core.models import EvidenceSegment, RawReelArtifact
from reels_wiki.core.text import normalize_search, search_tokens
from reels_wiki.interfaces.cli import main
from reels_wiki.knowledge.extraction import build_evidence_window, finalize, validate_chunk
from reels_wiki.library.items import record_knowledge, review_item
from reels_wiki.library.search import fts_query, search
from reels_wiki.library.store import LibraryStore

FIX = Path(__file__).parent / "fixtures" / "artifacts"
SC = "DAbCdEfGhIj"
SID = f"ig:{SC}"


def _art() -> RawReelArtifact:
    return RawReelArtifact.model_validate_json((FIX / "v2_main.json").read_text(encoding="utf-8"))


def _other(code: str, caption: str) -> RawReelArtifact:
    return RawReelArtifact(
        shortcode=code, url=f"https://www.instagram.com/reel/{code}/", caption=caption,
        evidence=[EvidenceSegment(id="cap-0001", source_type="caption", text=caption)],
    )


def _items(art: RawReelArtifact, items: list[dict]) -> KnowledgeResult:
    window = build_evidence_window(art, 12000)
    result = KnowledgeResult(source_id=window.source_id)
    validate_chunk({"contract_version": 1, "keep": True, "items": items}, window.chunks[0], window, result)
    return finalize(result)


def _item(statement: str, refs: list[str], **extra) -> dict:
    return {"kind": "technique", "assertion": "instruction", "title": statement[:40], "statement": statement,
            "evidence_refs": refs, **extra}


@pytest.fixture
def store(tmp_path: Path) -> LibraryStore:
    s = LibraryStore(tmp_path)
    s.import_artifact(_art(), storage_path=f"sources/reels/{SC}.json", job_shortcode=SC)
    s.import_artifact(_other("ZZZZZZZZZZZ", "Kırmızı elbise kombin önerisi"), storage_path="sources/reels/ZZZZZZZZZZZ.json")
    return s


# ---------------------------------------------------------------------- normalization (D7)
@pytest.mark.parametrize(
    ("a", "b"),
    [("KIRMIZI", "kırmızı"), ("İstanbul", "istanbul"), ("şçğöü", "scgou"), ("ÖNBELLEK", "önbellek"), ("café", "cafe")],
)
def test_turkish_and_accents_normalize_alike(a: str, b: str) -> None:
    assert normalize_search(a) == normalize_search(b)


def test_tokens_and_query_quoting() -> None:
    assert search_tokens('Redis "TTL" redis-cli') == ["redis", "ttl", "cli"]
    assert fts_query(['a"b', "c"], "AND") == '"a""b" AND "c"'


# ---------------------------------------------------------------------- source and evidence hits
def test_source_without_items_is_found_by_its_evidence(store: LibraryStore) -> None:
    found = search(store, "sicak anahtarlar")  # typed without Turkish letters
    assert found.mode == "and"
    [hit] = found.hits
    assert hit.kind == "source" and hit.source_id == SID
    assert hit.evidence[0].excerpt == "Sıcak anahtarlar" and hit.evidence[0].start_ms == 0


def test_capitals_match_turkish_lowercase(store: LibraryStore) -> None:
    [hit] = search(store, "KIRMIZI ELBİSE").hits
    assert hit.source_id == "ig:ZZZZZZZZZZZ"


def test_and_falls_back_to_or(store: LibraryStore) -> None:
    found = search(store, "redis elbise")
    assert found.mode == "or" and {h.source_id for h in found.hits} == {SID, "ig:ZZZZZZZZZZZ"}


def test_empty_and_unmatched_queries(store: LibraryStore, tmp_path: Path) -> None:
    assert search(store, "   ").hits == [] and search(store, "!!!").mode == "empty"
    assert search(store, "kubernetes").hits == []
    assert search(LibraryStore(tmp_path / "none"), "redis").hits == []


# ---------------------------------------------------------------------- items
def test_items_rank_above_evidence_and_carry_reasons(store: LibraryStore) -> None:
    art = _art()
    record_knowledge(store, _items(art, [
        _item("Add jitter to Redis TTLs so hot keys do not expire together.", ["E1", "E2"],
              entities=[{"name": "Redis", "type": "tool"}]),
        _item("Measure latency with the CLI.", ["E4"]),
    ]))
    hits = search(store, "jitter").hits
    assert [h.kind for h in hits] == ["item"] and "jitter" in hits[0].text
    assert hits[0].evidence[0].excerpt.startswith("Redis önbellek")  # the caption says "jitter" too
    # an item found only through cited evidence
    [lat] = search(store, "latency").hits
    assert lat.kind == "item" and lat.title.startswith("Measure latency")
    # sources that have items are no longer returned as bare source hits
    assert all(h.kind == "item" for h in search(store, "anahtarlar").hits)


def test_entity_names_and_tags_are_searchable(store: LibraryStore) -> None:
    record_knowledge(store, _items(_art(), [_item("Add jitter.", ["E1"], entities=[{"name": "Upstash", "type": "product"}],
                                                tags=["caching"])]))
    assert search(store, "upstash").hits[0].kind == "item"
    assert search(store, "caching").hits[0].kind == "item"


def test_edits_reindex_and_rejected_items_are_hidden(store: LibraryStore) -> None:
    record_knowledge(store, _items(_art(), [_item("Add jitter to TTLs.", ["E1"])]))
    [hit] = search(store, "jitter").hits
    review_item(store, hit.id, "edit", {"statement": "Randomize expiry with a spread."})
    assert search(store, "spread").hits[0].id == hit.id
    review_item(store, hit.id, "reject")
    assert all(h.id != hit.id for h in search(store, "spread").hits)
    assert search(store, "spread", include_rejected=True).hits[0].id == hit.id


def test_superseded_items_are_not_returned(store: LibraryStore) -> None:
    record_knowledge(store, _items(_art(), [_item("Watch latency.", ["E4"])]))
    record_knowledge(store, _items(_art(), [_item("Add jitter to TTLs.", ["E1"])]), kind="reprocess")
    assert search(store, "latency").hits == []  # the superseded item is hidden; the source has active items


def test_delete_source_removes_index_rows(store: LibraryStore) -> None:
    store.delete_source(SID)
    assert search(store, "redis").hits == []
    with closing(sqlite3.connect(store.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM evidence_fts WHERE source_id=?", (SID,)).fetchone()[0] == 0


# ---------------------------------------------------------------------- migration and reindex
def test_v1_library_upgrades_with_backup_and_indexes_existing_rows(tmp_path: Path) -> None:
    store = LibraryStore(tmp_path)
    store.import_artifact(_art(), storage_path=f"sources/reels/{SC}.json")
    with closing(sqlite3.connect(store.db_path)) as conn:  # simulate a library written by the LB-1 release
        conn.executescript(
            "DROP TABLE items_fts; DROP TABLE evidence_fts; DELETE FROM schema_migrations WHERE version>=2; "
            "DELETE FROM meta WHERE key IN ('fts_policy_version','fts_item_weights','normalization_version');"
        )
    upgraded = LibraryStore(tmp_path)
    assert upgraded.schema_version() == 3
    assert upgraded.backup_path(1).exists()
    assert search(upgraded, "redis").hits[0].source_id == SID


def test_normalization_version_change_rebuilds_the_index(store: LibraryStore) -> None:
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("DELETE FROM evidence_fts")
        conn.execute("UPDATE meta SET value='0' WHERE key='normalization_version'")
        conn.commit()
    assert search(LibraryStore(store.root), "redis").hits


def test_search_is_fast_enough_on_1000_sources(tmp_path: Path) -> None:
    s = LibraryStore(tmp_path)
    with s.transaction() as conn:
        for i in range(1000):
            code = f"P{i:010d}"
            s.import_artifact(_other(code, f"tarif {i} mercimek çorbası ve kırmızı biber"), storage_path=f"x/{code}.json", conn=conn)
    found = search(s, "mercimek corbasi", limit=10)
    assert len(found.hits) == 10 and found.elapsed_ms < 1000


# ---------------------------------------------------------------------- CLI
def test_cli_library_search_without_a_vault(tmp_path: Path, monkeypatch, capsys) -> None:
    lib = tmp_path / "lib"
    (lib / "sources" / "reels").mkdir(parents=True)
    shutil.copy(FIX / "v2_main.json", lib / "sources" / "reels" / f"{SC}.json")
    monkeypatch.delenv("REELS_WIKI_VAULT", raising=False)
    monkeypatch.setenv("REELS_WIKI_LIBRARY", str(lib))
    monkeypatch.chdir(tmp_path)
    assert main(["--json", "library", "import"]) == 0
    capsys.readouterr()
    assert main(["--json", "library", "search", "önbellek"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hits"][0]["source_id"] == SID and out["mode"] == "and"


def test_title_only_match_finds_the_source(tmp_path: Path) -> None:
    s = LibraryStore(tmp_path)
    art = _other("TITLE000001", "Work 25 minutes, rest 5.")
    art.title = "Pomodoro technique"
    s.import_artifact(art, storage_path="x.json")
    [hit] = search(s, "pomodoro").hits
    assert hit.kind == "source" and hit.title == "Pomodoro technique"
