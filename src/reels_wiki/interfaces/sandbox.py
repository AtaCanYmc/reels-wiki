"""Sandbox libraries for mock mode (Studio S3).

A sandbox is a library folder marked with ``.reels-sandbox``. ``reels-sync studio --mock`` creates one, seeds
its queue with the bundled fixture URLs and serves the Studio over it with mock mode on. Sandbox-only tools
(fault and lease injection, S7) refuse to run on a library without the marker, so they can never touch real data.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..core.config import Config, ConfigError
from ..core.models import utcnow_iso
from ..extractors.fixture import bundled_urls
from ..ingestion.queue_manager import QueueManager

SANDBOX_MARKER = ".reels-sandbox"
DEFAULT_SANDBOX = "reels-wiki-studio-sandbox"


def is_sandbox(root: Path | str) -> bool:
    return (Path(root) / SANDBOX_MARKER).is_file()


def prepare_sandbox(path: Path | str) -> Path:
    """Create (or reuse) a sandbox folder. Refuses a non-empty folder that is not already a sandbox."""
    root = Path(path).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ConfigError(f"sandbox path is not a folder: {root}")
    if root.is_dir() and any(root.iterdir()) and not is_sandbox(root):
        raise ConfigError(f"refusing to use {root} as a sandbox: it is not empty and has no {SANDBOX_MARKER} marker")
    root.mkdir(parents=True, exist_ok=True)
    marker = root / SANDBOX_MARKER
    if not marker.exists():
        marker.write_text(json.dumps({"created_at": utcnow_iso(), "purpose": "reels-wiki Studio mock sandbox"}) + "\n",
                          encoding="utf-8")
    return root


def sandbox_config(root: Path, *, fixtures_path: Path | None = None) -> Config:
    """Library-only config with every Studio-relevant feature on, mock mode enabled and the write API on."""
    cfg = Config.model_validate({
        "vault_path": str(root),
        "library_path": str(root),
        "delay_seconds": 0,
        "queue": {"fencing": True},
        "library": {"enabled": True},
        "artifacts": {"write_version": 3},
        "extraction": {"timed_segments": True},
        "synthesis": {"contract": "knowledge"},
        "mock": {"enabled": True, "fixtures_path": str(fixtures_path) if fixtures_path else None},
        "http": {"write_api": True},  # a sandbox is disposable, so the Studio write routes are on
    })
    cfg._vault_configured = False
    return cfg


def seed_sandbox(cfg: Config) -> dict[str, Any]:
    """Enqueue the bundled fixture URLs (duplicates are reported, not re-queued)."""
    return QueueManager(cfg.library_root).enqueue_many(bundled_urls(), source="cli")


__all__ = ["DEFAULT_SANDBOX", "SANDBOX_MARKER", "is_sandbox", "prepare_sandbox", "sandbox_config", "seed_sandbox"]
