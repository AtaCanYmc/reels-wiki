"""Pydantic schemas: queue items, raw extraction artifacts, and the LLM synthesis contract."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_serializer, model_validator

ARTIFACT_SCHEMA_VERSION = 1
ARTIFACT_SCHEMA_V2 = 2
ARTIFACT_SCHEMA_V3 = 3
QUEUE_SCHEMA_VERSION = 1
QueueStatus = Literal["pending", "processing", "processed", "skipped", "failed", "dead_letter"]
EvidenceSourceType = Literal["caption", "audio", "visual"]
ExtractionMode = Literal["fast", "balanced", "deep", "offline", "custom"]
# Artifact V3 (AR-3). "subtitle" means subtitle cues whose VTT/SRT format was not recorded (legacy only);
# "requested" means a frame time that ffmpeg did not confirm.
EvidenceModality = Literal["metadata", "caption", "subtitle", "transcript", "ocr", "visual"]
TimingSource = Literal["none", "vtt", "srt", "subtitle", "whisper", "groq", "decoder_pts", "requested"]


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class QueueItem(BaseModel):
    """One line (state snapshot) of ``inbox/reels-queue.jsonl``. Latest line per shortcode wins."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int = QUEUE_SCHEMA_VERSION
    shortcode: str
    url: str
    source: str = "manual"
    status: QueueStatus = "pending"
    enqueued_at: str = Field(default_factory=utcnow_iso)
    updated_at: str = Field(default_factory=utcnow_iso)
    note_path: str | None = None
    skip_reason: str | None = None
    error: str | None = None
    attempts: int = 0


class SynthesisMetrics(BaseModel):
    """LLM usage and retry metrics recorded per synthesis run."""

    provider: str | None = None
    model: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    retries: int = 0
    # BYOK telemetry (optional, so artifacts written before it still load).
    task: str | None = None
    latency_ms: int = 0
    calls: int = 0
    # Redacted, one line per failed provider in the chain (a fallback that succeeded keeps the earlier errors).
    errors: list[str] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def _omit_empty_telemetry(self, handler):
        # Artifacts written without BYOK telemetry stay byte-identical to the format before it.
        data = handler(self)
        for key, empty in (("task", None), ("latency_ms", 0), ("calls", 0), ("errors", [])):
            if key in data and data[key] == empty:
                del data[key]
        return data


class EvidenceSegment(BaseModel):
    """Timestamped multimodal evidence unit extracted from caption, audio, or visual frames."""

    model_config = ConfigDict(extra="ignore")

    id: str
    source_type: EvidenceSourceType
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    text: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    language: str | None = None
    # Artifact V3 fields. Optional so V1 and V2 files load unchanged; never written in V2 output.
    modality: EvidenceModality | None = None
    timing_source: TimingSource | None = None
    frame_pts_ms: int | None = Field(default=None, ge=0)
    producer: str | None = None
    model: str | None = None
    model_revision: str | None = None
    speaker: str | None = None
    parent_ids: list[str] = Field(default_factory=list)
    legacy_id: str | None = None

    def format_timestamp(self) -> str | None:
        if self.start_ms is None:
            return None

        def _fmt(ms: int) -> str:
            total_s = max(ms, 0) // 1000
            mins, secs = divmod(total_s, 60)
            return f"{mins:02d}:{secs:02d}"

        if self.end_ms is not None and self.end_ms >= self.start_ms:
            return f"{_fmt(self.start_ms)} - {_fmt(self.end_ms)}"
        return _fmt(self.start_ms)


class ArtifactRun(BaseModel):
    """Which processing run produced an artifact (Artifact V3)."""

    model_config = ConfigDict(extra="ignore")

    run_id: str
    kind: Literal["extract", "reprocess", "migrate", "import"] = "extract"
    pipeline_version: str
    extraction_mode: ExtractionMode | None = None
    config_sha256: str | None = None
    stages: list[str] = Field(default_factory=list)


V3_ARTIFACT_FIELDS = frozenset({"source_id", "run"})
V3_EVIDENCE_FIELDS = frozenset(
    {"modality", "timing_source", "frame_pts_ms", "producer", "model", "model_revision", "speaker", "parent_ids", "legacy_id"}
)


class RawReelArtifact(BaseModel):
    """Everything extracted for a reel; stored at ``sources/reels/<shortcode>.json``."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int = ARTIFACT_SCHEMA_VERSION
    shortcode: str
    url: str
    platform: str | None = None
    extraction_mode: ExtractionMode = "balanced"
    creator: str | None = None
    title: str | None = None
    caption: str = ""
    duration: float | None = None
    upload_date: str | None = None
    subtitles: str = ""
    transcript: str = ""
    transcript_source: str = "none"  # none | subtitles | groq | faster-whisper
    visual_notes: str = ""
    evidence: list[EvidenceSegment] = Field(default_factory=list)
    steps_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    synthesis_metrics: SynthesisMetrics | None = None
    # Validated knowledge extraction (KN-1) for the library; never serialized into the artifact file.
    _knowledge: Any = PrivateAttr(default=None)
    # Studio S8: wall-clock milliseconds per pipeline stage; written to the library run, never to the artifact file.
    _stage_ms: dict[str, int] = PrivateAttr(default_factory=dict)

    @property
    def stage_ms(self) -> dict[str, int]:
        return self._stage_ms

    def record_stage(self, stage: str, ms: float) -> None:
        self._stage_ms[stage] = self._stage_ms.get(stage, 0) + max(0, round(ms))

    @property
    def knowledge(self) -> Any:
        return self._knowledge

    def attach_knowledge(self, result: Any) -> None:
        self._knowledge = result
    extracted_at: str = Field(default_factory=utcnow_iso)
    # Artifact V3 fields; excluded from V1/V2 output.
    source_id: str | None = None
    run: ArtifactRun | None = None

    def has_content(self) -> bool:
        return bool(
            (self.caption or "").strip()
            or (self.transcript or "").strip()
            or (self.visual_notes or "").strip()
            or any(seg.text.strip() for seg in self.evidence)
        )


class AtomicNoteSynthesis(BaseModel):
    """Structured-output contract for the synthesis LLM."""

    should_keep: bool = Field(description="False for entertainment/memes/thirst traps or content with no actionable insight.")
    skip_reason: str | None = Field(default=None, description="Concise reason when should_keep is false.")
    title: str = Field(default="", description="Clear, concise title (Turkish or technical English, matching the content).")
    slug: str = Field(default="", description="ASCII kebab-case filename slug.")
    target_folder: str = Field(default="", description="One of the vault's allowed folders.")
    tags: list[str] = Field(default_factory=list, description="Lowercase tags aligned with existing vault tags.")
    core_insight: str = Field(default="", description="2-4 sentences distilling the core idea, tool, workflow or mental model.")
    for_future_agent: list[str] = Field(
        default_factory=list,
        description="Bullets: constraints, architecture patterns, context for future AI agents.",
    )
    actionable_next_step: str = Field(default="", description="One concrete next action or experiment.")
    related_wikilinks: list[str] = Field(default_factory=list, description="Existing note names (no brackets).")

    @model_validator(mode="after")
    def _require_fields_when_kept(self) -> "AtomicNoteSynthesis":
        if self.should_keep:
            missing = [n for n in ("title", "core_insight") if not getattr(self, n).strip()]
            if missing:
                raise ValueError(f"should_keep is true but these fields are empty: {', '.join(missing)}")
        elif not (self.skip_reason or "").strip():
            self.skip_reason = "Not worth keeping (no reason given by model)"
        return self
