"""Release configuration invariants: independent SemVer per package and a release-please token that triggers CI."""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CLIENT_PACKAGES = ("extension", "obsidian-plugin")


def _json(rel: str) -> dict:
    return json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def test_every_release_package_has_manifest_entry_and_existing_paths() -> None:
    cfg = _json("release-please-config.json")
    manifest = _json(".release-please-manifest.json")
    assert set(cfg["packages"]) == {".", *CLIENT_PACKAGES}
    assert set(manifest) == set(cfg["packages"])
    assert cfg.get("separate-pull-requests") is True
    for path, pkg in cfg["packages"].items():
        base = REPO_ROOT / path
        assert base.is_dir(), f"Package path missing: {path}"
        for extra in pkg.get("extra-files", []):
            assert (base / extra["path"]).is_file(), f"Missing extra-file {extra['path']} in package {path}"


def test_python_package_versions_agree() -> None:
    version = _json(".release-please-manifest.json")["."]
    pyproject = re.search(r'^version\s*=\s*"([^"]+)"', (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    init = re.search(r'__version__\s*=\s*"([^"]+)"', (REPO_ROOT / "src/reels_wiki/__init__.py").read_text(encoding="utf-8"))
    assert pyproject and init
    assert version == pyproject.group(1) == init.group(1)


def test_python_releases_ignore_client_packages_and_keep_v_tags() -> None:
    root = _json("release-please-config.json")["packages"]["."]
    assert root.get("include-component-in-tag") is False, "Python tags must stay vX.Y.Z for PyPI and Homebrew"
    assert set(root.get("exclude-paths", [])) == set(CLIENT_PACKAGES)
    assert not any(e["path"].startswith(CLIENT_PACKAGES) for e in root.get("extra-files", []))


def test_client_packages_version_independently() -> None:
    cfg = _json("release-please-config.json")
    manifest = _json(".release-please-manifest.json")
    for name in CLIENT_PACKAGES:
        pkg = cfg["packages"][name]
        assert pkg.get("include-component-in-tag") is True
        assert {"type": "json", "path": "manifest.json", "jsonpath": "$.version"} in pkg["extra-files"]
        app_manifest = _json(f"{name}/manifest.json")
        version_txt = (REPO_ROOT / name / "version.txt").read_text(encoding="utf-8").strip()
        assert manifest[name] == app_manifest["version"] == version_txt, f"{name} version files disagree"


def test_obsidian_versions_json_covers_min_app_version() -> None:
    plugin = _json("obsidian-plugin/manifest.json")
    versions = _json("obsidian-plugin/versions.json")
    assert plugin["minAppVersion"] in versions.values()


def test_release_please_uses_app_or_pat_credentials_and_fails_without_them() -> None:
    steps = _workflow("release-please.yml")["jobs"]["release-please"]["steps"]
    names = [s.get("name") for s in steps]
    creds = steps[names.index("Select release-please credentials")]
    mint = steps[names.index("Mint GitHub App installation token")]
    action = next(s for s in steps if "release-please-action" in s.get("uses", ""))
    assert names.index("Select release-please credentials") < names.index("Mint GitHub App installation token") < steps.index(action)
    assert "exit 1" in creds["run"]
    assert "create-github-app-token" in mint["uses"]
    assert mint["if"] == "${{ steps.creds.outputs.mode == 'app' }}"
    assert action["with"]["token"] == "${{ steps.app-token.outputs.token || secrets.RELEASE_PLEASE_TOKEN }}"
    assert "GITHUB_TOKEN" not in action["with"]["token"]


def test_release_prs_are_never_auto_merged() -> None:
    job = _workflow("owner-auto-merge.yml")["jobs"]["auto-merge"]
    assert "!startsWith(github.event.pull_request.head.ref, 'release-please--')" in job["if"]


def test_client_release_jobs_only_run_for_their_component() -> None:
    jobs = _workflow("release-please.yml")["jobs"]
    assert "extension_release_created" in jobs["build-extension-release"]["if"]
    assert "obsidian_release_created" in jobs["build-obsidian-release"]["if"]
    assert jobs["publish-pypi"]["if"] == "${{ needs.release-please.outputs.release_created == 'true' }}"
    assert jobs["verify-pypi-release"]["uses"] == "./.github/workflows/post-release-verify.yml"


def test_release_gate_requires_every_ci_job() -> None:
    jobs = _workflow("ci.yml")["jobs"]
    gate = jobs["release-gate"]
    assert set(gate["needs"]) == set(jobs) - {"release-gate"}
    assert gate["if"] == "${{ always() }}"
