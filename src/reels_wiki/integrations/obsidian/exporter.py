"""The Obsidian note exporter (AR-6): today's Markdown writer behind the ``NoteExporter`` interface.

Output is byte-identical to calling ``vault.writer.write_synthesis`` directly; the exporter only moves the
dependency on ``vault`` out of the pipeline. Writing the same artifact and synthesis again rewrites the
same note, so an export can be rerun.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core.config import Config
from ...core.exporter import NoteContext
from ...core.models import AtomicNoteSynthesis, RawReelArtifact
from ...vault.context import VaultContext
from ...vault.writer import write_synthesis


class ObsidianExporter:
    name = "obsidian"

    def context(self, cfg: Config) -> VaultContext:
        vault = cfg.require_vault("writing notes")
        return VaultContext.load(vault, allowed_override=cfg.allowed_folders, default_folder=cfg.default_folder)

    def write(
        self,
        queue: Any,
        ctx: NoteContext,
        artifact: RawReelArtifact,
        syn: AtomicNoteSynthesis,
        *,
        overwrite_path: str | Path | None = None,
        template_path: Path | None = None,
        enable_backlinks: bool = False,
        lease_token: str | None = None,
    ) -> dict[str, Any]:
        # ``ctx`` is the VaultContext returned by context(); duck-typed callers (tests) pass stand-ins
        return write_synthesis(
            queue,
            ctx,  # type: ignore[arg-type]
            artifact,
            syn,
            overwrite_path=overwrite_path,
            template_path=template_path,
            enable_backlinks=enable_backlinks,
            lease_token=lease_token,
        )


__all__ = ["ObsidianExporter"]
