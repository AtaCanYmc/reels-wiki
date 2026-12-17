# AGENTS.md

## Project
- `reels-wiki` (PyPI `reels-wiki`, module `reels_wiki`, repo dir `reels-secretary`); Python 3.10+, src layout `src/reels_wiki`, hatchling editable install. Not a Python monorepo; `extension/`, `obsidian-plugin/`, `site/`, `bruno/`, `docs/`, `SKILL.md` are separate packages/docs in the same repo.
- CLI `reels-sync` -> `reels_wiki.interfaces.cli:main`; `reels-wiki-mcp` -> `cli:mcp_main`; `reels-wiki-telegram` -> `cli:telegram_main`. `reels-sync mcp` uses `main` -> `run_mcp_server`; `reels-sync telegram` uses `main` -> `run_telegram_bot`.
- Shared pipeline `src/reels_wiki/pipeline/runner.py` `process_queue`/`reprocess` for CLI, MCP, HTTP ingest; Telegram only enqueues. Provider integrations isolated in `pipeline/extractor.py` + `pipeline/synthesizer.py`. `reels-sync reprocess` re-synthesizes stored `sources/reels/<shortcode>.json` without re-downloading media or re-running transcription.

## Commands
- Setup: `make install-dev` (`pip install -e ".[dev]"` into `.venv`); `make install-all` for optional `faster-whisper`; `make doctor`. Run via `.venv/bin/...` or activate `.venv`.
- Tests are offline, no network/LLM: `make test` (`pytest -v`); `make test-match K=<pattern>`; `make test-cov` (`--cov=reels_wiki --cov-fail-under=70`); single test `.venv/bin/pytest tests/test_synthesizer.py -k test_name`. pytest `testpaths=["tests"]`, `pythonpath=["src"]`.
- Quality order CI uses: `ruff check src tests`, `mypy src/reels_wiki`, `pytest -v --cov=reels_wiki --cov-report=term-missing --cov-fail-under=70`; plus smoke `reels-sync --help`. `make verify` runs `check-docs check-release check-site lint typecheck test-cov`. `make lint`, `make typecheck`.
- `ruff` line-length 140, target py310; `mypy` python_version 3.10, pydantic plugin, `disallow_untyped_defs=false`. `ffmpeg` on PATH only needed for audio/frame fallbacks.
- Docs gates: `make check-docs` rejects em-dash in `README.md` + `docs/*.md` and checks README links; `make check-release`; `make check-site` (`node --check`, JSON/XML). `.markdownlint.json`, `.editorconfig` (LF, final newline, 4-space Python, 2-space other, tabs in Makefile).
- Non-Python: `make check-site`, `make build-extension`, `make build-obsidian-plugin`; `cd bruno && bru run -r --env local`. `extension/` and `obsidian-plugin/` are versioned independently of the Python package (own release-please packages, `version.txt` + `manifest.json`, tags `extension-v*` / `obsidian-plugin-v*`); see `docs/compatibility.md`.

## Config and secrets
- `load_config` reads YAML first match `--config`, `$REELS_WIKI_CONFIG`, `./config.yaml`, `~/.config/reels-wiki/config.yaml`; `vault_path` `--vault` > `$REELS_WIKI_VAULT` > YAML; vault must exist. `reels-sync init`.
- `Config` `extra="forbid"`, `schema_version: 1`; unknown YAML keys rejected. Secrets are not required in YAML; use `.env`/environment. `.env` loaded `find_dotenv(usecwd=True)`, `override=False`. `.env`, `.env.*`, `config.yaml` gitignored; `.env.example`/`config.example.yaml` templates. Never commit secrets.
- Env keys `GROQ_API_KEY`, `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_CHAT_ID`, `REELS_WIKI_CONFIG`, `REELS_WIKI_VAULT`. `GROQ_API_KEY` for Groq Whisper + synthesis; `GEMINI_API_KEY` for Gemini vision + synthesis. `synthesis.provider: ollama` + `extraction.whisper_provider: local` needs no cloud keys. `reels-sync --json` before subcommand.
- `extraction.ffmpeg_path`, `delay_seconds`, `extraction.cookies_from_browser`/`cookies_file`, `synthesis.fallback_provider`, `synthesis.folder_prompts`; `template_path` optional.

## Pipeline / vault invariants
- `QueueManager` append-only `inbox/reels-queue.jsonl`, last snapshot per shortcode wins; `sources/.reels_index.json` rebuilt if lost/corrupt; atomic writes + `filelock`; one processor per vault `inbox/.reels-process.lock`; stale `processing` reset; per-item failures recorded `failed`, one bad reel does not stop batch; `reprocess` requires stored artifact.
- 3-stage waterfall: metadata -> audio transcription when caption < `min_caption_chars` and no usable subtitles -> frame OCR when caption+transcript < `min_transcript_chars`; artifacts `sources/reels/<shortcode>.json` `schema_version: 1`; no media saved in vault; raw/queue artifacts `extra="ignore"`, `schema_version: 1` frozen v1 (`docs/migration.md`).
- Vault discovery reads `_CLAUDE.md` (or `CLAUDE.md`) + `_index.md`; `allowed_folders` override; `sources/`, `inbox/` excluded; output `<folder>/<slug>.md`, update `_index.md`, `_log.md`; invalid folder -> `default_folder`; validate wikilinks; preserve `status`/`created` on forced re-run.
- Instagram `/reel/`, `/reels/`, `/p/`, `/tv/`, `/share/...` -> 11-char shortcode; YouTube Shorts `yt_<id>`; TikTok `tt_<id>`; `--force` bypasses dedup. `delay_seconds` >= 2 recommended; no media in vault; `should_keep=false` -> `skipped`.
- `reels-sync` verbs `ingest`, `import-ig`, `process --dry-run`, `process --limit`, `process --workers`, `process --retry-failed`, `reprocess`, `stats`, `digest`, `search`, `review`, `telegram`, `mcp`, `serve`, `reels-sync --json stats`. MCP tools `enqueue_reel`, `import_ig_export`, `process_reels_queue`, `get_queue_stats`, `reprocess_reel`, `search_vault_notes`. See `docs/cli-and-mcp.md`, `SKILL.md`.

## Release and docs
- Conventional Commits `feat/fix/docs/refactor/test/chore/ci`; branches `feat/`, `fix/`, `docs/`, `refactor/`; `CONTRIBUTING.md`, `.github/PULL_REQUEST_TEMPLATE/`. PR checks `make test`, no secrets/personal vault paths.
- Release Please manages `CHANGELOG.md`, version `0.1.5` (`# x-release-please-version`), `release-please-config.json`, `.release-please-manifest.json`, Python extra-files `src/reels_wiki/__init__.py`, `site/index.html`; client packages update their own `manifest.json`. Release Please runs with `secrets.RELEASE_PLEASE_TOKEN` so release PRs trigger CI. Don't hand-edit generated changelog/version. `make check-release` runs `tests/test_release_config.py` (manifest == pyproject == `__init__` for Python; manifest == `version.txt` == `manifest.json` per client). CI job `release-gate` is the single required check.
- Existing instruction sources: `CONTRIBUTING.md`, `SKILL.md`, `docs/architecture.md`, `docs/migration.md`, `docs/providers.md`, `docs/troubleshooting.md`. No repo `opencode.json`, `CLAUDE.md`, `.cursor/rules`.
