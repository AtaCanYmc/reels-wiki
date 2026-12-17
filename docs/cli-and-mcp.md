# CLI and MCP Reference

## CLI (`reels-sync`)

Global flags must appear **before** the subcommand:

```bash
reels-sync [--config PATH] [--vault PATH] [--json] [-v] <subcommand>
```

| Flag | Description |
| :--- | :--- |
| `--config PATH` | Path to `config.yaml` |
| `--vault PATH` | Override the vault path (the Markdown folder that receives notes) |
| `--json` | Emit machine-readable JSON to stdout (logs go to stderr) |
| `-v`, `--verbose` | Enable debug logging |

### Subcommands

| Command | Description | Key Flags |
| :--- | :--- | :--- |
| `demo` | Run zero-credential offline demo against a bundled sample Reel artifact | `--vault PATH` |
| `ingest <url>` | Enqueue an Instagram, YouTube Shorts, or TikTok URL | `--source`, `--force` |
| `import-ig <path>` | Bulk-import from `saved_posts.json` or export folder | `--reels-only`, `--force` |
| `process` | Run waterfall extraction, synthesis, and note writing | `--limit N`, `--dry-run`, `--retry-failed`, `--force`, `--workers N` |
| `reprocess [shortcode]` | Re-synthesize from `sources/reels/<code>.json` | `--all`, `--dry-run` |
| `stats` | Show queue counts, artifact count, extraction `stages`, and `llm_usage` token/retry metrics | None |
| `library import` | Experimental. Backfill the Knowledge Library (`sources/library.sqlite`) from stored artifacts and the queue; safe to rerun. Works without a vault | `--dry-run` |
| `library search <query>` | Experimental. Full-text search (FTS5) of library items and evidence; capitals, Turkish letters and accents match their plain forms. Works without a vault | `--limit N`, `--include-rejected` |
| `library doctor` | Experimental. Report where the queue, artifact files and library disagree (artifacts missing or stale in the library, processed jobs without an artifact, library sources without a job); exits non-zero while issues remain open | `--repair` (re-import artifacts that are missing or stale) |
| `doctor` | Verify Python, `ffmpeg`, cookies, API keys, and vault permissions | None |
| `init` | Run the setup wizard (storage, extraction/fallbacks, synthesis/keys, Telegram) and `doctor`. Sets up a library without a vault unless you answer yes to the vault question or pass `--vault` | `--env-path PATH`, `--force` |
| `telegram` | Start long-polling Telegram share capture bot | None |
| `mcp` | Start MCP server over stdio | None |
| `serve` | Start the local HTTP server: the unversioned v0 routes (`/health`, `/stats`, `/queue`, `/search`, `/ingest` with optional `process: true`, `/process`, `/reprocess`, `/digest`), the [`/v1` API](#http-read-api-v1) and the [Developer Studio](studio.md) at `/studio` | `--host`, `--port` |
| `studio` | Start the HTTP server and print the Developer Studio URL; with no usable config, or with `--setup`, start the [setup wizard](studio.md#setup-wizard) instead; `--mock` runs offline with fixtures and the mock provider | `--host`, `--port`, `--setup`, `--mock`, `--sandbox`, `--fixtures`, `--no-seed`, `--process` |
| `digest` | Generate summary note grouping recent vault notes by tag | `--days N`, `--tag TAG`, `--dry-run` |
| `search <query>` | Search vault notes via hybrid keyword + local embeddings (`sources/.embeddings.sqlite`) | `--limit N`, `--backend`, `--reindex` |
| `review` | Interactively promote, retag, or archive `status: inbox` vault notes | `--limit N` |

Without `vault_path` (only `library_path` set), `ingest`, `import-ig`, `stats`, `doctor`, `telegram`, `library`, `process`, `reprocess`, `serve`, `studio`, `reels-sync mcp` and the `reels-wiki-mcp` entry point work; `process` and `reprocess` then write knowledge items to the library and no Markdown. `search`, `digest` and `review` need a vault because they read notes, and so do the matching routes and tools: `/search` and `/digest` answer 409 and `search_vault_notes` returns an error. See [Configuration](configuration.md#library-path-library_path).

### Output Modes

- **Default (Terminal UI)**: Renders Rich panels, tables, and live per-item progress rows during `process` and `reprocess`.
- **Machine-Readable (`--json`)**: Emits pure JSON to stdout and sends logs to stderr, bypassing Rich formatting.

### Examples

```bash
# Run zero-credential offline demo in a starter vault
reels-sync demo --vault ./reels-wiki-demo-vault

# Enqueue a single Reel URL
reels-sync ingest "https://www.instagram.com/reel/ABC12345678/?igsh=xyz"

# Import saved posts from Instagram export (Reels only)
reels-sync import-ig ~/Downloads/instagram-export/saved_posts.json --reels-only

# Preview next 5 queued items without writing notes
reels-sync process --limit 5 --dry-run

# Process up to 10 items and retry previously failed ones
reels-sync --json process --limit 10 --retry-failed

# Re-synthesize a single stored artifact without re-downloading
reels-sync reprocess ABC12345678

# Check queue and index stats as JSON
reels-sync --json stats

# Run runtime diagnostics in human-readable or JSON format
reels-sync doctor
reels-sync --json doctor

# Start local HTTP ingest server for Shortcuts and browser extensions
reels-sync serve

# Generate weekly summary note for notes from the past 7 days
reels-sync digest --days 7

# Generate topic-scoped summary note across the last 30 days
reels-sync digest --days 30 --tag ai-agents

# Interactively curate inbox notes (promote to evergreen, retag, or archive)
reels-sync review --limit 10

# Backfill the experimental Knowledge Library and check it against the queue
reels-sync library import --dry-run
reels-sync library import
reels-sync --json library doctor --repair
reels-sync library search "kırmızı çorba" --limit 5

# Search vault notes via keyword or local Ollama/fastembed index
reels-sync search "ffmpeg framing" --backend ollama
```

## MCP Server (`reels-wiki-mcp`)

Run via `reels-wiki-mcp` or `reels-sync mcp` over `stdio` transport.

The server is read-only by default. Tools act on the configured library and vault; no tool accepts a per-call `vault_path`. Every tool carries MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`) where the installed SDK supports them.

Read-only tools (always on):

| Tool | Parameters | Description |
| :--- | :--- | :--- |
| `get_queue_stats` | none | Return index status counts and artifact count |
| `search_vault_notes` | `query`, `limit=10`, `backend="none"` | Search Markdown notes inside the vault via hybrid keyword + local embedding index |
| `search_library` | `query`, `limit=10` | Full-text search of library items and evidence, with cited excerpts and times (API v1) |
| `get_library_source` | `source_id` | One source (for example `ig:<shortcode>`) with its evidence and items (API v1) |
| `get_library_item` | `item_id` | One knowledge item with resolved citations (API v1) |

Write tools, registered only with `mcp: {write_tools: true}` in `config.yaml`:

| Tool | Parameters | Description |
| :--- | :--- | :--- |
| `enqueue_reel` | `url`, `source="mcp"`, `force=False` | Enqueue URL with shortcode deduplication |
| `import_ig_export` | `export_path`, `reels_only=False`, `force=False` | Bulk-import Instagram data export |
| `process_reels_queue` | `limit=10`, `dry_run=False`, `retry_failed=False`, `force=False` | Process pending queue items |
| `reprocess_reel` | `shortcode=None`, `all_items=False` | Re-synthesize from stored `sources/reels/<code>.json` artifacts |

Upgrading from 0.1.x: the write tools are now opt-in, and `vault_path` is no longer a tool parameter. Set `mcp.write_tools: true` to get the write tools back, and run one server per vault if you used `vault_path` to switch vaults.

## HTTP read API v1

`reels-sync serve` also serves a versioned, read-only API over the library. It needs the same token as the other routes. Every response has `api_version: 1`; version 1 only ever gains fields. The unversioned routes (`/stats`, `/queue`, `/search`, `/ingest`, `/process`, `/reprocess`, `/digest`) are unchanged.

| Route | Description |
| :--- | :--- |
| `GET /v1/stats` | Queue statistics |
| `GET /v1/library/search?q=&limit=` | Library search (items, evidence, sources) |
| `GET /v1/library/sources?limit=&offset=` | Sources, newest first, with item counts |
| `GET /v1/library/sources/<source_id>` | One source with evidence and items |
| `GET /v1/library/items/<item_id>` | One item with citations |
| `GET /v1/system/health`, `/config`, `/providers`, `/storage`, `/logs` | Read-only diagnostics for the [Developer Studio](studio.md) |
| `GET /v1/setup/state`, `/v1/setup/diagnostics`; `POST /v1/setup/validate`, `/providers/test`, `/apply`, `/verify` | The Studio [setup wizard](studio.md#setup-wizard) |
| `GET /v1/config/state`, `/file`, `/schema`, `/environment`, `/conflicts`, `/history`; `POST /v1/config/preview`, `/save`, `/secrets`, `/rollback`, `/reload` | The Studio [configuration manager](studio.md#configuration-manager) (local clients only by default) |
| `GET /v1/queue/jobs`, `/v1/queue/jobs/<shortcode>`, `.../events` | Queue jobs with lease state and event history (Studio Queue Inspector) |
| `GET /v1/tasks`, `/v1/tasks/<task_id>` | Background tasks started from the Studio |
| `GET /v1/library/search/explain`, `/v1/library/eval` | Query explain and the retrieval gate on the bundled corpus (Studio Search Workbench); `/v1/library/search` also takes `include_rejected=1` |
| `GET /v1/sandbox/faults`; `POST /v1/sandbox/faults`, `/v1/sandbox/leases/<shortcode>/expire`, `/v1/sandbox/jobs/<shortcode>/retry-now` | Fault and lease injection; only in a `studio --mock` sandbox (404 elsewhere) |
| `GET /v1/library/items`, `/v1/library/items/<item_id>/reviews` | Items for review with counts, and an item's review history (Studio Knowledge Review) |
| `POST /v1/captures`, `/v1/tasks`, `/v1/queue/jobs/<shortcode>/requeue`, `/v1/library/items/<item_id>/review` | Studio write routes; only with `http.write_api: true` and a loopback (or no) `Origin` |
| `GET /v1/library/sources/<source_id>/runs`, `/v1/library/runs/<run_id>`, `/v1/library/evidence/<evidence_id>` | Processing runs and evidence tracing (Studio Evidence Inspector) |
| `GET /v1/library/run-metrics` | Run wall time, per-stage time, tokens and cost grouped by kind and engine, mock vs real (Studio Processing Lab) |
