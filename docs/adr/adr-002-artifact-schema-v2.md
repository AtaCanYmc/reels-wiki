# ADR-002: Artifact Schema V2, EvidenceSegment Contract, and Plugin Interfaces

- **Status**: Accepted
- **Date**: 2026-12-14
- **Milestone**: M3 (Extraction Engine V2)
- **Backlog IDs**: `RW-017`, `RW-019`, `RW-020`

## Context

In `0.1.x`, `RawReelArtifact` (`sources/reels/<shortcode>.json`) stored `caption`, `transcript`, and `visual_notes` as flat text strings without source timestamps or extraction policy metadata. Additionally, the extraction waterfall branched solely on caption length, which could miss technical spoken or visual content when a video carried a long promotional caption.

## Decision

1. **Timestamped `EvidenceSegment` Contract (`../../src/reels_wiki/core/models.py`, `../../src/reels_wiki/knowledge/evidence.py`)**:
   - Define `EvidenceSegment` with `id`, `source_type` (`caption`, `audio`, `visual`), optional `start_ms`/`end_ms`, `text`, optional `confidence`, and optional `language`.
   - Provide `parse_vtt_segments()` for WEBVTT/SRT cue parsing and `fuse_evidence()` for deduplicating and ordering multimodal segments.
2. **Backward-Compatible Artifact Schema V2 (`ARTIFACT_SCHEMA_V2 = 2`)**:
   - Extend `RawReelArtifact` with additive optional fields (`platform`, `extraction_mode`, `evidence`) while keeping `schema_version: 1` as the default for v1 compatibility and providing `upgrade_artifact_v2()` to promote any v1 artifact to schema v2.
3. **Multimodal Extraction Policies (`ExtractionConfig.mode`)**:
   - Support `fast`, `balanced` (default), `deep`, `offline`, and `custom` extraction modes in `extract_reel()`.
4. **Extractor & Provider Base Interface Contracts (`../../src/reels_wiki/extractors`, `../../src/reels_wiki/providers`)**:
   - Define `BaseExtractor`, `YtDlpExtractor`, `LocalMediaExtractor`, and `ExtractorRegistry` (`DEFAULT_EXTRACTORS`).
   - Expose canonical `BaseProvider` and `ProviderRegistry` (`DEFAULT_PROVIDERS`) wrapping `pipeline/synthesizer.py` for future third-party plugin entry points.

## Compatibility

- All v1 `sources/reels/<shortcode>.json` artifacts continue to load cleanly via `ConfigDict(extra="ignore")` and can be upgraded to v2 without re-downloading media.
- All existing `../../config.yaml` files remain valid because `extraction.mode` defaults to `"balanced"`.
