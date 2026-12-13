from __future__ import annotations

import json
import re
from pathlib import Path

import frontmatter
import pytest

from reels_wiki.interfaces.cli import main

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_no_legacy_reels_secretary_references() -> None:
    targets = [
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "README.md",
        REPO_ROOT / "site" / "index.html",
        *sorted((REPO_ROOT / "docs").glob("*.md")),
    ]
    offenders = [p.relative_to(REPO_ROOT).as_posix() for p in targets if "reels-secretary" in p.read_text(encoding="utf-8")]
    assert offenders == []


def test_optional_provider_and_feature_extras() -> None:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    deps_match = re.search(r"dependencies\s*=\s*\[(.*?)\]", text, re.S)
    assert deps_match is not None
    base_block = deps_match.group(1)
    for optional_pkg in ("groq", "google-genai", "mcp"):
        assert f'"{optional_pkg}' not in base_block

    extras_section = text.split("[project.optional-dependencies]", 1)[1].split("[project.urls]", 1)[0]
    for extra_name in ("groq", "gemini", "local", "semantic", "mcp", "all", "dev"):
        assert re.search(rf"^{extra_name}\s*=", extras_section, re.M), f"Missing extra: {extra_name}"


def test_cli_demo_offline_end_to_end_and_idempotent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    demo_vault = tmp_path / "starter-vault"
    code = main(["--json", "demo", "--vault", str(demo_vault)])
    assert code == 0

    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "processed"
    assert first["shortcode"] == "DEMO0000001"
    assert first["unchanged"] is False

    artifact_file = demo_vault / "sources" / "reels" / "DEMO0000001.json"
    assert artifact_file.is_file()

    note_file = demo_vault / first["note_path"]
    assert note_file.is_file()
    post = frontmatter.load(note_file)
    assert post.metadata["shortcode"] == "DEMO0000001"
    assert post.metadata["status"] == "inbox"
    assert (demo_vault / "_index.md").is_file()
    assert (demo_vault / "_log.md").is_file()

    # Second run must be idempotent
    code2 = main(["--json", "demo", "--vault", str(demo_vault)])
    assert code2 == 0
    second = json.loads(capsys.readouterr().out)
    assert second["status"] == "processed"
    assert second["unchanged"] is True
