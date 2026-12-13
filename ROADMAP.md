# Roadmap

Product and engineering milestones for `reels-wiki`, an open-source, local-first Social Media Knowledge Engine that turns saved short-form and long-form videos into searchable, connected, evidence-backed Markdown notes.

## Product Direction

`reels-wiki` is architected as a modular monolith backed by local SQLite storage, pluggable media/LLM providers, and plain-text Markdown vaults.

- **Local-first vs. offline**: All vault files, queue state, and search indexes live on the user's machine. Fetching new social media URLs requires network access. Reprocessing stored `sources/reels/*.json` artifacts, local transcription (`faster-whisper`), and local synthesis (`ollama`) run completely offline.
- **Milestone decoupling**: Upcoming work is tracked by engineering milestones (`M1` through `M7`) rather than speculative SemVer tags. Published releases are managed by `release-please` and must match across `pyproject.toml`, `src/reels_wiki/__init__.py`, `.release-please-manifest.json`, `extension/manifest.json`, and `obsidian-plugin/manifest.json`.

## Milestone Overview

| Milestone | Priority | Focus | Status |
| :--- | :--- | :--- | :--- |
| `Baseline (0.1.x)` | - | Core 3-stage pipeline, 6 interfaces, frozen v1 contracts, local search, Obsidian plugin | Shipped |
| `M1` | P0 | Foundation, repository rename cleanup, release parity, packaging extras, cross-platform CI | Next |
| `M2` | P0 | Local HTTP security hardening, SQLite Queue Engine V2, process/reprocess locking, vault safety | Planned |
| `M3` | P0 | Extraction Engine V2, multimodal policies, timestamped evidence segments, long-form chunking | Planned |
| `M4` | P1 | Knowledge Synthesis V2, hallucination validator, Concept Intelligence Engine, 200-sample benchmark | Planned |
| `M5` | P1 | `reels-wiki Studio` dashboard, built-in watch daemon, multi-vault profiles, 60-second onboarding | Planned |
| `M6` | P1 | Ask Your Reels (hybrid RAG with citations), smart review, flashcards, and spaced repetition | Planned |
| `M7` | P1/P2 | Obsidian Community Store, browser stores, Python plugin entry points, graph export, interactive demo | Future |

## Shipped Baseline (`0.1.x`)

Capabilities currently implemented and verified in the `0.1.x` release line:

- **Core Pipeline (`src/reels_wiki/`)**: URL normalization (Instagram Reels/posts/carousels/`/share/...`, YouTube Shorts, TikTok), Instagram JSON export importer, append-only queue (`inbox/reels-queue.jsonl`) with JSON index (`sources/.reels_index.json`), crash recovery, 3-stage waterfall extraction (`pipeline/extractor.py`), Groq/Gemini/Ollama LLM synthesis with noise filtering (`pipeline/synthesizer.py`), stage/token observability, bounded worker concurrency (`--workers`), and atomic vault writes (`vault/writer.py`, `vault/context.py`).
- **Interfaces**: CLI (`reels-sync`), Python SDK (`reels_wiki.__all__`), MCP server (`reels-wiki-mcp`), allowlisted Telegram capture bot (`reels-wiki-telegram`), local HTTP ingest server + initial dashboard (`interfaces/http_server.py`), browser extension (`extension/`), native Obsidian plugin (`obsidian-plugin/`), and Agent Skill (`SKILL.md`).
- **Vault & Retrieval**: Frozen v1 schemas (`config.yaml`, `sources/reels/<shortcode>.json`, `inbox/reels-queue.jsonl`), optional local semantic search (`sources/.embeddings.sqlite` via Ollama or `fastembed`), bidirectional concept backlinks, interactive inbox review TUI (`reels-sync review`), weekly/topic-scoped digests (`reels-sync digest`), custom Jinja note templates, and per-folder prompt profiles.
- **Distribution & Governance**: PyPI publishing, Docker / Docker Compose, Homebrew formula, `launchd`/`systemd` deployment templates, CI lint/type/coverage gates, and `release-please` automation.

## M1: Foundation & Release Hardening (P0)

Focus: Eliminate remaining repository naming drift, enforce strict release/version parity, slim default dependencies, expand OS test coverage, and ship a zero-credential demo path.

- **Repository Rename Migration (`pyproject.toml`, `README.md`, `docs/`, `site/index.html`)**:
  - Replace all remaining `reels-secretary` repository URLs, clone paths, MCP examples, and service working directories with `reels-wiki`, and add a link/reference check in `make check-docs`.
- **Release & Version Parity Gate (`Makefile`, `.github/workflows/ci.yml`, `release-please-config.json`)**:
  - Keep `pyproject.toml`, `src/reels_wiki/__init__.py`, `.release-please-manifest.json`, `extension/manifest.json`, `obsidian-plugin/manifest.json`, and `CHANGELOG.md` synchronized automatically, without conflating roadmap milestones with published SemVer tags.
- **Optional Provider & Feature Extras (`pyproject.toml`)**:
  - Move cloud provider SDKs and optional features out of base dependencies into explicit extras: `reels-wiki[groq]`, `reels-wiki[gemini]`, `reels-wiki[local]`, `reels-wiki[semantic]` (including `fastembed`), `reels-wiki[mcp]`, and `reels-wiki[all]`.
- **Cross-Platform CI & Clean-Install Smoke Tests (`.github/workflows/ci.yml`)**:
  - Expand CI beyond Ubuntu to include macOS and Windows runners (validating file locking, Unicode paths, `ffmpeg` discovery, and browser cookie handling) plus clean virtual-environment install smoke tests.
- **Zero-Credential Onboarding Baseline (`interfaces/cli.py`)**:
  - Add `reels-sync demo` (runs end-to-end against a bundled sample artifact without Instagram cookies or API keys), `reels-sync quickstart`, and `reels-sync doctor --fix` / `--json`.

**Exit Criteria**: Zero `reels-secretary` references remain in user-facing configs or docs, `pip install reels-wiki` installs cleanly without cloud SDKs, `reels-sync demo` succeeds offline with zero credentials, and CI passes on Ubuntu, macOS, and Windows.

## M2: Security & Durable Storage (P0)

Focus: Close local HTTP attack surfaces, prevent concurrent pipeline corruption, guarantee user-written Obsidian prose is never overwritten, and replace JSONL/JSON queue files with transactional SQLite storage.

- **Local HTTP Server Hardening (`interfaces/http_server.py`, `security/`)**:
  - Require authentication by default (even on loopback), replace `Access-Control-Allow-Origin: *` with an explicit Origin allowlist, validate `Host` headers against DNS rebinding, add extension pairing, introduce scoped tokens (`read`, `capture`, `process`, `admin`), enforce rate limits and request/timeout bounds, redact secrets from error payloads/logs, and add security regression tests.
- **Unified Process & Reprocess Locking (`pipeline/runner.py`, `application/`)**:
  - Route CLI, MCP, and HTTP `process` and `reprocess` calls through a shared application service and vault-level lock so concurrent runs cannot overwrite artifacts, notes, or `_index.md` / `_log.md` or trigger duplicate LLM spend.
- **Vault User-Content Preservation (`vault/writer.py`)**:
  - Wrap AI-generated note sections in `<!-- reels-wiki:generated:start -->` and `<!-- reels-wiki:generated:end -->` markers so user-authored Markdown outside the managed block is never overwritten during `reprocess`.
  - Add note diff preview, local revision history with rollback, and optimistic conflict detection.
- **SQLite Queue Engine V2 (`storage/`, `ingestion/queue_manager.py`)**:
  - Write a storage ADR and migrate queue persistence from `inbox/reels-queue.jsonl` + `sources/.reels_index.json` to SQLite (WAL mode, `jobs` table, unique shortcode index, worker leases with expiration, configurable retry policy, dead-letter queue, event history retention, and transactional state transitions).
  - Provide a lossless JSONL-to-SQLite migration importer and retain JSONL as an export format.
- **Semantic Index Consistency (`vault/search.py`)**:
  - Store `embedding_model_id` and content SHA-256 hashes per note, invalidate stale embeddings automatically on model or content changes (removing stale `COALESCE` retention), add batch embedding, and combine SQLite FTS5 + BM25 with vector search via Reciprocal Rank Fusion (RRF).

**Exit Criteria**: Security regression tests verify Origin/Host/auth enforcement, concurrency tests verify zero corruption across simultaneous `process`/`reprocess` calls, reprocessing preserves arbitrary user Markdown, and existing JSONL queues migrate losslessly to SQLite.

## M3: Extraction Engine V2 (P0)

Focus: Replace caption-length heuristics with multimodal extraction profiles, attach timestamped evidence to every extracted fact, and support local media and long-form videos.

- **Multimodal Extraction Policies (`pipeline/extractor.py`, `core/config.py`)**:
  - Replace caption-length-only branching with explicit extraction modes: `fast` (metadata + caption), `balanced` (signal-aware audio/visual fallback), `deep` (caption + transcript + visual OCR), `offline` (local models only), and `custom` (user-selected stages).
- **Timestamped Evidence Contract (`core/models.py`, `knowledge/evidence.py`)**:
  - Introduce `EvidenceSegment` (`id`, `source_type` in `caption|audio|visual`, `start_ms`, `end_ms`, `text`, `confidence`, `language`) and an Evidence Fusion layer that deduplicates and aligns multimodal segments before synthesis.
- **Provider & Extractor Adapter Contracts (`extractors/`, `providers/`)**:
  - Separate platform extractors (`instagram`, `youtube`, `tiktok`, `local_media`) and LLM/transcription providers (`groq`, `gemini`, `ollama`) behind typed base interfaces and a central registry.
- **Local Media & Long-Form Chunking (`extractors/local_media.py`, `pipeline/synthesizer.py`)**:
  - Ingest local video/audio files directly from disk.
  - Split long YouTube videos and podcasts by chapter boundaries or token windows before synthesis, merging outputs into linked atomic notes instead of truncating at `max_input_chars`.
- **Artifact Schema V2 (`core/models.py`, `docs/migration.md`)**:
  - Design schema v2 for timestamped evidence and provenance while maintaining read/reprocess compatibility with frozen v1 `sources/reels/<shortcode>.json` artifacts.

**Exit Criteria**: Extracted artifacts carry timestamped `EvidenceSegment` entries across caption, audio, and visual stages; long-form videos chunk without silent truncation; and v1 artifacts remain reprocessable.

## M4: Knowledge Intelligence & Quality (P1)

Focus: Move from single-note summarization to verified, multi-note concept synthesis backed by an automated offline benchmark suite.

- **Knowledge Synthesis V2 (`core/models.py`, `pipeline/synthesizer.py`)**:
  - Support multi-note extraction per source video (`KnowledgeSynthesis`: source summary, concepts, claims, multiple `atomic_notes`, action items, evidence citations, relationships, and quality assessment) so a video covering three distinct patterns produces three linked atomic notes plus a source note.
- **KnowledgeValidator & Trust Controls (`knowledge/validation.py`)**:
  - Add post-synthesis validation gates: schema validation, evidence coverage check, unsupported claim detection, contradiction flagging against existing vault notes, untrusted-content prompt injection isolation, wikilink validation, quality scoring, and human-review routing for low-confidence or sensitive advice (finance, health, security).
- **Concept Intelligence Engine (`knowledge/concepts.py`, `vault/search.py`, `interfaces/cli.py`)**:
  - Expand near-duplicate detection (`reels-sync dedupe [--threshold 0.88] [--dry-run]`) into concept-level consolidation: automatic concept discovery, entity extraction, concept aliases, source counts, freshness tracking, contradiction surfacing, and user-approved note merging.
- **AI Quality Benchmark Corpus (`benchmarks/`)**:
  - Build a 200-sample offline evaluation corpus spanning software/tech (40), education (30), visual-heavy videos (25), Turkish content (30), English content (30), ads/low-signal noise (20), prompt-injection payloads (15), and broken/incomplete sources (10).
  - Track claim precision/recall, evidence attribution accuracy, hallucination rate, noise-filtering precision, tag F1, semantic duplicate F1, and per-video latency/cost.

**Exit Criteria**: Multi-note synthesis links every claim to an `EvidenceSegment`, prompt-injection test fixtures are quarantined by `KnowledgeValidator`, and the benchmark suite outputs reproducible scorecards.

## M5: `reels-wiki Studio` & Zero-Terminal UX (P1)

Focus: Deliver a unified local interface and 60-second onboarding experience so non-CLI Obsidian and Markdown users can install, capture, review, and monitor jobs without editing YAML or OS schedulers.

- **Local Knowledge Dashboard (`apps/dashboard/`, `interfaces/http_server.py`)**:
  - Mature the local HTTP dashboard into `reels-wiki Studio` behind M2 token auth with views for Overview, Capture Inbox, Live Queue (SSE progress streaming, filtering, bulk retry/reprocess, error traces), Library, Review, Ask AI, Knowledge Graph, Analytics, Integrations, and Settings.
- **Built-In Watch Daemon & Service Management (`interfaces/cli.py`)**:
  - Add `reels-sync watch [--interval 30]` for debounced background queue processing without external cron, `launchd`, or `systemd` boilerplate.
  - Add `reels-sync service install|start|status|uninstall` wrappers for macOS and Linux.
- **Multi-Vault Profiles & Starter Vault (`core/config.py`, `interfaces/cli.py`)**:
  - Support named `profiles:` in `config.yaml` selectable via `reels-sync --profile <name>` (per-vault paths, allowed folders, providers, and templates).
  - Auto-create a standard Markdown starter vault when no Obsidian vault exists so the 3-layer LLM Wiki layout is optional rather than mandatory.
- **Edge Ingest Front Door (Optional)**:
  - Ship a lightweight Cloudflare Worker + Postgres (Neon/Supabase) intake template plus `reels-sync pull` so mobile and Apple Shortcuts shares queue 24/7 while the host machine is asleep and pull from a residential IP when awake.

**Exit Criteria**: A new user can go from install to a generated note in under 60 seconds without manual YAML editing, Studio streams live job updates over SSE behind token auth, and `--profile` isolates multiple vaults cleanly.

## M6: Ask Your Reels & Active Learning (P1)

Focus: Give users a daily reason to query and retain what they saved rather than accumulating an unread archive.

- **Ask Your Reels (`knowledge/retrieval.py`, `interfaces/cli.py`, `interfaces/mcp_server.py`)**:
  - Add citation-aware Hybrid RAG (`reels-sync ask "<question>"`, MCP `ask_knowledge` tool, and Studio Ask AI view) combining FTS5 keyword search, vector search, metadata filtering (tags, date range, platform, folder), cross-source synthesis, and local LLM support.
  - Cite exact source notes and video timestamps in every answer.
- **Smart Review & Learning System (`vault/digest.py`, `interfaces/cli.py`)**:
  - Extend `reels-sync review` and `reels-sync digest` with unread capture reminders, automated flashcard generation from atomic notes, spaced repetition scheduling, quiz generation, Anki export, and weekly learning reports.

**Exit Criteria**: Natural-language queries return source-cited answers across multi-video topics via CLI, MCP, and Studio using either cloud or local Ollama models, and flashcards export cleanly to Anki.

## M7: Ecosystem, Extensions & Public Launch (P1/P2)

Focus: Distribute `reels-wiki` inside the tools users already live in, open third-party extensibility, and publish verifiable demos and benchmarks.

- **Obsidian Community Plugin Store Submission (`obsidian-plugin/`)**:
  - Mirror `obsidian-plugin/` into a dedicated public repository (`obsidian-reels-wiki`) with root `versions.json`, publish a bare SemVer tag (`X.Y.Z` without `v` prefix) with standalone `main.js`, `manifest.json`, and `styles.css`, and submit to the Obsidian Community Plugin directory.
- **Browser Extension Store Parity (`extension/`)**:
  - Maintain reproducible builds and store submissions for Chrome Web Store, Firefox AMO, and Safari Web Extension with minimum browser permissions and M2 pairing auth.
- **Python Plugin Entry Points (`pyproject.toml`, `providers/`, `extractors/`)**:
  - Discover third-party extractors and synthesis providers via `importlib.metadata` entry points (`reels_wiki.extractors`, `reels_wiki.providers`) without modifying core modules.
- **Vault Knowledge Graph Export (`knowledge/graph.py`, `interfaces/cli.py`)**:
  - Add `reels-sync graph --format json|mermaid|svg` to export topic clusters, orphan notes, and citation hubs.
- **Extended Importers & Exporters (P2)**:
  - Add Podcast/RSS feed ingestion, browser Bookmark HTML import, automatic translation, Notion and Logseq export adapters, and shareable knowledge cards.
- **README V2 & Website V2 (`README.md`, `site/`)**:
  - Streamline `README.md` around a 15-second demo GIF, single-command install, before/after note output, privacy model, and published benchmark results.
  - Add a zero-backend interactive demo on the website (`/demo`) powered by bundled artifacts showing video -> transcript -> atomic notes -> knowledge graph.

**Exit Criteria**: Third-party providers register via `entry_points`, `reels-sync graph` exports offline topology maps, the Obsidian plugin is submitted to the Community Store, and the website interactive demo runs without a server.

## Sprint 1 Engineering Backlog

Immediate, self-contained tasks covering `M1` and the foundation of `M2`/`M3`:

| ID | Priority | Status | Task | Milestone |
| :--- | :--- | :--- | :--- | :--- |
| `RW-001` | P0 | Done | Repository rename migration (`reels-secretary` -> `reels-wiki`) | M1 |
| `RW-002` | P0 | Done | Release version parity validation across all manifests and docs | M1 |
| `RW-003` | P0 | Done | Clean installation smoke tests in CI | M1 |
| `RW-004` | P1 | Done | Split optional provider and feature dependencies in `pyproject.toml` | M1 |
| `RW-005` | P1 | Done | Expand CI matrix to macOS and Windows | M1 |
| `RW-006` | P0 | Done | HTTP authentication hardening (default-on auth, loopback session token) | M2 |
| `RW-007` | P0 | Done | CORS Origin allowlist and Host header validation (DNS rebinding) | M2 |
| `RW-008` | P0 | Done | Secret and sensitive error redaction across logs and HTTP responses | M2 |
| `RW-009` | P0 | Done | Shared vault lock and concurrency tests for `process` and `reprocess` | M2 |
| `RW-010` | P0 | Done | Vault user-content preservation via managed generated-content blocks | M2 |
| `RW-011` | P0 | Planned | SQLite Queue Engine V2 Architecture Decision Record (ADR) | M2 |
| `RW-012` | P0 | Planned | SQLite queue engine and lossless JSONL migration implementation | M2 |
| `RW-013` | P0 | Planned | Crash recovery and lease expiration regression tests | M2 |
| `RW-014` | P1 | Done | Embedding cache invalidation (`model_id` + SHA-256 hash) | M2 |
| `RW-015` | P1 | Done | Zero-credential `reels-sync demo` command | M1 |
| `RW-016` | P1 | Planned | README quickstart redesign | M7 |
| `RW-017` | P1 | Planned | Artifact schema V2 design (backward-compatible with v1) | M3 |
| `RW-018` | P1 | Planned | Extraction and synthesis benchmark corpus scaffold | M4 |
| `RW-019` | P1 | Planned | Timestamped `EvidenceSegment` data contract | M3 |
| `RW-020` | P1 | Planned | Provider and extractor base interface contract | M3 |

## Target Quality & Product Benchmarks (Goals)

These are target engineering goals to be measured and verified in the M4 benchmark harness and CI, not current production measurements:

| Metric | Target Goal |
| :--- | :--- |
| Time to first generated note (new user) | <= 60 seconds |
| Offline `reels-sync demo` success rate | >= 99% |
| Processing success on reachable media sources | >= 95% |
| Data loss from duplicate or concurrent jobs | 0 |
| Unsupported AI claim rate (benchmark corpus) | < 5% |
| Test coverage on critical pipeline/storage/security modules | >= 90% |
| Keyword search latency (p95 on 10,000 notes) | < 200 ms |

## Non-Goals

To keep `reels-wiki` predictable, local-first, and maintainable, the project explicitly avoids:

- **Hosted SaaS Backend**: Processing, API keys, and vault state remain on the user's machine.
- **Microservices or Kubernetes**: A modular monolith with local SQLite and background workers is the target architecture.
- **Mandatory External Graph Databases (Neo4j)**: SQLite and Markdown wikilinks cover local graph needs without external database ops.
- **Instagram Anti-Bot Bypass**: The pipeline relies on standard `yt-dlp` sessions and user-supplied browser cookies rather than automated login or CAPTCHA solving.
- **Media Archival in Obsidian**: Video and audio files stay in temporary directories and are never copied into the Obsidian vault; only structured JSON artifacts and Markdown notes persist.
- **Custom LLM Training**: Rely on interchangeable cloud and local models rather than training bespoke weights.
- **Multi-Agent AI Orchestration**: Deterministic extraction and validation pipelines are preferred over autonomous multi-agent loops for reliability and cost predictability.
- **20+ Social Platform Sprawl**: Prioritize extraction fidelity on core video/audio sources over shallow support for dozens of brittle platforms.
- **Native iOS/Android Apps (Near-Term)**: Existing mobile capture channels (Telegram bot, Apple Shortcuts, Edge Ingest Front Door) cover mobile intake without maintaining native mobile codebases.
- **Paywalling Security or Data Portability**: Core local processing, security hardening, and full access to user data remain free and open-source under MIT.
