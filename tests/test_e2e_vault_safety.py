from __future__ import annotations

from pathlib import Path

import frontmatter

from reels_wiki.core.models import AtomicNoteSynthesis, RawReelArtifact
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.vault.context import VaultContext
from reels_wiki.vault.writer import GENERATED_END, GENERATED_START, write_synthesis


def _make_syn(insight: str) -> AtomicNoteSynthesis:
    return AtomicNoteSynthesis(
        should_keep=True,
        target_folder="ideas",
        slug="redis-caching",
        title="Redis Caching",
        tags=["redis"],
        for_future_agent=["Use TTL jitter."],
        core_insight=insight,
        actionable_next_step="Test with load generator.",
        related_wikilinks=[],
    )


def test_reprocess_preserves_user_sections_outside_managed_markers(tmp_path: Path) -> None:
    (tmp_path / "ideas").mkdir()
    qm = QueueManager(tmp_path)
    sc = "SAFE0000001"
    url = f"https://www.instagram.com/reel/{sc}/"
    qm.enqueue(url, source="cli")
    artifact = RawReelArtifact(shortcode=sc, url=url, caption="Redis tips")
    ctx = VaultContext.load(tmp_path, allowed_override=["ideas"], default_folder="ideas")

    res1 = write_synthesis(qm, ctx, artifact, _make_syn("Initial AI insight."))
    note_path = tmp_path / res1["note_path"]
    raw = note_path.read_text(encoding="utf-8")
    assert GENERATED_START in raw
    assert GENERATED_END in raw

    # Human adds personal callout above and personal notes below managed markers
    post = frontmatter.load(note_path)
    post.metadata["status"] = "evergreen"
    post.content = (
        "> [!note] Personal header\n\n"
        + post.content.rstrip("\n")
        + "\n\n## My Notes\n\nNever overwrite this human insight.\n"
    )
    note_path.write_text(frontmatter.dumps(post, sort_keys=False) + "\n", encoding="utf-8")

    # Reprocess with updated AI insight
    res2 = write_synthesis(qm, ctx, artifact, _make_syn("Updated AI insight v2."), overwrite_path=res1["note_path"])
    assert res2["unchanged"] is False

    updated = frontmatter.load(note_path)
    assert updated.metadata["status"] == "evergreen"
    assert "Updated AI insight v2." in updated.content
    assert "Initial AI insight." not in updated.content
    assert "> [!note] Personal header" in updated.content
    assert "## My Notes\n\nNever overwrite this human insight." in updated.content

    # Re-running with identical synthesis must be idempotent
    res3 = write_synthesis(qm, ctx, artifact, _make_syn("Updated AI insight v2."), overwrite_path=res1["note_path"])
    assert res3["unchanged"] is True


def test_legacy_note_without_markers_preserves_trailing_user_notes(tmp_path: Path) -> None:
    (tmp_path / "ideas").mkdir()
    qm = QueueManager(tmp_path)
    sc = "LEGACY00001"
    url = f"https://www.instagram.com/reel/{sc}/"
    qm.enqueue(url, source="cli")
    artifact = RawReelArtifact(shortcode=sc, url=url, caption="Legacy reel")
    ctx = VaultContext.load(tmp_path, allowed_override=["ideas"], default_folder="ideas")

    legacy_path = tmp_path / "ideas" / "redis-caching.md"
    legacy_path.write_text(
        f"---\ntitle: Redis Caching\nshortcode: {sc}\ncreated: '2025-01-01'\nstatus: evergreen\n---\n"
        "## Core Insight\nOld body.\n\n<details>\n<summary>Raw</summary>\n\n> raw\n\n</details>\n\n"
        "## Personal Follow-up\nKeep this legacy section!\n",
        encoding="utf-8",
    )

    write_synthesis(qm, ctx, artifact, _make_syn("Refreshed insight."), overwrite_path="ideas/redis-caching.md")
    text = legacy_path.read_text(encoding="utf-8")
    assert GENERATED_START in text and GENERATED_END in text
    assert "Refreshed insight." in text
    assert "## Personal Follow-up\nKeep this legacy section!" in text
