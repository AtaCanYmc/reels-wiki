# Configuration

## Config File Lookup

`reels-wiki` searches for `config.yaml` in this order:

1. `--config <path>` CLI flag
2. `$REELS_WIKI_CONFIG` environment variable
3. `./config.yaml` in the current working directory
4. `~/.config/reels-wiki/config.yaml`

The `.env` beside the `config.yaml` that was found is also loaded, after the environment and the working directory's `.env`, so it never overrides them. `reels-sync init` and the [Studio setup wizard](studio.md#setup-wizard) write keys there. Values that `init` writes for skipped keys (`your_groq_api_key` and the like) count as unset.

Unknown keys in `config.yaml` are rejected at load time (`extra="forbid"`). `schema_version: 1` is optional and defaults to `1`; deprecated keys emit a `DeprecationWarning` before removal. See [Migration Policy](migration.md).

## Vault Path Override

`--vault <path>` and `$REELS_WIKI_VAULT` override `vault_path` from `config.yaml`.

## Library Path (`library_path`)

`library_path` is where the capture queue, extraction artifacts and indexes live (`sources/` and `inbox/` under it). It defaults to `vault_path`, so existing setups change nothing. `$REELS_WIKI_LIBRARY` overrides it.

With only `library_path` set and no `vault_path`, reels-wiki runs without an Obsidian vault. Capture (`ingest`, `import-ig`, the Telegram bot) and `stats` and `doctor` work as usual. The MCP server works through the `reels-wiki-mcp` entry point; `reels-sync mcp`, `reels-sync serve` and `reels-sync studio` without `--mock` still refuse to start without a vault. `process` and `reprocess` also work: they use the evidence-id contract (`synthesis.contract: knowledge`) and write sources, evidence and knowledge items to the library database, which is always on in this mode, and they write no Markdown. Without a vault a library write failure fails the job, so it is retried, because the library is the only output. Read results with `reels-sync library search` or the `/v1` API. Only the commands that read or write Markdown notes (`search`, `digest`, `review`) need a vault.

`reels-sync init` sets up a library without a vault by default. Answer yes to the vault question, or pass `--vault`, to also write notes. Existing `config.yaml` files are not changed.

### Knowledge Library database (`library.enabled`)

With `library.enabled: true`, each processed source is also recorded in `<library_path>/sources/library.sqlite` (sources, captures, artifacts and timed evidence). It is off by default and a library write failure never fails a job; it is reported as a warning. `reels-sync library import [--dry-run]` backfills it from the artifacts already under `sources/reels/` and is safe to run again. `reels-sync library doctor [--repair]` reports queue jobs and artifacts that are missing from the library and, with `--repair`, imports them. `reels-sync library search "query"` searches items and evidence without a vault; capitals, Turkish letters and accents match their plain forms (`KIRMIZI` finds `kırmızı`, `corba` finds `çorba`). Schema migrations are versioned and the file is backed up before one runs.

## Custom Note Template (`template_path`)

Set `template_path` in `config.yaml` to render custom Markdown bodies via a sandboxed Jinja2 environment while keeping required frontmatter (`status`, `created`) and `_index.md` / `_log.md` invariants intact. See [Deployment and Scheduling](deployment.md#5-custom-note-templates-template_path) for available template variables.

## Environment Variables

| Variable | Required For | Description |
| :--- | :--- | :--- |
| `GROQ_API_KEY` | Whisper / Groq LLM | API key for Groq transcription and synthesis |
| `GEMINI_API_KEY` | Gemini Vision / LLM | API key for frame OCR and Gemini synthesis |
| `TELEGRAM_BOT_TOKEN` | `reels-sync telegram` | Bot token from `@BotFather` |
| `TELEGRAM_ALLOWED_CHAT_ID` | `reels-sync telegram` | Numeric Telegram chat ID; bot refuses to start if missing or non-numeric |
| `REELS_WIKI_HTTP_TOKEN` | `reels-sync serve` | Bearer token required when binding to non-loopback hosts (e.g. `0.0.0.0`) |
| `REELS_WIKI_CONFIG` | Optional | Path to `config.yaml` |
| `REELS_WIKI_VAULT` | Optional | Override `vault_path` |
| `REELS_WIKI_LIBRARY` | Optional | Override `library_path` |

## Telegram Capture Bot

The Telegram bot (`reels-sync telegram` or `reels-wiki-telegram`) enqueues Instagram, YouTube Shorts, and TikTok URLs from `TELEGRAM_ALLOWED_CHAT_ID` with `source="telegram"`. Messages from any other chat ID are ignored. It does not trigger `process`.

## Extraction Policy (`extraction:`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `mode` | `balanced` | Multimodal extraction mode: `fast` (metadata/caption only), `balanced` (cost-aware waterfall), `deep` (caption + audio + visual regardless of caption length), `offline` (local Whisper only, no cloud vision), or `custom` |
| `whisper_provider` | `groq` | Audio transcription backend: `groq` or `local` (`faster-whisper`) |
| `enable_whisper_fallback` | `true` | Enable audio transcription stage |
| `enable_vision_fallback` | `true` | Enable frame OCR/vision stage |
| `min_caption_chars` | `150` | Captions shorter than this trigger audio transcription (`balanced` mode) |
| `min_transcript_chars` | `40` | Caption and transcript both below their thresholds trigger the vision stage |
| `vision_frames` | `4` | Number of evenly spaced frames sent to the vision model (1 to 12) |
| `vision_model` | `gemini-2.5-flash` | Gemini model used for frame vision |
| `timed_segments` | `false` | Experimental. Keep subtitle cue times, Whisper segment times and per-frame vision notes (with ffmpeg decoder timestamps) as timed evidence instead of flat text. Groq timing and the Gemini frame response are not yet checked against the live APIs |

## Synthesis Providers (`synthesis:`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `provider` | `groq` | Primary synthesis backend: `groq`, `gemini`, or `ollama` |
| `fallback_provider` | `null` | Secondary backend (`groq`, `gemini`, or `ollama`) tried if primary fails |
| `groq_model` | `openai/gpt-oss-120b` | Model used when provider is `groq` |
| `gemini_model` | `gemini-2.5-flash` | Model used when provider is `gemini` |
| `ollama_base_url` | `http://localhost:11434/v1` | OpenAI-compatible base URL for `ollama` or local LLM servers |
| `ollama_model` | `llama3.1:8b` | Local model name when provider is `ollama` |
| `ollama_api_key` | `ollama` | Bearer token sent to the OpenAI-compatible local endpoint |
| `folder_prompts` | `{}` | Mapping of folder names (e.g. `tools`, `learning`) to synthesis guidance appended to the prompt |
| `contract` | `atomic` | `atomic` uses the note prompt. `knowledge` uses the evidence-id contract: the model cites numbered evidence (E1, E2, ...) and never writes quotes or times; items are validated, rejections logged, and the note is built from the items. Items are stored only with `library.enabled: true` |

## AI Providers and Models (`ai:`)

Optional. Named provider connections (`ai.providers`) and a model with fallbacks per task (`ai.tasks.synthesis`,
`extraction`, `vision`, `transcription`, `embeddings`, `classification`, `reranking`). Any OpenAI-compatible API or
local server works; keys are referenced by `api_key_env` and stored in `.env`. A task left unset keeps the
`synthesis:` and `extraction:` settings above. See [Providers: any provider, your own key](providers.md#5-any-provider-your-own-key-ai).

## Top-Level Vault & HTTP Options

| Top-Level Key | Default | Description |
| :--- | :--- | :--- |
| `allowed_folders` | `null` | Folder whitelist (accepts a YAML list or comma-separated string; `null` uses auto-discovery) |
| `default_folder` | `null` | Fallback folder used when the LLM chooses a folder outside `allowed_folders` |
| `enable_backlinks` | `false` | When `true`, append reciprocal `- [[source_slug|source_title]]` links into related existing notes |
| `http_access_logs` | `true` | Emit `reels_wiki.http` INFO access logs for incoming requests in `reels-sync serve` |

## MCP Tools (`mcp:`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `write_tools` | `false` | Opt-in. Registers the MCP write tools (`enqueue_reel`, `import_ig_export`, `process_reels_queue`, `reprocess_reel`). Without it the server exposes read-only tools only. No tool takes a per-call `vault_path`. See [CLI and MCP Reference](cli-and-mcp.md#mcp-server-reels-wiki-mcp) |

## HTTP Write API (`http:`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `write_api` | `false` | Opt-in. Enables the Developer Studio write routes (`POST /v1/captures`, `POST /v1/tasks`, `POST /v1/queue/jobs/<shortcode>/requeue`, `POST /v1/library/items/<item_id>/review`). They also need the API token and refuse any non-loopback `Origin`. The v0 routes (`/ingest`, `/process`, ...) are not affected. See [Developer Studio](studio.md#write-routes) |
| `config_editor` | `local` | Who may use the Studio [configuration manager](studio.md#configuration-manager): `local` (clients on this computer, with the token), `remote` (any client with the token) or `off`. Saving there also needs `write_api` or `reels-sync studio --setup` |

## Queue Execution (`queue:`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `fencing` | `false` | Opt-in. Claim each job under a fencing token, renew the lease with a heartbeat, refuse status writes from a worker that lost its lease, and retry transient errors with exponential backoff and jitter before `dead_letter`. The queue schema columns it needs are added on upgrade whether or not this switch is on (an additive migration that first backs the old file up to `sources/.reels_queue.sqlite.bak-v1`). Planned to become the default after one release |
| `lease_ttl_seconds` | `120` | Lease lifetime (10 to 3600) |
| `heartbeat_seconds` | `40` | Lease renewal interval; must be at most half of `lease_ttl_seconds` |

## Artifact Format (`artifacts:`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `write_version` | `2` | `2` writes the current format, byte-identical to 0.1.5. `3` (opt-in) writes Artifact V3: deterministic `ev_` evidence ids, modality, timing source and a run record, and copies the old file to `sources/reels/.versions/` on the first V3 write. See [Migration Policy](migration.md) |

## Mock Mode (`mock:`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `enabled` | `false` | Development only. Extraction returns synthetic fixture artifacts instead of downloading, synthesis uses the built-in `mock` provider, and queue processing runs under an offline guard that refuses every non-loopback network connection. No API key is needed and no paid call can be made |
| `fixtures_path` | none | Optional folder of `<shortcode>.json` artifacts. A file there overrides the bundled fixture for that shortcode; an unknown shortcode gets a deterministic generated artifact |

`reels-sync studio --mock --sandbox <dir>` sets this up in a separate sandbox folder without touching your config. See [Developer Studio](studio.md#mock-mode-and-sandbox).

## Run Pricing (`pricing:`)

Token prices used to put a cost on each library run (Developer Studio run metrics). Empty by default, and then every run costs 0: the Studio never shows a cost you did not configure.

```yaml
pricing:
  groq:llama-3.3-70b-versatile: {input_usd_per_mtok: 0.59, output_usd_per_mtok: 0.79}
  gemini: {input_usd_per_mtok: 0.10, output_usd_per_mtok: 0.40}
```

| Key | Default | Description |
| :--- | :--- | :--- |
| `<provider>:<model>`, `<model>` or `<provider>` | none | Looked up in that order for each run. `input_usd_per_mtok` and `output_usd_per_mtok` are USD per million tokens (default 0, never negative). Cost is stored per run in micro-dollars as `tokens_in * input + tokens_out * output` |

Only synthesis calls report token counts, so only synthesis runs are priced; Whisper and vision calls are timed but not costed. Check current prices with your provider; the numbers above are an example.

## Examples

### Minimal `config.yaml`

```yaml
schema_version: 1
vault_path: /path/to/ObsidianVault

extraction:
  whisper_provider: groq

synthesis:
  provider: groq
```

### Without a vault

```yaml
schema_version: 1
library_path: ~/reels-wiki-library   # queue, artifacts and indexes; no Obsidian vault needed

library:
  enabled: true                      # experimental: also record sources and evidence in sources/library.sqlite
```

Capture, `stats`, `doctor`, `library`, the Telegram bot, `process` and `reprocess` all work with this file. Without a vault, `process` writes knowledge items to the library and no Markdown, and the library is recorded whether or not `library.enabled` is set. Add `vault_path` for the note commands (`search`, `digest`, `review`) or to also write notes.

### Minimal `.env`

```dotenv
GROQ_API_KEY=gsk_your_groq_key_here
GEMINI_API_KEY=AIza_your_gemini_key_here
TELEGRAM_BOT_TOKEN=123456:ABC-DEF_your_bot_token
TELEGRAM_ALLOWED_CHAT_ID=987654321
```

### Override Config and Vault at Runtime

```bash
REELS_WIKI_VAULT=/tmp/test-vault reels-sync --config ./config.yaml stats
```

