"""AR-1: ``library_path`` holds capture and processing data; the Obsidian vault becomes optional for capture."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from reels_wiki.core.config import Config, ConfigError, load_config
from reels_wiki.interfaces import cli
from reels_wiki.pipeline.runner import process_queue, reprocess

URL = "https://www.instagram.com/reel/DAbCdEfGhIj/"


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("REELS_WIKI_VAULT", "REELS_WIKI_LIBRARY", "REELS_WIKI_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")


def _write_config(tmp_path: Path, **data: object) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text("".join(f"{k}: {v}\n" for k, v in data.items()), encoding="utf-8")
    return path


def test_default_library_root_is_the_vault(tmp_path: Path) -> None:
    cfg = Config(vault_path=tmp_path)
    assert cfg.library_root == tmp_path.resolve()
    assert cfg.has_vault is True


@pytest.mark.parametrize(
    ("vault", "library", "expected_root", "has_vault"),
    [
        ("vault", None, "vault", True),
        (None, "lib", "lib", False),
        ("vault", "lib", "lib", True),
    ],
)
def test_path_resolution_table(tmp_path: Path, vault: str | None, library: str | None, expected_root: str, has_vault: bool) -> None:
    data: dict[str, object] = {}
    for key, name in (("vault_path", vault), ("library_path", library)):
        if name:
            (tmp_path / name).mkdir()
            data[key] = tmp_path / name
    cfg = load_config(_write_config(tmp_path, **data))
    assert cfg.library_root == (tmp_path / expected_root).resolve()
    assert cfg.has_vault is has_vault


def test_library_from_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "lib").mkdir()
    monkeypatch.setenv("REELS_WIKI_LIBRARY", str(tmp_path / "lib"))
    cfg = load_config()
    assert cfg.library_root == (tmp_path / "lib").resolve()
    assert not cfg.has_vault


def test_neither_vault_nor_library_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="No vault or library configured"):
        load_config(_write_config(tmp_path, delay_seconds=2))


def test_missing_library_directory_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Library directory does not exist"):
        load_config(_write_config(tmp_path, library_path=tmp_path / "missing"))


def test_vault_commands_refuse_without_a_vault(tmp_path: Path) -> None:
    (tmp_path / "lib").mkdir()
    cfg = load_config(_write_config(tmp_path, library_path=tmp_path / "lib"))
    with pytest.raises(ConfigError, match="needs vault_path"):
        cfg.require_vault("digest")
    # Since migration step 12, process and reprocess run without a vault and write only to the library
    # (tests/test_library_only.py); with nothing queued they simply do nothing.
    assert "error" not in process_queue(cfg) and process_queue(cfg)["selected"] == 0
    assert reprocess(cfg, ["DAbCdEfGhIj"])["processed"] == 0  # no stored artifact: nothing to re-synthesize


def test_cli_capture_and_stats_work_with_only_a_library(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    cfg_path = _write_config(tmp_path, library_path=lib)

    assert cli.main(["--json", "--config", str(cfg_path), "ingest", URL]) == 0
    ingest = json.loads(capsys.readouterr().out)
    assert ingest["result"] == "enqueued"
    assert (lib / "sources" / ".reels_queue.sqlite").is_file()

    assert cli.main(["--json", "--config", str(cfg_path), "stats"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["total"] == 1 and stats["pending"] == 1

    # since migration step 12, process runs without a vault (library-only output)
    assert cli.main(["--json", "--config", str(cfg_path), "process", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["selected"] == 1


def test_queue_follows_library_path_when_both_are_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vault, lib = tmp_path / "vault", tmp_path / "lib"
    vault.mkdir()
    lib.mkdir()
    cfg_path = _write_config(tmp_path, vault_path=vault, library_path=lib)
    assert cli.main(["--json", "--config", str(cfg_path), "ingest", URL]) == 0
    capsys.readouterr()
    assert (lib / "sources" / ".reels_queue.sqlite").is_file()
    assert not (vault / "sources").exists()
    result = process_queue(load_config(cfg_path), dry_run=True)
    assert [r["shortcode"] for r in result["results"]] == ["DAbCdEfGhIj"]
