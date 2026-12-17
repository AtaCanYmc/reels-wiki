"""AR-6: notes are written through the NoteExporter interface; output is byte-identical to the inline writer."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from reels_wiki.core.config import Config, ConfigError, load_config
from reels_wiki.core.exporter import ExporterError, NoteExporter, get_exporter, register_exporter
from reels_wiki.core.models import AtomicNoteSynthesis, RawReelArtifact
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.integrations.obsidian.exporter import ObsidianExporter
from reels_wiki.pipeline import runner
from reels_wiki.pipeline.runner import process_item
from reels_wiki.vault.context import VaultContext
from reels_wiki.vault.writer import write_synthesis

SC = "DAbCdEfGhIj"
URL = f"https://www.instagram.com/reel/{SC}/"
ART = RawReelArtifact(shortcode=SC, url=URL, caption="Redis TTL jitter tip", creator="someone")
SYN = AtomicNoteSynthesis(should_keep=True, title="Redis TTL jitter", slug="redis-ttl-jitter", target_folder="ideas",
                          tags=["redis"], core_insight="Add jitter to TTLs.", actionable_next_step="Try it.")


def _vault(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "_CLAUDE.md").write_text("Folders: `ideas/`, `tools/`. Tags: #redis", encoding="utf-8")
    (root / "ideas").mkdir()
    return root


def _notes(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*.md")) if p.name != "_log.md"}


def test_obsidian_is_the_default_exporter() -> None:
    exporter = get_exporter()
    assert isinstance(exporter, ObsidianExporter) and isinstance(exporter, NoteExporter)
    with pytest.raises(ExporterError):
        get_exporter("notion")


def test_runner_output_is_byte_identical_to_the_inline_writer(tmp_path: Path) -> None:
    via_runner, inline = _vault(tmp_path / "a"), _vault(tmp_path / "b")
    cfg = Config(vault_path=via_runner)
    q = QueueManager(via_runner)
    q.enqueue(URL, source="cli")
    with (
        patch("reels_wiki.pipeline.runner.extract_reel", return_value=ART.model_copy(deep=True)),
        patch("reels_wiki.pipeline.runner.synthesize", return_value=SYN),
    ):
        res = process_item(cfg, q, q.pending()[0])
    assert res["status"] == "processed" and res["note_path"] == "ideas/redis-ttl-jitter.md"

    q2 = QueueManager(inline)
    q2.enqueue(URL, source="cli")
    write_synthesis(q2, VaultContext.load(inline), ART.model_copy(deep=True), SYN)
    assert _notes(via_runner) == _notes(inline)
    assert "ideas/redis-ttl-jitter.md" in _notes(via_runner)


def test_export_can_be_rerun_and_keeps_the_note(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "v")
    cfg = Config(vault_path=vault)
    q = QueueManager(vault)
    q.enqueue(URL, source="cli")
    exporter = ObsidianExporter()
    first = exporter.write(q, exporter.context(cfg), ART, SYN)
    before = _notes(vault)
    again = exporter.write(q, exporter.context(cfg), ART, SYN, overwrite_path=first["note_path"])
    assert again["note_path"] == first["note_path"] and _notes(vault) == before


def test_vault_less_config_cannot_export(tmp_path: Path, monkeypatch) -> None:
    for var in ("REELS_WIKI_VAULT", "REELS_WIKI_LIBRARY", "REELS_WIKI_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    lib = tmp_path / "lib"
    lib.mkdir()
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(f"library_path: {lib}\n", encoding="utf-8")
    cfg = load_config(cfg_file)
    assert not cfg.has_vault
    with pytest.raises(ConfigError, match="needs vault_path"):
        ObsidianExporter().context(cfg)


def test_a_registered_exporter_replaces_obsidian(tmp_path: Path, monkeypatch) -> None:
    written: list[tuple[str, str | None]] = []

    class Ctx:
        default_folder = "inbox"

        def prompt_block(self) -> str:
            return ""

        def resolve_folder(self, name: str | None) -> str | None:
            return None

        def resolve_wikilinks(self, names: list[str]) -> tuple[list[str], list[str]]:
            return [], list(names)

    class Recorder:
        name = "recorder"

        def context(self, cfg: Config) -> Ctx:
            return Ctx()

        def write(self, queue: Any, ctx: Any, artifact: RawReelArtifact, syn: AtomicNoteSynthesis, **kw: Any) -> dict:
            written.append((artifact.shortcode, kw.get("lease_token")))
            queue.update_status(artifact.shortcode, "processed", note_path="custom/x.md")
            return {"status": "processed", "shortcode": artifact.shortcode, "note_path": "custom/x.md"}

    register_exporter(Recorder())
    monkeypatch.setattr(runner, "NOTE_EXPORTER", "recorder")
    vault = _vault(tmp_path / "v")
    q = QueueManager(vault)
    q.enqueue(URL, source="cli")
    with (
        patch("reels_wiki.pipeline.runner.extract_reel", return_value=ART.model_copy(deep=True)),
        patch("reels_wiki.pipeline.runner.synthesize", return_value=SYN),
    ):
        res = process_item(Config(vault_path=vault), q, q.pending()[0])
    assert res["note_path"] == "custom/x.md" and written == [(SC, None)]
    assert not (vault / "ideas" / "redis-ttl-jitter.md").exists()
