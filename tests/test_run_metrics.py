"""Studio S8: per-stage wall time, duration and cost on library runs, and the mock vs real summary."""
from __future__ import annotations

import http.client
import json
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from reels_wiki.core.config import Config, ModelPrice, run_cost_micros
from reels_wiki.extractors import fixture
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.interfaces import sandbox
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.library import api as library_api
from reels_wiki.library.store import LibraryStore, _timed_stages
from reels_wiki.pipeline.extractor import artifact_path
from reels_wiki.pipeline.runner import process_queue

TOKEN = "metrics-test-token-123"
SC = "MOCKtrRedis"
URL = f"https://www.instagram.com/reel/{SC}/"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    fixture.clear_faults()
    yield
    fixture.clear_faults()


def _sandbox(tmp_path: Path, pricing: dict[str, ModelPrice] | None = None) -> Config:
    cfg = sandbox.sandbox_config(sandbox.prepare_sandbox(tmp_path / "sb"))
    if pricing is not None:
        cfg = cfg.model_copy(update={"pricing": pricing})
    QueueManager(cfg.library_root).enqueue(URL)
    return cfg


def _runs(cfg: Config) -> dict[str, dict[str, Any]]:
    store = LibraryStore(cfg.library_root)
    with sqlite3.connect(store.db_path) as conn:
        rows = conn.execute(
            "SELECT kind, stages_json, tokens_in, tokens_out, cost_micros, duration_ms FROM processing_runs"
        ).fetchall()
    return {
        r[0]: {"stages": json.loads(r[1]), "tokens_in": r[2], "tokens_out": r[3], "cost_micros": r[4], "duration_ms": r[5]}
        for r in rows
    }


def test_cost_is_zero_without_a_matching_price() -> None:
    assert run_cost_micros({}, "groq", "llama", 1000, 1000) == 0
    assert run_cost_micros({"gemini": ModelPrice(input_usd_per_mtok=1)}, "groq", "llama", 1000, 1000) == 0


def test_cost_lookup_prefers_provider_model_then_model_then_provider() -> None:
    pricing = {
        "groq:llama": ModelPrice(input_usd_per_mtok=1, output_usd_per_mtok=2),
        "llama": ModelPrice(input_usd_per_mtok=10, output_usd_per_mtok=20),
        "groq": ModelPrice(input_usd_per_mtok=100, output_usd_per_mtok=200),
    }
    assert run_cost_micros(pricing, "groq", "llama", 1000, 500) == 1000 * 1 + 500 * 2
    assert run_cost_micros(pricing, "other", "llama", 1000, 500) == 1000 * 10 + 500 * 20
    assert run_cost_micros(pricing, "groq", "mixtral", 1000, 500) == 1000 * 100 + 500 * 200
    # 1M input tokens at $0.59 per Mtok is $0.59, i.e. 590000 micro-dollars.
    assert run_cost_micros({"m": ModelPrice(input_usd_per_mtok=0.59)}, None, "m", 1_000_000, 0) == 590_000


def test_pricing_loads_from_config_and_rejects_negative_prices(tmp_path: Path) -> None:
    cfg = Config.model_validate({"vault_path": str(tmp_path), "pricing": {"groq:llama-3.3-70b-versatile": {
        "input_usd_per_mtok": 0.59, "output_usd_per_mtok": 0.79}}})
    assert cfg.pricing["groq:llama-3.3-70b-versatile"].output_usd_per_mtok == 0.79
    with pytest.raises(ValueError):
        Config.model_validate({"vault_path": str(tmp_path), "pricing": {"x": {"input_usd_per_mtok": -1}}})


def test_mock_run_records_durations_stages_and_tokens_with_zero_cost(tmp_path: Path) -> None:
    cfg = _sandbox(tmp_path)
    assert process_queue(cfg)["processed"] == 1
    runs = _runs(cfg)
    extract, synth = runs["extract"], runs["synthesize"]
    assert extract["duration_ms"] is not None and extract["duration_ms"] >= 0
    assert extract["stages"] == [{"stage": "fixture", "ms": extract["duration_ms"]}]
    assert synth["duration_ms"] is not None and synth["stages"][0]["ms"] == synth["duration_ms"]
    assert synth["stages"][0]["provider"] == "mock"
    assert synth["tokens_in"] > 0 and synth["tokens_out"] > 0
    assert synth["cost_micros"] == 0
    # Timings are library data: the artifact file on disk does not carry them.
    assert "stage_ms" not in artifact_path(cfg.library_root, SC).read_text(encoding="utf-8")


def test_cost_is_exact_with_a_price_table(tmp_path: Path) -> None:
    cfg = _sandbox(tmp_path, {"mock": ModelPrice(input_usd_per_mtok=3, output_usd_per_mtok=15)})
    process_queue(cfg)
    synth = _runs(cfg)["synthesize"]
    assert synth["cost_micros"] == synth["tokens_in"] * 3 + synth["tokens_out"] * 15
    assert _runs(cfg)["extract"]["cost_micros"] == 0


def test_slow_fault_shows_in_the_fixture_stage_time(tmp_path: Path) -> None:
    cfg = _sandbox(tmp_path)
    fixture.script_fault(SC, "slow", times=1, delay_ms=150)
    process_queue(cfg)
    extract = _runs(cfg)["extract"]
    assert extract["stages"][0]["ms"] >= 150 and extract["duration_ms"] >= 150


def test_timed_stages_lists_stages_without_output_and_sums_extraction_only() -> None:
    stages, total = _timed_stages(
        ["metadata", "whisper:groq"], {"metadata": 5, "subtitles": 2, "whisper": 10, "synthesize": 99}
    )
    assert stages == [
        {"stage": "metadata", "ms": 5}, {"stage": "whisper:groq", "ms": 10}, {"stage": "subtitles", "ms": 2, "used": False},
    ]
    assert total == 17
    assert _timed_stages(["metadata"], {}) == ([{"stage": "metadata"}], None)


def test_run_engine_separates_mock_from_real() -> None:
    assert library_api._run_engine("extract", "balanced", ["metadata"]) == ("balanced", False)
    assert library_api._run_engine("extract", "balanced", [{"stage": "fixture", "ms": 1}]) == ("mock fixture", True)
    assert library_api._run_engine("synthesize", None, [{"stage": "synthesize", "provider": "groq", "model": "m"}]) == ("groq:m", False)
    assert library_api._run_engine("synthesize", None, [{"stage": "synthesize", "keep": True}]) == ("unknown", False)


def test_run_metrics_route_groups_mock_runs(tmp_path: Path) -> None:
    cfg = _sandbox(tmp_path, {"mock": ModelPrice(input_usd_per_mtok=1, output_usd_per_mtok=1)})
    process_queue(cfg)
    srv = make_http_server(cfg, port=0, token=TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=30)
        conn.request("GET", "/v1/library/run-metrics", headers={"Authorization": f"Bearer {TOKEN}"})
        resp = conn.getresponse()
        body = json.loads(resp.read())
        assert resp.status == 200 and body["runs_scanned"] == 2
        groups = {(g["kind"], g["engine"]): g for g in body["groups"]}
        ext, syn = groups[("extract", "mock fixture")], groups[("synthesize", "mock")]
        assert ext["mock"] and syn["mock"] and ext["timed_runs"] == 1 and "fixture" in ext["avg_stage_ms"]
        assert syn["cost_micros"] == syn["tokens_in"] + syn["tokens_out"] > 0
        conn.request("GET", "/v1/library/run-metrics?limit=x", headers={"Authorization": f"Bearer {TOKEN}"})
        bad = conn.getresponse()
        bad.read()
        assert bad.status == 400
        conn.request("GET", "/v1/library/run-metrics")
        unauth = conn.getresponse()
        unauth.read()
        assert unauth.status == 401
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
