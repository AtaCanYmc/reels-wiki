"""Timestamped EvidenceSegment parsing, multimodal fusion, and Artifact Schema V2 upgrades."""
from __future__ import annotations

import re

from ..core.models import ARTIFACT_SCHEMA_V2, EvidenceSegment, RawReelArtifact

_CUE_TIME_RE = re.compile(
    r"^\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
)
_TAG_RE = re.compile(r"<[^>]+>")


def _to_ms(hours: str | None, minutes: str, seconds: str, millis: str) -> int:
    h = int(hours) if hours else 0
    return ((h * 3600) + (int(minutes) * 60) + int(seconds)) * 1000 + int(millis)


def parse_vtt_segments(raw_vtt: str, *, language: str | None = None) -> list[EvidenceSegment]:
    """Parse WEBVTT or SRT cues into timestamped audio ``EvidenceSegment`` objects."""
    if not raw_vtt or not raw_vtt.strip():
        return []
    segments: list[EvidenceSegment] = []
    lines = raw_vtt.splitlines()
    idx = 0
    counter = 1
    while idx < len(lines):
        m = _CUE_TIME_RE.match(lines[idx])
        if not m:
            idx += 1
            continue
        start_ms = _to_ms(m.group(1), m.group(2), m.group(3), m.group(4))
        end_ms = _to_ms(m.group(5), m.group(6), m.group(7), m.group(8))
        idx += 1
        cue_lines: list[str] = []
        while idx < len(lines) and lines[idx].strip():
            cleaned = _TAG_RE.sub("", lines[idx]).strip()
            if cleaned:
                cue_lines.append(cleaned)
            idx += 1
        text = " ".join(cue_lines).strip()
        if not text:
            continue
        if segments and segments[-1].text == text:
            segments[-1] = segments[-1].model_copy(update={"end_ms": max(segments[-1].end_ms or end_ms, end_ms)})
            continue
        segments.append(
            EvidenceSegment(
                id=f"aud-{counter:04d}",
                source_type="audio",
                start_ms=start_ms,
                end_ms=end_ms,
                text=text,
                language=language,
            )
        )
        counter += 1
    return segments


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


def upgrade_artifact_v2(artifact: RawReelArtifact) -> RawReelArtifact:
    """Return a copy of ``artifact`` upgraded to Artifact Schema V2 with fused evidence segments."""
    return artifact.model_copy(
        update={
            "schema_version": ARTIFACT_SCHEMA_V2,
            "evidence": fuse_evidence(artifact),
        }
    )


def format_evidence_markdown(segments: list[EvidenceSegment], *, max_segments: int = 12) -> str:
    """Render evidence segments as a concise Markdown bullet list."""
    lines: list[str] = []
    for seg in segments[: max(max_segments, 1)]:
        ts = seg.format_timestamp()
        prefix = f"[{ts} | {seg.source_type}]" if ts else f"[{seg.source_type}]"
        lines.append(f"- {prefix} {seg.text}")
    return "\n".join(lines)
