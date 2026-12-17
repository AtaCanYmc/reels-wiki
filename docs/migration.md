[Back to Documentation](README.md)

# Migration & Backward-Compatibility Policy

`reels-wiki` follows strict v1 backward-compatibility guarantees for configuration files, stored vault artifacts, and the Python SDK surface so upgrades do not break existing vaults, stored artifacts or offline reprocessing.

---

## Frozen v1 Contracts

| Surface | Schema / Location | Stability Guarantee |
| :--- | :--- | :--- |
| Configuration | `config.yaml` (`schema_version: 1`, optional) | Unknown keys rejected (`extra="forbid"`); deprecated v1 keys emit `DeprecationWarning` for at least one minor release before removal |
| Extracted Artifacts | `sources/reels/<shortcode>.json` (`schema_version: 1`, `2` or `3`) | Loaded with `extra="ignore"`; v1 artifacts remain reprocessable offline and can be promoted to v2 via `upgrade_artifact_v2()`. Artifact V3 is opt-in (`artifacts.write_version: 3`): every segment, time and text is kept, ids become deterministic `ev_` ids (the old id moves to `legacy_id`), and the first V3 write copies the old file to `sources/reels/.versions/<shortcode>.v<old>.json`. V3 files keep `source_type`, so older readers still load them. Rollback: set `write_version: 2` (the next write is V2 again) or copy the `.versions` file back. |
| Queue Store (V2) | `sources/.reels_queue.sqlite` | SQLite WAL queue with automatic lossless migration from `inbox/reels-queue.jsonl`, worker leases, dead-letter queue, and `QueueManager.export_jsonl()` export |
| Queue Log (V1 Mirror) | `inbox/reels-queue.jsonl` (`schema_version: 1`) | Append-only JSONL snapshots mirrored for v1 compatibility and loaded with `extra="ignore"` |
| Public Python SDK | `reels_wiki.__all__` (`11` symbols) | Locked exports: `Config`, `ConfigError`, `QueueManager`, `enqueue`, `extract_shortcode`, `import_ig_export`, `load_config`, `normalize_url`, `process_queue`, `queue_stats`, `reprocess` |

---

## Version Ownership Policy

The Python package, the browser extension and the Obsidian plugin are versioned independently by `release-please` (one package each in `release-please-config.json`). Compatibility between them is documented in [Component Versions and Compatibility](compatibility.md).

| Surface | Manifest File(s) | Ownership Rule |
| :--- | :--- | :--- |
| Python package (`reels-wiki`) | `pyproject.toml`, `src/reels_wiki/__init__.py` | Version from `.release-please-manifest.json` (`.`) |
| Browser extension | `extension/version.txt`, `extension/manifest.json` | Own version (`extension`), tags `extension-v*` |
| Obsidian plugin | `obsidian-plugin/version.txt`, `obsidian-plugin/manifest.json`, `obsidian-plugin/versions.json` | Own version (`obsidian-plugin`), tags `obsidian-plugin-v*`; `versions.json` maps plugin versions to `minAppVersion` |
| Website & Changelog | `site/index.html`, `CHANGELOG.md` | Synchronized by `release-please` |

Automated parity is enforced by `make check-release` in local verification and CI.

---

## Deprecation Policy

- Before any `config.yaml` key is removed or renamed across minor versions, it is registered in `DEPRECATED_CONFIG_KEYS` (`src/reels_wiki/core/config.py`) and remains functional while emitting a Python `DeprecationWarning` from `load_config()`.
- Unsupported major `schema_version` values raise `ConfigError` loudly at startup instead of silently ignoring configuration intent.
- Existing Markdown notes inside your vault never have human-edited `status` or `created` frontmatter fields overwritten during `reels-sync reprocess` or `reels-sync process --force`.

---

## Upgrading Safely

1. Update the package and extraction backend:

```bash
pip install -U reels-wiki yt-dlp
```

2. Back up your vault directory (or commit to git) before running bulk synthesis changes.
3. Verify dependencies, cookies, API keys, and `config.yaml` validation:

```bash
reels-sync doctor
```

4. Re-synthesize stored artifacts without touching upstream social platforms or Whisper:

```bash
reels-sync reprocess --all
```

Unchanged rendered notes (identical SHA-256 content hash) are skipped automatically without rewriting `_index.md` or appending `_log.md`.

---

## Changes on `main` since 0.1.5

These are on `main` and not yet in a published release. Check them before upgrading past 0.1.5.

| Change | What to do |
| :--- | :--- |
| MCP server is read-only by default; `vault_path` is no longer a tool parameter | Set `mcp: {write_tools: true}` to get `enqueue_reel`, `import_ig_export`, `process_reels_queue` and `reprocess_reel` back. Run one MCP server per vault if you used `vault_path` to switch vaults |
| `reels-sync init` sets up a library without a vault by default | Answer yes to the vault question, or pass `--vault`, to keep writing notes. Existing `config.yaml` files are not changed |
| Library schema migrations 0002 (search index) and 0003 (rejection reasons) | Applied automatically on first use, each after a backup (see below) |

---

## Recovery & Rollback

| Scenario | Recovery Action |
| :--- | :--- |
| Index cache corrupted or deleted (`sources/.reels_index.json`) | Automatically rebuilt from the SQLite queue on the next queue operation (`QueueManager.rebuild_index()`) |
| Crash during processing (`status: "processing"`) | Without `queue.fencing`, stale `processing` items reset to `pending` at the start of `reels-sync process`. With `queue.fencing: true`, an expired lease is reclaimed by the next worker and a late write from the old worker is refused |
| Queue schema v2 migration (lease and retry columns) | Runs automatically on upgrade and is additive; the v1 file is first copied to `sources/.reels_queue.sqlite.bak-v1`. To roll back, stop all runs and restore that file |
| Artifact V3 rollback | Set `artifacts.write_version: 2` (the next write is V2 again) or copy `sources/reels/.versions/<shortcode>.v<n>.json` back |
| Knowledge Library out of date or lost (`sources/library.sqlite`) | `reels-sync library doctor --repair` re-imports artifacts that are missing or stale. If the file is lost, `reels-sync library import` restores sources, artifacts and evidence from `sources/reels/`, but not knowledge items or reviews, which are never written to artifact files; `reels-sync reprocess --all` extracts items again (a new LLM call per source) and earlier reviews are lost. Back the file up if you review items or run without a vault. Each migration first backs the file up to `sources/library.sqlite.bak-v<n>`, where `n` is the version it upgrades from |
| Downgrading to an earlier patch/minor release | Existing v1 artifacts and queue lines with additive keys remain readable via `extra="ignore"` |
