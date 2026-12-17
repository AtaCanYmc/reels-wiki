<p align="center">
  <img src="assets/logo.png" alt="reels-wiki logo" width="120" />
</p>

# reels-wiki

[![CI](https://github.com/AtaCanYmc/reels-wiki/actions/workflows/ci.yml/badge.svg)](https://github.com/AtaCanYmc/reels-wiki/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/reels-wiki?logo=pypi&logoColor=white)](https://pypi.org/project/reels-wiki/)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/github/license/AtaCanYmc/reels-wiki)](LICENSE)
[![Website](https://img.shields.io/badge/website-atacanymc.github.io-0A66C2?logo=githubpages&logoColor=white)](https://atacanymc.github.io/reels-wiki/)
[![Chrome Web Store](https://img.shields.io/badge/Chrome%20Web%20Store-reels--wiki%20Capture-4285F4?logo=googlechrome&logoColor=white)](https://chromewebstore.google.com/detail/reels-wiki-capture/cenhmdpdngcmjhhllfmgndkcgmfcefhc)

Turn saved Instagram Reels, TikToks, and YouTube Shorts into searchable, evidence-backed knowledge you can find again. Local-first and open-source. Notes are plain Markdown in any folder you choose; Obsidian works out of the box but is not required.

Available interfaces: CLI (`reels-sync`), Python SDK (`reels_wiki`), MCP server (`reels-wiki-mcp`), Telegram capture bot (`reels-wiki-telegram`), local HTTP server with a versioned `/v1` API (`reels-sync serve`), Developer Studio (`reels-sync studio`), browser extension (`extension/`), native Obsidian plugin (`obsidian-plugin/`), and Agent Skill (`SKILL.md`).

## Quick Start (60 Seconds)

Try the full pipeline offline with zero API keys or Instagram credentials:

```bash
pip install reels-wiki
reels-sync demo
```

`reels-sync demo` creates a starter vault (`./reels-wiki-demo-vault`), writes a sample artifact, and generates your first atomic Markdown note with `_index.md` and `_log.md`.

### Optional Provider Extras

Install only the backends you need:

| Command | Adds |
| :--- | :--- |
| `pip install "reels-wiki[groq]"` | Groq Whisper transcription + Groq LLM synthesis |
| `pip install "reels-wiki[gemini]"` | Gemini Vision OCR + Gemini LLM synthesis |
| `pip install "reels-wiki[local]"` | Offline `faster-whisper` audio transcription |
| `pip install "reels-wiki[semantic]"` | Local `fastembed` semantic search embeddings |
| `pip install "reels-wiki[mcp]"` | Model Context Protocol server (`reels-wiki-mcp`) |
| `pip install "reels-wiki[all]"` | All optional providers and features |

### Before / After

Input: a saved Reel URL (`https://www.instagram.com/reel/DEMO0000001/`).
Output: `ideas/redis-cache-stampede-prevention.md` inside your vault:

```markdown
---
title: Redis Cache Stampede Prevention
source_url: https://www.instagram.com/reel/DEMO0000001/
shortcode: DEMO0000001
status: inbox
tags: [redis, caching, backend]
---
<!-- reels-wiki:generated:start -->
## Core Insight
Prevent cache stampedes on hot keys by pairing randomized TTL jitter with single-flight locking.
<!-- reels-wiki:generated:end -->

## My Notes
Your personal notes outside the generated markers are never overwritten on reprocess.
```

### Local-First vs. Offline

- **Local-first**: Your SQLite queue (`sources/.reels_queue.sqlite`), extracted JSON artifacts, search index, and Markdown notes stay on your device. No hosted backend is used.
- **Offline**: Reprocessing stored artifacts (`reels-sync reprocess`), local transcription (`faster-whisper`), and local LLM synthesis (`ollama`) run completely offline. Fetching new social media URLs requires network access.

## Demo

[![Watch reels-wiki Demo on YouTube](assets/promo-never-lose.jpg)](https://youtu.be/olA_FnqwgkY)

[Watch on YouTube](https://youtu.be/olA_FnqwgkY)

| Local Sync Pipeline | Offline Obsidian Vault |
| :---: | :---: |
| ![Local Sync Pipeline](assets/promo-local-sync.jpg) | ![Offline Obsidian Vault](assets/promo-offline-vault.jpg) |

## Table of Contents

- [Quick Start (Docker)](#quick-start-docker)
- [Quick Start (Local)](#quick-start-local)
- [Usage](#usage)
- [How It Works](#how-it-works)
- [Repository Layout](#repository-layout)
- [Documentation and Governance](#documentation-and-governance)
- [Notes and Limits](#notes-and-limits)

## Quick Start (Docker)

```bash
cp config.example.yaml config.yaml && cp .env.example .env
docker compose build
docker compose run --rm reels-process
docker compose up -d reels-telegram
```

## Quick Start (Local)

Prerequisites: Python 3.10 or newer and `ffmpeg` on your `PATH`. `ffmpeg` is only required when audio or frame fallbacks run.

### Step 1: Clone and install

```bash
git clone https://github.com/AtaCanYmc/reels-wiki.git
cd reels-wiki
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

To enable offline audio transcription with `faster-whisper`, include the `local` extra:

```bash
pip install -e ".[dev,local]"
```

### Step 2: Configure your vault path and credentials

Run the interactive setup wizard to generate `config.yaml` and `.env`, then run diagnostics automatically:

```bash
reels-sync init
```

Or run `reels-sync studio` and follow the setup wizard in your browser: it checks your system, sets up storage, providers and integrations, and verifies the result with an offline sample run. See [Developer Studio](docs/studio.md#setup-wizard).

Or copy the example configuration manually and set `vault_path` to the Markdown folder that should receive notes (an existing Obsidian vault works as-is):

```bash
cp config.example.yaml config.yaml
```

`reels-wiki` searches for configuration files in this order:

1. `--config <path>` CLI flag
2. `$REELS_WIKI_CONFIG` environment variable
3. `./config.yaml` in the current working directory
4. `~/.config/reels-wiki/config.yaml`

You can override `vault_path` at runtime with `--vault <path>` or `$REELS_WIKI_VAULT`. Capture data (queue, artifacts) lives under `library_path`, which defaults to the vault; with only `library_path` set, reels-wiki runs without a vault and processing writes to the knowledge library instead of Markdown notes (see [Configuration](docs/configuration.md#library-path-library_path)). Unknown keys in `config.yaml` are rejected on load to catch typos early.

### Step 3: Add API keys in `.env`

Create a `.env` file in the project root with your provider credentials:

```env
GROQ_API_KEY=your_groq_api_key
GEMINI_API_KEY=your_gemini_api_key

# Optional: only required for the Telegram capture bot
TELEGRAM_BOT_TOKEN=your_telegram_bot_token
TELEGRAM_ALLOWED_CHAT_ID=123456789
```

### Step 4: Set up Instagram authentication

Instagram blocks anonymous scraping. Choose one authentication method under the `extraction:` section in `config.yaml`:

- `cookies_from_browser: chrome`: reads your active browser session via `yt-dlp`. Also supports `firefox` or profile syntax such as `"chrome:Profile 1"`.
- `cookies_file: ~/cookies.txt`: reads a Netscape-format cookie export file.

Keep `delay_seconds` at `2.0` or higher, process items in small batches, and keep `yt-dlp` updated with `pip install -U yt-dlp`.

### Step 5: Verify the installation

Run the queue statistics command to verify configuration loading and vault access:

```bash
reels-sync stats
```

## Usage

### 1. Enqueue a single URL

`reels-sync ingest` accepts Instagram Reels/posts (`/share/...` supported), YouTube Shorts, and TikTok video URLs:

```bash
reels-sync ingest "https://www.instagram.com/reel/DAbCdEfGhIj/?igsh=xyz"
reels-sync ingest "https://www.youtube.com/shorts/dQw4w9WgXcQ"
reels-sync ingest "https://www.tiktok.com/@creator/video/7123456789012345678"
```

Duplicate media IDs are skipped automatically unless `--force` is passed.

### 2. Import an Instagram data export

1. Open Instagram and go to **Accounts Center > Your information and permissions > Export your information**.
2. Select **JSON** format and include **Saved** items.
3. Pass the downloaded folder or `saved_posts.json` file to the importer:

```bash
reels-sync import-ig ~/Downloads/instagram-export/
```

### 3. Process the queue

Preview pending items before spending LLM or transcription calls:

```bash
reels-sync process --dry-run
```

Run extraction, synthesis, and note writing in batches (optionally parallelize synthesis via `--workers`):

```bash
reels-sync process --limit 10
reels-sync process --limit 20 --workers 4
```

Retry previously failed items:

```bash
reels-sync process --retry-failed
```

### 4. Reprocess stored artifacts

Re-run LLM synthesis from the saved `sources/reels/<shortcode>.json` artifact without downloading media or running Whisper again:

```bash
reels-sync reprocess DAbCdEfGhIj
reels-sync reprocess --all
```

### 5. Inspect queue statistics

```bash
reels-sync stats
reels-sync --json stats
```

When using `--json`, global flags must appear before the subcommand.

### 6. Generate a weekly or topic-scoped digest

Scan atomic notes created within the last `N` days (excluding `sources/`, `inbox/`, and `digests/`) and write a summary note at `digests/<YYYY-MM-DD>-digest.md` (or `-<tag>-digest.md` with `--tag`):

```bash
reels-sync digest --days 7
reels-sync digest --days 30 --tag ai-agents
```

### 7. Search and curate inbox notes

Search vault notes offline via keyword or optional local embeddings (`ollama` / `fastembed`), and interactively promote, retag, or archive `status: inbox` notes:

```bash
reels-sync search "ffmpeg framing" --backend ollama
reels-sync review --limit 10
```

See [Search, Curation & Digests](docs/search-and-curation.md) for backlinks, folder prompt profiles, and worker concurrency details.

### 8. Knowledge Library (experimental)

The Knowledge Library is a local SQLite database (`sources/library.sqlite`) of sources, captures, processing runs, artifacts, timed evidence and knowledge items. It is written when `library.enabled: true`, and always when no vault is configured: with only `library_path` set, `process` writes knowledge items to the library and no Markdown notes. `reels-sync init` sets up this library-only mode by default.

```bash
reels-sync library import --dry-run      # backfill from stored artifacts (idempotent)
reels-sync library import
reels-sync library doctor --repair       # compare queue, artifacts and library
reels-sync library search "kırmızı çorba" # FTS5 over items and evidence; works without a vault
```

Knowledge items come from the evidence-id contract (`synthesis.contract: knowledge`, the default without a vault, opt-in with one): the model cites numbered evidence lines, items whose citations do not resolve are rejected and logged, and numbers, times or URLs missing from the cited evidence send an item to review. Search is lexical only; Turkish letters and accents match their plain forms. MCP clients read the library with `search_library`, `get_library_source` and `get_library_item`, and HTTP clients with the [`/v1` API](docs/cli-and-mcp.md#http-read-api-v1). See [Configuration](docs/configuration.md#library-path-library_path).

### 9. Developer Studio (for development)

`reels-sync serve` also serves a local Developer Studio at `http://127.0.0.1:8765/studio` for inspecting the queue, leases, evidence, processing runs, knowledge items and search. To try it with no API keys and no network:

```bash
reels-sync studio --mock --sandbox ./reels-wiki-studio-sandbox --process   # or: make studio-mock
```

Mock mode uses fixture artifacts and a mock provider in a separate sandbox folder and blocks outbound connections, so it never touches your vault or makes a paid call. Write actions (capture, process, requeue, review) need `http.write_api: true`, which the sandbox turns on. See [Developer Studio](docs/studio.md).

### Telegram Capture Bot

1. Create a bot via `@BotFather` and retrieve your numeric chat ID via `@userinfobot`.
2. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_CHAT_ID` in `.env`.
3. Start the long-polling listener:

```bash
reels-sync telegram
```

Share Instagram Reels, YouTube Shorts, or TikTok links to your bot from mobile. The bot rejects all other chat IDs and refuses to start without `TELEGRAM_ALLOWED_CHAT_ID`. It only enqueues URLs; schedule `reels-sync process` via cron or `launchd` to digest the queue.

### MCP Server

Add the server to your MCP client configuration:

```json
{
  "mcpServers": {
    "reels-wiki": {
      "command": "/path/to/reels-wiki/.venv/bin/reels-wiki-mcp",
      "env": {
        "REELS_WIKI_CONFIG": "/path/to/reels-wiki/config.yaml"
      }
    }
  }
}
```

Read-only MCP tools (default): `get_queue_stats`, `search_vault_notes`, `search_library`, `get_library_source`, `get_library_item`. Write tools (`enqueue_reel`, `import_ig_export`, `process_reels_queue`, `reprocess_reel`) need `mcp: {write_tools: true}` in `config.yaml`. See [docs/cli-and-mcp.md](docs/cli-and-mcp.md).

### Python SDK

```python
from reels_wiki import enqueue, load_config, process_queue

cfg = load_config()
enqueue("https://www.instagram.com/reel/DAbCdEfGhIj/", "script", vault=cfg.vault_path)
process_queue(cfg, limit=3)
```

## How It Works

![reels-wiki Core Pipeline Architecture](assets/architecture-diagram.svg)

The package has four layers with dependencies pointing one way: **capture** (ingestion and the SQLite queue), **processing** (metadata, transcription, frame vision, evidence and synthesis), **knowledge** (the library database, knowledge items, review and search) and **integration** (Markdown and Obsidian notes through a `NoteExporter`, CLI, HTTP API, Developer Studio, MCP, Telegram, browser extension, Obsidian plugin). Obsidian is one integration, not a requirement. A CI test enforces the boundaries; see the [Architecture Guide](docs/architecture.md#layers).

### Step 1: URL normalization and deduplication

Every incoming URL variant (`/reel/`, `/reels/`, `/p/`, `/tv/`, optional `/<user>/`, and tracking query parameters) is reduced to its 11-character shortcode and normalized to `https://www.instagram.com/reel/<shortcode>/`.

`sources/.reels_queue.sqlite` (SQLite Queue Engine V2, WAL mode) is the authoritative queue store with transactional state transitions, worker leases, dead-letter tracking, and an audit event log. Legacy `inbox/reels-queue.jsonl` files migrate losslessly on first run, and v1 JSONL + `sources/.reels_index.json` mirrors remain supported for backward compatibility and portable export (`QueueManager.export_jsonl()`). Items left in `processing` by a crashed run are returned to `pending` (or `dead_letter` once attempts are exhausted) at the start of the next run, and runs are serialized by a per-vault process lock. With `queue.fencing: true` (off by default in this release), the runner and `reprocess` claim each job under a fencing token, keep the lease alive with a heartbeat, and every status write is refused once another worker has taken the job over. In the same mode, network, timeout, rate-limit and 5xx errors are retried with exponential backoff and jitter, and a job that exhausts its attempts moves to `dead_letter`. A forced re-run reuses the existing `note_path` and preserves user edits to `status`, `created`, and any Markdown outside `<!-- reels-wiki:generated:start/end -->`.

### Step 2: Multimodal extraction modes (`fast`, `balanced`, `deep`, `offline`, `custom`)

1. **Metadata**: Calls `yt_dlp` Python API with `extract_info(download=False)` to retrieve the caption, creator, duration, upload date, and subtitles.
2. **Audio transcription**: Runs only when the caption is shorter than `min_caption_chars` (default `150`) and no usable subtitles exist. Audio is downloaded to a temporary directory and transcribed with Groq `whisper-large-v3-turbo` or local `faster-whisper`.
3. **Frame OCR**: Runs only when both caption and transcript fall below `min_caption_chars` and `min_transcript_chars` (default `40`). `vision_frames` (default `4`) evenly spaced frames are extracted via `ffmpeg` and read with `gemini-2.5-flash`.

With `extraction.timed_segments: true` (experimental, off by default), subtitle cue times, Whisper segment times and per-frame vision notes with ffmpeg decoder timestamps are kept as timed evidence segments. With `artifacts.write_version: 3` (opt-in), artifacts are written as Artifact V3 with deterministic evidence ids and a run record; the previous file is kept under `sources/reels/.versions/`. Subtitle and image URLs from remote metadata are only fetched from public internet addresses.

Failures in any stage are recorded in the artifact `warnings` list instead of aborting the pipeline. Reels with zero extracted text are marked `skipped` without spending an LLM synthesis call. Extracted payloads are stored in `sources/reels/<shortcode>.json`. No media files are saved inside the vault.

### Step 3: Vault discovery and strict enforcement

Before synthesis, `reels-wiki` reads the vault to discover allowed folders from backticked folder tokens in `_CLAUDE.md` and `_index.md`, existing `#tags`, and existing note titles. `sources/` and `inbox/` are excluded as output destinations. You can override discovery with `allowed_folders` in `config.yaml`.

Model output is validated before writing:

- Invalid folders fall back to `default_folder`.
- File slugs are transliterated to ASCII (including Turkish characters).
- Tags are normalized against the vault taxonomy.
- `related_wikilinks` that do not match an existing note are rendered as plain text `(new note candidate) ...` to prevent broken links.
- Notes are written atomically inside the vault path using `python-frontmatter`.
- `_index.md` entries are inserted idempotently under the matching folder heading, and `_log.md` entries match the file's existing format.

### Step 4: Noise filtering and retries

The `AtomicNoteSynthesis` schema includes a `should_keep` boolean. Memes, trends, and low-signal posts are marked `skipped` with `skip_reason` stored in the index. Malformed JSON responses trigger repair retries and then fall back to `fallback_provider` if configured.

## Repository Layout

```text
reels-wiki/
├── assets/
│   ├── chrome-store/
│   │   ├── promo-marquee-1400x560.png
│   │   ├── promo-small-440x280.png
│   │   └── screenshot-1280x800.png
│   ├── architecture-diagram.svg
│   ├── logo.png
│   ├── promo-local-sync.jpg
│   ├── promo-never-lose.jpg
│   └── promo-offline-vault.jpg
├── bruno/
│   ├── environments/
│   │   └── local.bru
│   ├── 01-health.bru ... 11-search.bru     # v0 capture routes
│   ├── 12-v1-stats.bru ... 20-v1-unknown-route.bru  # read-only /v1 library API
│   └── bruno.json
├── docs/
│   ├── README.md
│   ├── architecture.md
│   ├── adr/
│   ├── cli-and-mcp.md
│   ├── compatibility.md
│   ├── configuration.md
│   ├── deployment.md
│   ├── example-walkthrough.md
│   ├── migration.md
│   ├── providers.md
│   ├── release-capabilities.md
│   ├── saved-posts-workflow.md
│   ├── search-and-curation.md
│   ├── shortcuts-and-extension.md
│   ├── step-by-step.md
│   ├── studio.md
│   ├── telegram-bot.md
│   └── troubleshooting.md
├── src/
│   └── reels_wiki/
│       ├── core/            # shared kernel: config, models, Artifact V3, egress guard
│       ├── ingestion/       # capture: URL normalization, Instagram export import, queue manager
│       ├── storage/         # capture: SQLite queue (leases, dead letter, event log)
│       ├── extractors/      # processing: extractor registry and mock fixtures
│       ├── providers/       # processing: provider registry and the mock provider
│       ├── knowledge/       # processing: evidence fusion, knowledge contract validation and guards
│       ├── prompts/         # processing: Jinja2 prompt templates
│       ├── pipeline/        # extractor, synthesizer, runner, leases, library sync
│       ├── library/         # knowledge: library database, items, search, read API v1, retrieval gate
│       ├── integrations/    # integration: Obsidian note exporter
│       ├── vault/           # integration: Markdown notes, digest, search
│       └── interfaces/      # integration: CLI, HTTP server, Developer Studio, MCP server, Telegram bot
├── extension/
│   ├── icons/
│   ├── store-assets/
│   ├── STORE_LISTING.md
│   ├── background.js
│   ├── manifest.json
│   ├── popup.css
│   ├── popup.html
│   └── popup.js
├── obsidian-plugin/
│   ├── main.js
│   ├── manifest.json
│   ├── README.md
│   └── styles.css
├── site/
│   ├── architecture-diagram.html
│   ├── architecture-diagram.svg
│   ├── favicon.ico
│   ├── favicon.png
│   ├── index.css
│   ├── index.html
│   ├── index.js
│   ├── llms.txt
│   ├── privacy.html
│   ├── robots.txt
│   └── sitemap.xml
├── tests/
│   ├── test_cli.py
│   ├── test_e2e_vault.py
│   ├── test_extractor.py
│   ├── test_http_server.py
│   ├── test_ig_export.py
│   ├── test_mcp_server.py
│   ├── test_pipeline.py
│   ├── test_queue_manager.py
│   ├── test_search.py
│   ├── test_synthesizer.py
│   ├── test_telegram_bot.py
│   └── test_writer.py
├── config.example.yaml
├── docker-compose.yml
├── Dockerfile
├── Makefile
├── pyproject.toml
└── SKILL.md
```

Tests run offline via `make test` (`pytest`) without making network or LLM API calls. You can also verify the live HTTP ingest server endpoints using the Bruno collection (`make api-test TOKEN=<token>` against `make serve`, see [docs/shortcuts-and-extension.md](docs/shortcuts-and-extension.md#http-endpoint-tests-bruno)). `make retrieval-gate` and `make benchmark` run the offline retrieval and extraction benchmarks.

## Documentation and Governance

- [Architecture Guide](docs/architecture.md)
- [Step-by-Step Guide](docs/step-by-step.md)
- [Saved Posts Workflow](docs/saved-posts-workflow.md)
- [Telegram Bot Setup](docs/telegram-bot.md)
- [Deployment and Scheduling](docs/deployment.md)
- [Apple Shortcuts & Browser Extension](docs/shortcuts-and-extension.md)
- [Example Walkthrough](docs/example-walkthrough.md)
- [CLI and MCP Reference](docs/cli-and-mcp.md)
- [Developer Studio](docs/studio.md)
- [Search, Curation & Digests](docs/search-and-curation.md)
- [Configuration Reference](docs/configuration.md)
- [Migration Policy](docs/migration.md)
- [Component Versions and Compatibility](docs/compatibility.md)
- [Release Capability Manifest](docs/release-capabilities.md)
- [ADR-001: SQLite Queue V2](docs/adr/adr-001-sqlite-queue-v2.md)
- [ADR-002: Artifact Schema V2](docs/adr/adr-002-artifact-schema-v2.md)
- [AI Benchmark Corpus](benchmarks/README.md)
- [Providers Guide](docs/providers.md)
- [Troubleshooting Guide](docs/troubleshooting.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [Roadmap](ROADMAP.md)
- [MIT License](LICENSE)

## Notes and Limits

- Multi-platform ID normalization: Instagram URLs resolve to 11-character shortcodes (`[A-Za-z0-9_-]`, including `/share/...` HTTP redirects), YouTube Shorts normalize to `yt_<id>`, and TikTok video URLs normalize to `tt_<id>`.
- Carousel and image-only photo posts (`/p/`) are accepted: when `yt-dlp` finds no video stream, downloaded carousel/thumbnail frames are routed to Gemini Vision OCR. Use `import-ig --reels-only` to skip `/p/` posts during bulk import.
- Note titles are generated in Turkish for Turkish content and technical English otherwise.
- Offline synthesis is supported via `synthesis.provider: ollama` against any OpenAI-compatible local endpoint (`http://localhost:11434/v1`), requiring no cloud API keys when paired with `whisper_provider: local`.
- Provider integrations for Groq, Google GenAI, and `yt-dlp` are isolated in `extractor.py` and `synthesizer.py` so upstream SDK changes only require edits in those two files.
