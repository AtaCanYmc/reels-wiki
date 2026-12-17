"""Studio S5: Knowledge Review routes over review_item(), with history and optimistic concurrency."""
from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from reels_wiki.core.config import Config
from reels_wiki.interfaces import sandbox
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.library import api
from reels_wiki.library.items import StaleItem, review_item
from reels_wiki.library.store import LibraryStore
from reels_wiki.pipeline.runner import process_queue, reprocess

TOKEN = "review-test-token-123"


def _call(port: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


@pytest.fixture()
def processed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    cfg = sandbox.sandbox_config(sandbox.prepare_sandbox(tmp_path / "sb"))
    sandbox.seed_sandbox(cfg)
    assert process_queue(cfg=cfg)["failed"] == 0
    return cfg


def _serve(cfg: Config) -> Iterator[int]:
    srv = make_http_server(cfg, port=0, token=TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def port(processed: Config) -> Iterator[int]:
    yield from _serve(processed)


def _first_item(port: int, **filters: str) -> dict[str, Any]:
    qs = "&".join(f"{k}={v}" for k, v in filters.items())
    status, data = _call(port, "GET", f"/v1/library/items?{qs}")
    assert status == 200 and data["items"], data
    status, data = _call(port, "GET", f"/v1/library/items/{data['items'][0]['item_id']}")
    assert status == 200
    return data["item"]


def test_list_items_filters_and_counts(port: int) -> None:
    status, data = _call(port, "GET", "/v1/library/items")
    assert status == 200 and data["api_version"] == 1 and data["total"] > 0
    assert data["by_review_status"]["unreviewed"] == data["total"]
    assert set(data["by_lifecycle"]) == {"active", "superseded", "needs_review"}
    row = data["items"][0]
    assert {"item_id", "title", "statement", "kind", "review_status", "lifecycle", "source_title", "citation_count", "edited"} <= set(row)
    assert _call(port, "GET", "/v1/library/items?review_status=accepted")[1]["total"] == 0
    assert _call(port, "GET", "/v1/library/items?review_status=bogus")[0] == 400
    assert _call(port, "GET", "/v1/library/items?lifecycle=bogus")[0] == 400
    assert _call(port, "GET", f"/v1/library/items?source_id={row['source_id']}")[1]["total"] >= 1


def test_accept_reject_edit_restore_with_history(port: int) -> None:
    item = _first_item(port)
    iid = item["item_id"]
    path = f"/v1/library/items/{iid}/review"
    assert item["revision"] and item["original"]["statement"] == item["statement"]

    status, data = _call(port, "POST", path, {"action": "accept", "expected_revision": item["revision"]})
    assert status == 200 and data["item"]["review_status"] == "accepted"
    accepted = data["item"]

    edits = {"statement": "Edited statement.", "tags": ["mine"], "kind": "fact"}
    status, data = _call(port, "POST", path, {"action": "edit", "edits": edits, "expected_revision": accepted["revision"]})
    assert status == 200
    edited = data["item"]
    assert edited["item_id"] == iid and edited["review_status"] == "edited"
    assert edited["statement"] == "Edited statement." and edited["original"]["statement"] == item["statement"]
    assert edited["edited_fields"] == ["kind", "statement", "tags"]
    assert edited["citations"] == item["citations"]  # an edit never touches provenance

    status, data = _call(port, "POST", path, {"action": "reject", "expected_updated_at": edited["updated_at"]})
    assert status == 200 and data["item"]["review_status"] == "rejected"
    status, data = _call(port, "POST", path, {"action": "restore", "expected_revision": data["item"]["revision"]})
    restored = data["item"]
    assert status == 200 and restored["review_status"] == "unreviewed" and restored["edited_fields"] == []
    assert restored["statement"] == item["statement"]

    status, hist = _call(port, "GET", f"/v1/library/items/{iid}/reviews")
    assert status == 200 and [r["action"] for r in hist["reviews"]] == ["restore", "reject", "edit", "accept"]
    edit = hist["reviews"][2]
    assert edit["before"]["overrides"] == {} and edit["after"]["overrides"]["statement"] == "Edited statement."
    assert edit["before"]["review_status"] == "accepted" and edit["after"]["review_status"] == "edited"
    assert _call(port, "GET", "/v1/library/items/ki_unknown/reviews")[0] == 404


def test_stale_review_is_refused(port: int) -> None:
    item = _first_item(port)
    path = f"/v1/library/items/{item['item_id']}/review"
    assert _call(port, "POST", path, {"action": "accept", "expected_revision": item["revision"]})[0] == 200
    # A second tab still holds the old revision.
    status, data = _call(port, "POST", path, {"action": "edit", "edits": {"title": "Tab two"}, "expected_revision": item["revision"]})
    assert status == 409 and data["reason"] == "stale" and data["revision"] != item["revision"]
    status, data = _call(port, "GET", f"/v1/library/items/{item['item_id']}")
    assert data["item"]["title"] == item["title"] and data["item"]["review_status"] == "accepted"


def test_review_input_is_validated(port: int) -> None:
    item = _first_item(port)
    path = f"/v1/library/items/{item['item_id']}/review"
    rev = item["revision"]
    assert _call(port, "POST", path, {"action": "accept"})[0] == 400  # no revision
    assert _call(port, "POST", path, {"action": "approve", "expected_revision": rev})[0] == 400
    assert _call(port, "POST", path, {"action": "edit", "edits": {}, "expected_revision": rev})[0] == 400
    assert _call(port, "POST", path, {"action": "edit", "edits": {"evidence_ids": ["x"]}, "expected_revision": rev})[0] == 400
    assert _call(port, "POST", path, {"action": "edit", "edits": {"kind": "rumour"}, "expected_revision": rev})[0] == 400
    assert _call(port, "POST", path, {"action": "edit", "edits": {"title": "  "}, "expected_revision": rev})[0] == 400
    assert _call(port, "POST", path, {"action": "edit", "edits": {"tags": "x"}, "expected_revision": rev})[0] == 400
    assert _call(port, "POST", path, {"action": "accept", "edits": {"title": "x"}, "expected_revision": rev})[0] == 400
    assert _call(port, "POST", "/v1/library/items/ki_unknown/review", {"action": "accept", "expected_revision": rev})[0] == 404
    status, data = _call(port, "GET", f"/v1/library/items/{item['item_id']}/reviews")
    assert data["reviews"] == []  # nothing above wrote a review


def test_review_needs_write_api(processed: Config) -> None:
    cfg = processed.model_copy(update={"http": processed.http.model_copy(update={"write_api": False})})
    for p in _serve(cfg):
        item = _first_item(p)
        status, data = _call(p, "POST", f"/v1/library/items/{item['item_id']}/review",
                             {"action": "accept", "expected_revision": item["revision"]})
        assert status == 403 and data["error"] == "write API disabled"


def test_edited_item_keeps_id_and_override_after_reprocess(processed: Config) -> None:
    store = LibraryStore(processed.library_root)
    item = api.list_items(store, review_status="unreviewed")["items"][0]
    review_item(store, item["item_id"], "edit", {"title": "Pinned by me"})
    summary = reprocess(processed, all_items=True)
    assert summary["failed"] == 0, summary
    after = api.get_item(store, item["item_id"])
    assert after is not None
    assert after["item"]["item_id"] == item["item_id"] and after["item"]["title"] == "Pinned by me"
    assert after["item"]["review_status"] == "edited" and after["item"]["lifecycle"] != "superseded"
    with pytest.raises(StaleItem):
        review_item(store, item["item_id"], "accept", expected_revision="0" * 16)
