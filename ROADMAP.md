# reels-wiki — Product & Engineering Roadmap

> Updated: 2026-12-18 | Reviewed main: `46da33e` | Python package metadata: `0.1.5` (extension and Obsidian plugin version independently)

**Mission:** Turn saved social media into a private, searchable, evidence-backed knowledge base. Stop saving. Start knowing.

**Product:** reels-wiki is a personal knowledge extraction and retrieval engine for content saved from social platforms (product ideas, launches, techniques, business ideas, design references, educational content). It captures the content, extracts the knowledge inside it from audio, captions, metadata and frames, keeps every claim traceable to timestamped evidence, connects related items, and makes them easy to rediscover. Obsidian and other tools are optional integrations, not the core.

## Status and release policy

Every capability carries one status level: **Implemented** (merged on main), **Tested** (covered by passing tests on the full CI matrix), **Verified** (acceptance criteria met in a clean environment or fault-injection run) or **Released** (in a published artifact, confirmed by post-release verification). The per-capability table lives in [docs/release-capabilities.md](docs/release-capabilities.md). A merged commit is not a published feature. All thresholds below are proposed acceptance targets, not measured results.

Revalidation on 2026-12-18 against main `46da33e`: the 0.1.6 release PRs (#17 extension, #18 Obsidian plugin, #19 Python package) are open and green on the full matrix, including `release-gate`, CodeQL and package smoke. Old release PR #8 is closed. A `main` ruleset now requires `release-gate`. One code-scanning alert stays open (alert 11, `py/path-injection` in `interfaces/config_manager.py`; see DX-7).

| Milestone | Priority | Status | Estimated focused days |
|---|---|---|---:|
| M1 — Foundation | P0 | Release gate, token and independent versioning implemented; 0.1.6 verification pending | 4–6 |
| M2 — Security & durability | P0 | Fenced runner leases and retry tested behind `queue.fencing`; egress guard tested; crash-recovery protocol and remaining security gates pending | 8–12 |
| M3 — Extraction V2 | P0 | Timed subtitle, transcript and frame evidence tested behind `extraction.timed_segments`; Artifact V3 opt-in; registries not on execution path | 10–15 |
| AR — Knowledge core | P0/P1 | AR-1, AR-2 and AR-6 interface implemented; AR-3 and AR-4 opt-in; library store, lexical search and `/v1` read API tested; re-export, vectors and the Obsidian plugin on `/v1` open | 10–14 plus AR-1 to AR-3 inside M2/M3 |
| M4 — Knowledge intelligence | P1 | Benchmark scaffold only | 10–16 |
| M5 — Studio & onboarding | P1 | Developer Studio S0 to S8 tested; Setup Wizard, Configuration Manager and AI providers panel merged (#38 to #42); user-facing Studio, live progress and browser E2E open | 8–14 |
| DX — Developer experience | P1 | New track (2026-12-18): CI gates and Makefile exist; no pre-commit, browser tests, generated API reference or error catalogue | 6–10 |
| UX — User experience | P1 | New track (2026-12-18): wizard and copyable CLI/API help exist; one onboarding path, user mode, live status and capture feedback open | 10–16 |
| M6 — Ask Your Reels | P1 | Planned | 7–12 |
| M7 — Ecosystem & launch | P1/P2 | Partial distribution infrastructure | 5–10 |

Estimates are planning ranges for one developer, not commitments. Preserve M1–M7 identifiers; use release-please for actual SemVer. P0 blocks broad launch; P1 delivers core product value; P2 is optional expansion.

## Implemented baseline on main

- CLI, SDK, MCP, Telegram, HTTP/dashboard, browser extension, Obsidian plugin, agent skill; Instagram/Shorts/TikTok ingestion and Instagram export import.
- SQLite WAL queue, migration, leases/dead-letter/event primitives; shared process/reprocess lock.
- Default HTTP authentication, Host/Origin checks and body limit; generated note markers; search cache invalidation and FTS5 hybrid search.
- Artifact V2, evidence schema, extraction modes and adapter registry scaffolding; 16-case benchmark seed across eight categories.
- Provider extras, offline demo, cross-platform CI configuration, release automation and Homebrew dispatch.
- Developer Studio with Setup Wizard (`reels-sync studio --setup`), Configuration & Environment Manager (validated edits, masked secrets, diff, history, rollback), and a BYOK AI layer (`ai.providers`, per-task routing and fallbacks, ADR-003) with a Studio panel.

Evidence: [commits](https://github.com/AtaCanYmc/reels-wiki/commits/main/), [existing roadmap](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/ROADMAP.md). Do not infer full acceptance from this inventory.

## Product direction and architecture

The core must work with no vault and no Obsidian installed. Four layers, with dependencies pointing one way only:

| Layer | Responsibility | Existing modules |
| --- | --- | --- |
| Capture | Platform integrations and ingestion | `ingestion/`, `storage/sqlite_queue.py`, browser extension, Telegram capture |
| Processing | Transcription, extraction, metadata, multimodal analysis, knowledge extraction | `pipeline/extractor.py`, `extractors/`, `providers/`, `knowledge/evidence.py`, `pipeline/synthesizer.py` |
| Knowledge | Structured records, relationships, indexing, search, retrieval, review | New `library/` package; search logic moves from `vault/search.py` |
| Integration | Markdown/Obsidian export, Obsidian plugin, CLI, HTTP API, MCP, later Notion | `vault/` (becomes an exporter), `obsidian-plugin/`, `interfaces/` |

Audit (2026-12-17): no module imports Obsidian, but the core depends on a Markdown vault. `vault_path` is mandatory (`core/config.py`), all engine state lives inside the vault, the LLM contract `AtomicNoteSynthesis` carries `target_folder` and `related_wikilinks`, the synthesizer reads vault context, and search indexes `.md` files. The writer, digest and Obsidian plugin are already separable.

Knowledge model: **Source** (`ig:`, `yt:`, `tt:`, `file:<sha256>` ids), **Capture**, **Artifact V3** (extends experimental V2 with source id, modalities, per-segment provenance and an extraction run record with tokens and cost), **EvidenceSegment**, **KnowledgeItem** (product, brand, idea, technique, concept, business idea, design reference, fact; always linked to evidence ids), **Entity**, **Relation**.

Minimum viable Knowledge Library: local SQLite store with JSON export; FTS5 plus optional local embeddings; filters by kind, entity, platform, creator, tag, status and date; trace from item to timestamped evidence and source URL; related items; review that survives reprocessing; CLI, HTTP and read-only MCP access; Markdown and JSON export.

Status on main `2c5ea71`: AR-1 implemented and tested (`library_path`, [PR #21](https://github.com/AtaCanYmc/reels-wiki/pull/21); vault-less processing in [PR #25](https://github.com/AtaCanYmc/reels-wiki/pull/25)); AR-2 implemented (`tests/test_architecture_boundaries.py`, [PR #20](https://github.com/AtaCanYmc/reels-wiki/pull/20); known exceptions now none); AR-3 opt-in Artifact V3 ([PR #22](https://github.com/AtaCanYmc/reels-wiki/pull/22)); AR-4 and AR-5 search in [PR #23](https://github.com/AtaCanYmc/reels-wiki/pull/23); AR-6 interface and AR-7 read API in [PR #25](https://github.com/AtaCanYmc/reels-wiki/pull/25). The Developer Studio (PRs #27, #28, #30 to #36) reads and reviews through the same library API.

Incremental tasks (each needs approval before it starts; existing `vault/` imports keep working through shims):

- [ ] AR-1 Decouple storage: `library_path` separate from an optional `vault_path`; existing configs resolve to identical paths. Runs before RW-203. Status: tested; migration step 12 done (vault-less `process`/`reprocess` write only to the library, `init` defaults to library-only).
- [ ] AR-2 Layer-boundary test: core packages never import `vault/`, `interfaces/` or integrations.
- [ ] AR-3 Artifact V3 and the Source record; v1 and v2 upgrade on read. Absorbs RW-302 provenance fields.
- [ ] AR-4 Vault-agnostic `KnowledgeExtraction` contract; an adapter still produces `AtomicNoteSynthesis` for the Markdown exporter. Absorbs RW-401. Status: contract version 1 tested behind `synthesis.contract: knowledge` (KN-1), and the default without a vault: evidence aliases only, rejection log, deterministic ids, reprocessing and review rules. Review UI in the Developer Studio (S5); seed-set quality not measured.
- [ ] AR-5 `library/` store and search; the runner commits to the library in one transaction. Status: store, migration 0001, backfill (`reels-sync library import`) and consistency check (`library doctor`) tested behind `library.enabled` (LB-1, LB-2, Q-4). Lexical search over items and evidence tested (LB-3, `reels-sync library search`); vectors wait for the retrieval gate.
- [ ] AR-6 Markdown and Obsidian export behind one exporter interface, rerunnable from the library. Status: `core/exporter.py` interface and `integrations/obsidian/exporter.py`; the runner and synthesizer no longer import `vault/` (layer allowlist is empty); notes are byte-identical to the inline writer (`tests/test_note_exporter.py`). Re-export from the library is not built yet.
- [ ] AR-7 CLI, HTTP API, MCP and the Obsidian plugin read from a versioned library API. Status: `library/api.py` v1, HTTP `/v1/...` read routes and read-only MCP by default (`mcp.write_tools` opt-in, no `vault_path` parameter) tested. The Obsidian plugin still reads v0 routes.

**Gate:** with no vault and no Obsidian installed, a user can capture, process, search, filter, trace an item to its timestamped evidence, and review it.

## M1 — Release and documentation integrity (P0)

- [ ] RW-101 Review the release PRs, check actual CI results and release diff; regenerate if stale. Publish only after gates pass. Status: 0.1.6 PRs #17, #18 and #19 open with every check green (2026-12-18); `main` ruleset requires `release-gate`. Remaining: review the release diffs (they now include the Studio, BYOK and config-manager work), merge, then run post-release verification.
- [ ] RW-102 Build wheel/sdist; install from artifacts and published PyPI in fresh environments; smoke CLI/demo and each provider extra, including missing-extra errors.
- [ ] RW-103 Verify Ubuntu/macOS/Windows CI, Windows paths/locking, Unicode, ffmpeg discovery; pin third-party actions to reviewed SHAs and restrict workflow permissions.
- [x] RW-104 Define version ownership for Python, extension and Obsidian (independent versions if necessary); automate consistency checks for release metadata, docs and website. Implemented: independent SemVer per component ([docs/compatibility.md](docs/compatibility.md)), enforced by `tests/test_release_config.py`.
- [ ] RW-105 Remove stale JSONL-primary and waterfall-only descriptions in README, site, diagrams and docs; preserve migration instructions. Select one canonical website and align metadata, sitemap, links and repo homepage. Status: JSONL-primary text, the lease-recovery overclaim and Obsidian-required positioning removed; enforced by `tests/test_docs_claims.py`. Waterfall wording and diagrams still to review.
- [ ] RW-106 Add link checks, installed-package smoke tests and a release capability manifest; distinguish main-only and shipped features. Verify Homebrew/Docker/extension distribution independently. Status: CI `docs` job (internal links), `package-smoke`, `post-release-verify.yml` (PyPI install on three OSes) and a four-level capability manifest implemented. Homebrew, Docker and store distribution not yet verified.

**Gate:** clean installation and demo from the published artifact on supported OSes; no misleading release claims; CI green. Do not mark M1 verified before evidence exists.

## M2 — Durable execution and trust boundary (P0)

- [ ] RW-201 Status: implemented behind `queue.fencing` (queue schema v2, claim, heartbeat, fenced writes on all runner and writer paths, `reprocess` claims); tested in `tests/test_queue_fencing.py`. Flip the default after one release. (Previous state: `pipeline/runner.py` sets `processing` without a lease and recovers stuck jobs only at the next run start; leases are never claimed or renewed.) Audit the store lease lifecycle in isolation first, then wire queue claim/lease ownership into runner; heartbeat, fencing generation, compare-and-set transitions and stale-worker rejection. Retain vault lock for filesystem mutations.
- [ ] RW-202 Status: retryable/permanent classification, jittered backoff and dead letter implemented behind `queue.fencing`; cancellation, dead-letter CLI and bounded history still open. Define retryable/permanent failures, exponential backoff with jitter, cancellation, dead-letter inspection/retry, bounded history and backup/restore.
- [ ] RW-203 Add crash recovery protocol for SQLite + artifact + Markdown writes; deterministic paths, atomic replace, reconciliation and idempotency. Test kill points before/after each durable write; no duplicate note or silent loss. Document that external LLM calls cannot guarantee exactly-once billing.
- [ ] RW-204 Verify migration preserves latest job state, attempts, note paths and original history/archive; rollback, interrupted migration, corrupt input and repeat migration tests.
- [ ] RW-205 Verify generated-block preservation, malformed/duplicate markers, legacy notes, frontmatter, symlink escape and concurrent external edits; add diff preview, revision backup and rollback where missing.
- [ ] RW-206 Pair exact extension origins; scoped read/capture/process/admin credentials, rotation/revocation, safe token storage and no secret logging. Reject malformed Host/Origin; explicit insecure mode only for development.
- [ ] RW-207 Status: egress guard for subtitle and image URLs from remote metadata implemented and tested (`core/egress.py`, `tests/test_egress.py`): non-global addresses refused after DNS resolution and on every redirect hop, bodies size-capped. DNS rebinding between check and connect, request deadlines and rate limits still open. Add request deadlines, rate/concurrency limits, safe error payloads and resource caps; audit media/subtitle/image redirects, private-address access and DNS resolution; test SSRF and local path boundaries.
- [ ] RW-208 Status: MCP read-only by default with annotated tools and `mcp.write_tools` opt-in; HTTP `/v1` write routes behind `http.write_api` and loopback origins only. Extension and Obsidian auth interoperability still to verify. Audit MCP tool permissions and destructive operations; default read-only where practical; ensure dashboard/extension/Obsidian auth interoperability.
- [ ] RW-209 Verify embedding model/content fingerprint invalidation, dimension mismatch, deleted notes, FTS fallback and deterministic hybrid ranking; benchmark 1k/10k notes.

**Gate:** fault-injection suite passes; stale worker cannot commit; no user prose loss; migration is repeatable; unauthorized requests rejected; no secrets in captured logs. Record results and threat model.

## M3 — Real evidence and extraction quality (P0)

- [ ] RW-301 Status: subtitle cue times and Whisper/Groq segment times kept as timed evidence behind `extraction.timed_segments` (off by default); tested in `tests/test_timed_evidence.py`. The Groq `verbose_json` fixture is hand-written, not recorded from the live API. Per-frame vision notes carry ffmpeg decoder timestamps (`showinfo` with `-copyts`) from one labelled Gemini call with validated JSON output (EV-3). Connect VTT/SRT cue parser to actual extraction before flattening; preserve Whisper segment times and frame timestamps. Caption/legacy timestamps remain null when unknown.
- [ ] RW-302 Validate ranges, duration bounds, unique stable IDs and provenance (provider/model/version, source locator, language, artifact hash). Preserve v1 read/reprocess compatibility and golden fixtures.
- [ ] RW-303 Implement multimodal fusion that aligns segments, handles overlaps/repeated cues, preserves contradictory evidence and never invents timestamps. Do not discard distinct modality evidence when one modality is already populated.
- [ ] RW-304 Replace length-only balanced/custom routing with signal-aware policies and explicit stage overrides; record stage decision reasons, partial failures, token/time/cost budgets and actual provider usage.
- [ ] RW-305 Make registries the actual execution path; typed adapter contracts and contract tests for each provider/platform, capability discovery, deterministic fake adapters and actionable missing dependency errors.
- [ ] RW-306 Separate network capture from local inference and offline reprocessing; verify offline mode with network blocked and local models preinstalled. Document model downloads and cloud fallback policy.
- [ ] RW-307 Add explicit local video/audio ingestion with safe file validation and content-based identity; support long YouTube videos and podcasts via chapter/token chunking, overlap and deterministic merge. No silent truncation.
- [ ] RW-308 Build extraction fixtures for Turkish/English, captions, speech, visual-only, carousel, deleted/private sources, rate limits and malformed media. Add bounded subprocess and temporary file cleanup tests.

**Gate:** actual extractor produces timestamped segments for timestamp-capable fixtures; v1 artifacts remain readable; long inputs retain coverage; offline reprocessing makes no network calls. Publish per-mode cost/latency/quality tradeoffs.

## M4 — Knowledge intelligence and evaluation (P1)

Depends on M3 evidence contract.

- [ ] RW-401 Define versioned KnowledgeSynthesis V2: source summary, claims, concepts, multiple atomic notes, actions, evidence IDs, relationships, quality and review status. Keep v1 SDK compatibility via adapters.
- [ ] RW-402 Validate citation existence and claim support separately; distinguish source assertion from verified truth, detect contradictions, flag unsupported claims and route low-confidence/sensitive output to review. Never silently publish ungrounded claims.
- [ ] RW-403 Treat all extracted text as untrusted data; isolate prompts, constrain tool access and output schema, prevent source instructions from controlling vault writes. Test paraphrased/multilingual injections and benign negatives.
- [ ] RW-404 Concept intelligence: aliases, entity linking, related concepts, near-duplicate candidates, source counts and freshness. User-approved merge/split with backlinks, provenance and undo.
- [ ] RW-405 Expand 16 seed cases to >=200 licensed/synthetic fixtures across eight categories: tech 40, education 30, visual 25, Turkish 30, English 30, noise 20, injection 15, broken 10. Keep category labels and language orthogonal in metadata; freeze a held-out set.
- [ ] RW-406 Separate deterministic fixture checks from recorded-provider replay and opt-in live model evaluation. Annotate expected claims, evidence spans, concepts, keep/skip and attacks; version corpus, prompts and baselines. Measure precision/recall/F1, unsupported claims, false positives, citation validity, p50/p95 latency and cost per successful note.
- [ ] RW-407 Publish reproducible JSON/Markdown scorecards and regression gates. Proposed targets: attribution precision >=95%, claim F1 >=85%, unsupported claims <=3%, noise F1 >=90%, citation validity 100%, zero successful attacks on held-out safety fixtures. Report sample sizes and uncertainty; calibrate after baseline.

**Gate:** multi-note output is traceable to evidence; user approval required for destructive merges; benchmark measures actual model outputs, not just artifact conversion or regex matches.

## M5 — Studio and onboarding (P1)

- [ ] RW-501 Status: Developer Studio at `/studio` (S0 to S8, [docs/studio.md](docs/studio.md)) covers diagnostics, jobs, evidence, library review and search for developers; inbox, settings and a user-facing layout are open. Evolve existing local dashboard into a responsive Studio; navigation for inbox, jobs, library, evidence, review, settings and diagnostics. Keep public landing page separate from private Studio.
- [ ] RW-502 Status: Processing Lab polls background tasks with per-item results, epoch-checked requeue, per-stage timings and configurable cost (`pricing:`); cancel and SSE open. Job timeline with SSE or bounded polling, stage progress, retry/cancel, partial failure details, cost preview and clear empty/error states. Use authenticated API and safe rendering of untrusted Markdown.
- [ ] RW-503 Status: Evidence Inspector (modality time line, segment trace to runs and items) and Knowledge Review (accept, reject, edit, restore with history and stale-write protection) tested; source deep links, note diff, duplicates and concept graph open. Evidence viewer with transcript timestamps, source deep links, generated/user diff, edit/review/approve, duplicate candidates and concept graph.
- [ ] RW-504 Multi-vault profiles with explicit active vault, isolated queue/index/config, safe switching and backup/export.
- [ ] RW-505 Built-in watch daemon with single-instance lock, graceful shutdown, service install/start/status/stop and OS-specific documentation.
- [ ] RW-506 Verify zero-credential demo and quickstart on clean systems; guided provider setup, doctor --json/--fix (safe changes only), copyable diagnostics without secrets. Clearly label canned demo vs real AI inference.
- [ ] RW-507 Accessibility keyboard navigation, contrast, responsive layouts, browser E2E and offline/error states; avoid mandatory Node runtime for CLI users.

RW-501, RW-502, RW-506 and RW-507 are now delivered through the UX track below (UX-1 to UX-5, UX-7); keep these ids for history and close them when the matching UX item is verified.

**Gate:** five first-time testers can complete demo without help; target median <=60 seconds after installation, report installation time separately; no credential required for demo. Capture-to-review workflow works across supported clients.

## M6 — Ask Your Reels and learning loop (P1)

Depends on M4 and retrieval integrity in M2.

- [ ] RW-601 Chunk-level index with stable IDs, source/evidence links, model fingerprint, incremental rebuild and metadata filters. Hybrid BM25/vector retrieval with RRF or measured alternative; optional reranker.
- [ ] RW-602 Citation-grounded answer generation with abstention, conflicting-source presentation, local provider support and token budget. Expose `reels-sync ask` and read-only `ask_knowledge` MCP tool; Studio chat later.
- [ ] RW-603 Retrieval and answer evaluation: Recall@10 >=90% proposed, MRR/nDCG, citation precision, abstention accuracy, Turkish/English cross-language queries, stale/deleted note tests. Status: offline lexical gate tested on a 40-document seed corpus (LB-4, `benchmarks/eval_retrieval.py`); library FTS nDCG@10 0.961 vs 0.957 for today's blend. Corpus still below the 300-item target; answer and citation evaluation not started.
- [ ] RW-604 Smart review and digest: source diversity, unreviewed concepts, recurring themes and actionable items; evidence links throughout.
- [ ] RW-605 Optional flashcards, Anki export and spaced repetition after review workflow proves useful; no invented answers or mandatory hosted service.

**Gate:** every cited source resolves; unsupported questions abstain; local mode tested without network; user can inspect and export all underlying evidence.

## M7 — Public website, distribution and community (P1/P2)

- [ ] RW-701 Align public website with release capabilities. Hero: save → understand → retrieve; primary CTA demo, secondary install/Chrome. Show real before/after note and evidence. Update canonical, Open Graph image, sitemap, robots, llms.txt and structured metadata.
- [ ] RW-702 Keep existing pipeline sandbox but explicitly label simulated/fixture data; add interactive evidence/knowledge demo with no credentials, no arbitrary URL fetching and no private vault access.
- [ ] RW-703 Browser E2E for landing page, mobile, language switch, clipboard, anchors, external links and subpath hosting. Accessibility and performance budgets: proposed Lighthouse >=90 in relevant categories; record actual measurements.
- [ ] RW-704 Verify Chrome store listing/version, extension permissions, pairing and offline capture queue; Firefox/Edge only after Chrome reliability. Prepare Obsidian Community Plugins submission, review requirements and reproducible plugin build.
- [ ] RW-705 Publish installation matrix, migration guide, provider/privacy matrix, troubleshooting, benchmark report, changelog, short demo video and example vault. Document which data leaves device for cloud providers.
- [ ] RW-706 Add contributor starter issues, discussions, governance, security reporting, dependency audit, SBOM and release provenance/attestation where supported.
- [ ] RW-707 Launch to Obsidian/PKM communities, Show HN and Product Hunt after gates; collect consent-based feedback. Track activation, repeat usage, capture success and time-to-note; do not add invasive telemetry.
- [ ] RW-708 P2: plugin entry points with capability contracts, graph export (JSON/GraphML), optional remote capture relay with explicit opt-in threat model. Defer until demand is demonstrated.

**Gate:** published package, website and store links verified; 10 external beta users invited, feedback tracked; no known P0 defects; benchmark and demo reproducible. Stars are a lagging indicator, not a release gate.

## Developer and user experience (DX and UX tracks, P1)

Added 2026-12-18. The engine is ahead of the experience around it: most open friction is in setup, feedback and contributor tooling, not in extraction. These tracks run alongside M2 to M6 and reuse their ids where they overlap. Three audiences: **capturers** (save from a phone, read results, no terminal), **power users and agents** (CLI, MCP, HTTP, BYOK), and **contributors** (clone, change, ship).

Audit on main `46da33e`:

- The Studio is plain ES modules (`interfaces/studio/app.js`, `ai.js`, `config.js`) checked only by `node --check` and markup tests. A merge in #41 dropped one `</section>` and blanked Diagnostics and Configuration until #42; no browser test would have caught it.
- No `.pre-commit-config.yaml` or devcontainer; contributors learn the CI order from `AGENTS.md` and the Makefile. Local `make test` takes about 55 s; CI test jobs take 1.5 to 4 minutes each.
- Two onboarding paths: `reels-sync init` (terminal) and the Studio Setup Wizard. Both work; they are not presented as one flow.
- Processing progress is polled; there is no event stream, cancel or capture-to-result feedback in the extension, Telegram bot or Obsidian plugin.
- Errors already carry a `fix` hint in the Configuration Manager, but CLI, HTTP, MCP and Studio do not share codes or wording.

**North-star measures** (proposed, to be baselined before targets are claimed): time from install to first processed note; share of first-time testers who finish setup without docs; time from clone to a green `make verify`; share of failed jobs whose message names a working fix.

### DX: developer experience

- [ ] DX-1 One-command contributor setup: `make bootstrap` (venv, dev extras, git hooks) plus `.pre-commit-config.yaml` running ruff, `check-docs`, `check-release` and `node --check` on changed files; optional devcontainer. Acceptance: clone to green `make verify` in 10 minutes or less on fresh macOS and Ubuntu, written in `CONTRIBUTING.md`.
- [ ] DX-2 Fast inner loop: mark slow and subprocess tests, keep `make test-fast` under 20 s, add optional `pytest-xdist`; in CI, run lint and type checks as a fail-fast job before the OS matrix.
- [ ] DX-3 Studio safety net: headless browser smoke tests (dev extra only, never a CLI runtime dependency) that open every panel, the Setup Wizard happy path and the mock sandbox; run on Ubuntu in CI. Acceptance: reintroducing the #41 markup bug fails CI.
- [ ] DX-4 Generated references: OpenAPI for `/v1` (and documented v0) from route definitions, checked against the Bruno collection; MCP tool reference generated from tool definitions; `py.typed` and an SDK reference. Doc drift fails `make check-docs`.
- [ ] DX-5 Provider kit: `reels-sync ai test <task>` dry run against recorded fixtures, a contract-test template for new adapters and documented fake providers, so adding a BYOK provider needs no live key. Feeds RW-305.
- [ ] DX-6 Error catalogue: stable error codes with one `fix` hint each, returned the same way by CLI (`--json`), HTTP, MCP and Studio; `docs/troubleshooting.md` indexed by code. Shared with UX-5.
- [ ] DX-7 Zero open code-scanning alerts as a release gate. Status: alerts 12 to 20 (ReDoS) fixed in #44; alert 11 (`py/path-injection`, home-directory folder probe in `validate_env_text`) still open because CodeQL does not recognise the guard. Resolve with a recognised sanitiser or a documented dismissal.

### UX: user experience

- [ ] UX-1 One onboarding path: `reels-sync init` and the Setup Wizard share `setup_service` and write identical configs; `init` offers to open the wizard; setup ends on a processed item (real or sandbox), never an empty screen. Acceptance: sandbox demo median 60 s or less; first real note with a cloud key median 5 minutes or less. Closes RW-506.
- [ ] UX-2 User mode for the Studio: default navigation Inbox, Review, Library, Search; queue internals, raw artifacts and diagnostics behind a Developer toggle. Same API, no second app. Closes the open part of RW-501.
- [ ] UX-3 Live progress: server-sent events with polling fallback, per-stage progress, cancel, and retry from the failed stage. Closes the open part of RW-502.
- [ ] UX-4 Capture feedback: the extension, Telegram bot and Obsidian plugin show queued, processing, done or failed (with reason) and link to the item in the Studio. Failed captures name the fix (cookies, private post, rate limit).
- [ ] UX-5 Plain-language failures and empty states: every failure maps to a DX-6 code and one action; no stack traces in the Studio; the same wording in every client.
- [ ] UX-6 Cost and privacy before you run: estimated cost and which data leaves the device for the selected BYOK route, shown before processing; actual cost per run in history; a visible "local only" state. Feeds RW-705.
- [ ] UX-7 Accessible and mobile-friendly review: keyboard-only flows, contrast, screen-reader labels and a phone layout for Review and Search. Closes RW-507.
- [ ] UX-8 Rediscovery: filter chips, "why this result" evidence snippet with its timestamp, and open-at-time links to the source. Built on M6 retrieval.
- [ ] UX-9 Painless upgrades: deprecated config keys reported with a one-click or `doctor --fix` rewrite, migration preview, and release highlights in the Studio after an upgrade.

**Gate:** five first-time testers finish setup and review one note without help; reintroducing a known Studio regression fails CI; a new contributor reaches a green `make verify` within the DX-1 budget; zero open code-scanning alerts at release.

## Architecture guardrails

Keep a modular monolith. SQLite is the durable job/index store; Markdown remains user-owned and portable. The core never depends on Obsidian or any other integration; integrations consume the core through versioned interfaces. Application services coordinate interfaces; adapters isolate providers; knowledge contracts isolate extraction from synthesis. No Kafka, Kubernetes, mandatory cloud, media archive, anti-bot bypass or speculative microservices. Avoid breaking frozen v1 contracts without migration and deprecation policy. No paywall on security, privacy or data export.

## Execution order and definition of done

1. M1: ship 0.1.6 behind the release gate (RW-101 to RW-106), with DX-7 cleared.
2. Cheap DX that protects everything after it: DX-1, DX-2 and DX-3.
3. AR-1, AR-2, then M2 durability (RW-201 to RW-204).
4. AR-3, M3 evidence and the M2 security boundary (RW-301 to RW-306, RW-206 to RW-208).
5. Knowledge Library MVP (AR-4 to AR-7, absorbing RW-401 and part of RW-404).
6. Beta-facing UX: UX-1 to UX-5 with DX-6, then UX-6 and UX-7.
7. Cross-component clean-install and end-to-end tests, threat model, then a go or no-go for an external beta.

Do not start graph UI or new platforms before evidence integrity.

Every PR: scoped change, tests (including negative paths), compatibility/migration note, documentation, security/privacy impact, and measurable acceptance evidence. Use feature PRs rather than direct large commits; require CI and review for release-critical changes. Keep test fixtures free of credentials and private media. Record baseline commit, corpus version, provider/model, OS and results. Mark checklist complete only with linked evidence; mark released only after public artifact verification.

## Review sources and limitations

- [PR #8](https://github.com/AtaCanYmc/reels-wiki/pull/8), [PR #14](https://github.com/AtaCanYmc/reels-wiki/pull/14), [PR #15](https://github.com/AtaCanYmc/reels-wiki/pull/15), [PR list](https://github.com/AtaCanYmc/reels-wiki/pulls?q=is%3Apr)
- [Queue](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/src/reels_wiki/storage/sqlite_queue.py), [runner](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/src/reels_wiki/pipeline/runner.py), [extractor](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/src/reels_wiki/pipeline/extractor.py), [evidence](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/src/reels_wiki/knowledge/evidence.py)
- [HTTP](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/src/reels_wiki/interfaces/http_server.py), [benchmark](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/benchmarks/run_benchmark.py), [website source](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/site/index.html), [CI](https://github.com/AtaCanYmc/reels-wiki/blob/e242851e/.github/workflows/ci.yml)

The 2026-12-18 review added the DX and UX tracks from the merged PRs #37 to #44, release PR checks, the `main` ruleset and open code-scanning alerts. The 2026-12-17 revalidation checked PyPI (0.1.2 to 0.1.5 published), CI runs, open PRs and a local test run. No exploit reproduction, live provider benchmarks or store verification were performed. Pending tasks include verification of existing implementations, not claims that all listed capabilities are absent.
