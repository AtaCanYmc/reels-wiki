# Architecture

`reels-wiki` is a local-first knowledge engine for content saved from social platforms. It captures URLs into a SQLite queue (`sources/.reels_queue.sqlite`), extracts evidence from metadata, captions, audio and frames with configurable extraction modes (`fast`, `balanced`, `deep`, `offline`, `custom`), synthesizes notes with an LLM, and writes plain Markdown. Obsidian is an optional integration: any Markdown folder works, and capture runs with no vault at all when only `library_path` is set (see [Configuration](configuration.md#library-path-library_path)).

## Layers

The package is organized in four layers. Dependencies point one way only, from integrations toward the core.

| Layer | Responsibility | Modules |
| :--- | :--- | :--- |
| Capture | Platform URLs, ingestion and the job queue | `ingestion/`, `storage/sqlite_queue.py` |
| Processing | Metadata, transcription, frame vision, evidence and synthesis | `pipeline/extractor.py`, `pipeline/synthesizer.py`, `extractors/`, `providers/`, `knowledge/`, `prompts/` |
| Knowledge | Local library database of sources, captures, artifacts and evidence | `library/` (experimental, behind `library.enabled`) |
| Integration | Markdown and Obsidian notes, CLI, HTTP API, MCP, Telegram, browser extension, Obsidian plugin | `vault/`, `interfaces/`, `extension/`, `obsidian-plugin/` |

`core/` is a shared kernel (config, models, Artifact V3 transforms, egress guard) that imports nothing else from the package. `pipeline/runner.py`, `pipeline/lease.py` and `pipeline/library_sync.py` orchestrate the layers and may not import integrations.

`tests/test_architecture_boundaries.py` enforces these rules on every CI run. Three known exceptions remain and the list may only shrink: the runner still imports `vault.context` and `vault.writer` (removed by the Markdown exporter, AR-6), and the synthesizer still reads `vault.context` (removed by the vault-agnostic extraction contract, AR-4). See [ROADMAP.md](../ROADMAP.md), Product direction and architecture.

## Data Flow

![reels-wiki Core Pipeline Architecture](../assets/architecture-diagram.svg)

## Storage Layout

Engine state lives under `library_path`; notes live under `vault_path`. `library_path` defaults to `vault_path`, so existing setups keep every file where it was.

| Path | Under | Purpose |
| :--- | :--- | :--- |
| `sources/.reels_queue.sqlite` | `library_path` | Authoritative SQLite queue (WAL, dead-letter queue, event history; fenced leases with `queue.fencing`) |
| `sources/.reels_queue.sqlite.bak-v1` | `library_path` | Backup of a v1 queue, written once before the additive schema v2 migration |
| `inbox/reels-queue.jsonl` | `library_path` | Append-only JSONL mirror and portable export of queued URLs |
| `sources/.reels_index.json` | `library_path` | Shortcode-keyed state index (`pending`, `processing`, `processed`, `skipped`, `failed`, `dead_letter`) |
| `sources/reels/<code>.json` | `library_path` | Extracted artifact: metadata, caption, transcript, vision notes and evidence segments |
| `sources/reels/.versions/<code>.v<n>.json` | `library_path` | Copy of a pre-V3 artifact, written on its first Artifact V3 write |
| `sources/library.sqlite` | `library_path` | Knowledge Library database, only with `library.enabled: true` (experimental) |
| `<folder>/<slug>.md` | `vault_path` | Synthesized atomic Markdown note with YAML frontmatter |
| `_index.md` | `vault_path` | Idempotent vault index updated on each kept note |
| `_log.md` | `vault_path` | Append-only processing log |
| `_CLAUDE.md` | `vault_path` | Vault-level conventions, allowed folders, and tag rules |

## Design Guarantees

- **Multi-Platform ID Deduplication**: Instagram `/reel/`, `/reels/`, `/p/`, `/tv/`, and `/share/...` URLs normalize to 11-character shortcodes, YouTube Shorts normalize to `yt_<id>`, and TikTok video URLs normalize to `tt_<id>` (`https://www.tiktok.com/@_/video/<id>`).
- **Frozen v1 Contracts**: `sources/reels/<code>.json`, `inbox/reels-queue.jsonl`, and `config.yaml` carry `schema_version: 1` with backward/forward-compatible `extra="ignore"` loading for persisted queue and artifact data. Artifact V2 is experimental and Artifact V3 is opt-in; both load v1 files. See [Migration Policy](migration.md).
- **No Media Stored**: Downloaded audio and video frames are deleted after extraction; only `sources/reels/<code>.json` persists.
- **Re-synthesizable Artifacts**: `reels-sync reprocess` re-runs LLM synthesis from `sources/reels/<code>.json` without re-downloading media.
- **Shared Process & Reprocess Lock**: Both `process` and `reprocess` acquire `inbox/.reels-process.lock` so concurrent CLI, MCP, and HTTP runs cannot corrupt artifacts, queue state, or vault notes. Without fencing, jobs left in `processing` by a crashed run return to `pending` at the start of the next run.
- **Fenced Leases (opt-in)**: With `queue.fencing: true`, the runner and `reprocess` claim each job under a fencing token, renew the lease with a heartbeat, and every status write is refused once another worker has taken the job over. Transient errors (network, timeout, rate limit, 5xx) are retried with exponential backoff and jitter before the job moves to `dead_letter`. Off by default for one release.
- **User-Content Preservation**: Generated note bodies are wrapped in `<!-- reels-wiki:generated:start -->` and `<!-- reels-wiki:generated:end -->` markers. Human-authored Markdown outside those markers is preserved verbatim across `reprocess` runs.
- **Local HTTP Security**: `reels-sync serve` enforces token authentication by default (auto-generating a loopback session token when `REELS_WIKI_HTTP_TOKEN` is unset), validates `Host` headers against DNS rebinding, enforces an explicit `Origin` allowlist, and redacts secrets from error payloads.
- **Egress Guard**: Subtitle and image URLs taken from remote metadata are fetched only when every resolved address is globally routable, checked again on each redirect hop, with response bodies size-capped (`core/egress.py`). DNS rebinding between the check and the connection is not yet covered.
- **Timed Evidence (opt-in)**: With `extraction.timed_segments: true`, subtitle cue times, Whisper segment times and per-frame vision notes (with ffmpeg decoder timestamps) are kept as timed `EvidenceSegment` entries instead of being flattened. Caption evidence and anything without a known time keep null timestamps; times are never invented.
- **Multimodal Evidence & Plugin Contracts**: `extract_reel()` honors `extraction.mode` and populates `EvidenceSegment` entries via `reels_wiki.knowledge.fuse_evidence()`. `BaseExtractor` (`reels_wiki.extractors`) and `BaseProvider` (`reels_wiki.providers`) registries exist but are not yet the runner's execution path (M3).
- **Derived Library**: The Knowledge Library database is rebuilt from artifacts (`reels-sync library import`). A library write failure is logged as a warning and never fails a job.

## Examples

### Stored Raw Artifact (`sources/reels/ABC12345678.json`)

```json
{
  "schema_version": 1,
  "shortcode": "ABC12345678",
  "url": "https://www.instagram.com/reel/ABC12345678/",
  "creator": "example_creator",
  "caption": "Three habits for local-first note taking.",
  "transcript": "Keep raw sources separate from synthesized atomic notes...",
  "visual_notes": "",
  "steps_used": ["metadata", "whisper:groq"]
}
```

### Synthesized Atomic Note (`ideas/local-first-note-taking.md`)

```markdown
---
title: Local-First Note Taking
source_url: https://www.instagram.com/reel/ABC12345678/
shortcode: ABC12345678
tags: [pkm, obsidian]
status: inbox
created: 2026-11-24
---

Separate raw captured sources from synthesized atomic notes so prompts can evolve without re-downloading media.
```

