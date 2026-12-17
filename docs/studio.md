[Back to Documentation](README.md)

# Developer Studio

The Developer Studio is a local, developer-facing page for operating and inspecting `reels-wiki` during development. It is served by the same HTTP server as the ingest routes and the `/v1` read API, and it reads the same queue and library databases. It keeps no data of its own.

The Studio is built in small steps. This page lists what is available now.

## Start it

```bash
reels-sync studio           # or: reels-sync serve, make serve
```

`reels-sync studio` prints the Studio URL with the API token in its `#token=` fragment, so the link opens signed in; the fragment never reaches the server or its logs. With `serve`, open `http://127.0.0.1:8765/studio` and paste the token it prints (or the value of `REELS_WIKI_HTTP_TOKEN`). The token is kept in the browser tab's `sessionStorage` only and is sent as a bearer header.

## Setup wizard

On a new computer, `reels-sync studio` finds no usable configuration and starts the setup wizard instead of the Studio. `reels-sync studio --setup` opens it when a configuration exists, and **Settings: Setup wizard** in the Studio reopens it at any time.

```bash
reels-sync studio           # no config yet: the wizard starts
reels-sync studio --setup   # change an existing setup
```

The wizard has six steps, with Back and Continue, inline errors on the field they concern, and a progress bar:

1. **Welcome.** Quick setup (a library in `~/reels-wiki-library` and one provider), Advanced setup (every option below), or Sandbox / demo. It shows what it found on disk: a new install, a working one, an incomplete one (with what is missing) or a configuration that does not load.
2. **System check.** Python 3.10+, the required packages, SQLite with FTS5 and a writable config folder are required. FFmpeg and the optional packages (`groq`, `google-genai`, `faster-whisper`, `mcp`) only enable steps; each failing item says how to fix it.
3. **Storage.** Knowledge Library only (recommended; no Obsidian needed), an existing Obsidian vault, any Markdown folder, or a custom location. It shows where captures, the SQLite databases, artifacts and notes will live. Folders must be absolute (or start with `~/`); `..` segments, files, the filesystem root, the home folder itself and system folders are refused. An Obsidian vault must already exist.
4. **AI providers.** Groq, Gemini or Ollama for notes and knowledge items, an optional fallback, Groq or local Whisper for audio, and Gemini frame reading. Each key is marked required (the primary provider's) or optional (fallback, Whisper, vision) for the choices made, and whether one is already stored. **Test connection** lists the provider's models with the typed or stored key.
5. **Integrations**, all optional: Studio write controls (`http.write_api`, off by default), Obsidian backlinks, MCP (with the client config snippet and `mcp.write_tools`), the Telegram bot token and chat id, and how to connect the browser extension.
6. **Review.** The settings, the keys still missing, and the exact `config.yaml` that will be saved. **Save and verify** writes it, restarts the Studio on it, then runs the doctor and an offline sample pipeline (a fixture reel through the mock provider in a temporary sandbox, so your library is not touched) and shows a completion report.

**What it writes.** `config.yaml` goes to the file `load_config` would read, else `~/.config/reels-wiki/config.yaml` (or `--config`); the page never chooses the path. Keys go to the `.env` beside it, merged key by key (other lines stay), with mode 600; that `.env` is loaded with the config. Nothing else in your folders changes except the library folder and its database, which are created if missing.

**Safety.**

- An existing `config.yaml` is replaced only after you confirm, and only if it has not changed since the wizard read it; the old file and any replaced `.env` are kept as `<name>.bak-<UTC time>`. Saving the same settings again writes nothing.
- Existing data is never deleted. An incomplete setup is repaired by saving again.
- Keys are never sent back to the page or logged: responses say only whether each key is set, and the draft the browser keeps to resume setup (in `localStorage`) holds no keys.
- Wizard routes need the API token and refuse any Origin but this server's own loopback page. Saving also needs setup mode or `http.write_api: true`, and is refused while the Studio runs a mock sandbox. One save runs at a time (a second gets 409).
- Sandbox / demo prepares a marked sandbox folder and restarts the Studio on it in mock mode; it never writes your config and makes no network calls (connection tests are refused).
- "Save progress and exit" keeps the draft in this browser; the wizard resumes at the same step.

`reels-sync init` still works as before in the terminal.

The wizard's **Edit files directly** button opens the [configuration manager](#configuration-manager), which also works in `--setup` mode.

## Configuration manager

**Settings: Configuration** edits the `config.yaml` that `reels-sync` loads and the `.env` beside it (the same pair the setup wizard and `reels-sync init` write). Nothing else on disk can be read or written from it.

| Tab | What it does |
| :--- | :--- |
| Settings | A form for every setting of the `Config` model, grouped (storage, AI providers and models, extraction, queue, library, HTTP, MCP, mock). Each field shows its type, range, default, whether `config.yaml` sets it, the value the running server uses and the environment variable that overrides it. **Use default** removes the line. Settings added to the model later appear here automatically; maps such as `pricing` or `synthesis.folder_prompts` are edited in the raw tab |
| config.yaml | Raw editor with syntax highlighting, line numbers and validation as you type. Errors name the line, the setting and a fix (unknown key, wrong value, YAML syntax) |
| .env | Raw editor for the environment file, with the same checks (malformed lines, duplicates, placeholders, chat id format) |
| API keys | Set, replace, remove and test credentials. Any `..._API_KEY`, `..._TOKEN` or `..._SECRET` name can be added for another provider |
| Environment | Every variable reels-wiki reads, where its value comes from (environment, working-directory `.env`, this `.env`) and whether it is set |
| History | Every earlier version with its reason and hash, a diff against the current file, and **Restore** |

The header lists **conflicts**: another `config.yaml` that is loaded before this one, `REELS_WIKI_VAULT` / `REELS_WIKI_LIBRARY` replacing a YAML path, a key in both `config.yaml` and the environment, a `.env` value that the process environment hides, the same key in two `.env` files, and settings the running server has not applied yet.

**Saving.** Every save shows the changed settings, a before/after diff and the validation result, and needs a confirmation checkbox. An invalid edit is never written. The visual editor changes lines in place, so comments and order stay; a file too unusual to edit line by line is rewritten cleanly, and the review says comments will be dropped. A tab with unsaved edits is marked, and leaving the page asks first.

**Applying.** `reels-sync studio` restarts itself in place on the saved files (**Reload Studio**, same port and token). Other servers say a restart is needed, and so do changes to `REELS_WIKI_HTTP_TOKEN` or a variable the shell also sets (`load_dotenv` never overrides the environment). Running `serve`, `telegram` or `mcp` processes need a restart too.

**Safety.**

- Only two files, chosen by the server: requests name `config` or `env`, never a path. Version ids are checked against a fixed pattern, and symbolic links, files over 256 KB and anything outside the config folder are refused.
- Credentials never reach the page, the API or the logs. Values of secret-named keys (`*_api_key`, `*_token`, `*_secret`, `*password`, `TELEGRAM_ALLOWED_CHAT_ID`) arrive as `********`; leave the mask to keep the stored value. A secret written in a form that cannot be masked (a YAML block scalar or anchor) hides the raw text entirely. Diffs, validation messages and errors are masked too.
- An existing file is replaced only with confirmation and the hash the editor read (409 `confirm_required` or `changed` otherwise). Each write keeps a copy first in `.reels-wiki-config-history/` beside `config.yaml` (folder 0700, files 0600, last 50 per file); setup wizard backups (`config.yaml.bak-*`) are listed in History as well. A restore backs up the current file first.
- Writes are atomic. `.env` is always 0600; `config.yaml` keeps its mode without group or other write access. The file cards flag permissions that are too open.
- `http.config_editor` decides who may use it: `local` (default) answers only to clients on this computer, `remote` allows any client with the token (the server must then be bound beyond loopback, which already needs `REELS_WIKI_HTTP_TOKEN`), `off` hides it. The routes always need the token (a server started without authentication refuses them) and refuse any Origin but this page's own, for reads too. Saving also needs `http.write_api: true` or `reels-sync studio --setup`, and is refused in a mock sandbox.

## Mock mode and sandbox

```bash
reels-sync studio --mock --sandbox ./reels-wiki-studio-sandbox --process   # or: make studio-mock
```

`reels-sync studio` starts the same server as `serve` and prints the Studio URL. With `--mock` it runs without paid API calls:

- Extraction returns synthetic fixture artifacts (Turkish and English, captions, transcripts, OCR and visual segments, one empty reel that is skipped). `--fixtures <dir>` adds `<shortcode>.json` files that override them.
- Synthesis uses the built-in `mock` provider, which builds knowledge items only from the cited evidence lines it is given.
- Queue processing and reprocessing run under an offline guard: any connection to a non-loopback host fails with `OfflineModeError`, so a code path that would reach a real provider fails the job instead of spending money.
- `--sandbox <dir>` (default `./reels-wiki-studio-sandbox`) uses a library-only config in that folder, never your vault or library. The folder gets a `.reels-sandbox` marker; a non-empty folder without it is refused. The sandbox turns on fencing, the library, Artifact V3 and the knowledge contract.
- The sandbox queue is seeded with the bundled fixture URLs unless `--no-seed` is given; `--process` processes them before the server starts.
- A sandbox turns on `http.write_api`, so the Capture Playground, the Processing Lab and Requeue work there without touching your config.

`--mock` always runs in a sandbox: without `--sandbox` it uses `./reels-wiki-studio-sandbox`, never your config, vault or library. To run mock mode over your own config instead, set [`mock.enabled: true`](configuration.md#mock-mode-mock) and use `reels-sync serve` or `reels-sync studio` without `--mock`. The mode tag at the top of the Studio shows `MOCK`, and System Diagnostics lists the mock providers with `paid_calls_possible: false`.

## Panels

| Panel | Status | Routes |
| :--- | :--- | :--- |
| System Diagnostics | Available | `/v1/system/*` |
| Queue Inspector | Available | `/v1/queue/jobs*` |
| Evidence Inspector | Available | `/v1/library/sources/<id>/runs`, `/v1/library/runs/<id>`, `/v1/library/evidence/<id>` |
| Capture Playground | Available (writes need `http.write_api`) | `POST /v1/captures` |
| Processing Lab | Available (writes need `http.write_api`) | `POST /v1/tasks`, `GET /v1/tasks*` |
| Knowledge Review | Available (reviews need `http.write_api`) | `GET /v1/library/items*`, `POST /v1/library/items/<id>/review` |
| Search Workbench | Available | `/v1/library/search`, `/v1/library/search/explain`, `/v1/library/eval` |
| AI providers | Available (saving needs `http.write_api`) | `/v1/ai/*` |
| Configuration | Available (saving needs `http.write_api` or `--setup`) | `/v1/config/*` |

Every panel opens with a one-line description and a **How this works, CLI and API** panel. It explains the terms the page uses and lists the matching `reels-sync` commands and API routes, each with a copy button. The `curl` examples read the token from `$REELS_WIKI_HTTP_TOKEN` and never contain it.

- **Links:** the address keeps the open panel (`/studio#queue`), so a reload or a shared link opens the same page.
- **Errors:** a failed request shows what went wrong and how to fix it, for example a wrong token, write routes being off, or setup not finished. The header pill shows whether the Studio is connected.
- **Job details:** the Queue Inspector shows the job's shortcode and URL with copy buttons. It explains whether a failure is retried, and a **Debug this job: CLI and API** panel lists the CLI commands and `curl` calls for that job.
- **Logs:** lines are coloured by level, and you can filter them as you type and copy the visible lines. Secrets are redacted on the server before lines reach the page.

### System Diagnostics

Shows doctor checks (Python, ffmpeg, cookies, API key presence, vault), the queue and library databases (schema version, integrity, job counts, foreign-key problems, row counts), configuration hints that explain empty panels, provider readiness, storage sizes, the effective config and a live log tail. The "Reconcile" option adds the `library doctor` report; it never repairs.

### Queue Inspector

Lists jobs by status (pending, processing, processed, skipped, failed, dead letter) with attempts, lease epoch, a fingerprint of the lease token, time left on the lease, heartbeat age, the scheduled retry time and the error class. Clicking a job shows its full state and its event history from `job_events`. With `queue.fencing: false` jobs carry no lease token or heartbeat, and the panel says so. Failed and dead-letter jobs can be requeued (see Requeue below).

### Capture Playground

Paste an Instagram Reel, YouTube Short or TikTok URL. "Check (dry run)" says whether it would be queued, is already known (with its status and note) or is not a supported URL, and writes nothing: not the queue, not the index cache, not the log. "Enqueue" adds it with source `studio`; a known URL is reported and never re-queued.

### Processing Lab

Starts `process` (limit, include failed jobs, re-extract) or `reprocess` (one shortcode or every stored artifact) as a background task and shows each item's result as it arrives. Only one task runs at a time, so the Studio never contends for the per-vault process lock; a second start is refused with 409 until the first ends. A task that meets the lock held by a CLI run ends with that error. Tasks live in server memory (the last 20) and are cleared on restart; the queue and the library stay the record.

Below the tasks, **Run metrics** groups the latest 2,000 library runs by kind and by what did the work (the extraction mode or `mock fixture` for extract runs, `provider:model` for synthesis runs) and marks each group mock or real, so a sandbox run sits beside a real one. Each group shows run counts, mean, median and longest wall time, mean time per stage (`metadata`, `subtitles`, `whisper`, `vision`, `fixture`, `synthesize`), token totals and cost. Cost comes from the [`pricing:`](configuration.md#run-pricing-pricing) table and is $0 without one. Runs recorded before timings existed, or imported by `library import`, have no duration and count toward Runs only. A scripted slow fault shows up in the `fixture` stage time.

### Requeue

In the Queue Inspector a `failed` or `dead_letter` job has a Requeue button. It moves the job back to `pending` in one transaction, and only if no live lease holds the job and its lease epoch still equals the epoch the page showed, so a requeue based on a stale view never races a worker. Attempts are kept, so repeated failures stay visible, unless "Reset attempts" is ticked. Each requeue writes a `requeued` event.

### Knowledge Review

Lists knowledge items by review status (unreviewed, accepted, edited, rejected) and lifecycle (active, needs review, superseded). An item shows its original fields, as the model wrote them, beside the current ones, with edited fields marked; its citations, each with a Trace button that opens the segment in the Evidence Inspector; and its full review history with what each action changed. Accept, Reject, Edit (title, statement, details, kind, tags) and Restore original call the same `review_item()` as the library: edits are stored as overrides, the item keeps its id (D2) and its citations, and a reprocess never overwrites a reviewed item.

Every review sends the item's `revision`, a short hash of the item and its overrides as the page read them. If the item changed in between (another tab, a reprocess), the review is refused with 409 and the page reloads the item. Items exist only with `synthesis.contract: knowledge`.

### Search Workbench

Runs the library's lexical search (FTS5, the same as `reels-sync library search`) and shows, for each hit, why it matched (the evidence segments it rolled up from) and its lexical score, with an option to include rejected items. The explain view shows how the query was read: the normalized text (D7 folds Turkish `ı` and `İ` to `i` and drops diacritics), the tokens, the AND match string and the OR fallback, how many items and evidence segments each token matches, the bm25 field weights and the policy versions. The folding probe compares two strings, by default `KIRMIZI` and `kırmızı`.

"Run gate" runs the frozen retrieval gate (the same code as `make retrieval-gate`, now in `reels_wiki.library.evaluation`) on a temporary index of the bundled corpus and compares the lexical metrics, overall and per language, with the stored baseline. It never reads or writes your library. Vector search is on hold (LB-5, D5, D6), so its column is shown as unavailable rather than wired to the vault-note embeddings, which index different documents.

### Sandbox fault and lease injection

In a mock sandbox (`reels-sync studio --mock --sandbox ...`), the Queue Inspector's job detail gets a sandbox box for reproducing failures on demand:

- **Script** queues outcomes for the job's next extractions: a retryable failure (classified like a timeout, so the job is rescheduled with backoff and dead-lettered at `max_attempts`), a permanent failure (stays `failed`), or a slow extraction of N ms, which holds the lease while the background task runs. Scripts live in the server's memory and are consumed one per extraction.
- **Make retry due now** moves a waiting job's `next_attempt_at` to now, so the next run picks it up without waiting for the backoff. Attempts and history stay.
- **Expire lease now** reclaims the job with an injected clock one second past its lease expiry, through the same `reclaim_expired_leases()` that recovers a crashed worker. The job returns to `pending`, its token stops working, and the worker that held it fails its next heartbeat or write with `LeaseLost`, so its result is discarded. Lease timings and the process lock (D12) are not changed.

These routes do not exist (404) unless mock mode is on and the library root carries the `.reels-sandbox` marker, so they can never touch a real library.

### AI providers

Lists provider connections with their base URL, key variable, whether the key is set and which tasks use them; the
model chain of every task with readiness; and every key variable with a write-only field. The provider editor tests a
connection (model list, latency, detected capabilities and context window) and, on request, sends one tiny chat
request. Task routing edits `ai.tasks`. Changes are kept in the page until **Review changes** shows the `ai:` section
before and after and the whole `config.yaml`; **Save** writes it with a backup and refuses if the file changed since it
was read. Leaving the page with unsaved changes asks first. **Recent model calls** shows provider, model, latency,
tokens and errors from the processing log. See [Providers](providers.md#5-any-provider-your-own-key-ai).

### Evidence Inspector

Lists library sources. For one source it draws its evidence on a time line (one row per modality: caption, subtitle, transcript, OCR, visual) and lists every segment with its times, timing source, frame time and producer. Selecting a segment shows its trace: the source, its captures, every artifact that contains the segment, the run that first produced it, and the items that cite it. The runs table lists the source's processing runs; opening one shows each stage with its wall time (a stage that ran but added nothing, such as a subtitle lookup that found none, is marked "no output"), token counts, duration and cost, artifacts, items and validation rejections. Frame images are not stored, so frames show their time and notes only.

## Routes

All `/v1` routes need the API token and return `api_version: 1`.

| Route | Returns |
| :--- | :--- |
| `GET /studio` | The Studio page (no token needed; it holds no data) |
| `GET /v1/setup/state` | Setup status from disk (`fresh`, `complete`, `incomplete` with `missing`, or `invalid` with the redacted error), config and `.env` paths, the config hash, a prefill draft (no secrets), which keys are set, and whether this server can save (`setup_mode`, `can_save`) |
| `GET /v1/setup/diagnostics` | Required and optional system checks with fixes |
| `GET /v1/config/state`, `/conflicts` | Managed files (path, size, hash, permissions) and conflicts between `config.yaml`, `.env`, the environment and the running server |
| `GET /v1/config/file?file=config\|env` | Masked text, hash and validation of one file |
| `GET /v1/config/schema` | Fields for the visual editor with file, default and running values (no secrets) |
| `GET /v1/config/environment` | Variables, their source and whether each is set (values only for non-secrets) |
| `GET /v1/config/history?file=`, `/v1/config/history/diff?version=` | Stored versions and a masked diff to one |
| `POST /v1/config/preview {file, text\|changes}` | Validation, changed settings and masked diff; writes nothing |
| `POST /v1/config/save {file, text\|changes, expected_sha256, confirm}` | Write. Backs up, then saves; 400 when invalid, 409 `confirm_required` / `changed` |
| `POST /v1/config/secrets {key, value\|null, expected_sha256, confirm}` | Write. Sets or removes one credential in `.env` |
| `POST /v1/config/rollback {version, expected_sha256, confirm}` | Write. Restores a version after backing up the current file |
| `POST /v1/config/reload` | Restart a `reels-sync studio` server on the saved files (409 `restart_required` elsewhere) |
| `POST /v1/setup/validate {draft}` | Field errors, warnings, key requirements, the `config.yaml` preview and checks for the draft; writes nothing |
| `POST /v1/setup/providers/test {provider, api_key?, ollama_base_url?, custom?}` | Lists the provider's models with the given or stored key; returns only `ok`, a model count and a detail. 409 in a mock sandbox |
| `POST /v1/setup/apply {draft, overwrite, expected_config_sha256}` | Write. Saves the setup; 409 `exists` or `changed` for an existing config, 409 while another save runs, 403 unless in setup mode or `http.write_api`. A `studio` server restarts on the result |
| `POST /v1/setup/verify` | Doctor on the saved config plus the offline sample run |
| `GET /v1/ai/overview` | Providers, task routing with readiness and detected capabilities, presets, key variables (set or not, never values), the `ai:` section and the config hash |
| `GET /v1/ai/config` | The `ai:` section of `config.yaml` and its SHA-256 |
| `GET /v1/ai/providers/<name>/models?refresh=` | The provider's models with discovered metadata and capabilities (calls the provider) |
| `POST /v1/ai/test {name, provider?, api_key?, model?, deep}` | Connection test of a saved or unsaved provider; `deep` sends one tiny chat request. Returns steps, latency, usage and capabilities, never the key. 409 in mock mode |
| `POST /v1/ai/config {ai, expected_sha256, dry_run}` | Write. Validates and saves the `ai:` section with a backup; 409 when the file changed, 400 with field errors. A `studio` server reloads |
| `POST /v1/ai/credentials {env, value}` / `POST /v1/ai/credentials/remove {env}` | Write. Sets or deletes a key variable in `.env` (backup, mode 600). Only names ending in `_API_KEY`, `_KEY`, `_TOKEN` or `_SECRET` |
| `GET /v1/system/health?deep=0\|1` | Doctor checks, queue and library database health, configuration hints; `deep=1` adds the reconcile report |
| `GET /v1/system/config` | Effective configuration; each secret appears only as `{"set": true\|false}` |
| `GET /v1/system/providers` | Synthesis, transcription and vision providers with role, model, key presence and readiness, and whether paid calls are possible |
| `GET /v1/system/storage` | Sizes of the queue and library databases (with WAL and backups), artifacts, artifact backups and the queue log |
| `GET /v1/system/logs?since=&level=&limit=` | Recent `reels_wiki` log records from an in-memory buffer of 1,000, redacted |
| `GET /v1/queue/jobs?status=&limit=&offset=` | Jobs with lease state, newest change first, plus counts per status; `limit` up to 200 |
| `GET /v1/queue/jobs/<shortcode>` | One job with its lease state |
| `GET /v1/queue/jobs/<shortcode>/events?limit=` | The job's newest events (default 200), oldest first |
| `GET /v1/library/sources/<source_id>/runs` | Processing runs of a source, newest first, with counts of artifacts, evidence, items and rejections |
| `GET /v1/library/runs/<run_id>` | One run with its stages, usage, artifacts, items, child runs and rejections |
| `GET /v1/library/run-metrics?limit=` | The latest `limit` runs (default 2,000) grouped by kind and engine, flagged mock or real, with wall time (mean, median, max), mean time per stage, tokens and cost in micro-dollars |
| `GET /v1/library/evidence/<evidence_id>` | One segment traced to its source, captures, artifacts, run and citing items |
| `GET /v1/library/search/explain?q=` | Normalized query, tokens, FTS match strings, per-token match counts, bm25 weights and policy versions |
| `GET /v1/library/eval` | Runs the retrieval gate (lexical) on a temporary index of the bundled corpus; the report, the baseline, any regressions and `passed`. 409 while another run is in progress |
| `GET /v1/library/items?review_status=&lifecycle=&source_id=&limit=&offset=` | Items with overrides applied, newest change first, plus counts per review status and lifecycle |
| `GET /v1/library/items/<item_id>/reviews` | The item's review history, newest first, with the state before and after each action |
| `GET /v1/tasks` | Background tasks, newest first, the running task id and whether `http.write_api` is on |
| `GET /v1/tasks/<task_id>?since=` | One task with its progress events (from index `since`) and, when done, its result |
| `POST /v1/captures {url, dry_run}` | Write. `enqueued`, `duplicate` or `invalid` (400); `dry_run: true` writes nothing |
| `POST /v1/tasks {kind, ...}` | Write. `kind: process` with `limit`, `retry_failed`, `force`; or `kind: reprocess` with `shortcode` or `all: true`. 202 with the task; 409 while another runs |
| `POST /v1/library/items/<item_id>/review {action, edits, expected_revision}` | Write. `action` is `accept`, `reject`, `edit` (with `edits`) or `restore`; `expected_updated_at` is accepted instead of `expected_revision`. 200 with the item; 409 with `reason: stale` and the current `revision` |
| `GET /v1/sandbox/faults` | Sandbox only. Scripted outcomes per shortcode |
| `POST /v1/sandbox/faults {shortcode, outcome, times, delay_ms}` | Write, sandbox only. `outcome` is `retryable`, `permanent` or `slow` (with `delay_ms`); `times` 1 to 20; `{clear: true}` removes all |
| `POST /v1/sandbox/leases/<shortcode>/expire` | Write, sandbox only. Reclaims the job's lease with an injected clock; 409 when it holds no lease |
| `POST /v1/sandbox/jobs/<shortcode>/retry-now` | Write, sandbox only. Makes a scheduled retry due now; 409 when none is waiting |
| `POST /v1/queue/jobs/<shortcode>/requeue {expected_epoch, reset_attempts}` | Write. 200 with the job; 409 with `reason` `lease_live`, `stale_epoch` or `not_requeueable`; 404 for an unknown job |

### Write routes

Write routes are off unless `http.write_api: true` (a `--mock --sandbox` Studio turns them on for its sandbox). They need the API token, and when the request carries an `Origin` it must be this server's own loopback origin (`http://127.0.0.1:<port>`, `http://localhost:<port>` or `http://[::1]:<port>`). Browser-extension and Obsidian origins, which the v0 routes accept, are refused, so an installed extension cannot use them even with the token. Clients that send no `Origin` (curl, Bruno) only need the token.

## Safety

- Diagnostics open both databases read-only, so they never create a database or run a migration.
- Lease tokens never leave the server. A job or a run shows `lease_token_fp`, the first 8 hex characters of the token's SHA-256, which tells leases apart but cannot be used to write.
- Secrets never leave the server: API keys, the Telegram token and chat id, and the HTTP token are reported as set or not set, and every string in a response passes through secret redaction.
- Every response carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and a Content Security Policy. The Studio page allows only its own scripts and styles; JSON responses allow nothing.
- The Studio renders all data as text, never as HTML.
- Write routes are off by default and refuse every non-loopback origin; a dry-run capture opens the queue read-only.
- Fault and lease injection exist only in a mock sandbox; outside one their routes answer 404.
- Mock mode blocks outbound network connections while processing and never writes outside the sandbox folder when `--sandbox` is used.
