[Back to Repository Root](../README.md)

# Documentation

Technical reference and operational guides for `reels-wiki`.

| Document | Scope |
| :--- | :--- |
| [Step-by-Step Guide](step-by-step.md) | End-to-end lifecycle from installation and deduplication through synthesis and vault writes |
| [Saved Posts Workflow](saved-posts-workflow.md) | Official Instagram JSON export backfill and Telegram bot workflow for saved posts |
| [Telegram Bot Setup](telegram-bot.md) | Creating a bot with `@BotFather`, retrieving chat IDs, and running `reels-sync telegram` |
| [Deployment and Scheduling](deployment.md) | Docker Compose, macOS `launchd`, Linux `systemd`, package installs, and custom templates |
| [Apple Shortcuts & Browser Extension](shortcuts-and-extension.md) | Direct HTTP capture via `reels-sync serve`, Shortcuts, Chrome/Firefox/Safari extension, `obsidian-plugin/`, and `bruno/` tests |
| [Architecture Guide](architecture.md) | Four layers (capture, processing, knowledge, integration), storage layout under `library_path` and `vault_path`, and design guarantees |
| [Developer Studio](studio.md) | Local `/studio` page for diagnostics and inspection, its `/v1/system` routes, and its safety rules |
| [CLI and MCP Reference](cli-and-mcp.md) | `reels-sync` flags, subcommands, Rich/JSON output modes, and `reels-wiki-mcp` tools |
| [Search, Curation & Digests](search-and-curation.md) | Hybrid search (`sources/.embeddings.sqlite`), `reels-sync review`, topic digests, backlinks, and `--workers` |
| [Configuration Reference](configuration.md) | Config file lookup order, `.env` variables, extraction settings, and synthesis options |
| [Providers Guide](providers.md) | Obtaining API keys and discovering models for Groq, Google Gemini, and Ollama |
| [Migration Policy](migration.md) | Frozen v1 schemas, version ownership, deprecation policy, upgrade steps, and queue/index recovery |
| [Release Capability Manifest](release-capabilities.md) | Clear split between published PyPI (`0.1.5`), `main`-only features, and planned milestones |
| [Component Versions and Compatibility](compatibility.md) | Independent SemVer for the Python package, browser extension and Obsidian plugin, and the HTTP API contract between them |
| [ADR-001: SQLite Queue V2](adr/adr-001-sqlite-queue-v2.md) | SQLite WAL queue schema, worker leases, dead-letter policy, and JSONL migration |
| [ADR-002: Artifact Schema V2](adr/adr-002-artifact-schema-v2.md) | Timestamped `EvidenceSegment` contract, multimodal extraction modes, and extractor/provider interfaces |
| [AI Benchmark Corpus](../benchmarks/README.md) | Offline 8-category extraction, evidence coverage, and prompt-injection benchmark scaffold |
| [Example Walkthrough](example-walkthrough.md) | Real Instagram Reel, YouTube Shorts, and TikTok extraction traces (`Df44o7WhunQ`, `Df2jr_RN9gb`, `DdYn6ekug5W`, `DgNTHLDg9X5`, `yt_VpW4T7e34EI`, `tt_7684682826159049991`) |
| [Troubleshooting Guide](troubleshooting.md) | Diagnostics (`reels-sync doctor`), cookie expiration, `yt-dlp` updates, and lock recovery |

## Demo Video

[![Watch reels-wiki Demo on YouTube](../assets/promo-never-lose.jpg)](https://youtu.be/olA_FnqwgkY)

| Local Sync Pipeline | Offline Obsidian Vault |
| :---: | :---: |
| ![Local Sync Pipeline](../assets/promo-local-sync.jpg) | ![Offline Obsidian Vault](../assets/promo-offline-vault.jpg) |
