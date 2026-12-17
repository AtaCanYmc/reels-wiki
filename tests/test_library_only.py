"""Migration step 12: without a vault, processing writes only to the library (evidence-id contract)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from reels_wiki.core.config import Config, load_config
from reels_wiki.core.models import RawReelArtifact
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.library.items import items_for
from reels_wiki.library.store import LibraryStore
from reels_wiki.pipeline import synthesizer
from reels_wiki.pipeline.runner import process_queue, reprocess

FIX = Path(__file__).parent / "fixtures" / "artifacts"
SC = "DAbCdEfGhIj"
URL = f"https://www.instagram.com/reel/{SC}/"


def _art() -> RawReelArtifact:
    return RawReelArtifact.model_validate_json((FIX / "v2_main.json").read_text(encoding="utf-8"))


def _reply(keep: bool = True) -> str:
    items = [{"kind": "technique", "assertion": "instruction", "title": "TTL jitter", "statement": "Add jitter to TTLs.",
              "evidence_refs": ["E1"]}] if keep else []
    return json.dumps({"contract_version": 1, "keep": keep, "skip_reason": None if keep else "meme", "items": items})


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    for var in ("REELS_WIKI_VAULT", "REELS_WIKI_LIBRARY", "REELS_WIKI_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    lib = tmp_path / "lib"
    lib.mkdir()
    path = tmp_path / "config.yaml"
    path.write_text(f"library_path: {lib}\n", encoding="utf-8")
    c = load_config(path)
    assert not c.has_vault and not c.library.enabled
    return c.model_copy(update={"groq_api_key": "k"})


def test_process_without_a_vault_records_items_and_writes_no_notes(cfg: Config, monkeypatch) -> None:
    prompts: list[str] = []

    def fake(system: str, user: str, c: Config) -> str:
        prompts.append(system)
        return _reply()

    monkeypatch.setitem(synthesizer.PROVIDERS, "groq", fake)
    QueueManager(cfg.library_root).enqueue(URL, source="cli")
    with patch("reels_wiki.pipeline.runner.extract_reel", return_value=_art()):
        summary = process_queue(cfg)
    assert summary["processed"] == 1, summary
    [res] = summary["results"]
    assert res["note_path"] is None
    assert "Cite evidence ONLY by the aliases" in prompts[0]  # evidence-id contract, not the note prompt
    items = items_for(LibraryStore(cfg.library_root), f"ig:{SC}")
    assert [i["statement"] for i in items] == ["Add jitter to TTLs."]
    assert not list(cfg.library_root.rglob("*.md"))
    assert QueueManager(cfg.library_root).read_queue()[SC].status == "processed"

    # reprocess works offline from the stored artifact, still without a vault
    monkeypatch.setitem(synthesizer.PROVIDERS, "groq", lambda *a: _reply())
    again = reprocess(cfg, [SC])
    assert again["processed"] == 1 and again["results"][0]["note_path"] is None


def test_skip_without_a_vault(cfg: Config, monkeypatch) -> None:
    monkeypatch.setitem(synthesizer.PROVIDERS, "groq", lambda *a: _reply(keep=False))
    QueueManager(cfg.library_root).enqueue(URL, source="cli")
    with patch("reels_wiki.pipeline.runner.extract_reel", return_value=_art()):
        summary = process_queue(cfg)
    assert summary["skipped"] == 1 and summary["results"][0]["skip_reason"] == "meme"


def test_library_failure_fails_the_job_without_a_vault(cfg: Config, monkeypatch) -> None:
    monkeypatch.setitem(synthesizer.PROVIDERS, "groq", lambda *a: _reply())
    QueueManager(cfg.library_root).enqueue(URL, source="cli")
    with (
        patch("reels_wiki.pipeline.runner.extract_reel", return_value=_art()),
        patch("reels_wiki.pipeline.runner.commit_artifact", side_effect=sqlite3.OperationalError("disk I/O error")),
    ):
        summary = process_queue(cfg)
    assert summary["failed"] == 1 and "disk I/O error" in summary["results"][0]["error"]
    assert QueueManager(cfg.library_root).read_queue()[SC].status != "processed"
