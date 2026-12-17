"""Docs must not claim more than the code does (RW-105): no JSONL-primary queue, no Obsidian requirement,
no lease-based crash recovery before the runner actually uses leases."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DOCS = [REPO_ROOT / "README.md", REPO_ROOT / "site" / "index.html", REPO_ROOT / "site" / "index.js"] + sorted(
    (REPO_ROOT / "docs").glob("*.md")
)
RUNNER = REPO_ROOT / "src" / "reels_wiki" / "pipeline" / "runner.py"

FORBIDDEN = {
    "JSONL described as the primary queue": re.compile(
        r"(appends? (a `?pending`? snapshot )?to `?(<code>)?inbox/reels-queue\.jsonl"
        r"|Queue \(inbox/reels-queue\.jsonl\)"
        r"|rebuilds? automatically from `?inbox/reels-queue\.jsonl)",
        re.I,
    ),
    "Obsidian presented as required": re.compile(
        r"(built for Obsidian|inside (an existing |a )?3-layer Obsidian|Obsidian LLM Wiki root directory|requires? an Obsidian vault)",
        re.I,
    ),
}


@pytest.mark.parametrize("doc", PUBLIC_DOCS, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_public_docs_do_not_overclaim(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    for label, pattern in FORBIDDEN.items():
        match = pattern.search(text)
        assert match is None, f"{label} in {doc.relative_to(REPO_ROOT)}: {match.group(0)!r}"


def test_lease_recovery_is_only_claimed_once_the_runner_uses_leases() -> None:
    runner_uses_leases = "acquire_lease" in RUNNER.read_text(encoding="utf-8")
    claim = re.compile(r"recovered via lease expiration", re.I)
    for doc in PUBLIC_DOCS:
        if claim.search(doc.read_text(encoding="utf-8")):
            assert runner_uses_leases, f"{doc.relative_to(REPO_ROOT)} claims lease-based recovery, but the runner never claims a lease"
