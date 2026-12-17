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

from ..core.config import Config, load_config
from ..ingestion.ig_export import import_ig_export as _import_ig_export
from ..ingestion.queue_manager import enqueue, queue_stats
from ..pipeline.runner import process_queue, reprocess
from ..vault.search import search_vault


def create_mcp_server(default_cfg: Config | None = None) -> Any:
    if FastMCP is None:
        raise RuntimeError("MCP support is not installed. Run: pip install 'reels-wiki[mcp]'")
    base_cfg = default_cfg or load_config()
    mcp = FastMCP("reels-wiki")

    def _resolve_cfg(vault_path: str | None = None) -> Config:
        override = Path(vault_path).expanduser() if vault_path else None
        if override is None:
            return base_cfg
        return load_config(path=getattr(base_cfg, "config_path", None), vault_override=override)

    @mcp.tool()
    def enqueue_reel(
        url: str,
        source: str = "mcp",
        force: bool = False,
        vault_path: str | None = None,
    ) -> dict[str, Any]:
        """Enqueue an Instagram Reel/post URL into the Obsidian vault queue with shortcode deduplication."""
        cfg = _resolve_cfg(vault_path)
        return enqueue(url=url, source=source, vault=cfg.library_root, force=force)

    @mcp.tool()
    def import_ig_export(
        export_path: str,
        reels_only: bool = False,
        force: bool = False,
        vault_path: str | None = None,
    ) -> dict[str, Any]:
        """Bulk-import saved Instagram URLs from saved_posts.json or an export directory."""
        cfg = _resolve_cfg(vault_path)
        return _import_ig_export(
            Path(export_path).expanduser(),
            vault=cfg.library_root,
            force=force,
            include_posts=not reels_only,
        )

    @mcp.tool()
    def process_reels_queue(
        limit: int | None = 10,
        dry_run: bool = False,
        retry_failed: bool = False,
        force: bool = False,
        vault_path: str | None = None,
    ) -> dict[str, Any]:
        """Process queued Instagram Reels through waterfall extraction, LLM synthesis, and Obsidian note writing."""
        cfg = _resolve_cfg(vault_path)
        return process_queue(
            cfg=cfg,
            limit=limit,
            dry_run=dry_run,
            retry_failed=retry_failed,
            re_extract=force,
        )

    @mcp.tool()
    def get_queue_stats(vault_path: str | None = None) -> dict[str, Any]:
        """Return queue counts, index status breakdown, and raw artifact counts for the vault."""
        cfg = _resolve_cfg(vault_path)
        return queue_stats(vault=cfg.library_root)

    @mcp.tool()
    def reprocess_reel(
        shortcode: str | None = None,
        all_items: bool = False,
        vault_path: str | None = None,
    ) -> dict[str, Any]:
        """Re-synthesize notes from stored sources/reels/<shortcode>.json artifacts without downloading media."""
        cfg = _resolve_cfg(vault_path)
        if not shortcode and not all_items:
            return {"error": "Provide a shortcode or set all_items=True."}
        return reprocess(
            cfg=cfg,
            shortcodes=[shortcode] if shortcode else None,
            all_items=all_items,
        )

    @mcp.tool()
    def search_vault_notes(
        query: str,
        limit: int = 10,
        backend: str = "none",
        vault_path: str | None = None,
    ) -> dict[str, Any]:
        """Search Markdown notes inside the Obsidian vault via hybrid keyword + local embedding index."""
        cfg = _resolve_cfg(vault_path)
        return search_vault(
            cfg.vault_path,
            query,
            limit=limit,
            backend=backend,
            ollama_url=cfg.synthesis.ollama_base_url,
        )

    return mcp


def run_mcp_server(cfg: Config | None = None) -> None:
    server = create_mcp_server(default_cfg=cfg)
    server.run(transport="stdio")
