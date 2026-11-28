# Roadmap

Product and engineering milestones for `reels-wiki`, grouped by SemVer releases managed via `release-please`. Each milestone lists concrete module deliverables and verification gates.

## Milestone Overview

| Version | Focus | Status |
| :--- | :--- | :--- |
| `v0.1.0` | Core pipeline, 5 interfaces, governance, release automation | Completed |
| `v0.2.0` | Reliability, static analysis, coverage gates, `init` wizard, PyPI publishing | Completed |
| `v0.3.0` | Extraction fidelity, local LLM synthesis, observability | Completed |
| `v0.4.0` | Background scheduling, container packaging, ecosystem distribution | Completed |
| `v0.5.0` | Multi-platform (Shorts/TikTok), weekly digest, extension auto-sync | Completed |
| `v1.0.0` | Frozen schemas, public SDK contract, E2E fixture suite | Completed |
| `v1.1.0` | Local semantic search, bidirectional graph links, multi-platform bot | Completed |
| `v1.2.0` | Interactive review TUI, topic digests, bounded worker concurrency | Completed |
| `v1.3.0` | Native Obsidian plugin, automated browser store packaging | Completed |
| `v1.4.0` | Multi-vault profiles, long-form chunking, near-duplicate concept dedupe | Planned |
| `v1.5.0` | Local web dashboard, built-in watch daemon | Planned |
| `v2.0.0` | Plugin entry points, vault knowledge graph export | Future |

## v0.1.0 (Completed)

- **Core Pipeline (`src/reels_wiki/`)**: URL normalization, append-only queue (`inbox/reels-queue.jsonl`) with O(1) index (`sources/.reels_index.json`), crash recovery, 3-stage waterfall extraction (`extractor.py`), LLM synthesis with noise filtering (`synthesizer.py`), and atomic vault updates (`writer.py`, `vault_context.py`).
- **Interfaces**: Python SDK (`reels_wiki`), CLI (`reels-sync`), MCP server (`reels-wiki-mcp`), Telegram capture bot (`reels-wiki-telegram`), and Agent Skill (`SKILL.md`).
- **Engineering Governance**: CI matrix across Python 3.10, 3.11, and 3.12, `release-please` automation with wheel/sdist/SHA256 release artifacts, Dependabot, Issue/PR templates, `Makefile`, and technical guides in `docs/`.

## v0.2.0 (Completed - Reliability, Quality Gates, and Packaging)

Focus: Turn the repository into a strictly verified package with zero broken entry points, static analysis gates, and automated PyPI releases.

- [x] **Entrypoint Smoke Verification**: Lock `reels-sync`, `reels-wiki-mcp`, and `reels-wiki-telegram` console scripts in `pyproject.toml` and run `--help` smoke tests in `.github/workflows/ci.yml`.
- [x] **Expanded Unit Coverage**: Add mocked-boundary tests for `extractor.py` (3-stage fallback branching), `pipeline.py` (crash reset and lock contention), and `mcp_server.py` (tool schemas and JSON outputs).
- [x] **Coverage Enforcement**: Add `pytest-cov` reporting and minimum coverage thresholds to `Makefile` and `.github/workflows/ci.yml`.
- [x] **Static Analysis Gates**: Add `ruff` (lint and formatting) and `mypy` (strict typing on `src/reels_wiki/`) to `pyproject.toml`, `Makefile`, and CI.
- [x] **Configuration & Diagnostics**:
  - Add `.env.example` with sanitized placeholders for all supported keys.
  - Implement `reels-sync doctor` to validate Python version, `ffmpeg`, cookie configuration, API key presence, and vault write permissions.
  - Implement `reels-sync init` interactive setup wizard for `config.yaml` and `.env` with automatic `doctor` verification.
  - Add `docs/troubleshooting.md`, `docs/saved-posts-workflow.md`, and `docs/telegram-bot.md`.
- [x] **PyPI Trusted Publishing**: Extend `.github/workflows/release-please.yml` to publish tagged wheels and sdists to PyPI via OIDC after checksum generation.

**Exit Criteria**: `make verify` passes `ruff`, `mypy`, `check-docs`, `check-release`, and `pytest` across Python 3.10 to 3.12, and all CLI entry points execute cleanly in CI.

## v0.3.0 (Completed - Extraction Fidelity and Local-First Providers)

Focus: Reduce failed extractions on edge-case Instagram posts, enable 100% offline synthesis, and expose cost/stage metrics.

- [x] **Instagram Edge Cases (`ingestion/queue_manager.py`, `pipeline/extractor.py`)**:
  - Resolve `/share/...` redirect URLs before shortcode extraction.
  - Handle image-only `/p/` carousel posts by routing downloaded frames to Gemini Vision when `yt-dlp` finds no video stream.
- [x] **Offline LLM Synthesis (`synthesizer.py`, `config.py`, `cli.py`)**:
  - Add an `ollama` / OpenAI-compatible local provider option alongside `groq` and `gemini` so audio (`faster-whisper`) and synthesis run completely offline.
- [x] **Stage & Token Observability (`pipeline/runner.py`, `pipeline/synthesizer.py`, `ingestion/queue_manager.py`)**:
  - Track waterfall stage counts (`metadata`, `subtitles`, `whisper`, `vision`) and LLM token/retry counts (`prompt_tokens`, `completion_tokens`, `total_tokens`, `retries`) in `sources/reels/<shortcode>.json` and `reels-sync --json stats`.
- [x] **Content-Hash Reprocessing (`vault/writer.py`)**:
  - Skip rewriting identical notes during `reels-sync reprocess --all` unless synthesized content or frontmatter actually changed.

**Exit Criteria**: A sample batch can run end-to-end offline using `faster-whisper` + local LLM without external API calls, and stage metrics appear in `reels-sync --json stats`.

## v0.4.0 (Completed - Automation, Scheduling, and Ecosystem)

Focus: Unattended background execution, containerized deployment, and broader package distribution.

- [x] **Unattended Scheduling & Containers**:
  - Ship copy-pasteable macOS `launchd` plist and Linux `systemd` user timer examples in `docs/deployment.md` for scheduled `reels-sync process` and `reels-sync telegram` execution.
  - Add a minimal `Dockerfile` and `docker-compose.yml` bundling Python and `ffmpeg` for headless server runs.
- [x] **Custom Note Templates & Vault Profiles (`vault/writer.py`, `core/config.py`)**:
  - Support an optional `template_path` in `config.yaml` while preserving required frontmatter (`status`, `created`) and `_index.md` / `_log.md` invariants.
- [x] **Package Manager Distribution**:
  - Publish a Homebrew formula and verify `pipx install` / `uv tool install` workflows in `docs/deployment.md`.
- [x] **MCP Server Expansion (`interfaces/mcp_server.py`)**:
  - Expose `reprocess_reel` and `search_vault_notes` tools so MCP agents can inspect existing vault notes and trigger targeted re-synthesis.

**Exit Criteria**: Containerized `reels-sync process` and `launchd`/`systemd` schedules run unattended against a mounted vault with zero manual intervention.

## v0.5.0 (Completed - Multi-Platform, Digests, and Extension Sync)

Focus: Expand capture beyond Instagram, synthesize periodic digests across recent notes, and automate offline extension syncing.

- [x] **Multi-Platform Short-Form Support (`ingestion/queue_manager.py`)**:
  - Accept YouTube Shorts and TikTok URLs alongside Instagram Reels through the same `yt-dlp` waterfall and Obsidian writer.
- [x] **Weekly Knowledge Digest (`vault/digest.py`, `interfaces/cli.py`)**:
  - Add `reels-sync digest --days 7` to synthesize a weekly summary note grouping recent atomic notes by theme and tag.
- [x] **Extension Background Auto-Sync (`extension/background.js`, `extension/manifest.json`)**:
  - Use `chrome.alarms` to flush `pendingQueue` automatically when `reels-sync serve` comes online.

**Exit Criteria**: Users can ingest Shorts/TikTok/Reels, generate weekly digest notes from CLI, and capture offline in the extension without manual sync clicks.

## v1.0.0 (Completed - Stable Contract)

Focus: Guarantee backward compatibility for configuration, on-disk vault artifacts, and Python SDK consumers.

- [x] **Frozen Contracts (`core/config.py`, `core/models.py`, `__init__.py`)**:
  - Lock `config.yaml` v1 schema (`schema_version: 1`) with `DeprecationWarning` warnings in `load_config()` via `DEPRECATED_CONFIG_KEYS` before removing any key.
  - Freeze `sources/reels/<shortcode>.json` (`ARTIFACT_SCHEMA_VERSION = 1`) and `inbox/reels-queue.jsonl` (`QUEUE_SCHEMA_VERSION = 1`) with `ConfigDict(extra="ignore")` so stored artifacts remain reprocessable across minor upgrades.
  - Lock the 11 public Python SDK exports in `reels_wiki.__all__`.
- [x] **E2E Fixture Vault Suite (`tests/test_e2e_vault.py`)**:
  - Run automated end-to-end integration tests against a reference 3-layer Obsidian vault fixture verifying folder routing, tag normalization, wikilink preservation, `_index.md` idempotency, human frontmatter preservation, and `_log.md` formatting.
- [x] **Migration Policy (`CHANGELOG.md`, `docs/migration.md`)**:
  - Document frozen v1 contracts, deprecation windows, safe upgrade workflow, and queue/index recovery procedures.

**Exit Criteria**: Contract tests pass in CI (`make verify`), locking `reels_wiki.__all__`, `config.yaml` v1 validation, and legacy/additive artifact reprocessing.

## v1.1.0 (Completed - Semantic Search, Graph Links, and Multi-Platform Bot)

Focus: Improve vault recall and graph connectivity locally while bringing Telegram capture to parity with CLI and extension ingestion.

- [x] **Local Semantic Search (`vault/search.py`, `interfaces/cli.py`, `interfaces/mcp_server.py`)**:
  - Add an optional local embedding index (`ollama` embeddings or `fastembed`) stored in `sources/.embeddings.sqlite` (rebuildable from Markdown notes, zero cloud lock-in).
  - Expose `reels-sync search "<query>"` and upgrade MCP `search_vault_notes` with hybrid keyword + vector ranking.
- [x] **Bidirectional Concept & Backlink Enrichment (`core/config.py`, `vault/writer.py`, `pipeline/runner.py`)**:
  - Detect reciprocal topic matches against existing vault notes and optionally append backlinks into related concept notes without touching user-curated prose or frontmatter (`status`, `created`).
- [x] **Multi-Platform Telegram Capture (`interfaces/telegram_bot.py`)**:
  - Expand `extract_media_urls` (aliased as `extract_instagram_urls`) in the allowlisted Telegram bot beyond Instagram so shared YouTube Shorts and TikTok links from mobile apps enqueue cleanly alongside Reels.

**Exit Criteria**: Hybrid search returns ranked vault notes offline via CLI and MCP, reciprocal backlinks pass idempotency tests, and Telegram bot tests verify Reels, Shorts, and TikTok URLs.

## v1.2.0 (Completed - Review TUI, Topic Digests, and Bounded Concurrency)

Focus: Streamline human note curation inside the vault, support theme-scoped syntheses, and speed up multi-item queue runs safely.

- [x] **Interactive Inbox Review TUI (`interfaces/cli.py`, `interfaces/cli_ui.py`, `vault/writer.py`)**:
  - Add `reels-sync review` to step through `status: inbox` notes in the terminal, promote notes to `evergreen`, edit tags, or archive low-value captures while updating `_index.md` and `_log.md`.
- [x] **Topic-Scoped Digests & Folder Prompt Profiles (`vault/digest.py`, `prompts/`, `core/config.py`)**:
  - Extend `reels-sync digest --days 30 --tag <tag>` to synthesize focused thematic summaries across longer windows.
  - Support per-folder prompt overrides under `synthesis:` so `tools/` notes emphasize commands/configs while `learning/` notes emphasize mental models.
- [x] **Bounded Stage Concurrency (`pipeline/runner.py`)**:
  - Introduce opt-in `--workers N` concurrency for Whisper transcription and LLM synthesis stages while keeping serial per-host `delay_seconds` throttling on `yt-dlp` extraction.

**Exit Criteria**: `reels-sync review` curates `inbox` notes without duplicating `_index.md` entries, topic digests accept `--tag`, and `--workers` runs pass lock/race tests cleanly.

## v1.3.0 (Completed - Native Obsidian Plugin and Store Distribution)

Focus: Embed `reels-wiki` workflows directly inside Obsidian and automate browser extension store publishing.

- [x] **Native Obsidian Community Plugin (`obsidian-plugin/`, `interfaces/http_server.py`)**:
  - Ship an official Obsidian sidebar view backed by `reels-sync serve` for in-app queue health checks (`/health`, `/stats`), one-click URL ingest (`/ingest`), targeted artifact reprocessing (`/reprocess`), and weekly digest triggers (`/digest`).
- [x] **Automated Chrome Web Store & Firefox AMO Packaging (`.github/workflows/release-please.yml`, `release-please-config.json`, `Makefile`)**:
  - Automate reproducible extension and Obsidian plugin ZIP builds (`make build-extension`, `make build-obsidian-plugin`), version-parity checks across Python, extension, and Obsidian manifests, and release asset uploads alongside PyPI wheels.

**Exit Criteria**: Obsidian plugin triggers `reels-sync serve` endpoints from within a vault pane, and release tags publish reproducible browser extension bundles alongside PyPI wheels.

## v1.4.0 (Planned - Multi-Vault Profiles, Long-Form Media, and Concept Dedupe)

Focus: Support separate vaults/work-vs-personal profiles, handle longer YouTube/podcast captures, and prevent semantic near-duplicate notes.

- **Named Vault Profiles (`core/config.py`, `interfaces/cli.py`)**:
  - Support multiple named `profiles:` inside `config.yaml` (vault path, allowed folders, provider defaults, custom template) selectable via `reels-sync --profile <name>`.
- **Long-Form YouTube & Podcast Chunking (`pipeline/extractor.py`, `pipeline/synthesizer.py`)**:
  - Split long transcripts by YouTube chapters or token windows before synthesis, merging extracted insights into linked atomic notes instead of truncating at `max_input_chars`.
- **Near-Duplicate Concept Detection (`vault/search.py`, `interfaces/cli.py`)**:
  - Add `reels-sync dedupe [--threshold 0.88] [--dry-run]` using `sources/.embeddings.sqlite` vectors to flag overlapping notes and propose clean merge targets or reciprocal links.

**Exit Criteria**: Users can switch vaults cleanly with `--profile`, chunk long-form videos without truncation loss, and identify near-duplicate notes via `reels-sync dedupe --dry-run`.

## v1.5.0 (Planned - Local Web Dashboard and Watch Daemon)

Focus: Zero-terminal local observability and built-in queue watching without OS scheduler boilerplate.

- **Minimal Local Web Dashboard (`interfaces/http_server.py`)**:
  - Serve a lightweight local status UI at `GET /` on `reels-sync serve` showing queue health, failed-item error traces, one-click retry/reprocess triggers, and recent notes.
- **Built-in Watch Daemon (`interfaces/cli.py`)**:
  - Add `reels-sync watch [--interval 30]` to poll `inbox/reels-queue.jsonl` and auto-process newly ingested URLs on a debounced schedule without external cron, `launchd`, or `systemd` configuration.
- **Obsidian Community Plugin Store Submission (`obsidian-plugin/`)**:
  - Mirror `obsidian-plugin/` into a dedicated public GitHub repository (`obsidian-reels-wiki`) with root `versions.json`, publish a bare SemVer tag release (`X.Y.Z` without `v` prefix) attaching standalone `main.js`, `manifest.json`, and `styles.css` assets, and submit via `https://community.obsidian.md/account/plugins`.
- **Edge Ingest Front Door (Cloudflare Worker + Neon/Supabase + `reels-sync pull`)**:
  - Ship an optional lightweight Cloudflare Worker + Postgres (Neon/Supabase) edge intake template so mobile/Apple Shortcuts shares queue 24/7 while the Mac is asleep, and `reels-sync pull` / `reels-sync watch` auto-pulls from a residential home IP when awake—avoiding datacenter `yt-dlp` IP blocks with zero lost shares.

**Exit Criteria**: Opening `http://127.0.0.1:8765/` renders live queue state safely behind optional token auth, and `reels-sync watch` processes newly captured URLs automatically in foreground/Docker containers.

## v2.0.0 (Future - Plugin Entry Points and Knowledge Graph Export)

Focus: Extensible third-party providers/extractors and periodic graph audits.

- **Python Plugin Entry Points (`pyproject.toml`, `pipeline/`)**:
  - Discover third-party extractors and LLM synthesis providers via standard `importlib.metadata` entry points (`reels_wiki.extractors`, `reels_wiki.providers`) without editing core modules.
- **Vault Knowledge Graph Export (`vault/graph.py`, `interfaces/cli.py`)**:
  - Add `reels-sync graph --format json|mermaid|svg` to export topic clusters, orphan notes, and citation hubs for vault hygiene reviews.

**Exit Criteria**: External packages register custom providers cleanly via `entry_points`, and `reels-sync graph` builds complete vault topology maps offline.

## Non-Goals

To keep `reels-wiki` predictable and local-first, the project explicitly avoids:

- **Hosted SaaS Backend**: Processing, keys, and vault state remain on the user's machine.
- **Instagram Anti-Bot Bypass**: The pipeline relies on standard `yt-dlp` sessions and user-supplied browser cookies rather than automated login or CAPTCHA solving.
- **Media Archival in Obsidian**: Video and audio files stay in temporary directories and are never copied into the Obsidian vault; only structured JSON artifacts and Markdown notes persist.
