"""Studio S2: processing runs and evidence tracing over the library (read-only, API v1, additive)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest

from reels_wiki.core.config import Config
from reels_wiki.core.knowledge import KnowledgeResult
from reels_wiki.core.models import RawReelArtifact
from reels_wiki.core.utils import lease_token_fingerprint
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.knowledge.extraction import build_evidence_window, finalize, validate_chunk
from reels_wiki.library import api
from reels_wiki.library.items import record_knowledge
from reels_wiki.library.store import LibraryStore

FIX = Path(__file__).parent / "fixtures" / "artifacts"
SC = "DAbCdEfGhIj"
SID = f"ig:{SC}"
TOKEN = "s2-tok-123456"
LEASE = "f" * 32


def _seed(root: Path) -> dict[str, str]:
    art = RawReelArtifact.model_validate_json((FIX / "v2_main.json").read_text(encoding="utf-8"))
    store = LibraryStore(root)
    imported = store.import_artifact(art, storage_path=f"sources/reels/{SC}.json", job_shortcode=SC, lease_token=LEASE)
    store.record_capture(SID, client="extension", captured_at="2026-12-01T10:00:00+00:00", raw_url=f"https://instagram.com/reel/{SC}/")
    window = build_evidence_window(art, 12000)
    result = KnowledgeResult(source_id=window.source_id)
    good = {"kind": "technique", "assertion": "instruction", "title": "TTL jitter", "statement": "Add jitter to TTLs.",
            "evidence_refs": ["E1"]}
    bad = {"kind": "fact", "assertion": "source_claim", "title": "No refs", "statement": "Something.", "evidence_refs": []}
    validate_chunk({"contract_version": 1, "keep": True, "items": [good, bad]}, window.chunks[0], window, result)
    summary = record_knowledge(store, finalize(result), job_shortcode=SC, lease_token=LEASE)
    return {"artifact_id": imported["artifact_id"], "knowledge_run": summary["run_id"], "item_id": result.items[0].item_id}


def test_list_runs_and_get_run(tmp_path: Path) -> None:
    seeded = _seed(tmp_path)
    store = LibraryStore(tmp_path)
    runs = api.list_runs(store, SID)
    assert runs is not None and runs["api_version"] == 1 and runs["count"] == 2
    by_kind = {r["kind"]: r for r in runs["runs"]}
    assert set(by_kind) == {"migrate", "synthesize"}  # a V2 artifact is imported under a "migrate" run
    extract, synth = by_kind["migrate"], by_kind["synthesize"]
    assert extract["artifact_count"] == 1 and extract["evidence_count"] == 4 and extract["item_count"] == 0
    assert synth["parent_run_id"] == extract["run_id"] and synth["item_count"] == 1 and synth["rejection_count"] == 1
    for r in runs["runs"]:
        assert "lease_token" not in r and r["lease_token_fp"] == lease_token_fingerprint(LEASE)
        assert isinstance(r["stages"], list) and "stages_json" not in r
    detail = api.get_run(store, seeded["knowledge_run"])
    assert detail is not None
    assert [i["item_id"] for i in detail["items"]] == [seeded["item_id"]]
    assert detail["rejections"][0]["reason"] == "no_evidence"
    parent = api.get_run(store, extract["run_id"])
    assert parent is not None and parent["artifacts"][0]["is_current"] is True and parent["child_run_ids"] == [seeded["knowledge_run"]]
    assert api.list_runs(store, "ig:missing") is None and api.get_run(store, "run_missing") is None
    assert api.list_runs(LibraryStore(tmp_path / "none"), SID) is None


def test_get_evidence_traces_to_source_capture_artifact_run_and_items(tmp_path: Path) -> None:
    seeded = _seed(tmp_path)
    store = LibraryStore(tmp_path)
    evidence = store.evidence_for(SID)
    assert {"frame_pts_ms", "producer", "model", "language", "confidence"} <= set(evidence[0])  # additive fields
    cited_ids = {c["evidence_id"] for c in api.get_item(store, seeded["item_id"])["item"]["citations"]}  # type: ignore[index]
    target = next(e for e in evidence if e["evidence_id"] in cited_ids)
    trace = api.get_evidence(store, target["evidence_id"])
    assert trace is not None
    assert trace["source"]["source_id"] == SID
    assert [c["client"] for c in trace["captures"]] == ["extension"]
    assert trace["artifacts"][0]["artifact_id"] == seeded["artifact_id"] and trace["artifacts"][0]["is_current"]
    assert trace["run"]["kind"] == "migrate" and "lease_token" not in trace["run"]
    assert [c["item_id"] for c in trace["cited_by"]] == [seeded["item_id"]]
    assert isinstance(trace["evidence"]["parent_ids"], list)
    assert api.get_evidence(store, "ev_missing") is None


@pytest.fixture()
def server(tmp_path: Path) -> Iterator[tuple[int, dict[str, str]]]:
    seeded = _seed(tmp_path)
    srv = make_http_server(Config(vault_path=tmp_path), port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv.server_address[1], seeded
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


def _get(port: int, path: str, token: str | None = TOKEN) -> tuple[int, str]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def test_http_routes(server: tuple[int, dict[str, str]]) -> None:
    port, seeded = server
    status, raw = _get(port, f"/v1/library/sources/{quote(SID, safe='')}/runs")
    assert status == 200 and json.loads(raw)["count"] == 2
    status, raw = _get(port, f"/v1/library/runs/{seeded['knowledge_run']}")
    assert status == 200 and json.loads(raw)["run"]["run_id"] == seeded["knowledge_run"]
    _, raw = _get(port, f"/v1/library/sources/{quote(SID, safe='')}")
    ev_id = json.loads(raw)["evidence"][0]["evidence_id"]
    status, raw = _get(port, f"/v1/library/evidence/{ev_id}")
    assert status == 200 and json.loads(raw)["evidence"]["evidence_id"] == ev_id
    sid = quote(SID, safe='')
    routes = (f"/v1/library/sources/{sid}/runs", f"/v1/library/runs/{seeded['knowledge_run']}", f"/v1/library/evidence/{ev_id}")
    for path in routes:
        assert LEASE not in _get(port, path)[1]
        assert _get(port, path, token=None)[0] == 401
    for path, kind in (("/v1/library/sources/ig%3Anope/runs", "source"), ("/v1/library/runs/run_nope", "run"),
                       ("/v1/library/evidence/ev_nope", "evidence")):
        status, raw = _get(port, path)
        assert status == 404 and json.loads(raw)["error"] == f"unknown {kind}"
