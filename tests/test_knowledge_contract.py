"""KN-1: evidence-id extraction contract, validation, rejection log, reprocessing rules and reviews."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from reels_wiki.core.config import Config, LibraryConfig, SynthesisConfig
from reels_wiki.core.knowledge import KnowledgeExtraction, KnowledgeResult
from reels_wiki.core.models import RawReelArtifact
from reels_wiki.knowledge.extraction import build_evidence_window, finalize, to_atomic_note, validate_chunk
from reels_wiki.library.items import items_for, record_knowledge, rejections_for_run, review_item
from reels_wiki.library.store import LibraryError, LibraryStore
from reels_wiki.pipeline import synthesizer
from reels_wiki.pipeline.library_sync import commit_artifact
from reels_wiki.pipeline.synthesizer import synthesize
from reels_wiki.vault.context import VaultContext

FIX = Path(__file__).parent / "fixtures" / "artifacts"
SC = "DAbCdEfGhIj"
SID = f"ig:{SC}"
# Evidence of v2_main.json as the model sees it:
# E1 [caption] Redis önbellek ipucu: TTL'e jitter ekle.
# E2 [transcript 00:00-00:02] Sıcak anahtarlar
# E3 [transcript 00:02-00:05] aynı anda düşer.
# E4 [visual] redis-cli --latency


def _art() -> RawReelArtifact:
    return RawReelArtifact.model_validate_json((FIX / "v2_main.json").read_text(encoding="utf-8"))


def _item(statement: str, refs: list[str], kind: str = "technique", **extra) -> dict:
    return {"kind": kind, "assertion": "instruction", "title": statement[:40], "statement": statement,
            "evidence_refs": refs, **extra}


def _response(items: list[dict], keep: bool = True) -> dict:
    return {"contract_version": 1, "keep": keep, "summary": {"text": "Redis TTL jitter.", "evidence_refs": ["E1"]},
            "items": items, "next_step": {"text": "Add jitter to TTLs.", "evidence_refs": ["E1"]}}


def _validate(raw: dict, art: RawReelArtifact | None = None, budget: int = 12000) -> KnowledgeResult:
    window = build_evidence_window(art or _art(), budget)
    result = KnowledgeResult(source_id=window.source_id)
    validate_chunk(raw, window.chunks[0], window, result)
    return finalize(result)


# ---------------------------------------------------------------------- contract
@pytest.mark.parametrize("field", ["quote", "timestamp", "url", "start_ms"])
def test_contract_forbids_quotes_timestamps_and_urls(field: str) -> None:
    raw = _response([_item("Add jitter to TTLs.", ["E1"], **{field: "x"})])
    with pytest.raises(ValidationError):
        KnowledgeExtraction.model_validate(raw)


def test_aliases_map_to_stored_evidence_ids() -> None:
    window = build_evidence_window(_art(), 12000)
    v3_ids = [s.id for s in window.all_ids.values()]
    assert list(window.chunks[0].aliases) == ["E1", "E2", "E3", "E4"]
    assert list(window.chunks[0].aliases.values()) == v3_ids
    assert all(i.startswith("ev_") for i in v3_ids)
    assert "00:00-00:02" in window.chunks[0].render()


def test_kept_item_cites_existing_ids_only() -> None:
    result = _validate(_response([_item("Hot keys expire together; add jitter to the TTL.", ["E1", "E2", "E3"])]))
    assert len(result.items) == 1 and not result.rejections
    window = build_evidence_window(_art(), 12000)
    assert set(result.items[0].evidence_ids) <= set(window.all_ids)


@pytest.mark.parametrize(
    ("refs", "reason"),
    [(["E9"], "unknown_evidence"), (["ev_invented"], "unknown_evidence"), ([], "no_evidence")],
)
def test_bad_references_are_rejected_and_logged(refs: list[str], reason: str) -> None:
    result = _validate(_response([_item("Add jitter.", refs), _item("Watch latency with redis-cli.", ["E4"])]))
    assert [i.statement for i in result.items] == ["Watch latency with redis-cli."]
    assert [(r.candidate_index, r.reason) for r in result.rejections] == [(0, reason)]
    assert result.rejections[0].payload["evidence_refs"] == refs


def test_alias_from_another_chunk_is_out_of_chunk() -> None:
    window = build_evidence_window(_art(), 60)  # one segment per chunk
    assert len(window.chunks) == 4
    result = KnowledgeResult(source_id=window.source_id)
    # chunk 0 has only E1; E2 exists in no chunk because aliases restart, so use an alias owned elsewhere
    window.chunks[1].aliases["E7"] = window.chunks[1].aliases.pop("E1")
    validate_chunk(_response([_item("Hot keys fall together.", ["E7"])]), window.chunks[0], window, result)
    assert [r.reason for r in result.rejections] == ["out_of_chunk"]


def test_empty_statement_and_limits() -> None:
    many_tags = [f"t{i}" for i in range(7)]
    result = _validate(_response([_item("   ", ["E1"]), _item("Add jitter.", ["E1"], tags=many_tags)]))
    assert [r.reason for r in result.rejections] == ["empty_statement", "over_limit"]
    assert result.needs_review  # the model kept the source but nothing survived


def test_unsupported_numbers_and_times_need_review() -> None:
    result = _validate(_response([
        _item("Add 30 percent jitter to TTLs.", ["E1"]),
        _item("At 01:30 the keys expire.", ["E2"]),
        _item("Add jitter to TTLs.", ["E1"]),
    ]))
    lifecycles = [i.lifecycle for i in result.items]
    assert lifecycles == ["needs_review", "needs_review", "active"]
    assert [r.reason for r in result.rejections] == ["unsupported_number", "unsupported_timestamp"]


def test_duplicate_items_merge_references() -> None:
    a = _item("Add jitter to TTLs.", ["E1"])
    result = _validate(_response([a, dict(a)]))
    assert len(result.items) == 1
    assert [r.reason for r in result.rejections] == ["duplicate"]


def test_item_ids_are_deterministic_and_turkish_safe() -> None:
    first = _validate(_response([_item("SICAK ANAHTARLAR aynı anda düşer.", ["E3", "E2"])])).items[0].item_id
    again = _validate(_response([_item("  sıcak anahtarlar aynı anda düşer ", ["E2", "E3"])])).items[0].item_id
    assert first == again
    assert first.startswith("ki_") and len(first) == 35
    other = _validate(_response([_item("Sıcak anahtarlar aynı anda düşer.", ["E2", "E3"], kind="fact")])).items[0].item_id
    assert other != first


def test_skip_is_kept_as_skip() -> None:
    result = _validate({"contract_version": 1, "keep": False, "skip_reason": "meme", "items": []})
    note = to_atomic_note(result)
    assert note.should_keep is False and note.skip_reason == "meme"


def test_adapter_builds_atomic_note() -> None:
    result = _validate(_response([
        _item("Add jitter to TTLs.", ["E1"], entities=[{"name": "Redis", "type": "tool"}], tags=["#Redis"]),
        _item("Redis caches values.", ["E1"], kind="concept"),
    ]))
    note = to_atomic_note(result)
    assert note.should_keep and note.title == "Add jitter to TTLs."
    assert note.core_insight == "Redis TTL jitter."
    assert note.for_future_agent == ["Add jitter to TTLs."]
    assert note.actionable_next_step == "Add jitter to TTLs."
    assert note.tags == ["redis"] and note.related_wikilinks == ["Redis"]


# ---------------------------------------------------------------------- synthesizer integration
@pytest.fixture
def ctx(tmp_path: Path) -> VaultContext:
    (tmp_path / "_CLAUDE.md").write_text("Folders: `ideas/`, `tools/`.", encoding="utf-8")
    (tmp_path / "ideas").mkdir()
    return VaultContext.load(tmp_path)


def _cfg(tmp_path: Path, **synth) -> Config:
    return Config(vault_path=tmp_path, groq_api_key="k", gemini_api_key="k",
                  synthesis=SynthesisConfig(contract="knowledge", **synth), library=LibraryConfig(enabled=True))


def test_synthesize_knowledge_mode_returns_atomic_note_and_attaches_result(tmp_path, ctx, monkeypatch) -> None:
    prompts: list[tuple[str, str]] = []

    def fake(system: str, user: str, cfg: Config) -> str:
        prompts.append((system, user))
        return json.dumps(_response([_item("Add jitter to TTLs.", ["E1"])]))

    monkeypatch.setitem(synthesizer.PROVIDERS, "groq", fake)
    art = _art()
    note = synthesize(art, ctx, _cfg(tmp_path))
    assert note.should_keep and note.target_folder == ctx.default_folder and note.slug
    assert art.knowledge is not None and len(art.knowledge.items) == 1
    assert "E1 [caption]" in prompts[0][1] and "Cite evidence ONLY by the aliases" in prompts[0][0]
    assert "knowledge" not in art.model_dump()  # never written into the artifact file


def test_contract_violation_is_repaired_then_accepted(tmp_path, ctx, monkeypatch) -> None:
    replies = [json.dumps(_response([_item("x", ["E1"], quote="copied text")])), json.dumps(_response([_item("Add jitter.", ["E1"])]))]
    users: list[str] = []

    def fake(system: str, user: str, cfg: Config) -> str:
        users.append(user)
        return replies.pop(0)

    monkeypatch.setitem(synthesizer.PROVIDERS, "groq", fake)
    art = _art()
    synthesize(art, ctx, _cfg(tmp_path))
    assert "previous reply was invalid" in users[1]
    assert art.synthesis_metrics is not None and art.synthesis_metrics.retries == 1


def test_long_sources_are_sent_in_chunks(tmp_path, ctx, monkeypatch) -> None:
    seen: list[str] = []

    def fake(system: str, user: str, cfg: Config) -> str:
        seen.append(user)
        return json.dumps(_response([_item(f"Point {len(seen)} about caching.", ["E1"])]))

    monkeypatch.setitem(synthesizer.PROVIDERS, "groq", fake)
    art = RawReelArtifact(shortcode=SC, url=f"https://www.instagram.com/reel/{SC}/", caption="cache " * 150,
                          visual_notes="latency " * 110)
    synthesize(art, ctx, _cfg(tmp_path, max_input_chars=1000))
    assert len(seen) == 2 and all("E1 [" in u and "E2 [" not in u for u in seen)
    assert "part: 2 of 2" in seen[1]
    assert art.knowledge is not None and len(art.knowledge.items) == 2


# ---------------------------------------------------------------------- library: record, reprocess, review
def _recorded(tmp_path: Path, items: list[dict]) -> tuple[LibraryStore, dict]:
    store = LibraryStore(tmp_path)
    art = _art()
    store.import_artifact(art, storage_path=f"sources/reels/{SC}.json", job_shortcode=SC)
    return store, record_knowledge(store, _validate(_response(items), art))


def test_record_resolves_excerpts_and_times_from_evidence(tmp_path: Path) -> None:
    store, summary = _recorded(tmp_path, [_item("Hot keys fall together.", ["E2", "E3"], entities=[{"name": "Redis", "type": "tool"}])])
    assert summary["created"] == 1
    [item] = items_for(store, SID)
    assert [c["excerpt"] for c in item["citations"]] == ["Sıcak anahtarlar", "aynı anda düşer."]
    assert [(c["start_ms"], c["end_ms"]) for c in item["citations"]] == [(0, 2480), (2480, 5120)]
    assert item["citations"][0]["deep_link"] is None  # Instagram: time shown, no deep link
    assert item["entities"][0]["name"] == "Redis"


def test_rejections_are_logged_per_run(tmp_path: Path) -> None:
    _store, summary = _recorded(tmp_path, [_item("Add jitter.", ["E9"]), _item("Add jitter to TTLs.", ["E1"])])
    rows = rejections_for_run(LibraryStore(tmp_path), summary["run_id"])
    assert [(r["candidate_index"], r["reason"]) for r in rows] == [(0, "unknown_evidence")]


def test_reprocess_updates_same_ids_and_supersedes_the_rest(tmp_path: Path) -> None:
    store, _ = _recorded(tmp_path, [_item("Add jitter to TTLs.", ["E1"]), _item("Watch latency.", ["E4"])])
    again = record_knowledge(store, _validate(_response([_item("Add jitter to TTLs.", ["E1"])])), kind="reprocess")
    assert (again["updated"], again["created"], again["superseded"]) == (1, 0, 1)
    assert [i["statement"] for i in items_for(store, SID)] == ["Add jitter to TTLs."]
    assert len(items_for(store, SID, include_inactive=True)) == 2


def test_user_edits_survive_reprocessing(tmp_path: Path) -> None:
    store, _ = _recorded(tmp_path, [_item("Add jitter to TTLs.", ["E1"]), _item("Watch latency.", ["E4"])])
    edited_id, rejected_id = (i["item_id"] for i in items_for(store, SID))
    review_item(store, edited_id, "edit", {"statement": "Add 10-20% jitter to every TTL.", "tags": ["redis"]})
    review_item(store, rejected_id, "reject")
    # the model now words it differently: a new id whose evidence overlaps the edited item
    out = record_knowledge(store, _validate(_response([_item("Randomize TTLs with jitter.", ["E1"])])), kind="reprocess")
    assert out["superseded"] == 0 and out["needs_review"] == 1
    items = {i["item_id"]: i for i in items_for(store, SID)}
    assert items[edited_id]["statement"] == "Add 10-20% jitter to every TTL." and items[edited_id]["review_status"] == "edited"
    assert items[edited_id]["lifecycle"] == "active" and items[edited_id]["edited_fields"] == ["statement", "tags"]
    assert items[rejected_id]["review_status"] == "rejected"
    [new] = [i for i in items.values() if i["item_id"] not in (edited_id, rejected_id)]
    assert new["lifecycle"] == "needs_review" and new["superseded_by"] == edited_id
    with closing(sqlite3.connect(store.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM item_overrides").fetchone()[0] == 1
        actions = [r[0] for r in conn.execute("SELECT action FROM reviews ORDER BY created_at, rowid")]
    assert actions == ["edit", "reject"]


def test_review_rejects_unknown_fields_and_restore_clears_edits(tmp_path: Path) -> None:
    store, _ = _recorded(tmp_path, [_item("Add jitter to TTLs.", ["E1"])])
    [item] = items_for(store, SID)
    with pytest.raises(ValueError):
        review_item(store, item["item_id"], "edit", {"evidence_ids": ["x"]})
    review_item(store, item["item_id"], "edit", {"title": "Mine"})
    after = review_item(store, item["item_id"], "restore")
    assert after["review_status"] == "unreviewed" and after["overrides"] == {}
    assert items_for(store, SID)[0]["title"] == "Add jitter to TTLs."


def test_record_refuses_evidence_that_is_not_stored(tmp_path: Path) -> None:
    store = LibraryStore(tmp_path)
    with pytest.raises(LibraryError):
        record_knowledge(store, _validate(_response([_item("Add jitter.", ["E1"])])))


def test_commit_artifact_records_attached_knowledge(tmp_path: Path) -> None:
    art = _art()
    art.attach_knowledge(_validate(_response([_item("Add jitter to TTLs.", ["E1"])]), art))
    from reels_wiki.pipeline.extractor import save_artifact

    save_artifact(tmp_path, art)
    res = commit_artifact(tmp_path, art)
    assert res["knowledge"]["created"] == 1
    assert len(items_for(LibraryStore(tmp_path), SID)) == 1
