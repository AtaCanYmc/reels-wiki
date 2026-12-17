[Back to Documentation](README.md)

# Release Capability Manifest

Every capability carries exactly one status level, with the evidence that supports it. A capability merged on `main` is not released until it ships in a published artifact, and it is not verified until its acceptance criteria were met in a clean environment or a recorded fault-injection run.

| Level | Meaning | Evidence required |
| :--- | :--- | :--- |
| Implemented | Code merged on `main` | Commit or pull request |
| Tested | Automated tests cover the behavior and pass on the full CI matrix | Test files and a green CI run |
| Verified | Acceptance criteria met in a clean environment or fault-injection run | Linked workflow run or recorded result |
| Released | Shipped in a published artifact (PyPI, Chrome Web Store, Obsidian release) | Release tag and post-release verification run |

Published Python package: **0.1.5** (PyPI). Next Python release: **0.1.6** (release-please). The browser extension and Obsidian plugin are versioned independently; see [Component Versions and Compatibility](compatibility.md).

## Python package

| Capability | Status | Evidence | Notes |
| :--- | :--- | :--- | :--- |
| Instagram Reels/posts, YouTube Shorts, TikTok ingestion and deduplication | Released (0.1.5) | `tests/test_queue_manager.py`, `tests/test_ig_export.py` | |
| 3-stage extraction (`yt-dlp` metadata, Whisper, Gemini Vision OCR) | Released (0.1.5) | `tests/test_extractor.py` | |
| CLI, Python SDK, MCP server, Telegram bot, HTTP server | Released (0.1.5) | `tests/test_cli.py`, `tests/test_mcp_server.py`, `tests/test_telegram_bot.py`, `tests/test_http_server.py` | |
| Local semantic search, review TUI, digests | Released (0.1.5) | `tests/test_search.py`, `tests/test_writer.py` | |
| Optional provider extras with actionable missing-extra errors | Tested | `tests/test_missing_extras.py`, CI `package-smoke` | Ships in 0.1.6 |
| Zero-credential offline demo (`reels-sync demo`) | Tested | CI smoke step, `package-smoke` | Ships in 0.1.6 |
| Default-on loopback HTTP auth, Host/Origin allowlist, body limit, secret redaction | Tested | `tests/test_http_security.py` | Threat model pending (M2) |
| Shared `process` / `reprocess` vault lock | Tested | `tests/test_e2e_concurrency.py` | |
| User-content preservation outside generated markers | Tested | `tests/test_e2e_vault_safety.py` | |
| Embedding cache invalidation and FTS5 hybrid search | Tested | `tests/test_e2e_search_cache.py` | |
| SQLite Queue Engine V2 (WAL, dead-letter, event log, JSONL migration) | Tested | `tests/test_e2e_sqlite_queue.py` | |
| Crash recovery of stuck `processing` jobs at the next run | Tested | `tests/test_e2e_sqlite_queue.py` | Runs are serialized by a per-vault lock |
| Worker leases with heartbeat and fencing in the runner | Tested | `tests/test_queue_fencing.py` | Behind `queue.fencing` (off by default for one release); queue schema v2 migrates additively with a backup |
| Retry with backoff and jitter for transient errors, then dead letter | Tested | `tests/test_queue_fencing.py` | Same `queue.fencing` switch |
| Egress guard on subtitle and image downloads (no private, loopback or link-local targets) | Tested | `tests/test_egress.py` | Checked on every redirect hop; DNS rebinding not yet covered |
| Timed transcript, subtitle and per-frame vision evidence (`extraction.timed_segments`) | Tested | `tests/test_timed_evidence.py` | Off by default; Groq timing and the Gemini JSON frame response not yet checked against the live APIs |
| Artifact V3 (deterministic evidence ids, modality, timing source, run provenance) | Tested | `tests/test_artifact_v3.py` | `artifacts.write_version: 3` opt-in; V2 output byte-identical to 0.1.5 golden files |
| Capture without an Obsidian vault (`library_path`) | Tested | `tests/test_library_path.py` | |
| Processing without a vault: knowledge items to the library, no Markdown; `init` defaults to library-only | Tested | `tests/test_library_only.py`, `tests/test_cli.py` | `search`, `digest`, `review` still need `vault_path`; existing configs unchanged |
| Knowledge Library database (`sources/library.sqlite`): sources, captures, artifacts, evidence | Tested | `tests/test_library_store.py` | `library.enabled` off by default with a vault; always on without one. Entities and relations have tables but are not filled yet |
| Evidence-id knowledge extraction (`synthesis.contract: knowledge`): validation, rejection log, deterministic item ids, reprocessing rules, reviews; numbers, times and URLs missing from the cited evidence are flagged for review | Tested | `tests/test_knowledge_contract.py`, `tests/test_knowledge_guards.py` | Off by default; checked against stub providers only, not live models |
| Library full-text search (`reels-sync library search`): FTS5 over items and evidence, Turkish and accent folding, AND then OR | Tested | `tests/test_library_search.py` | Lexical only; vectors and fusion wait for the retrieval gate (LB-4) |
| Offline retrieval gate (`benchmarks/eval_retrieval.py`, metrics and corpus in `reels_wiki.library.evaluation`): nDCG@10, Recall@20, MRR@10 per language, unanswerable queries, corpus fingerprint; CI fails on regression | Tested | `tests/test_retrieval_gate.py` | Seed corpus: 40 synthetic documents, 35 queries. The design target is 300 items and 60 queries |
| Note writing through a `NoteExporter` interface (Obsidian is the built-in exporter); pipeline has no `vault` imports | Tested | `tests/test_note_exporter.py`, `tests/test_architecture_boundaries.py` | Notes byte-identical to 0.1.5; re-export from the library not built |
| Read-only MCP by default (annotated tools, no per-call `vault_path`), write tools behind `mcp.write_tools`; HTTP `/v1` read API over the library | Tested | `tests/test_mcp_server.py`, `tests/test_read_api_v1.py` | Breaking for MCP clients that used write tools or `vault_path` |
| `reels-sync library import` (backfill from stored artifacts) and `library doctor` (queue/library consistency) | Tested | `tests/test_library_store.py` | Idempotent; `--dry-run` writes nothing |
| Developer Studio (`/studio`): System Diagnostics, Queue Inspector, Evidence Inspector, Search Workbench | Tested | `tests/test_studio_system.py`, `tests/test_studio_queue.py`, `tests/test_studio_evidence.py`, `tests/test_studio_search.py` | Developer tool; read-only; served by `reels-sync serve` |
| Studio write actions: Capture Playground, Processing Lab, epoch-checked Requeue, Knowledge Review with stale-write protection | Tested | `tests/test_studio_writes.py`, `tests/test_review_routes.py` | `http.write_api` off by default; loopback or no `Origin` only |
| Mock mode and sandbox (`reels-sync studio --mock`): fixture extraction, mock provider, offline guard, fault and lease injection | Tested | `tests/test_mock_mode.py`, `tests/test_fault_injection.py` | Development only; fault routes exist only in a marked sandbox |
| Run metrics: wall time, per-stage time, tokens and configurable cost (`pricing:`) | Tested | `tests/test_run_metrics.py` | Only synthesis runs report tokens; cost is 0 without a `pricing:` table |
| Artifact Schema V2 and `EvidenceSegment` | Implemented, experimental | `tests/test_e2e_m3_extraction_v2.py` | May change before it is declared stable |
| Timestamped evidence from subtitles | Implemented for local media only | `tests/test_e2e_m3_extraction_v2.py` | URL extraction keeps cue times only with `extraction.timed_segments` (see the timed evidence row) |
| Extractor and provider registries | Implemented | `tests/test_e2e_m3_extraction_v2.py` | Not yet the runner's execution path (M3) |
| Offline 8-category benchmark corpus (16 seed cases) | Implemented | `tests/test_e2e_benchmarks.py` | Expansion planned (M4) |
| Release gate, independent component versions, post-release PyPI verification | Implemented | `tests/test_release_config.py` | Verified after the first release that uses them |

No capability is at the Verified level yet. The 0.1.6 post-release verification run is the first planned evidence for that level.

## Clients

| Component | Status | Notes |
| :--- | :--- | :--- |
| Browser extension 0.1.5 | Released (Chrome Web Store) | Talks only to the local HTTP API |
| Obsidian plugin 0.1.5 | Released (GitHub release asset) | Optional integration; talks only to the local HTTP API |

## Planned

| Capability | Milestone |
| :--- | :--- |
| Knowledge Library: entities, relations, vector search, re-export from the library, Obsidian plugin on `/v1` | Architecture tasks AR-5 to AR-7 |
| Multi-note knowledge extraction with evidence validation | M4 |
| User-facing Studio (inbox, review and settings beyond the developer panels), `reels-sync watch`, multi-vault profiles | M5 |
| Ask Your Reels (hybrid RAG with citations) | M6 |
| Obsidian Community Store submission, ecosystem integrations | M7 |
