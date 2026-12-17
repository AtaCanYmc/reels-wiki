[Back to Documentation](README.md)

# Component Versions and Compatibility

reels-wiki ships three independently versioned components from this repository. Each follows SemVer on its own and is released by its own release-please pull request.

| Component | Path | Version source | Tag format | Published to |
| :--- | :--- | :--- | :--- | :--- |
| Python package (`reels-wiki`) | `.` | `pyproject.toml`, `src/reels_wiki/__init__.py` | `vX.Y.Z` | PyPI, GitHub release, Homebrew tap |
| Browser extension | `extension/` | `extension/manifest.json`, `extension/version.txt` | `extension-vX.Y.Z` | GitHub release asset, Chrome Web Store (manual upload) |
| Obsidian plugin | `obsidian-plugin/` | `obsidian-plugin/manifest.json`, `obsidian-plugin/version.txt` | `obsidian-plugin-vX.Y.Z` | GitHub release assets (`manifest.json`, `main.js`, `styles.css`) |

Python releases ignore commits that only touch `extension/` or `obsidian-plugin/`, and the reverse. A change to one client does not force a release of the others.

## Shared contracts

The clients never import Python code. They depend only on the local HTTP API served by `reels-sync serve` (default `http://127.0.0.1:8765`).

| Contract | Current version | Used by |
| :--- | :--- | :--- |
| Local HTTP API v0 | Unversioned | Extension: `GET /health`, `GET /stats`, `GET /search`, `POST /ingest`, `POST /process`. Obsidian plugin: `GET /health`, `GET /stats`, `POST /ingest`, `POST /reprocess`, `POST /digest` |
| Authentication | `Authorization: Bearer <token>` on every endpoint except `/health` | Extension, Obsidian plugin |
| Local HTTP API v1 (`/v1/...`) | `api_version: 1`; version 1 only gains fields. Write routes off unless `http.write_api: true` and refuse extension and Obsidian origins | Developer Studio, Bruno collection, scripts. Not used by the clients yet |
| MCP tools | Read-only by default; write tools behind `mcp.write_tools`; no per-call `vault_path` | MCP clients (not versioned with the clients in this repo) |
| Artifact schema | v1 stable; v2 experimental; v3 opt-in (`artifacts.write_version: 3`) | Python package only; not exposed to clients |

## Compatibility rules

1. A change that removes or renames an HTTP endpoint, a request field, or a response field is breaking for the API and needs a coordinated release: bump the Python package, then release each affected client, and record the minimum versions in the table below.
2. Additive API changes (new endpoints, new optional fields) need no client release.
3. Artifact schema changes stay inside the Python package; clients must not read artifact files directly.
4. Raising the Obsidian `minAppVersion` requires a new entry in `obsidian-plugin/versions.json`.

## Minimum versions

| Client version | Requires Python package |
| :--- | :--- |
| extension 0.1.5 | reels-wiki 0.1.5 or later |
| obsidian-plugin 0.1.5 | reels-wiki 0.1.5 or later |

The `/v1` routes report `api_version`, but the clients still call the v0 routes and do not check versions. Moving the Obsidian plugin to `/v1` is open (AR-7); until then, this table is the source of truth.
