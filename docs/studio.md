[Back to Documentation](README.md)

# Developer Studio

The Developer Studio is a local, developer-facing page for operating and inspecting `reels-wiki` during development. It is served by the same HTTP server as the ingest routes and the `/v1` read API, and it reads the same queue and library databases. It keeps no data of its own.

The Studio is built in small steps. This page lists what is available now.

## Start it

```bash
reels-sync serve            # or: make serve
```

Open `http://127.0.0.1:8765/studio` and paste the API token that `serve` prints (or the value of `REELS_WIKI_HTTP_TOKEN`). The token is kept in the browser tab's `sessionStorage` only and is sent as a bearer header.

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

Without `--sandbox`, `--mock` uses your config with `mock.enabled` forced on. The mode tag at the top of the Studio shows `MOCK`, and System Diagnostics lists the mock providers with `paid_calls_possible: false`.

## Panels

| Panel | Status | Routes |
| :--- | :--- | :--- |
| System Diagnostics | Available | `/v1/system/*` |
| Queue Inspector | Available | `/v1/queue/jobs*` |
| Evidence Inspector | Available | `/v1/library/sources/<id>/runs`, `/v1/library/runs/<id>`, `/v1/library/evidence/<id>` |
| Capture Playground, Processing Lab, Knowledge Review, Search Workbench | Planned | |

### System Diagnostics

Shows doctor checks (Python, ffmpeg, cookies, API key presence, vault), the queue and library databases (schema version, integrity, job counts, foreign-key problems, row counts), configuration hints that explain empty panels, provider readiness, storage sizes, the effective config and a live log tail. The "Reconcile" option adds the `library doctor` report; it never repairs.

### Queue Inspector

Lists jobs by status (pending, processing, processed, skipped, failed, dead letter) with attempts, lease epoch, a fingerprint of the lease token, time left on the lease, heartbeat age, the scheduled retry time and the error class. Clicking a job shows its full state and its event history from `job_events`. With `queue.fencing: false` jobs carry no lease token or heartbeat, and the panel says so. The panel only reads; retry and requeue come in a later step.

### Evidence Inspector

Lists library sources. For one source it draws its evidence on a time line (one row per modality: caption, subtitle, transcript, OCR, visual) and lists every segment with its times, timing source, frame time and producer. Selecting a segment shows its trace: the source, its captures, every artifact that contains the segment, the run that first produced it, and the items that cite it. The runs table lists the source's processing runs; opening one shows its stages, token counts, duration and cost (when recorded), artifacts, items and validation rejections. Frame images are not stored, so frames show their time and notes only.

## Routes

All routes need the API token and return `api_version: 1`.

| Route | Returns |
| :--- | :--- |
| `GET /studio` | The Studio page (no token needed; it holds no data) |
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
| `GET /v1/library/evidence/<evidence_id>` | One segment traced to its source, captures, artifacts, run and citing items |

## Safety

- Diagnostics open both databases read-only, so they never create a database or run a migration.
- Lease tokens never leave the server. A job or a run shows `lease_token_fp`, the first 8 hex characters of the token's SHA-256, which tells leases apart but cannot be used to write.
- Secrets never leave the server: API keys, the Telegram token and chat id, and the HTTP token are reported as set or not set, and every string in a response passes through secret redaction.
- Every response carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and a Content Security Policy. The Studio page allows only its own scripts and styles; JSON responses allow nothing.
- The Studio renders all data as text, never as HTML.
- Mock mode blocks outbound network connections while processing and never writes outside the sandbox folder when `--sandbox` is used.
