"""Studio S6: search explain route, the in-package retrieval gate and the eval route."""
from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from reels_wiki.core.config import Config
from reels_wiki.interfaces import sandbox, studio_api
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.library import evaluation
from reels_wiki.library.items import review_item
from reels_wiki.library.search import explain
from reels_wiki.library.store import LibraryStore
from reels_wiki.pipeline.runner import process_queue

TOKEN = "search-test-token-123"
ROOT = Path(__file__).resolve().parent.parent


def _get(port: int, path: str) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {TOKEN}"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


@pytest.fixture()
def mock_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    cfg = sandbox.sandbox_config(sandbox.prepare_sandbox(tmp_path / "sb"))
    sandbox.seed_sandbox(cfg)
    assert process_queue(cfg=cfg)["failed"] == 0
    return cfg


@pytest.fixture()
def port(mock_cfg: Config) -> Iterator[int]:
    srv = make_http_server(mock_cfg, port=0, token=TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_explain_shows_folding_tokens_and_counts(mock_cfg: Config) -> None:
    store = LibraryStore(mock_cfg.library_root)
    ex = explain(store, "Redis TTL redis")
    assert ex["tokens"] == ["redis", "ttl"] and ex["match_and"] == '"redis" AND "ttl"' and ex["match_or"] == '"redis" OR "ttl"'
    assert ex["item_weights"] == {"title": 4.0, "statement": 5.0, "entities": 2.0, "tags": 2.0, "details": 1.0}
    assert ex["fts_policy_version"] == "1" and ex["vector"]["available"] is False
    assert ex["per_token"][0]["token"] == "redis" and ex["per_token"][0]["evidence"] > 0
    assert explain(store, "KIRMIZI")["tokens"] == explain(store, "kırmızı")["tokens"] == ["kirmizi"]  # D7
    empty = explain(store, "!!!")
    assert empty["tokens"] == [] and empty["per_token"] == []
    assert explain(LibraryStore(mock_cfg.library_root / "nowhere"), "redis")["per_token"] == []


def test_explain_and_search_routes(port: int, mock_cfg: Config) -> None:
    status, data = _get(port, "/v1/library/search/explain?q=Redis%20TTL")
    assert status == 200 and data["api_version"] == 1 and data["tokens"] == ["redis", "ttl"]
    assert _get(port, "/v1/library/search/explain?q=")[0] == 400
    status, hits = _get(port, "/v1/library/search?q=redis&limit=20")
    assert status == 200 and hits["count"] > 0
    store = LibraryStore(mock_cfg.library_root)
    item_hit = next(h for h in hits["hits"] if h["kind"] == "item")
    review_item(store, item_hit["id"], "reject")
    ids = {h["id"] for h in _get(port, "/v1/library/search?q=redis&limit=20")[1]["hits"]}
    assert item_hit["id"] not in ids
    ids = {h["id"] for h in _get(port, "/v1/library/search?q=redis&limit=20&include_rejected=1")[1]["hits"]}
    assert item_hit["id"] in ids


def test_eval_route_runs_the_gate_without_touching_the_library(port: int, mock_cfg: Config) -> None:
    db = mock_cfg.library_root / "sources" / "library.sqlite"
    before = db.stat().st_mtime_ns if db.exists() else None
    status, data = _get(port, "/v1/library/eval")
    assert status == 200 and data["passed"] is True and data["regressions"] == []
    assert set(data["report"]["methods"]) == {"lexical"}
    assert data["report"]["corpus_fingerprint"] == data["baseline"]["corpus_fingerprint"]
    assert data["vector"]["available"] is False
    assert (db.stat().st_mtime_ns if db.exists() else None) == before


def test_eval_is_one_at_a_time() -> None:
    assert studio_api._EVAL_LOCK.acquire(blocking=False)
    try:
        with pytest.raises(studio_api.EvalBusy):
            studio_api.run_retrieval_eval()
    finally:
        studio_api._EVAL_LOCK.release()


def test_package_evaluation_matches_the_benchmark_script() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("eval_retrieval_s6", ROOT / "benchmarks" / "eval_retrieval.py")
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    pkg = evaluation.strip_volatile(evaluation.evaluate(methods=("lexical",)))
    cli = evaluation.strip_volatile(script.evaluate(methods=("lexical",)))
    assert pkg == cli
    assert evaluation.DEFAULT_CORPUS.is_file() and evaluation.DEFAULT_BASELINE.is_file()
    with pytest.raises(ValueError):
        evaluation.evaluate(methods=("vector",))
