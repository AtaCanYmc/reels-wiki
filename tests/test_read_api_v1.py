"""AR-7: versioned read API (v1) over the library; v0 routes are untouched."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import pytest

from reels_wiki.core.config import Config
from reels_wiki.core.knowledge import KnowledgeResult
from reels_wiki.core.models import RawReelArtifact
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.knowledge.extraction import build_evidence_window, finalize, validate_chunk
from reels_wiki.library import api
from reels_wiki.library.items import record_knowledge
from reels_wiki.library.store import LibraryStore

FIX = Path(__file__).parent / "fixtures" / "artifacts"
SC = "DAbCdEfGhIj"
SID = f"ig:{SC}"
TOKEN = "v1-tok"


def _seed(root: Path) -> str:
    art = RawReelArtifact.model_validate_json((FIX / "v2_main.json").read_text(encoding="utf-8"))
    store = LibraryStore(root)
    store.import_artifact(art, storage_path=f"sources/reels/{SC}.json")
    window = build_evidence_window(art, 12000)
    result = KnowledgeResult(source_id=window.source_id)
    item = {"kind": "technique", "assertion": "instruction", "title": "TTL jitter", "statement": "Add jitter to TTLs.",
            "evidence_refs": ["E1"]}
    validate_chunk({"contract_version": 1, "keep": True, "items": [item]}, window.chunks[0], window, result)
    record_knowledge(store, finalize(result))
    return result.items[0].item_id


def test_api_functions_are_versioned(tmp_path: Path) -> None:
    item_id = _seed(tmp_path)
    store = LibraryStore(tmp_path)
    listing = api.list_sources(store)
    assert listing["api_version"] == 1 and listing["total"] == 1 and listing["sources"][0]["item_count"] == 1
    source = api.get_source(store, SID)
    assert source is not None and len(source["evidence"]) == 4 and source["items"][0]["item_id"] == item_id
    item = api.get_item(store, item_id)
    assert item is not None and item["item"]["citations"][0]["excerpt"].startswith("Redis")
    assert api.get_source(store, "ig:missing") is None and api.get_item(store, "ki_missing") is None
    assert api.search_library(store, "jitter", limit=500)["count"] == 1  # limit is clamped, not rejected
    assert api.list_sources(LibraryStore(tmp_path / "empty"))["total"] == 0


@pytest.fixture
def server(tmp_path: Path):
    item_id = _seed(tmp_path)
    srv = make_http_server(Config(vault_path=tmp_path), port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", item_id
    finally:
        srv.shutdown()
        srv.server_close()


def _get(url: str, token: str | None = TOKEN) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_v1_routes(server) -> None:
    base, item_id = server
    assert _get(f"{base}/v1/library/search?q=jitter", token=None)[0] == 401
    code, found = _get(f"{base}/v1/library/search?q=jitter")
    assert code == 200 and found["api_version"] == 1 and found["hits"][0]["id"] == item_id
    assert _get(f"{base}/v1/library/search")[0] == 400
    code, listing = _get(f"{base}/v1/library/sources?limit=5&offset=0")
    assert code == 200 and listing["sources"][0]["source_id"] == SID
    assert _get(f"{base}/v1/library/sources?limit=x")[0] == 400
    code, source = _get(f"{base}/v1/library/sources/{quote(SID)}")
    assert code == 200 and source["source"]["platform"] == "instagram"
    code, item = _get(f"{base}/v1/library/items/{item_id}")
    assert code == 200 and item["item"]["statement"] == "Add jitter to TTLs."
    assert _get(f"{base}/v1/library/items/ki_nope")[0] == 404
    assert _get(f"{base}/v1/nothing")[0] == 404
    code, stats = _get(f"{base}/v1/stats")
    assert code == 200 and stats["api_version"] == 1


def test_v0_routes_are_unchanged(server) -> None:
    base, _ = server
    code, stats = _get(f"{base}/stats")
    assert code == 200 and "api_version" not in stats
    code, search = _get(f"{base}/search?q=jitter")
    assert code == 200 and "matches" in search
