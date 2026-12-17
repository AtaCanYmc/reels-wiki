"""Artifact V3 transforms shared by processing and the library (AR-3). Pure functions over core models."""
from __future__ import annotations

import hashlib

from .. import __version__
from .models import ARTIFACT_SCHEMA_V3, ArtifactRun, EvidenceModality, EvidenceSegment, RawReelArtifact, TimingSource
from .text import normalize_for_id


def fuse_evidence(artifact: RawReelArtifact) -> list[EvidenceSegment]:
    """Build a deduplicated, time-ordered list of multimodal ``EvidenceSegment`` items for an artifact."""
    if artifact.evidence:
        seen: set[tuple[str, int | None, int | None, str]] = set()
        fused: list[EvidenceSegment] = []
        for seg in artifact.evidence:
            clean = seg.text.strip()
            if not clean:
                continue
            key = (seg.source_type, seg.start_ms, seg.end_ms, clean)
            if key in seen:
                continue
            seen.add(key)
            fused.append(seg.model_copy(update={"text": clean}))
        fused.sort(key=lambda s: (s.start_ms is None, s.start_ms or 0, s.id))
        return fused

    out: list[EvidenceSegment] = []
    if artifact.caption.strip():
        out.append(EvidenceSegment(id="cap-0001", source_type="caption", text=artifact.caption.strip()))
    if artifact.transcript.strip():
        out.append(EvidenceSegment(id="aud-0001", source_type="audio", text=artifact.transcript.strip()))
    if artifact.visual_notes.strip():
        out.append(EvidenceSegment(id="vis-0001", source_type="visual", text=artifact.visual_notes.strip()))
    return out


def source_id_for(shortcode: str) -> str:
    """Cross-platform source identity: ``ig:<code>``, ``yt:<id>``, ``tt:<id>``."""
    if shortcode.startswith("yt_"):
        return f"yt:{shortcode.removeprefix('yt_')}"
    if shortcode.startswith("tt_"):
        return f"tt:{shortcode.removeprefix('tt_')}"
    return f"ig:{shortcode}"


def _sha(*parts: object) -> str:
    return hashlib.sha256("\x1f".join("" if p is None else str(p) for p in parts).encode("utf-8")).hexdigest()


def evidence_id(source_id: str, modality: str, timing_source: str, start_ms: int | None, end_ms: int | None, text: str) -> str:
    """Deterministic ``ev_`` id: the same segment from a rerun gets the same id."""
    return "ev_" + _sha(source_id, modality, timing_source, start_ms, end_ms, normalize_for_id(text))[:32]


def _legacy_modality(seg: EvidenceSegment, artifact: RawReelArtifact) -> EvidenceModality:
    if seg.source_type == "caption":
        return "caption"
    if seg.source_type == "visual":
        return "visual"
    return "subtitle" if artifact.transcript_source == "subtitles" else "transcript"


def _legacy_timing(seg: EvidenceSegment, artifact: RawReelArtifact) -> TimingSource:
    if seg.start_ms is None:
        return "none"
    if seg.source_type == "visual":
        return "requested"
    legacy: dict[str, TimingSource] = {"subtitles": "subtitle", "groq": "groq", "faster-whisper": "whisper"}
    return legacy.get(artifact.transcript_source, "none")


def upgrade_artifact_v3(artifact: RawReelArtifact) -> RawReelArtifact:
    """Return a V3 copy. Idempotent: segments, times and text are kept; ids become deterministic ``ev_`` ids.

    The previous id moves to ``legacy_id``. Modality and timing source are inferred only where the
    artifact records them; times are never invented. An artifact without a run gets a synthetic
    ``migrate`` run with a deterministic id.
    """
    if artifact.schema_version >= ARTIFACT_SCHEMA_V3 and artifact.source_id and artifact.run:
        return artifact
    sid = artifact.source_id or source_id_for(artifact.shortcode)
    base = artifact.evidence or fuse_evidence(artifact)
    upgraded: list[EvidenceSegment] = []
    for seg in base:
        modality = seg.modality or _legacy_modality(seg, artifact)
        timing = seg.timing_source or _legacy_timing(seg, artifact)
        new_id = evidence_id(sid, modality, timing, seg.start_ms, seg.end_ms, seg.text)
        upgraded.append(
            seg.model_copy(
                update={
                    "id": new_id,
                    "legacy_id": seg.legacy_id or (seg.id if seg.id != new_id else None),
                    "modality": modality,
                    "timing_source": timing,
                }
            )
        )
    run = artifact.run or ArtifactRun(
        run_id="run_" + _sha(sid, "migrate", artifact.extracted_at)[:26],
        kind="migrate",
        pipeline_version=f"legacy-v{artifact.schema_version}",
        extraction_mode=artifact.extraction_mode,
        stages=list(artifact.steps_used),
    )
    return artifact.model_copy(update={"schema_version": ARTIFACT_SCHEMA_V3, "source_id": sid, "run": run, "evidence": upgraded})


def new_extract_run(artifact: RawReelArtifact, run_id: str) -> ArtifactRun:
    return ArtifactRun(
        run_id=run_id,
        kind="extract",
        pipeline_version=__version__,
        extraction_mode=artifact.extraction_mode,
        stages=list(artifact.steps_used),
    )
