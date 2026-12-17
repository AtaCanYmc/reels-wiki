"""AR-3: Artifact V3 read-upgrade, deterministic evidence ids, versioned writing and rollback copies.

``fixtures/artifacts/v1_main.json`` and ``v2_main.json`` were written by the code on main before this change.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from reels_wiki.core.models import ARTIFACT_SCHEMA_V3, RawReelArtifact
from reels_wiki.core.text import normalize_for_id
from reels_wiki.knowledge.evidence import evidence_id, source_id_for, upgrade_artifact_v3
from reels_wiki.pipeline.extractor import artifact_backup_path, artifact_path, dump_artifact, load_artifact, save_artifact

FIX = Path(__file__).parent / "fixtures" / "artifacts"


def _load(name: str) -> RawReelArtifact:
    return RawReelArtifact.model_validate_json((FIX / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["v1_main.json", "v2_main.json"])
def test_write_version_2_is_byte_identical_to_main(name: str) -> None:
    assert dump_artifact(_load(name), 2) == (FIX / name).read_text(encoding="utf-8")


def test_v2_upgrade_keeps_every_segment_time_and_text() -> None:
    v2 = _load("v2_main.json")
    v3 = upgrade_artifact_v3(v2)
    assert v3.schema_version == ARTIFACT_SCHEMA_V3
    assert v3.source_id == "ig:DAbCdEfGhIj"
    assert [(s.source_type, s.start_ms, s.end_ms, s.text, s.language) for s in v3.evidence] == [
        (s.source_type, s.start_ms, s.end_ms, s.text, s.language) for s in v2.evidence
    ]
    assert [s.legacy_id for s in v3.evidence] == [s.id for s in v2.evidence]
    assert all(s.id.startswith("ev_") and len(s.id) == 35 for s in v3.evidence)
    by_legacy = {s.legacy_id: s for s in v3.evidence}
    assert by_legacy["cap-0001"].modality == "caption" and by_legacy["cap-0001"].timing_source == "none"
    assert by_legacy["aud-0001"].modality == "transcript" and by_legacy["aud-0001"].timing_source == "groq"
    assert by_legacy["vis-0001"].timing_source == "none"
    assert v3.run is not None and v3.run.kind == "migrate" and v3.run.pipeline_version == "legacy-v2"
    # flat fields untouched, so synthesis input does not change
    assert (v3.caption, v3.transcript, v3.visual_notes) == (v2.caption, v2.transcript, v2.visual_notes)
    assert v3.synthesis_metrics == v2.synthesis_metrics


def test_v1_upgrade_builds_evidence_from_flat_fields_without_inventing_times() -> None:
    v3 = upgrade_artifact_v3(_load("v1_main.json"))
    assert [s.modality for s in v3.evidence] == ["caption", "transcript", "visual"]
    assert all(s.start_ms is None and s.timing_source == "none" for s in v3.evidence)
    assert v3.run is not None and v3.run.pipeline_version == "legacy-v1"


def test_upgrade_is_deterministic_and_idempotent() -> None:
    a = upgrade_artifact_v3(_load("v2_main.json"))
    b = upgrade_artifact_v3(_load("v2_main.json"))
    assert a.model_dump() == b.model_dump()
    assert upgrade_artifact_v3(a).model_dump() == a.model_dump()


def test_evidence_id_ignores_case_whitespace_and_turkish_i_variants() -> None:
    sid = source_id_for("DAbCdEfGhIj")
    base = evidence_id(sid, "caption", "none", None, None, "İSTANBUL  ipucu")
    assert base == evidence_id(sid, "caption", "none", None, None, "istanbul ipucu.")
    assert base == evidence_id(sid, "caption", "none", None, None, "ıstanbul ipucu")
    assert base != evidence_id(sid, "caption", "none", 0, None, "istanbul ipucu")
    assert base != evidence_id("yt:x", "caption", "none", None, None, "istanbul ipucu")


def test_normalize_for_id() -> None:
    assert normalize_for_id("  KIRMIZI   Elma! ") == "kirmizi elma"
    assert normalize_for_id("Şişe") == "şişe"  # diacritics other than the dotted/dotless i are kept for ids


def test_source_ids() -> None:
    assert source_id_for("yt_abc") == "yt:abc"
    assert source_id_for("tt_123") == "tt:123"
    assert source_id_for("DAbCdEfGhIj") == "ig:DAbCdEfGhIj"


def test_v3_write_keeps_a_pre_v3_copy_once(tmp_path: Path) -> None:
    v2 = _load("v2_main.json")
    path = artifact_path(tmp_path, v2.shortcode)
    path.parent.mkdir(parents=True)
    original = (FIX / "v2_main.json").read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")

    save_artifact(tmp_path, v2, write_version=3)
    backup = artifact_backup_path(tmp_path, v2.shortcode, 2)
    assert backup.read_text(encoding="utf-8") == original
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["schema_version"] == 3 and stored["source_id"] == "ig:DAbCdEfGhIj"
    assert all("source_type" in e for e in stored["evidence"])  # kept so V2 readers still work

    save_artifact(tmp_path, v2, write_version=3)
    assert backup.read_text(encoding="utf-8") == original
    assert sorted(p.name for p in path.parent.glob("*.json")) == [path.name]  # backups stay out of the glob


def test_v2_readers_load_v3_files_and_rollback_writes_v2(tmp_path: Path) -> None:
    v2 = _load("v2_main.json")
    save_artifact(tmp_path, v2, write_version=3)
    loaded = load_artifact(tmp_path, v2.shortcode)
    assert loaded is not None and loaded.schema_version == 3

    save_artifact(tmp_path, loaded, write_version=2)
    data = json.loads(artifact_path(tmp_path, v2.shortcode).read_text(encoding="utf-8"))
    assert data["schema_version"] == 2
    assert "source_id" not in data and "run" not in data
    assert all("modality" not in e for e in data["evidence"])
    assert [e["text"] for e in data["evidence"]] == [s.text for s in v2.evidence]
