from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CANONICAL_SITE = "https://atacanymc.github.io/reels-wiki/"
_SHA_PIN_RE = re.compile(r"uses:\s+[^@\s]+@[0-9a-f]{40}\b")


def test_all_github_actions_are_sha_pinned_and_have_permissions() -> None:
    workflows = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
    assert len(workflows) >= 5
    for wf in workflows:
        text = wf.read_text(encoding="utf-8")
        assert "permissions:" in text, f"{wf.name} is missing explicit permissions"
        for line_no, line in enumerate(text.splitlines(), start=1):
            if "uses:" in line and not line.strip().startswith("#"):
                if "uses: ./" in line:
                    continue  # local reusable workflow in this repository
                assert _SHA_PIN_RE.search(line), f"Unpinned action in {wf.name}:{line_no}: {line.strip()}"


def test_canonical_website_alignment() -> None:
    for rel in ("pyproject.toml", "README.md", "site/index.html", "site/sitemap.xml", "site/robots.txt"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert CANONICAL_SITE in text, f"Canonical site URL missing in {rel}"


def test_release_capability_manifest_and_release_please_paths() -> None:
    cap = (REPO_ROOT / "docs" / "release-capabilities.md").read_text(encoding="utf-8")
    assert "0.1.5" in cap
    for level in ("Implemented", "Tested", "Verified", "Released"):
        assert f"| {level} |" in cap, f"Status level {level} missing from release capability manifest"

    cfg = json.loads((REPO_ROOT / "release-please-config.json").read_text(encoding="utf-8"))
    for path, pkg in cfg["packages"].items():
        for ef in pkg.get("extra-files", []):
            assert (REPO_ROOT / path / ef["path"]).is_file(), f"Missing extra-file: {path}/{ef['path']}"
