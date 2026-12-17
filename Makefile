.DEFAULT_GOAL := help

PYTHON ?= python3
VENV ?= .venv
VENV_PYTHON := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
PYTEST := $(VENV)/bin/pytest
RUFF := $(VENV)/bin/ruff
MYPY := $(VENV)/bin/mypy
REELS_SYNC := $(VENV)/bin/reels-sync

CONFIG ?=
VAULT ?=
LIMIT ?= 10
URL ?=
SHORTCODE ?=
EXPORT_DIR ?=
K ?=
Q ?=
DAYS ?= 7
HOST ?= 127.0.0.1
PORT ?= 8765
TOKEN ?=
BRU ?= bru
BASELINE ?= src/reels_wiki/library/retrieval_eval/baseline_v1.json

GLOBAL_FLAGS := $(if $(CONFIG),--config "$(CONFIG)",) $(if $(VAULT),--vault "$(VAULT)",)

.PHONY: help venv install install-dev install-local install-all update-yt-dlp init-config init doctor \
        test test-fast test-match test-cov lint typecheck check-docs check-release check-site verify \
        demo stats stats-json ingest import-ig process-dry process retry-failed reprocess reprocess-all \
        search digest-dry digest telegram mcp serve studio studio-mock \
        library-import library-import-dry library-doctor library-repair library-search library-search-json \
        benchmark benchmark-json retrieval-eval retrieval-gate retrieval-baseline api-test \
        docker-build docker-process docker-telegram build build-extension build-obsidian-plugin build-safari-extension clean-cache clean clean-all

help: ## Show available targets grouped by category
	@echo "reels-wiki Makefile targets"
	@echo ""
	@echo "Variables: CONFIG= VAULT= LIMIT=$(LIMIT) URL= SHORTCODE= EXPORT_DIR= K= Q= DAYS=$(DAYS) HOST=$(HOST) PORT=$(PORT) TOKEN= BRU=$(BRU)"
	@echo ""
	@awk 'BEGIN {FS = ":.*## "} \
		/^# --- / { printf "\n\033[1m%s\033[0m\n", substr($$0, 7); next } \
		/^[a-zA-Z0-9_.-]+:.*## / { printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

# --- Setup & Environment
$(VENV_PYTHON):
	$(PYTHON) -m venv $(VENV)

venv: $(VENV_PYTHON) ## Create Python virtual environment in $(VENV)

install: $(VENV_PYTHON) ## Install package in editable mode
	$(PIP) install -e .

install-dev: $(VENV_PYTHON) ## Install package with dev dependencies
	$(PIP) install -e ".[dev]"

install-local: $(VENV_PYTHON) ## Install package with local faster-whisper dependencies
	$(PIP) install -e ".[local]"

install-all: $(VENV_PYTHON) ## Install package with dev and local dependencies
	$(PIP) install -e ".[dev,local]"

update-yt-dlp: $(VENV_PYTHON) ## Upgrade yt-dlp to latest release
	$(PIP) install -U yt-dlp

init-config: ## Copy config.example.yaml to config.yaml if missing
	@if [ -f config.yaml ]; then \
		echo "config.yaml already exists, skipping."; \
	else \
		cp config.example.yaml config.yaml && echo "Created config.yaml from config.example.yaml."; \
	fi

doctor: ## Check Python, ffmpeg, virtual environment, and config files
	@echo "Python: $$($(PYTHON) --version 2>&1)"
	@echo "Venv:   $$([ -x $(VENV_PYTHON) ] && $(VENV_PYTHON) --version || echo 'not created')"
	@echo "ffmpeg: $$(command -v ffmpeg >/dev/null 2>&1 && ffmpeg -version | head -n 1 || echo 'missing (required only for audio/vision fallbacks)')"
	@echo "config: $$([ -f config.yaml ] && echo 'config.yaml present' || echo 'config.yaml missing')"
	@echo ".env:   $$([ -f .env ] && echo '.env present' || echo '.env missing')"

# --- Testing & Quality
test: ## Run full pytest suite with verbose output
	$(PYTEST) -v

test-fast: ## Run pytest stopping on first failure without verbose tracebacks
	$(PYTEST) -x -q --tb=short

test-match: ## Run pytest matching K=<pattern>
	@test -n "$(K)" || (echo "Usage: make test-match K=<pattern>" && exit 1)
	$(PYTEST) -v -k "$(K)"

test-cov: ## Run pytest with coverage report and 70% minimum threshold
	$(PYTEST) -v --cov=reels_wiki --cov-report=term-missing --cov-fail-under=70

lint: ## Run ruff linter on src and tests
	$(RUFF) check src tests

typecheck: ## Run mypy type checker on src/reels_wiki
	$(MYPY) src/reels_wiki

check-docs: ## Verify internal links across README/ROADMAP/docs, zero em-dashes in README/docs, and zero legacy rename refs
	@$(PYTHON) -c 'import pathlib, re; \
		em_docs = [pathlib.Path("README.md")] + sorted(pathlib.Path("docs").glob("*.md")) + sorted(pathlib.Path("docs/adr").glob("*.md")); \
		[(_ for _ in ()).throw(AssertionError(f"Em-dash found in {p}")) for p in em_docs if "—" in p.read_text()]; \
		docs = em_docs + [pathlib.Path("ROADMAP.md")]; \
		rename_files = [pathlib.Path("README.md"), pathlib.Path("pyproject.toml"), pathlib.Path("site/index.html")] + sorted(pathlib.Path("docs").glob("*.md")); \
		[(_ for _ in ()).throw(AssertionError(f"Legacy reels-secretary reference found in {p}")) for p in rename_files if "reels-secretary" in p.read_text()]; \
		links = [(p, raw.split("#", 1)[0]) for p in docs for raw in (re.findall(r"\]\(([^)#http][^)]*)\)", p.read_text()) + re.findall(r"src=\"([^\"]+)\"", p.read_text())) if not raw.startswith(("mailto:", "tel:", "data:")) and raw.split("#", 1)[0]]; \
		missing = [f"{p}: {t}" for p, t in links if not (p.parent / t).resolve().exists()]; \
		assert not missing, f"Missing links: {missing}"; \
		print(f"Docs check passed ({len(docs)} markdown files, {len(links)} internal links, 0 legacy rename refs).")'

check-release: ## Validate release-please packages, independent versions, and release workflow wiring
	@$(PYTHON) -m pytest -q tests/test_release_config.py tests/test_e2e_m1_release_integrity.py

check-site: ## Validate site/, extension/, and obsidian-plugin/ JS, JSON, and XML files
	@if command -v node >/dev/null 2>&1; then \
		node --check site/index.js && node --check extension/background.js && node --check extension/popup.js && node --check obsidian-plugin/main.js && for f in app ai config; do node --input-type=module --check < src/reels_wiki/interfaces/studio/$$f.js || exit 1; done; \
	fi
	@$(PYTHON) -c 'import json, pathlib, xml.etree.ElementTree as ET; \
		json.loads(pathlib.Path("extension/manifest.json").read_text()); \
		json.loads(pathlib.Path("obsidian-plugin/manifest.json").read_text()); \
		ET.fromstring(pathlib.Path("site/sitemap.xml").read_text()); \
		print("Site and extension checks passed.")'

verify: check-docs check-release check-site lint typecheck test-cov ## Run all docs, release, site, lint, type, and test gates

# --- CLI Workflows
init: ## Run interactive setup wizard (config.yaml + .env + doctor)
	$(REELS_SYNC) $(GLOBAL_FLAGS) init

demo: ## Run the zero-credential offline demo against a bundled sample Reel
	$(REELS_SYNC) $(GLOBAL_FLAGS) demo

stats: ## Show queue statistics
	$(REELS_SYNC) $(GLOBAL_FLAGS) stats

stats-json: ## Show queue statistics in JSON format
	$(REELS_SYNC) $(GLOBAL_FLAGS) --json stats

ingest: ## Enqueue a single Reel URL (make ingest URL=<instagram_url>)
	@test -n "$(URL)" || (echo "Usage: make ingest URL=<instagram_url>" && exit 1)
	$(REELS_SYNC) $(GLOBAL_FLAGS) ingest "$(URL)"

import-ig: ## Import Instagram data export (make import-ig EXPORT_DIR=<path>)
	@test -n "$(EXPORT_DIR)" || (echo "Usage: make import-ig EXPORT_DIR=<path>" && exit 1)
	$(REELS_SYNC) $(GLOBAL_FLAGS) import-ig "$(EXPORT_DIR)"

process-dry: ## Preview pending queue items without running extraction or LLM calls
	$(REELS_SYNC) $(GLOBAL_FLAGS) process --dry-run

process: ## Process pending queue items (LIMIT=$(LIMIT))
	$(REELS_SYNC) $(GLOBAL_FLAGS) process --limit $(LIMIT)

retry-failed: ## Retry failed queue items (LIMIT=$(LIMIT))
	$(REELS_SYNC) $(GLOBAL_FLAGS) process --retry-failed --limit $(LIMIT)

reprocess: ## Re-synthesize note from stored artifact (make reprocess SHORTCODE=<code>)
	@test -n "$(SHORTCODE)" || (echo "Usage: make reprocess SHORTCODE=<code>" && exit 1)
	$(REELS_SYNC) $(GLOBAL_FLAGS) reprocess "$(SHORTCODE)"

reprocess-all: ## Re-synthesize all stored artifacts
	$(REELS_SYNC) $(GLOBAL_FLAGS) reprocess --all

search: ## Search vault notes by keyword (make search Q=<query>, LIMIT=$(LIMIT))
	@test -n "$(Q)" || (echo "Usage: make search Q=<query>" && exit 1)
	$(REELS_SYNC) $(GLOBAL_FLAGS) search "$(Q)" --limit $(LIMIT)

digest-dry: ## Preview notes a digest would cover without writing (DAYS=$(DAYS))
	$(REELS_SYNC) $(GLOBAL_FLAGS) digest --days $(DAYS) --dry-run

digest: ## Write a digest note for recent vault notes (DAYS=$(DAYS))
	$(REELS_SYNC) $(GLOBAL_FLAGS) digest --days $(DAYS)

telegram: ## Start the Telegram capture bot
	$(REELS_SYNC) $(GLOBAL_FLAGS) telegram

mcp: ## Start the MCP server on stdio (read-only unless config sets mcp.write_tools: true)
	$(REELS_SYNC) $(GLOBAL_FLAGS) mcp

serve: ## Start local HTTP server: v0 ingest routes and read-only /v1 library API (HOST=$(HOST) PORT=$(PORT))
	$(REELS_SYNC) $(GLOBAL_FLAGS) serve --host $(HOST) --port $(PORT)

studio: ## Start the local HTTP server and print the Developer Studio URL (/studio)
	@echo "Developer Studio: http://$(HOST):$(PORT)/studio (paste the token printed below)"
	$(REELS_SYNC) $(GLOBAL_FLAGS) serve --host $(HOST) --port $(PORT)

studio-mock: ## Start the Studio offline over a seeded sandbox (SANDBOX=./reels-wiki-studio-sandbox); no paid calls
	$(REELS_SYNC) studio --mock --sandbox $(or $(SANDBOX),reels-wiki-studio-sandbox) --process --host $(HOST) --port $(PORT)

# --- Library
library-import: ## Backfill the library from stored artifacts and the queue (idempotent)
	$(REELS_SYNC) $(GLOBAL_FLAGS) library import

library-import-dry: ## Report what library import would write, without writing
	$(REELS_SYNC) $(GLOBAL_FLAGS) library import --dry-run

library-doctor: ## Find where the queue, artifact files and library disagree
	$(REELS_SYNC) $(GLOBAL_FLAGS) library doctor

library-repair: ## Re-import artifacts missing from the library (library doctor --repair)
	$(REELS_SYNC) $(GLOBAL_FLAGS) library doctor --repair

library-search: ## Full-text search of library items and evidence (make library-search Q=<query>, LIMIT=$(LIMIT))
	@test -n "$(Q)" || (echo "Usage: make library-search Q=<query>" && exit 1)
	$(REELS_SYNC) $(GLOBAL_FLAGS) library search "$(Q)" --limit $(LIMIT)

library-search-json: ## Library search with JSON output (make library-search-json Q=<query>)
	@test -n "$(Q)" || (echo "Usage: make library-search-json Q=<query>" && exit 1)
	$(REELS_SYNC) $(GLOBAL_FLAGS) --json library search "$(Q)" --limit $(LIMIT)

# --- Benchmarks & API
benchmark: ## Run the offline extraction/safety benchmark (no API keys)
	$(VENV_PYTHON) benchmarks/run_benchmark.py

benchmark-json: ## Write the benchmark scorecard to benchmarks/reports/latest.json
	@mkdir -p benchmarks/reports
	$(VENV_PYTHON) benchmarks/run_benchmark.py --json --output benchmarks/reports/latest.json

retrieval-eval: ## Score library search on the frozen retrieval corpus and print the report
	$(VENV_PYTHON) benchmarks/eval_retrieval.py

retrieval-gate: ## Fail if retrieval metrics regressed against BASELINE=$(BASELINE)
	$(VENV_PYTHON) benchmarks/eval_retrieval.py --check $(BASELINE)

retrieval-baseline: ## Regenerate BASELINE after an intended search or corpus change
	$(VENV_PYTHON) benchmarks/eval_retrieval.py --write-baseline $(BASELINE)

api-test: ## Run the Bruno collection against a running `make serve` (TOKEN=<api token>, BRU=$(BRU))
	@command -v $(BRU) >/dev/null 2>&1 || (echo "Bruno CLI not found: npm install -g @usebruno/cli" && exit 1)
	cd bruno && $(BRU) run -r --env local --env-var baseUrl=http://$(HOST):$(PORT) $(if $(TOKEN),--env-var token=$(TOKEN),)

# --- Docker
docker-build: ## Build Docker image via docker compose
	docker compose build

docker-process: ## Run queued processor inside Docker container
	docker compose run --rm reels-process

docker-telegram: ## Start Telegram capture bot container in background
	docker compose up -d reels-telegram

# --- Build & Cleanup
build: $(VENV_PYTHON) ## Build sdist and wheel distributions into dist/
	$(VENV_PYTHON) -m pip install --upgrade build
	$(VENV_PYTHON) -m build

build-extension: ## Package Chrome/Firefox extension ZIP into dist/
	@mkdir -p dist
	@cd extension && rm -f ../dist/reels-wiki-extension.zip && zip -q -r -X ../dist/reels-wiki-extension.zip manifest.json background.js popup.html popup.css popup.js icons/ -x "*.DS_Store"
	@echo "Built dist/reels-wiki-extension.zip"

build-obsidian-plugin: ## Package native Obsidian plugin ZIP into dist/
	@mkdir -p dist
	@cd obsidian-plugin && rm -f ../dist/reels-wiki-obsidian-plugin.zip && zip -q -r -X ../dist/reels-wiki-obsidian-plugin.zip manifest.json main.js styles.css README.md -x "*.DS_Store"
	@echo "Built dist/reels-wiki-obsidian-plugin.zip"

build-safari-extension: ## Generate Safari Web Extension Xcode project into dist/safari-extension
	@mkdir -p dist
	@xcrun safari-web-extension-converter extension/ \
		--project-location dist/safari-extension \
		--app-name "reels-wiki Capture" \
		--bundle-identifier com.atacanymc.reels-wiki \
		--macos-only --force --no-open --no-prompt
	@echo "Generated dist/safari-extension"

clean-cache: ## Remove pytest, ruff, mypy, coverage, and Python bytecode caches
	rm -rf .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov/
	find . -path "./$(VENV)" -prune -o -type d -name "__pycache__" -exec rm -rf {} +
	find . -path "./$(VENV)" -prune -o -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete

clean: clean-cache ## Remove build artifacts and caches
	rm -rf build/ dist/ *.egg-info src/*.egg-info

clean-all: clean ## Remove build artifacts, caches, and $(VENV)
	rm -rf $(VENV)
