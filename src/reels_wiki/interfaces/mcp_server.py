from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef,attr-defined]
    except ImportError:
        FastMCP = None  # type: ignore[assignment,misc]

try:
    from mcp.types import ToolAnnotations
except ImportError:  # older SDKs: tools are registered without annotations
    ToolAnnotations = None  # type: ignore[assignment,misc]

from ..core.config import Config, load_config
from ..ingestion.ig_export import import_ig_export as _import_ig_export
from ..ingestion.queue_manager import enqueue, queue_stats
from ..library import api as _api
from ..library.store import LibraryStore
from ..pipeline.runner import process_queue, reprocess
from ..vault.search import search_vault


def _annotations(read_only: bool, destructive: bool = False, idempotent: bool = False) -> Any:
    if ToolAnnotations is None:
        return None
    return ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive, idempotent_hint=idempotent,
                           open_world_hint=not read_only)


def _tool(mcp: Any, annotations: Any) -> Any:
    """``mcp.tool`` with annotations when the installed SDK supports them (mcp >= 1.6), plain otherwise."""
    if annotations is not None:
        try:
            return mcp.tool(annotations=annotations)
        except TypeError:
            pass
    return mcp.tool()


def create_mcp_server(default_cfg: Config | None = None) -> Any:
    """Build the MCP server for the configured library and vault (AR-7).

    Read-only tools are always exposed. Write tools (enqueue, import, process, reprocess) are registered only
    with ``mcp.write_tools: true``. No tool accepts a per-call ``vault_path``: tools act on the configuration
    the server started with, so a client cannot point the server at an arbitrary directory.
    """
    if FastMCP is None:
        raise RuntimeError("MCP support is not installed. Run: pip install 'reels-wiki[mcp]'")
    cfg = default_cfg or load_config()
    mcp = FastMCP("reels-wiki")
    read = _annotations(read_only=True, idempotent=True)

    @_tool(mcp, read)
    def get_queue_stats() -> dict[str, Any]:
        """Return queue counts, index status breakdown, and raw artifact counts for the configured library."""
        return queue_stats(vault=cfg.library_root)

    @_tool(mcp, read)
    def search_vault_notes(query: str, limit: int = 10, backend: str = "none") -> dict[str, Any]:
        """Search Markdown notes inside the configured Obsidian vault via hybrid keyword + local embedding index."""
        if not cfg.has_vault:
            return {"error": "search_vault_notes needs vault_path (only library_path is set); use search_library"}
        return search_vault(cfg.vault_path, query, limit=limit, backend=backend, ollama_url=cfg.synthesis.ollama_base_url)

    @_tool(mcp, read)
    def search_library(query: str, limit: int = 10) -> dict[str, Any]:
        """Full-text search of library knowledge items and evidence, with cited excerpts and times (API v1)."""
        return _api.search_library(LibraryStore(cfg.library_root), query, limit=limit)

    @_tool(mcp, read)
    def get_library_source(source_id: str) -> dict[str, Any]:
        """One library source (for example ig:<shortcode>) with its evidence and knowledge items (API v1)."""
        found = _api.get_source(LibraryStore(cfg.library_root), source_id)
        return found if found is not None else {"api_version": _api.API_VERSION, "error": f"unknown source {source_id}"}

    @_tool(mcp, read)
    def get_library_item(item_id: str) -> dict[str, Any]:
        """One knowledge item with its citations resolved from stored evidence (API v1)."""
        found = _api.get_item(LibraryStore(cfg.library_root), item_id)
        return found if found is not None else {"api_version": _api.API_VERSION, "error": f"unknown item {item_id}"}

    if not cfg.mcp.write_tools:
        return mcp

    write = _annotations(read_only=False)

    @_tool(mcp, _annotations(read_only=False, idempotent=True))
    def enqueue_reel(url: str, source: str = "mcp", force: bool = False) -> dict[str, Any]:
        """Enqueue an Instagram Reel/post, YouTube Short or TikTok URL into the queue with deduplication."""
        return enqueue(url=url, source=source, vault=cfg.library_root, force=force)

    @_tool(mcp, write)
    def import_ig_export(export_path: str, reels_only: bool = False, force: bool = False) -> dict[str, Any]:
        """Bulk-import saved Instagram URLs from saved_posts.json or an export directory."""
        return _import_ig_export(Path(export_path).expanduser(), vault=cfg.library_root, force=force, include_posts=not reels_only)

    @_tool(mcp, write)
    def process_reels_queue(limit: int | None = 10, dry_run: bool = False, retry_failed: bool = False,
                            force: bool = False) -> dict[str, Any]:
        """Process queued items through extraction, LLM synthesis and note writing."""
        return process_queue(cfg=cfg, limit=limit, dry_run=dry_run, retry_failed=retry_failed, re_extract=force)

    @_tool(mcp, write)
    def reprocess_reel(shortcode: str | None = None, all_items: bool = False) -> dict[str, Any]:
        """Re-synthesize notes from stored sources/reels/<shortcode>.json artifacts without downloading media."""
        if not shortcode and not all_items:
            return {"error": "Provide a shortcode or set all_items=True."}
        return reprocess(cfg=cfg, shortcodes=[shortcode] if shortcode else None, all_items=all_items)

    return mcp


def run_mcp_server(cfg: Config | None = None) -> None:
    server = create_mcp_server(default_cfg=cfg)
    server.run(transport="stdio")
