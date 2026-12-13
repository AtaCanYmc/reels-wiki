from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

from reels_wiki.core.config import Config
from reels_wiki.core.models import AtomicNoteSynthesis, RawReelArtifact
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.pipeline.extractor import save_artifact
from reels_wiki.pipeline.runner import process_queue, reprocess


def _sample_synthesis() -> AtomicNoteSynthesis:
    return AtomicNoteSynthesis(
        should_keep=True,
        target_folder="ideas",
        slug="lock-test-note",
        title="Lock Test Note",
        tags=["concurrency"],
        for_future_agent=["Vault lock prevents concurrent corruption."],
        core_insight="Serialize process and reprocess operations per vault.",
        actionable_next_step="Keep vault-level lock shared across interfaces.",
        related_wikilinks=[],
    )


def test_reprocess_blocked_while_process_queue_holds_lock(tmp_path: Path) -> None:
    (tmp_path / "ideas").mkdir()
    cfg = Config(vault_path=tmp_path, allowed_folders=["ideas"], default_folder="ideas")
    sc = "LOCKTEST001"
    url = f"https://www.instagram.com/reel/{sc}/"
    QueueManager(tmp_path).enqueue(url, source="cli")
    save_artifact(tmp_path, RawReelArtifact(shortcode=sc, url=url, caption="Caption text"))

    entered = threading.Event()
    release = threading.Event()

    def slow_synthesize(*_args, **_kwargs):
        entered.set()
        release.wait(timeout=5)
        return _sample_synthesis()

    with patch("reels_wiki.pipeline.runner.synthesize", side_effect=slow_synthesize):
        t = threading.Thread(target=process_queue, kwargs={"cfg": cfg, "limit": 1})
        t.start()
        assert entered.wait(timeout=3)

        rep = reprocess(cfg, shortcodes=[sc])
        assert "already running" in rep.get("error", "")
        assert rep["processed"] == 0

        release.set()
        t.join(timeout=5)

    # After lock is released, reprocess succeeds cleanly
    with patch("reels_wiki.pipeline.runner.synthesize", return_value=_sample_synthesis()):
        rep_ok = reprocess(cfg, shortcodes=[sc])
    assert rep_ok["processed"] == 1
    assert "error" not in rep_ok


def test_process_queue_blocked_while_reprocess_holds_lock(tmp_path: Path) -> None:
    (tmp_path / "ideas").mkdir()
    cfg = Config(vault_path=tmp_path, allowed_folders=["ideas"], default_folder="ideas")
    sc = "LOCKTEST002"
    url = f"https://www.instagram.com/reel/{sc}/"
    QueueManager(tmp_path).enqueue(url, source="cli")
    save_artifact(tmp_path, RawReelArtifact(shortcode=sc, url=url, caption="Caption text"))

    entered = threading.Event()
    release = threading.Event()

    def slow_synthesize(*_args, **_kwargs):
        entered.set()
        release.wait(timeout=5)
        return _sample_synthesis()

    with patch("reels_wiki.pipeline.runner.synthesize", side_effect=slow_synthesize):
        t = threading.Thread(target=reprocess, kwargs={"cfg": cfg, "shortcodes": [sc]})
        t.start()
        assert entered.wait(timeout=3)

        proc = process_queue(cfg, limit=1)
        assert "already running" in proc.get("error", "")
        assert proc["processed"] == 0

        release.set()
        t.join(timeout=5)
