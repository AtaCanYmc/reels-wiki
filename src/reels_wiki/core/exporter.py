"""Note export interface (AR-6): how processing and the runner reach Markdown/Obsidian without importing it.

Processing needs a ``NoteContext`` (allowed folders, existing note names, the prompt block); the runner needs
a ``NoteExporter`` that writes a synthesized note. Both are Protocols here in core, so the dependency points
from the integration to core, never from core or the pipeline to the integration.

Built-in exporters are named by import string and loaded on first use, the way entry points work; this is
what lets ``pipeline.runner`` stay free of ``vault`` imports. Third-party exporters call
``register_exporter``.
"""
from __future__ import annotations

import importlib
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from .config import Config
    from .models import AtomicNoteSynthesis, RawReelArtifact


@runtime_checkable
class NoteContext(Protocol):
    default_folder: str

    def prompt_block(self) -> str: ...

    def resolve_folder(self, name: str | None) -> str | None: ...

    def resolve_wikilinks(self, names: list[str]) -> tuple[list[str], list[str]]: ...


@runtime_checkable
class NoteExporter(Protocol):
    name: str

    def context(self, cfg: Config) -> NoteContext: ...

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
    ) -> dict[str, Any]: ...


_BUILTIN = {
    "obsidian": "reels_wiki.integrations.obsidian.exporter:ObsidianExporter",
    "none": "reels_wiki.core.exporter:LibraryOnlyExporter",
}
_REGISTRY: dict[str, NoteExporter] = {}
_LOCK = threading.Lock()


class EmptyNoteContext:
    """Context for runs without a vault: no folders, no existing notes, nothing for the prompt."""

    default_folder = "inbox"

    def prompt_block(self) -> str:
        return ""

    def resolve_folder(self, name: str | None) -> str | None:
        return None

    def resolve_wikilinks(self, names: list[str]) -> tuple[list[str], list[str]]:
        return [], list(names)


class LibraryOnlyExporter:
    """Writes no notes: the library is the only output. Records the queue status the note writer would."""

    name = "none"

    def context(self, cfg: Config) -> NoteContext:
        return EmptyNoteContext()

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
        sc = artifact.shortcode
        if not syn.should_keep:
            reason = (syn.skip_reason or "Not worth keeping").strip()
            queue.update_status(sc, "skipped", skip_reason=reason, lease_token=lease_token)
            return {"status": "skipped", "shortcode": sc, "skip_reason": reason, "note_path": None}
        queue.update_status(sc, "processed", lease_token=lease_token)
        return {"status": "processed", "shortcode": sc, "note_path": None, "title": syn.title}


class ExporterError(LookupError):
    """No exporter is registered under that name."""


def register_exporter(exporter: NoteExporter) -> None:
    with _LOCK:
        _REGISTRY[exporter.name] = exporter


def get_exporter(name: str = "obsidian") -> NoteExporter:
    with _LOCK:
        found = _REGISTRY.get(name)
        if found is not None:
            return found
        target = _BUILTIN.get(name)
        if target is None:
            raise ExporterError(f"unknown note exporter {name!r}; known: {sorted({*_REGISTRY, *_BUILTIN})}")
        module, _, attr = target.partition(":")
        exporter: NoteExporter = getattr(importlib.import_module(module), attr)()
        _REGISTRY[name] = exporter
        return exporter


__all__ = [
    "EmptyNoteContext", "ExporterError", "LibraryOnlyExporter", "NoteContext", "NoteExporter", "get_exporter", "register_exporter",
]
