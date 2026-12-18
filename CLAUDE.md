# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

The canonical agent instructions (project identity, commands, config/secrets, pipeline and vault invariants, release rules) live in `AGENTS.md` and are imported here. Keep facts there; this file only adds the cross-file architecture picture.

@AGENTS.md

## Quick commands

- `make install-dev`, then use `.venv/bin/...`.
- Single test: `.venv/bin/pytest tests/test_synthesizer.py -k test_name` (or `make test-match K=<pattern>`).
- Before a PR, mirror CI: `.venv/bin/ruff check src tests && .venv/bin/mypy src/reels_wiki && make test-cov`; `make verify` adds the docs, release and site gates.
- Developer Studio: `make studio` (real config) or `make studio-mock` (offline seeded sandbox, mock provider, no paid calls).

## Architecture

Four layers, dependencies pointing one way (integration -> knowledge -> processing -> capture), with `core/` as a kernel that imports nothing else from the package. `tests/test_architecture_boundaries.py` fails the build on any new cross-layer import.

| Layer | Modules |
| :--- | :--- |
| Kernel | `core/` (`config.py`, `models.py`, `ai_config.py`, `artifact_v3.py`, `exporter.py` = `NoteExporter`/`NoteContext`, `egress.py`) |
| Capture | `ingestion/` (URL normalization, `queue_manager.py`), `storage/sqlite_queue.py` |
| Processing | `pipeline/` (`extractor.py`, `synthesizer.py`, `runner.py`, `lease.py`, `library_sync.py`), `extractors/`, `providers/`, `knowledge/`, `prompts/` |
| Knowledge | `library/` (`store.py`, `items.py`, `search.py`, `api.py`, `evaluation.py`, `migrations/`, `retrieval_eval/`) |
| Integration | `integrations/obsidian/`, `vault/`, `interfaces/` (CLI, HTTP server, MCP, Telegram, Studio) |

Flow of one item: an interface enqueues a URL -> `pipeline/runner.py` claims it under the process lock (and a fenced lease when `queue.fencing: true`) -> `extractor.py` runs the metadata/transcript/frame waterfall and writes `sources/reels/<code>.json` -> `synthesizer.py` calls the provider (legacy `synthesis.*` or the BYOK router) -> the runner writes the note through a `NoteExporter` (Obsidian exporter, or `none` when there is no vault) and syncs the library DB via `library_sync.py`.

Points that are easy to miss:

- `pipeline/runner.py`, `lease.py` and `library_sync.py` must not import `integrations/`; add new output targets as a `NoteExporter`, not as runner code.
- Library writes are derived data with a vault (failure only warns) but the sole output without one (failure fails the job and retries).
- Generated note bodies sit between `<!-- reels-wiki:generated:start -->` / `<!-- reels-wiki:generated:end -->`; text outside the markers must survive `reprocess`.
- Remote subtitle/image URLs must go through `core/egress.py` (public-address check per redirect, size cap).
- Mock mode (`mock.enabled` / `studio --mock`) runs processing under an offline guard that refuses non-loopback connections; tests rely on this style of offline behavior.
- `BaseExtractor` / `BaseProvider` registries exist but are not yet the runner's execution path.
- Studio frontend is plain ES modules in `interfaces/studio/` (`app.js`, `ai.js`, `config.js`), syntax-checked by `make check-site`, served by `interfaces/http_server.py` + `studio_api.py`.

Deeper references: `docs/architecture.md` (storage layout, design guarantees), `docs/migration.md` (frozen v1 contracts, Artifact V2/V3), `docs/providers.md` and `docs/adr/adr-003-byok-provider-layer.md` (BYOK), `docs/cli-and-mcp.md`.
