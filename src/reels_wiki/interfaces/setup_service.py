"""Studio Setup Wizard backend: first-run detection, validation, safe config writes and verification.

The wizard never decides from a "setup done" flag alone. ``setup_state`` reads the real configuration and checks
the storage, databases and credentials it points at. ``apply_setup`` writes ``config.yaml`` and ``.env`` beside it
(the same pair ``reels-sync init`` writes), only over an existing file with explicit confirmation, keeps a
timestamped backup of anything it replaces, never deletes user data and is safe to repeat. Secrets go into
``.env`` only and are never returned: every response says only whether a key is set.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import dotenv_values
from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..core.config import Config, ConfigError, config_target_path, is_placeholder_secret, load_config, validate_config_mapping
from ..core.utils import atomic_write_text, redact_secrets
from ..library.store import LIBRARY_DB_REL, LibraryStore
from ..storage.sqlite_queue import QUEUE_DB_REL
from . import sandbox
from .studio_api import _importable

SETUP_RECORD = ".reels-wiki-setup.json"
DEFAULT_LIBRARY = "~/reels-wiki-library"
DEFAULT_SANDBOX_DIR = "~/reels-wiki-studio-sandbox"
_SECRET_VALUE_RE = re.compile(r"[A-Za-z0-9_\-.:]{8,512}")
_CHAT_ID_RE = re.compile(r"-?\d{1,20}")
# Folders the wizard refuses to use for storage: system locations, never user data.
_SYSTEM_DIRS = tuple(Path(p) for p in (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/sbin", "/sys", "/usr", "/System", "/private/etc",
    "C:/Windows", "C:/Program Files", "C:/Program Files (x86)",
))


class SetupError(Exception):
    """Base for refusals the HTTP layer maps to a status code."""

    status = 400


class SetupInvalid(SetupError):
    def __init__(self, errors: list[dict[str, str]]):
        super().__init__("; ".join(f"{e['field']}: {e['message']}" for e in errors))
        self.errors = errors


class SetupConflict(SetupError):
    status = 409

    def __init__(self, reason: str, message: str, current_sha256: str | None):
        super().__init__(message)
        self.reason = reason
        self.current_sha256 = current_sha256


class SetupBusy(SetupError):
    status = 409


class SetupRefused(SetupError):
    status = 409


# ---------------------------------------------------------------------------------------------- draft
class StorageDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # library: Knowledge Library only. obsidian / markdown: also write notes to that folder. custom: a library
    # folder you choose, with an optional notes folder.
    kind: Literal["library", "obsidian", "markdown", "custom"] = "library"
    library_path: str | None = None
    notes_path: str | None = None
    # With a notes folder, also keep the SQLite library (recommended; always on without a notes folder).
    library_enabled: bool = True


class ProvidersDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # "custom": any OpenAI-compatible cloud or local endpoint (BYOK), written to the ai: section.
    synthesis: Literal["groq", "gemini", "ollama", "custom"] = "groq"
    fallback: Literal["none", "groq", "gemini", "ollama"] = "none"
    whisper: Literal["groq", "local", "off"] = "groq"
    vision: bool = False
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "llama3.1:8b"
    custom_name: str = "custom"
    custom_preset: str | None = None
    custom_base_url: str = ""
    custom_model: str = ""
    custom_api_key_env: str = ""


class IntegrationsDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    studio_write_api: bool = False
    mcp_write_tools: bool = False
    obsidian_backlinks: bool = False


class SecretsDraft(BaseModel):
    """Write-only. Blank means keep what ``.env`` already has."""

    model_config = ConfigDict(extra="forbid")

    groq_api_key: str | None = None
    gemini_api_key: str | None = None
    telegram_bot_token: str | None = None
    telegram_allowed_chat_id: str | None = None
    # Key for the "custom" provider; stored in .env under the provider's api_key_env.
    custom_api_key: str | None = None


class SetupDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["quick", "advanced", "sandbox"] = "quick"
    storage: StorageDraft = Field(default_factory=StorageDraft)
    providers: ProvidersDraft = Field(default_factory=ProvidersDraft)
    integrations: IntegrationsDraft = Field(default_factory=IntegrationsDraft)
    secrets: SecretsDraft = Field(default_factory=SecretsDraft)
    sandbox_path: str | None = None
    # The config's ai: section, carried through the wizard so saving never drops providers set up elsewhere.
    ai: dict[str, Any] | None = None


def parse_draft(data: Any) -> SetupDraft:
    if not isinstance(data, dict):
        raise SetupInvalid([{"field": "draft", "message": "must be an object"}])
    try:
        return SetupDraft.model_validate(data)
    except ValidationError as exc:
        errors = []
        for err in exc.errors():
            field = ".".join(str(p) for p in err["loc"]) or "draft"
            msg = err["msg"]
            if field.startswith("secrets."):
                msg = "invalid value"  # never echo a submitted secret back
            errors.append({"field": field, "message": msg})
        raise SetupInvalid(errors) from None


# ---------------------------------------------------------------------------------------------- paths
@dataclass(frozen=True)
class SetupPaths:
    config_path: Path
    env_path: Path

    @property
    def record_path(self) -> Path:
        return self.config_path.parent / SETUP_RECORD

    @property
    def lock_path(self) -> Path:
        return self.config_path.parent / f".{self.config_path.name}.setup.lock"


def default_setup_paths(explicit: Path | str | None = None) -> SetupPaths:
    """The config file the wizard edits: the one ``load_config`` would read, else ``~/.config/reels-wiki/config.yaml``.
    The frontend never chooses it."""
    cfg_path = config_target_path(explicit).expanduser().absolute()
    return SetupPaths(cfg_path, cfg_path.parent / ".env")


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def check_dir(raw: str | None, field: str, *, must_exist: bool) -> tuple[Path | None, list[dict[str, str]]]:
    """Validate a storage folder typed by the user. Returns the resolved path and any errors.

    Accepts an absolute path or one starting with ``~``. Refuses ``..`` segments, files, filesystem roots, the home
    folder itself and system folders, and a folder that is neither writable nor creatable."""
    def err(message: str) -> tuple[None, list[dict[str, str]]]:
        return None, [{"field": field, "message": message}]

    if raw is None or not str(raw).strip():
        return err("choose a folder")
    text = str(raw).strip()
    if len(text) > 1024 or any(c in text for c in ("\x00", "\n", "\r")):
        return err("not a valid folder path")
    if ".." in re.split(r"[\\/]+", text):
        return err("use a path without '..' segments")
    path = Path(text).expanduser()
    if not path.is_absolute():
        return err("use an absolute path or one starting with ~/")
    resolved = path.resolve(strict=False)
    if resolved == Path(resolved.anchor) or resolved == Path.home().resolve():
        return err("choose a dedicated folder, not the filesystem root or your home folder itself")
    for system in _SYSTEM_DIRS:
        if _is_within(resolved, system):
            return err(f"refusing a system folder ({system})")
    if resolved.exists() and not resolved.is_dir():
        return err("a file with that name exists; choose a folder")
    if must_exist and not resolved.is_dir():
        return err("folder does not exist")
    probe = resolved
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not os.access(probe, os.W_OK):
        return err(f"not writable ({probe})")
    return resolved, []


# ---------------------------------------------------------------------------------------------- secrets
def _env_file_values(paths: SetupPaths) -> dict[str, str]:
    if not paths.env_path.is_file():
        return {}
    return {k: v for k, v in dotenv_values(paths.env_path).items() if v is not None}


def _secret_present(paths: SetupPaths, key: str, draft_value: str | None = None) -> bool:
    for value in (draft_value, os.environ.get(key), _env_file_values(paths).get(key)):
        if value and value.strip() and not is_placeholder_secret(value):
            return True
    return False


def credential_requirements(providers: ProvidersDraft, paths: SetupPaths, secrets: SecretsDraft | None = None,
                            *, telegram: bool = False) -> list[dict[str, Any]]:
    """Which keys this workflow needs. The primary synthesis provider's key is required; keys for the fallback,
    Whisper and vision are optional (that step is skipped without them)."""
    s = secrets or SecretsDraft()
    needs: dict[str, dict[str, Any]] = {}

    def need(key: str, required: bool, reason: str) -> None:
        entry = needs.setdefault(key, {"key": key, "required": False, "reasons": []})
        entry["required"] = entry["required"] or required
        entry["reasons"].append(reason)

    if providers.synthesis in ("groq", "gemini"):
        need(f"{providers.synthesis.upper()}_API_KEY", True, f"{providers.synthesis} writes the notes and items")
    custom_env = _custom_key_env(providers)
    if custom_env:
        need(custom_env, True, f"{providers.custom_name or 'custom'} writes the notes and items")
    if providers.fallback in ("groq", "gemini") and providers.fallback != providers.synthesis:
        need(f"{providers.fallback.upper()}_API_KEY", False, f"{providers.fallback} is the fallback provider")
    if providers.whisper == "groq":
        need("GROQ_API_KEY", False, "Groq Whisper transcribes audio when a reel has no subtitles")
    if providers.vision:
        need("GEMINI_API_KEY", False, "Gemini reads frames of reels with little speech or text")
    if telegram:
        need("TELEGRAM_BOT_TOKEN", False, "the Telegram capture bot")
        need("TELEGRAM_ALLOWED_CHAT_ID", False, "the one chat the bot accepts")
    draft_values = {"GROQ_API_KEY": s.groq_api_key, "GEMINI_API_KEY": s.gemini_api_key,
                    "TELEGRAM_BOT_TOKEN": s.telegram_bot_token, "TELEGRAM_ALLOWED_CHAT_ID": s.telegram_allowed_chat_id}
    if custom_env:
        draft_values[custom_env] = s.custom_api_key
    for entry in needs.values():
        entry["set"] = _secret_present(paths, entry["key"], draft_values.get(entry["key"]))
    return sorted(needs.values(), key=lambda e: (not e["required"], e["key"]))


def _custom_key_env(providers: ProvidersDraft) -> str | None:
    """The variable the "custom" provider reads its key from; ``None`` for keyless local servers."""
    if providers.synthesis != "custom":
        return None
    from ..core.ai_config import PRESETS
    from .provider_service import wizard_key_env

    preset = PRESETS.get(providers.custom_preset or providers.custom_name or "")
    if not providers.custom_api_key_env.strip() and preset is not None and preset.api_key_env is None:
        return None
    if not providers.custom_api_key_env.strip() and preset is None and _is_local_url(providers.custom_base_url):
        return None
    return wizard_key_env(providers.custom_name or "custom", providers.custom_preset, providers.custom_api_key_env.strip() or None)


def _is_local_url(url: str) -> bool:
    m = re.match(r"https?://([^/:]+|\[[^\]]+\])", (url or "").strip())
    return m is not None and m.group(1).strip("[]") in ("localhost", "127.0.0.1", "::1")


def _validate_secrets(secrets: SecretsDraft) -> list[dict[str, str]]:
    errors = []
    key = secrets.custom_api_key
    if key and key.strip() and not re.fullmatch(r"[A-Za-z0-9_\-.:/+=~]{8,2048}", key.strip()):
        errors.append({"field": "secrets.custom_api_key", "message": "does not look like a key (no spaces or quotes)"})
    for field in ("groq_api_key", "gemini_api_key", "telegram_bot_token"):
        value = getattr(secrets, field)
        if value and value.strip() and not _SECRET_VALUE_RE.fullmatch(value.strip()):
            errors.append({"field": f"secrets.{field}", "message": "does not look like a key (letters, digits, - _ . : only)"})
    chat = secrets.telegram_allowed_chat_id
    if chat and chat.strip() and not _CHAT_ID_RE.fullmatch(chat.strip()):
        errors.append({"field": "secrets.telegram_allowed_chat_id", "message": "must be a whole number"})
    return errors


# ---------------------------------------------------------------------------------------------- validation
def build_config(draft: SetupDraft) -> tuple[dict[str, Any], list[dict[str, str]], list[str]]:
    """Turn a draft into the ``config.yaml`` mapping. Returns ``(mapping, errors, warnings)``; no secrets."""
    errors: list[dict[str, str]] = []
    warnings: list[str] = []
    st = draft.storage
    data: dict[str, Any] = {}
    if st.kind in ("obsidian", "markdown"):
        notes, errs = check_dir(st.notes_path, "storage.notes_path", must_exist=st.kind == "obsidian")
        errors += errs
        if notes is not None:
            data["vault_path"] = str(notes)
            if st.kind == "obsidian" and not (notes / ".obsidian").is_dir():
                warnings.append(f"{notes} has no .obsidian folder; is it an Obsidian vault?")
        if st.library_path:
            lib, errs = check_dir(st.library_path, "storage.library_path", must_exist=False)
            errors += errs
            if lib is not None:
                data["library_path"] = str(lib)
        if st.library_enabled:
            data["library"] = {"enabled": True}
        if draft.integrations.obsidian_backlinks:
            data["enable_backlinks"] = True
    else:
        lib, errs = check_dir(st.library_path or DEFAULT_LIBRARY, "storage.library_path", must_exist=False)
        errors += errs
        if lib is not None:
            data["library_path"] = str(lib)
        if st.kind == "custom" and st.notes_path:
            notes, errs = check_dir(st.notes_path, "storage.notes_path", must_exist=False)
            errors += errs
            if notes is not None:
                data["vault_path"] = str(notes)
                if st.library_enabled:
                    data["library"] = {"enabled": True}
    pv = draft.providers
    extraction: dict[str, Any] = {"enable_whisper_fallback": pv.whisper != "off", "enable_vision_fallback": pv.vision}
    if pv.whisper != "off":
        extraction["whisper_provider"] = pv.whisper
    synthesis: dict[str, Any] = {"provider": pv.synthesis,
                                 "fallback_provider": None if pv.fallback in ("none", pv.synthesis) else pv.fallback}
    ai: dict[str, Any] | None = dict(draft.ai) if draft.ai else None
    if pv.synthesis == "custom":
        from ..core.ai_config import PRESETS, PROVIDER_NAME_RE
        from .provider_service import wizard_ai_section

        name = (pv.custom_name or "custom").strip().lower()
        preset = (pv.custom_preset or "").strip() or (name if name in PRESETS else None)
        if not PROVIDER_NAME_RE.fullmatch(name):
            errors.append({"field": "providers.custom_name", "message": "lowercase letters, digits, - and _, starting with a letter"})
        if preset is not None and preset not in PRESETS:
            errors.append({"field": "providers.custom_preset", "message": "unknown preset"})
        if preset is None and not pv.custom_base_url.strip():
            errors.append({"field": "providers.custom_base_url", "message": "enter the API base URL (or choose a preset)"})
        if not pv.custom_model.strip():
            errors.append({"field": "providers.custom_model", "message": "enter the model id"})
        # The legacy keys stay at their defaults; ai.tasks.synthesis takes precedence over them.
        synthesis = {}
        ai = wizard_ai_section(ai, name=name, preset=preset, base_url=pv.custom_base_url.strip() or None,
                               model=pv.custom_model.strip(), api_key_env=pv.custom_api_key_env.strip() or None,
                               fallback=pv.fallback, ollama_model=pv.ollama_model.strip() or "llama3.1:8b")
    if "ollama" in (pv.synthesis, pv.fallback):
        if not re.fullmatch(r"https?://[^\s/]+(?:/[^\s]*)?", pv.ollama_base_url.strip()):
            errors.append({"field": "providers.ollama_base_url", "message": "must be an http:// or https:// URL"})
        synthesis["ollama_base_url"] = pv.ollama_base_url.strip()
        synthesis["ollama_model"] = pv.ollama_model.strip() or "llama3.1:8b"
    data["extraction"] = extraction
    if synthesis:
        data["synthesis"] = synthesis
    if ai:
        data["ai"] = ai
    if draft.integrations.studio_write_api:
        data["http"] = {"write_api": True}
    if draft.integrations.mcp_write_tools:
        data["mcp"] = {"write_tools": True}
    errors += _validate_secrets(draft.secrets)
    if not errors:
        try:
            validate_config_mapping(data)
        except ConfigError as exc:
            errors.append({"field": "config", "message": redact_secrets(str(exc))[:500]})
    return data, errors, warnings


def _yaml(data: dict[str, Any]) -> str:
    return "# Written by the reels-wiki Studio setup wizard. Secrets live in .env beside this file.\n" + yaml.safe_dump(
        data, sort_keys=False, allow_unicode=True)


def validate_draft(draft: SetupDraft, paths: SetupPaths) -> dict[str, Any]:
    if draft.mode == "sandbox":
        root, errors = check_dir(draft.sandbox_path or DEFAULT_SANDBOX_DIR, "sandbox_path", must_exist=False)
        if root is not None and root.is_dir() and any(root.iterdir()) and not sandbox.is_sandbox(root):
            errors.append({"field": "sandbox_path", "message": "folder is not empty and is not a sandbox; choose another"})
        return {"ok": not errors, "errors": errors, "warnings": [], "mode": "sandbox",
                "sandbox_path": str(root) if root else None, "config_preview": None, "credentials": []}
    data, errors, warnings = build_config(draft)
    creds = credential_requirements(draft.providers, paths, draft.secrets, telegram=bool(
        draft.secrets.telegram_bot_token or draft.secrets.telegram_allowed_chat_id))
    missing = [c["key"] for c in creds if c["required"] and not c["set"]]
    if missing:
        warnings.append("missing required key " + ", ".join(missing) + ": processing fails until it is added")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "mode": draft.mode,
            "config_preview": _yaml(data) if not errors else None, "credentials": creds,
            "config_path": str(paths.config_path), "env_path": str(paths.env_path)}


# ---------------------------------------------------------------------------------------------- state
def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _dir_state(path: Path) -> dict[str, Any]:
    exists = path.is_dir()
    return {"path": str(path), "exists": exists, "writable": bool(exists and os.access(path, os.W_OK))}


def _data_state(root: Path) -> dict[str, Any]:
    artifacts = root / "sources" / "reels"
    count = sum(1 for _ in artifacts.glob("*.json")) if artifacts.is_dir() else 0
    return {
        **_dir_state(root),
        "queue_db": (root / QUEUE_DB_REL).is_file(),
        "queue_log": (root / "inbox" / "reels-queue.jsonl").is_file(),
        "library_db": (root / LIBRARY_DB_REL).is_file(),
        "artifacts": count,
    }


def _read_record(paths: SetupPaths) -> dict[str, Any] | None:
    try:
        data = yaml.safe_load(paths.record_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) else None


def draft_from_config(cfg: Config) -> dict[str, Any]:
    """Prefill the wizard from a working config (no secrets)."""
    if cfg.has_vault:
        kind = "obsidian" if (cfg.vault_path / ".obsidian").is_dir() else "markdown"
        storage = {"kind": kind, "notes_path": str(cfg.vault_path),
                   "library_path": str(cfg.library_path) if cfg.library_path else None, "library_enabled": cfg.library.enabled}
    else:
        storage = {"kind": "library", "library_path": str(cfg.library_root), "notes_path": None, "library_enabled": True}
    syn, ext = cfg.synthesis, cfg.extraction
    providers: dict[str, Any] = {
        "synthesis": syn.provider if syn.provider in ("groq", "gemini", "ollama") else "groq",
        "fallback": syn.fallback_provider if syn.fallback_provider in ("groq", "gemini", "ollama") else "none",
        "whisper": ext.whisper_provider if ext.enable_whisper_fallback else "off",
        "vision": ext.enable_vision_fallback, "ollama_base_url": syn.ollama_base_url, "ollama_model": syn.ollama_model,
    }
    routed = cfg.ai.tasks.synthesis
    if routed is not None:
        from ..core.ai_config import split_model_ref

        name, model = split_model_ref(routed.model)
        prov = cfg.ai.providers.get(name)
        providers.update(synthesis="custom", fallback="none", custom_name=name, custom_model=model,
                         custom_preset=(prov.preset if prov else None) or None,
                         custom_base_url=(prov.base_url if prov else None) or "",
                         custom_api_key_env=(prov.api_key_env if prov else None) or "")
        for ref in routed.fallbacks[:1]:
            fb = split_model_ref(ref)[0]
            if fb in ("groq", "gemini", "ollama"):
                providers["fallback"] = fb
    ai_section = cfg.ai.model_dump(mode="json", exclude_defaults=True)
    return SetupDraft.model_validate({
        "mode": "advanced",
        "storage": storage,
        "providers": providers,
        "ai": ai_section or None,
        "integrations": {"studio_write_api": cfg.http.write_api, "mcp_write_tools": cfg.mcp.write_tools,
                         "obsidian_backlinks": cfg.enable_backlinks},
    }).model_dump(exclude={"secrets"})


def setup_state(paths: SetupPaths) -> dict[str, Any]:
    """Classify the install from what is on disk: ``fresh`` (no config), ``invalid`` (config does not load),
    ``incomplete`` (config loads but storage or a required key is missing) or ``complete``."""
    out: dict[str, Any] = {
        "config_path": str(paths.config_path), "env_path": str(paths.env_path),
        "config_exists": paths.config_path.is_file(), "config_sha256": _sha256(paths.config_path),
        "env_exists": paths.env_path.is_file(), "last_setup": _read_record(paths),
        "config_error": None, "missing": [], "summary": None, "draft": None, "credentials": [], "data": None,
    }
    default_root = Path(DEFAULT_LIBRARY).expanduser()
    out["default_library"] = _data_state(default_root)
    if not out["config_exists"]:
        out["status"] = "fresh"
        return out
    try:
        cfg = load_config(path=paths.config_path, require_vault=False)
    except ConfigError as exc:
        out["status"] = "invalid"
        out["config_error"] = redact_secrets(str(exc))[:1000]
        return out
    out["draft"] = draft_from_config(cfg)
    out["data"] = _data_state(cfg.library_root)
    vault = _dir_state(cfg.vault_path) if cfg.has_vault else None
    out["summary"] = {
        "storage": "notes folder + library" if cfg.has_vault else "library only",
        "library_root": str(cfg.library_root), "vault_path": str(cfg.vault_path) if cfg.has_vault else None,
        "vault": vault,
        "synthesis_provider": cfg.ai.tasks.synthesis.model if cfg.ai.tasks.synthesis else cfg.synthesis.provider,
        "fallback_provider": ((", ".join(cfg.ai.tasks.synthesis.fallbacks) or None) if cfg.ai.tasks.synthesis
                              else cfg.synthesis.fallback_provider),
        "write_api": cfg.http.write_api, "mcp_write_tools": cfg.mcp.write_tools, "mock": cfg.mock.enabled,
    }
    providers = SetupDraft.model_validate(out["draft"]).providers
    out["credentials"] = credential_requirements(providers, paths)
    missing = []
    if not out["data"]["exists"]:
        missing.append({"item": "library folder", "detail": str(cfg.library_root)})
    elif not out["data"]["writable"]:
        missing.append({"item": "writable library folder", "detail": str(cfg.library_root)})
    if vault is not None and not vault["exists"]:
        missing.append({"item": "notes folder", "detail": vault["path"]})
    missing += [{"item": c["key"], "detail": "required key not set"} for c in out["credentials"] if c["required"] and not c["set"]]
    out["missing"] = missing
    out["status"] = "incomplete" if missing else "complete"
    return out


# ---------------------------------------------------------------------------------------------- diagnostics
_REQUIRED_MODULES = (("pydantic", "pydantic"), ("pyyaml", "yaml"), ("python-dotenv", "dotenv"), ("rich", "rich"),
                     ("yt-dlp", "yt_dlp"), ("python-frontmatter", "frontmatter"), ("filelock", "filelock"),
                     ("httpx", "httpx"), ("jinja2", "jinja2"))
_OPTIONAL_MODULES = (("groq", "groq", "Groq synthesis and Whisper", "pip install 'reels-wiki[groq]'"),
                     ("google-genai", "google.genai", "Gemini synthesis and vision", "pip install 'reels-wiki[gemini]'"),
                     ("faster-whisper", "faster_whisper", "local (offline) Whisper", "pip install 'reels-wiki[local]'"),
                     ("mcp", "mcp", "the MCP server for AI clients", "pip install 'reels-wiki[mcp]'"))


def _check(cid: str, label: str, ok: bool, *, required: bool, detail: str = "", fix: str = "") -> dict[str, Any]:
    return {"id": cid, "label": label, "ok": bool(ok), "required": required, "detail": detail, "fix": "" if ok else fix}


def _sqlite_check() -> dict[str, Any]:
    try:
        with tempfile.TemporaryDirectory(prefix="reels-wiki-sqlite-") as tmp, closing(sqlite3.connect(Path(tmp) / "t.db")) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(body)")
            conn.execute("INSERT INTO t(body) VALUES ('hello world')")
            hit = conn.execute("SELECT count(*) FROM t WHERE t MATCH 'hello'").fetchone()[0]
            conn.commit()
        return _check("sqlite", "SQLite with FTS5", hit == 1, required=True, detail=f"SQLite {sqlite3.sqlite_version}")
    except sqlite3.Error as exc:
        return _check("sqlite", "SQLite with FTS5", False, required=True, detail=str(exc),
                      fix="use a Python build whose SQLite includes FTS5 (python.org and Homebrew builds do)")


def diagnostics(paths: SetupPaths, draft: SetupDraft | None = None) -> dict[str, Any]:
    """Environment checks for the wizard. ``required`` failures block processing; optional ones only disable a step."""
    checks = [_check("python", "Python 3.10 or newer", sys.version_info >= (3, 10), required=True,
                     detail=sys.version.split()[0], fix="install Python 3.10 or newer")]
    missing = [dist for dist, mod in _REQUIRED_MODULES if not _importable(mod)]
    checks.append(_check("packages", "Required packages", not missing, required=True,
                         detail="all installed" if not missing else "missing: " + ", ".join(missing),
                         fix="pip install --upgrade reels-wiki"))
    checks.append(_sqlite_check())
    ffmpeg = shutil.which("ffmpeg")
    checks.append(_check("ffmpeg", "FFmpeg", bool(ffmpeg), required=False, detail=ffmpeg or "not on PATH",
                         fix="install FFmpeg (brew install ffmpeg, apt install ffmpeg, winget install ffmpeg); "
                             "only audio transcription and frame reading need it"))
    for dist, mod, purpose, fix in _OPTIONAL_MODULES:
        checks.append(_check(f"pkg:{dist}", f"{dist} ({purpose})", _importable(mod), required=False,
                             detail="installed" if _importable(mod) else "not installed", fix=fix))
    config_dir = paths.config_path.parent
    probe = config_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    checks.append(_check("config_dir", "Config folder writable", os.access(probe, os.W_OK), required=True,
                         detail=str(config_dir), fix=f"make {probe} writable or start with --config <path>"))
    if paths.config_path.is_file():
        try:
            load_config(path=paths.config_path, require_vault=False)
            checks.append(_check("config", "Current configuration", True, required=False, detail=str(paths.config_path)))
        except ConfigError as exc:
            checks.append(_check("config", "Current configuration", False, required=False,
                                 detail=redact_secrets(str(exc))[:300], fix="the wizard can replace it (a backup is kept)"))
    if draft is not None and draft.mode != "sandbox":
        _data, errors, _warn = build_config(draft)
        for e in errors:
            if e["field"].startswith("storage."):
                checks.append(_check(e["field"], "Storage folder", False, required=True, detail=e["message"],
                                     fix="choose another folder in the Storage step"))
    req_fail = [c for c in checks if c["required"] and not c["ok"]]
    return {"ok": not req_fail, "checks": checks, "required_failures": len(req_fail),
            "optional_failures": sum(1 for c in checks if not c["required"] and not c["ok"])}


# ---------------------------------------------------------------------------------------------- apply
_APPLY_LOCK = threading.Lock()


@contextmanager
def _exclusive(paths: SetupPaths, *, file_lock: bool = True) -> Iterator[None]:
    """One setup write at a time: in this process (thread lock) and, for config writes, across processes (file
    lock beside the config). A sandbox save writes nothing near the config, so it takes the thread lock only."""
    if not _APPLY_LOCK.acquire(blocking=False):
        raise SetupBusy("another setup save is in progress")
    try:
        if not file_lock:
            yield
            return
        paths.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with FileLock(str(paths.lock_path), timeout=0):
                yield
        except Timeout:
            raise SetupBusy("another process is saving the setup") from None
    finally:
        _APPLY_LOCK.release()


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _backup(path: Path) -> Path:
    target = path.with_name(f"{path.name}.bak-{_stamp()}")
    n = 1
    while target.exists():
        target = path.with_name(f"{path.name}.bak-{_stamp()}-{n}")
        n += 1
    shutil.copy2(path, target)
    return target


def _merge_env(paths: SetupPaths, updates: dict[str, str]) -> dict[str, Any]:
    """Set the given keys in ``.env``, keeping every other line. Unchanged values are not rewritten."""
    if not updates:
        return {"written": False, "keys": [], "backup": None}
    lines = paths.env_path.read_text(encoding="utf-8").splitlines() if paths.env_path.is_file() else []
    existing = _env_file_values(paths)
    changed = {k: v for k, v in updates.items() if existing.get(k) != v}
    if not changed:
        return {"written": False, "keys": [], "backup": None}
    backup = _backup(paths.env_path) if paths.env_path.is_file() else None
    out, seen = [], set()
    for line in lines:
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        key = m.group(1) if m else None
        if key in changed and key not in seen:
            out.append(f"{key}={changed[key]}")
            seen.add(key)
        elif key in changed:
            continue  # a duplicate assignment would shadow the new value
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in changed.items() if k not in seen]
    atomic_write_text(paths.env_path, "\n".join(out) + "\n")
    try:
        os.chmod(paths.env_path, 0o600)
    except OSError:
        pass
    for k, v in changed.items():
        os.environ[k] = v  # the reloaded Studio reads the new value; load_config never overrides the environment
    return {"written": True, "keys": sorted(changed), "backup": str(backup) if backup else None}


def _init_storage(cfg: Config) -> list[str]:
    created = []
    root = cfg.library_root
    for d in (root, root / "sources", root / "inbox"):
        if not d.is_dir():
            d.mkdir(parents=True, exist_ok=True)
            created.append(str(d))
    if cfg.has_vault and not cfg.vault_path.is_dir():
        cfg.vault_path.mkdir(parents=True, exist_ok=True)
        created.append(str(cfg.vault_path))
    if cfg.library.enabled or not cfg.has_vault:
        db_existed = (root / LIBRARY_DB_REL).is_file()
        with LibraryStore(root).transaction():
            pass  # applies migrations; a no-op on an existing database
        if not db_existed:
            created.append(str(root / LIBRARY_DB_REL))
    return created


def apply_setup(paths: SetupPaths, draft: SetupDraft, *, overwrite: bool = False,
                expected_config_sha256: str | None = None) -> dict[str, Any]:
    """Save the setup. Over an existing ``config.yaml`` this needs ``overwrite`` and the hash the wizard last saw
    (409 ``exists`` / ``changed`` otherwise), and keeps a backup. Saving the same draft again changes nothing."""
    with _exclusive(paths, file_lock=draft.mode != "sandbox"):
        if draft.mode == "sandbox":
            check = validate_draft(draft, paths)
            if not check["ok"]:
                raise SetupInvalid(check["errors"])
            try:
                root = sandbox.prepare_sandbox(Path(check["sandbox_path"]))
            except ConfigError as exc:
                raise SetupInvalid([{"field": "sandbox_path", "message": str(exc)}]) from None
            seeded = sandbox.seed_sandbox(sandbox.sandbox_config(root))
            return {"ok": True, "mode": "sandbox", "sandbox_path": str(root), "seeded": seeded, "config_written": False,
                    "reload": {"sandbox": str(root)}}
        data, errors, warnings = build_config(draft)
        if errors:
            raise SetupInvalid(errors)
        text = _yaml(data)
        current_sha = _sha256(paths.config_path)
        config_backup = None
        config_written = False
        if current_sha is not None:
            current_text = paths.config_path.read_text(encoding="utf-8", errors="replace")
            if current_text != text:
                if not overwrite:
                    raise SetupConflict("exists", f"{paths.config_path} already exists; confirm to replace it (a backup is kept)",
                                        current_sha)
                if expected_config_sha256 != current_sha:
                    raise SetupConflict("changed", f"{paths.config_path} changed since the wizard read it; review again",
                                        current_sha)
                config_backup = str(_backup(paths.config_path))
                atomic_write_text(paths.config_path, text)
                config_written = True
        else:
            atomic_write_text(paths.config_path, text)
            config_written = True
        s = draft.secrets
        updates = {k: v.strip() for k, v in (("GROQ_API_KEY", s.groq_api_key), ("GEMINI_API_KEY", s.gemini_api_key),
                                              ("TELEGRAM_BOT_TOKEN", s.telegram_bot_token),
                                              ("TELEGRAM_ALLOWED_CHAT_ID", s.telegram_allowed_chat_id)) if v and v.strip()}
        custom_env = _custom_key_env(draft.providers)
        if custom_env and s.custom_api_key and s.custom_api_key.strip():
            updates[custom_env] = s.custom_api_key.strip()
        env = _merge_env(paths, updates)
        cfg = load_config(path=paths.config_path, require_vault=False)
        created = _init_storage(cfg)
        record = {"version": 1, "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": draft.mode,
                  "storage": draft.storage.kind, "config_sha256": _sha256(paths.config_path)}
        atomic_write_text(paths.record_path, yaml.safe_dump(record, sort_keys=False))
        state = setup_state(paths)
        return {"ok": True, "mode": draft.mode, "config_written": config_written, "config_backup": config_backup,
                "env": env, "created": created, "warnings": warnings, "state": state, "reload": {"config": True}}


# ---------------------------------------------------------------------------------------------- provider test
_TEST_ENDPOINTS = {
    "groq": "https://api.groq.com/openai/v1/models",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
}


def check_provider(paths: SetupPaths, provider: str, *, api_key: str | None = None,
                  ollama_base_url: str | None = None, offline: bool = False, custom: dict[str, Any] | None = None) -> dict[str, Any]:
    """List the provider's models with the given or stored key. Only the outcome is returned, never the key.
    ``provider: custom`` tests any OpenAI-compatible endpoint described by ``custom`` (the wizard's "Other" choice)."""
    import httpx

    if offline:
        raise SetupRefused("connection tests are off in a mock sandbox: it makes no network calls")
    if provider == "custom":
        return _check_custom(paths, custom or {}, api_key)
    if provider not in ("groq", "gemini", "ollama"):
        raise SetupInvalid([{"field": "provider", "message": "groq, gemini or ollama"}])
    key = (api_key or "").strip()
    if provider != "ollama":
        env_key = f"{provider.upper()}_API_KEY"
        if not key:
            stored = os.environ.get(env_key) or _env_file_values(paths).get(env_key) or ""
            key = "" if is_placeholder_secret(stored) else stored.strip()
        if not key:
            return {"provider": provider, "ok": False, "detail": f"{env_key} is not set", "models": None}
        if not _SECRET_VALUE_RE.fullmatch(key):
            return {"provider": provider, "ok": False, "detail": f"{env_key} does not look like a key", "models": None}
        url = _TEST_ENDPOINTS[provider]
        headers = {"Authorization": f"Bearer {key}"} if provider == "groq" else {"x-goog-api-key": key}
    else:
        base = (ollama_base_url or "http://localhost:11434/v1").strip().rstrip("/")
        if not re.fullmatch(r"https?://[^\s/]+(?:/[^\s]*)?", base):
            raise SetupInvalid([{"field": "ollama_base_url", "message": "must be an http:// or https:// URL"}])
        url, headers = base + "/models", {}
    started = time.perf_counter()
    try:
        resp = httpx.get(url, headers=headers, timeout=8.0, follow_redirects=False)
    except httpx.HTTPError as exc:
        return {"provider": provider, "ok": False, "models": None,
                "detail": redact_secrets(f"connection failed: {type(exc).__name__}: {exc}", [key])[:300]}
    ms = round((time.perf_counter() - started) * 1000)
    models = None
    if resp.status_code == 200:
        try:
            body = resp.json()
            models = len(body.get("data") or body.get("models") or [])
        except ValueError:
            models = None
        return {"provider": provider, "ok": True, "detail": f"connected in {ms} ms", "models": models}
    hint = {401: "key rejected", 403: "key not allowed", 404: "endpoint not found", 429: "rate limited"}.get(resp.status_code, "")
    return {"provider": provider, "ok": False, "models": None, "detail": f"HTTP {resp.status_code} {hint}".strip()}


def _check_custom(paths: SetupPaths, custom: dict[str, Any], api_key: str | None) -> dict[str, Any]:
    from ..core.ai_config import PRESETS
    from .provider_service import check_connection

    try:
        draft = ProvidersDraft.model_validate({"synthesis": "custom", **{k: v for k, v in custom.items() if k.startswith("custom_")}})
    except ValidationError:
        raise SetupInvalid([{"field": "custom", "message": "custom_name, custom_preset, custom_base_url, custom_model and "
                                                            "custom_api_key_env must be strings"}]) from None
    name = (draft.custom_name or "custom").strip().lower()
    preset = (draft.custom_preset or "").strip() or (name if name in PRESETS else None)
    prov: dict[str, Any] = {"preset": preset} if preset and preset != name else {}
    if draft.custom_base_url.strip():
        prov["base_url"] = draft.custom_base_url.strip()
    env = _custom_key_env(draft)
    if env:
        prov["api_key_env"] = env
    key = (api_key or "").strip() or (os.environ.get(env or "") or _env_file_values(paths).get(env or "") or "").strip() or None
    if key and is_placeholder_secret(key):
        key = None
    stand_in = validate_config_mapping({"library_path": tempfile.gettempdir()})
    try:
        r = check_connection(stand_in, name, draft=prov, api_key=key, model=draft.custom_model.strip() or None)
    except ConfigError as exc:
        return {"provider": "custom", "ok": False, "models": None, "detail": redact_secrets(str(exc), [key] if key else None)[:300]}
    models = r.get("models")
    return {"provider": "custom", "ok": r["ok"], "models": len(models) if models is not None else None,
            "detail": redact_secrets(r.get("detail") or "", [key] if key else None)[:300],
            "model_listed": r.get("model_listed")}


# ---------------------------------------------------------------------------------------------- verify
def verify_install(paths: SetupPaths) -> dict[str, Any]:
    """Doctor on the saved config plus an offline sample run (mock fixture + mock provider under the offline guard)
    in a temporary sandbox, so the user's library is never touched and nothing is downloaded or billed."""
    from ..ingestion.queue_manager import QueueManager
    from ..pipeline.runner import process_queue
    from .cli import run_doctor

    out: dict[str, Any] = {"state": setup_state(paths), "doctor": None, "sample": None}
    if out["state"]["status"] in ("complete", "incomplete"):
        cfg = load_config(path=paths.config_path, require_vault=False)
        out["doctor"] = studio_redact(run_doctor(cfg))
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="reels-wiki-verify-", ignore_cleanup_errors=True) as tmp:
        root = sandbox.prepare_sandbox(Path(tmp) / "sandbox")
        cfg = sandbox.sandbox_config(root)
        url = "https://www.instagram.com/reel/MOCKtrRedis/"
        QueueManager(root).enqueue(url, source="setup-verify")
        try:
            summary = process_queue(cfg=cfg, limit=1)
        except Exception as exc:  # noqa: BLE001 - reported, never raised to the wizard
            out["sample"] = {"ok": False, "detail": redact_secrets(f"{type(exc).__name__}: {exc}")[:300]}
        else:
            result = (summary.get("results") or [{}])[0]
            items = 0
            if (root / LIBRARY_DB_REL).is_file():
                with closing(sqlite3.connect(root / LIBRARY_DB_REL)) as conn:
                    items = int(conn.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0])
            ok = summary.get("processed") == 1 and items > 0
            out["sample"] = {"ok": ok, "status": result.get("status"), "title": result.get("title"), "items": items,
                             "steps": result.get("steps"), "ms": round((time.perf_counter() - started) * 1000),
                             "detail": "offline sample processed" if ok else redact_secrets(str(result.get("error") or ""))[:300]}
    state = out["state"]
    out["ok"] = bool(state["status"] == "complete" and out["sample"] and out["sample"]["ok"]
                     and (out["doctor"] is None or out["doctor"]["python"]["ok"]))
    return out


def studio_redact(value: Any) -> Any:
    from .studio_api import redact_tree

    return redact_tree(value)


__all__ = [
    "DEFAULT_LIBRARY", "DEFAULT_SANDBOX_DIR", "SetupBusy", "SetupConflict", "SetupDraft", "SetupError", "SetupInvalid",
    "SetupPaths", "SetupRefused", "apply_setup", "build_config", "check_dir", "check_provider", "credential_requirements",
    "default_setup_paths", "diagnostics", "parse_draft", "setup_state", "validate_draft", "verify_install",
]
