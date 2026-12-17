"""KN-2: numbers, clock times and URLs absent from the cited evidence are flagged for review."""
from __future__ import annotations

import pytest

from reels_wiki.core.knowledge import KnowledgeResult
from reels_wiki.core.models import EvidenceSegment, RawReelArtifact
from reels_wiki.knowledge.extraction import build_evidence_window, finalize, validate_chunk
from reels_wiki.knowledge.guards import unsupported_reasons
from reels_wiki.library.items import record_knowledge, rejections_for_run
from reels_wiki.library.store import LibraryStore


def _seg(text: str) -> EvidenceSegment:
    return EvidenceSegment(id="x", source_type="caption", text=text)


@pytest.mark.parametrize(
    ("statement", "evidence", "reasons"),
    [
        ("Costs 1,000 TL a month.", "Ayda 1.000 TL", []),
        ("Costs 1200 TL.", "Ayda 1.000 TL", ["unsupported_number"]),
        ("Starts at 09:30.", "09:30'da başlıyor", []),
        ("Starts at 10:00.", "09:30'da başlıyor", ["unsupported_timestamp"]),
        ("See raycast.com for the app.", "Link: https://www.raycast.com/", []),
        ("Download from https://raycast.com/pro/free", "raycast.com", ["unsupported_url"]),
        ("Try example.io today.", "no links here", ["unsupported_url"]),
        ("Use v2 of the tool at 10:00 from evil.dev", "nothing", ["unsupported_timestamp", "unsupported_number", "unsupported_url"]),
        ("No numbers, no links.", "nothing", []),
    ],
)
def test_unsupported_reasons(statement: str, evidence: str, reasons: list[str]) -> None:
    assert unsupported_reasons([statement], [_seg(evidence)]) == reasons


def test_details_are_checked_too() -> None:
    assert unsupported_reasons(["Fine.", "Costs 99 USD"], [_seg("free")]) == ["unsupported_number"]


def _art() -> RawReelArtifact:
    return RawReelArtifact(
        shortcode="GUARD000001", url="https://www.instagram.com/reel/GUARD000001/",
        caption="Raycast is free; pro costs 8 USD. Site: raycast.com",
        evidence=[EvidenceSegment(id="cap-0001", source_type="caption", text="Raycast is free; pro costs 8 USD. Site: raycast.com")],
    )


def test_flagged_items_are_kept_for_review_and_logged(tmp_path) -> None:
    art = _art()
    window = build_evidence_window(art, 12000)
    result = KnowledgeResult(source_id=window.source_id)
    items = [
        {"kind": "product", "assertion": "source_claim", "title": "Raycast", "statement": "Raycast Pro costs 8 USD at raycast.com.",
         "evidence_refs": ["E1"]},
        {"kind": "product", "assertion": "source_claim", "title": "Raycast Teams", "statement": "Teams costs 12 USD.",
         "details": "See raycast.com/teams", "evidence_refs": ["E1"]},
    ]
    validate_chunk({"contract_version": 1, "keep": True, "items": items}, window.chunks[0], window, result)
    finalize(result)
    assert [i.lifecycle for i in result.items] == ["active", "needs_review"]
    assert [r.reason for r in result.rejections] == ["unsupported_number", "unsupported_url"]

    store = LibraryStore(tmp_path)
    store.import_artifact(art, storage_path="sources/reels/GUARD000001.json")
    run = record_knowledge(store, result)
    assert [r["reason"] for r in rejections_for_run(store, run["run_id"])] == ["unsupported_number", "unsupported_url"]
    assert run["needs_review"] == 1
