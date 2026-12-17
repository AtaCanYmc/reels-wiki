from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from reels_wiki.core.config import Config, McpConfig
from reels_wiki.interfaces.mcp_server import create_mcp_server


def _call_tool_json(server, name: str, args: dict) -> dict:
    res = asyncio.run(server.call_tool(name, args))
    contents = res.content if hasattr(res, "content") else (res[0] if isinstance(res, tuple) else res)
    return json.loads(contents[0].text)


READ_TOOLS = {"get_queue_stats", "search_vault_notes", "search_library", "get_library_source", "get_library_item"}
WRITE_TOOLS = {"enqueue_reel", "import_ig_export", "process_reels_queue", "reprocess_reel"}


def _writable(tmp_path: Path) -> Config:
    return Config(vault_path=tmp_path, mcp=McpConfig(write_tools=True))


def test_mcp_server_is_read_only_by_default(tmp_path: Path) -> None:
    tools = asyncio.run(create_mcp_server(Config(vault_path=tmp_path)).list_tools())
    assert {t.name for t in tools} == READ_TOOLS
    for tool in tools:
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
        assert schema["type"] == "object"
        assert "vault_path" not in schema.get("properties", {})  # no per-call path (RW-208)
        ann = tool.annotations
        assert ann is not None and ann.read_only_hint is True and ann.destructive_hint is False


def test_mcp_write_tools_are_opt_in(tmp_path: Path) -> None:
    tools = asyncio.run(create_mcp_server(_writable(tmp_path)).list_tools())
    assert {t.name for t in tools} == READ_TOOLS | WRITE_TOOLS
    for tool in tools:
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
        assert "vault_path" not in schema.get("properties", {})
        assert tool.annotations.read_only_hint is (tool.name in READ_TOOLS)


def test_library_read_tools_return_api_v1(tmp_path: Path) -> None:
    server = create_mcp_server(Config(vault_path=tmp_path))
    found = _call_tool_json(server, "search_library", {"query": "anything"})
    assert found["api_version"] == 1 and found["hits"] == []
    missing = _call_tool_json(server, "get_library_source", {"source_id": "ig:nope"})
    assert missing["api_version"] == 1 and "unknown source" in missing["error"]


def test_mcp_tools_delegate_and_return_json(tmp_path: Path) -> None:
    server = create_mcp_server(_writable(tmp_path))

    with patch("reels_wiki.interfaces.mcp_server.enqueue", return_value={"enqueued": True, "shortcode": "ABC12345678"}):
        enq = _call_tool_json(server, "enqueue_reel", {"url": "https://www.instagram.com/reel/ABC12345678/"})
    assert enq["enqueued"] is True

    with patch(
        "reels_wiki.interfaces.mcp_server._import_ig_export",
        return_value={"found": 2, "enqueued": 2, "duplicates": 0, "ignored": 0},
    ) as mock_imp:
        imp = _call_tool_json(server, "import_ig_export", {"export_path": str(tmp_path / "saved_posts.json")})
    mock_imp.assert_called_once()
    assert imp["enqueued"] == 2

    with patch(
        "reels_wiki.interfaces.mcp_server.process_queue",
        return_value={"selected": 1, "processed": 1, "skipped": 0, "failed": 0},
    ) as mock_proc:
        proc = _call_tool_json(server, "process_reels_queue", {"limit": 1, "force": True})
    mock_proc.assert_called_once()
    assert mock_proc.call_args.kwargs["re_extract"] is True
    assert proc["processed"] == 1

    with patch("reels_wiki.interfaces.mcp_server.queue_stats", return_value={"total_indexed": 5}):
        stats = _call_tool_json(server, "get_queue_stats", {})
    assert stats["total_indexed"] == 5

    with patch(
        "reels_wiki.interfaces.mcp_server.reprocess",
        return_value={"selected": 1, "processed": 1, "skipped": 0, "failed": 0},
    ) as mock_rep:
        rep = _call_tool_json(server, "reprocess_reel", {"shortcode": "ABC12345678"})
    mock_rep.assert_called_once()
    assert rep["processed"] == 1

    (tmp_path / "ideas").mkdir()
    (tmp_path / "sources").mkdir()
    (tmp_path / "ideas" / "cache-tip.md").write_text("# Cache Tip\nUse content hash.", encoding="utf-8")
    (tmp_path / "sources" / "ignored.md").write_text("Use content hash.", encoding="utf-8")
    search = _call_tool_json(server, "search_vault_notes", {"query": "content hash"})
    assert search["count"] == 1
    assert search["matches"][0]["path"] == "ideas/cache-tip.md"
