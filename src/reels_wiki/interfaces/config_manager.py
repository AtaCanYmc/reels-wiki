"""Studio Configuration & Environment Manager: read, validate, diff, edit, back up and roll back the two approved
configuration files (``config.yaml`` and the ``.env`` beside it).

Safety rules, all enforced here and not in the browser:

- Only two files can be touched, named by id (``config`` or ``env``); their paths come from :class:`SetupPaths`, the
  same pair the setup wizard and ``reels-sync init`` write. A request never carries a path. Backups live in one
  fixed folder beside them and are addressed by an id that must match :data:`_VERSION_ID_RE`.
- Secrets never leave this module: every text returned has each credential value replaced by :data:`MASK`, and a
  save that still contains :data:`MASK` puts the stored value back. A file whose secrets cannot be masked reliably
  is not shown raw at all.
- An existing file is replaced only with ``confirm`` and the sha256 the editor last read (409 otherwise). Every
  write keeps a backup first, writes atomically, keeps the file's permissions (``.env`` is always 0600) and
  refuses a symlink.
- Validation reuses :func:`reels_wiki.core.config.validate_config_mapping` (the pydantic ``Config`` model) and
  :func:`apply_env_overrides`, so the editor accepts exactly what ``load_config`` accepts.
"""
from __future__ import annotations

import difflib
import hashlib
import io
import json
import logging
import os
import re
import stat
import types
import typing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Union

import yaml
from dotenv import dotenv_values, find_dotenv
from pydantic import BaseModel, ValidationError

from ..core.config import (
    DEPRECATED_CONFIG_KEYS,
    ENV_OVERRIDES,
    ENV_SECRETS,
    Config,
    ConfigError,
    _candidate_paths,
    apply_env_overrides,
    is_placeholder_secret,
)
from ..core.utils import atomic_write_text, is_secret_name, redact_secrets
from .setup_service import SetupPaths, _exclusive

logger = logging.getLogger("reels_wiki.config_manager")

FileId = Literal["config", "env"]
FILE_IDS: tuple[str, ...] = ("config", "env")
MASK = "********"
HISTORY_DIR = ".reels-wiki-config-history"
HISTORY_INDEX = "history.jsonl"
HISTORY_KEEP = 50
MAX_FILE_BYTES = 256 * 1024
_VERSION_ID_RE = re.compile(
    r"(?:\d{8}T\d{6}\d{6}Z-(?:config|env)-[0-9a-f]{8}|legacy:(?:config\.yaml|\.env)\.bak-\d{8}T\d{6}Z(?:-\d{1,4})?)")
_ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
# The value group starts on a non-space so ``\s*`` and ``.*`` never compete for the same spaces (no ReDoS).
_ENV_LINE_RE = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)((?:\S.*)?)$")
_SECRET_VALUE_RE = re.compile(r"[A-Za-z0-9_\-.:/+=]{8,1024}")
# Variables the Studio always lists, set or not.
KNOWN_ENV: dict[str, str] = {
    "GROQ_API_KEY": "Groq synthesis and Whisper transcription",
    "GEMINI_API_KEY": "Gemini synthesis and frame reading (vision)",
    "TELEGRAM_BOT_TOKEN": "Telegram capture bot",
    "TELEGRAM_ALLOWED_CHAT_ID": "the one chat the Telegram bot accepts",
    "REELS_WIKI_HTTP_TOKEN": "fixed API token for the HTTP server and Studio",
    "REELS_WIKI_CONFIG": "which config.yaml to load",
    "REELS_WIKI_VAULT": "overrides vault_path",
    "REELS_WIKI_LIBRARY": "overrides library_path",
}
# Read once at start-up, never from config.yaml or a reload of this server.
_PROCESS_ONLY_ENV = {"REELS_WIKI_HTTP_TOKEN", "REELS_WIKI_CONFIG"}
_HIDDEN_FIELDS = {"schema_version", *ENV_SECRETS, "telegram_allowed_chat_id"}


class ConfigManagerError(Exception):
    status = 400

    def __init__(self, message: str, *, reason: str = "invalid", **extra: Any):
        super().__init__(message)
        self.reason = reason
        self.extra = extra


class ConfigConflict(ConfigManagerError):
    status = 409


class ConfigRefused(ConfigManagerError):
    status = 403


class ConfigNotFound(ConfigManagerError):
    status = 404


# ---------------------------------------------------------------------------------------------- files
@dataclass(frozen=True)
class ManagedFile:
    id: str
    path: Path
    label: str


def managed_files(paths: SetupPaths) -> dict[str, ManagedFile]:
    """The allowlist. Nothing outside it is read or written by this module."""
    return {
        "config": ManagedFile("config", paths.config_path, "config.yaml"),
        "env": ManagedFile("env", paths.env_path, ".env"),
    }


def _file(paths: SetupPaths, file_id: Any) -> ManagedFile:
    if not isinstance(file_id, str) or file_id not in FILE_IDS:
        raise ConfigManagerError("file must be 'config' or 'env'", reason="unknown_file")
    return managed_files(paths)[file_id]


def _sha256_text(text: str | None) -> str | None:
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(mf: ManagedFile) -> str | None:
    p = mf.path
    if p.is_symlink():
        raise ConfigRefused(f"{mf.label} is a symbolic link; edit it outside the Studio", reason="symlink")
    if not p.exists():
        return None
    if not p.is_file():
        raise ConfigRefused(f"{mf.label} is not a regular file", reason="not_a_file")
    if p.stat().st_size > MAX_FILE_BYTES:
        raise ConfigRefused(f"{mf.label} is larger than {MAX_FILE_BYTES // 1024} KB; edit it outside the Studio", reason="too_large")
    return p.read_text(encoding="utf-8", errors="replace")


def _file_info(mf: ManagedFile) -> dict[str, Any]:
    p = mf.path
    info: dict[str, Any] = {"id": mf.id, "label": mf.label, "path": str(p), "exists": False, "symlink": p.is_symlink(),
                            "sha256": None, "size": None, "modified": None, "mode": None, "permissions_ok": None,
                            "permission_hint": None}
    if p.is_symlink() or not p.is_file():
        return info
    st = p.stat()
    mode = stat.S_IMODE(st.st_mode)
    info.update(exists=True, size=st.st_size, mode=format(mode, "03o"),
                modified=datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds"))
    try:
        info["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        pass
    if os.name == "posix":
        # Group/other may not read .env (keys) or write either file.
        bad = mode & (0o077 if mf.id == "env" else 0o022)
        info["permissions_ok"] = not bad
        if bad:
            want = "600" if mf.id == "env" else "644 or 600"
            info["permission_hint"] = f"chmod {want} {p} (other users can {'read' if mf.id == 'env' else 'change'} it)"
    return info


# ---------------------------------------------------------------------------------------------- masking
def _yaml_scalar_text(value: Any) -> str:
    """One value as it would appear after ``key: `` in block YAML (flow style for lists and maps)."""
    dumped = yaml.safe_dump({"k": value}, default_flow_style=True, allow_unicode=True, width=1 << 30).strip()
    return dumped[len("{k: "):-1]


# ``rest`` starts and ends on a non-space, so it never competes with the spaces around it for a match (no ReDoS).
_YAML_KEY_LINE_RE = re.compile(
    r"""^(?P<indent>[ ]*)(?P<dash>-[ ]+)?(?P<key>[A-Za-z0-9_.\-]+|"[^"\n]*"|'[^'\n]*')[ ]*:(?:[ ]+(?P<rest>[^ \n](?:.*[^ \n])?))?[ ]*$""")


def _split_comment(rest: str) -> tuple[str, str]:
    """Split ``value  # comment`` on the first ``#`` outside quotes that follows whitespace."""
    quote = None
    for i, ch in enumerate(rest):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"') and (i == 0 or rest[i - 1] in " \t[{,:"):
            quote = ch
        elif ch == "#" and (i == 0 or rest[i - 1] in " \t"):
            return rest[:i].rstrip(), rest[i:]
    return rest, ""


def _mask_yaml(text: str) -> tuple[str, list[str]]:
    """Replace the value of every secret-named key with :data:`MASK`. Returns the text and the masked key names."""
    out, masked = [], []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        m = _YAML_KEY_LINE_RE.match(body)
        if m and m.group("rest") and is_secret_name(m.group("key").strip("'\"")):
            value, comment = _split_comment(m.group("rest"))
            if value and not value.startswith(("&", "*", "|", ">")):
                start = m.start("rest")
                eol = line[len(body):]
                line = body[:start] + MASK + ((" " + comment) if comment else "") + eol
                masked.append(m.group("key").strip("'\""))
        out.append(line)
    return "".join(out), masked


def _secret_leaves(data: Any, prefix: str = "") -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    if isinstance(data, dict):
        for k, v in data.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if is_secret_name(str(k)) and not isinstance(v, (dict, list)):
                out.append((path, v))
            else:
                out += _secret_leaves(v, path)
    elif isinstance(data, list):
        for i, v in enumerate(data):
            out += _secret_leaves(v, f"{prefix}[{i}]")
    return out


def _masking_is_complete(masked_text: str) -> bool:
    """After masking, every secret-named value must be the mask, empty or a placeholder: otherwise (block scalars,
    anchors, flow maps) the raw text is not shown."""
    try:
        data = yaml.safe_load(masked_text)
    except yaml.YAMLError:
        # Unparseable YAML: only lines the regex understood were masked; refuse to show if any line still names a
        # secret key with a value.
        for line in masked_text.splitlines():
            m = _YAML_KEY_LINE_RE.match(line)
            if m and is_secret_name(m.group("key").strip("'\"")) and _split_comment(m.group("rest") or "")[0] not in ("", MASK):
                return False
        return True
    return all(v in (None, "", MASK) or (isinstance(v, str) and is_placeholder_secret(v)) for _, v in _secret_leaves(data))


def _unmask_yaml(new_text: str, old_text: str | None) -> str:
    """Put stored secret values back where the edited text still has :data:`MASK`, matched by key name and order."""
    if MASK not in new_text:
        return new_text
    stored: dict[str, list[str]] = {}
    for line in (old_text or "").splitlines():
        m = _YAML_KEY_LINE_RE.match(line)
        if m and m.group("rest") and is_secret_name(m.group("key").strip("'\"")):
            stored.setdefault(m.group("key").strip("'\""), []).append(_split_comment(m.group("rest"))[0])
    used: dict[str, int] = {}
    out = []
    for line in new_text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        m = _YAML_KEY_LINE_RE.match(body)
        if m and m.group("rest"):
            key = m.group("key").strip("'\"")
            value, comment = _split_comment(m.group("rest"))
            if value == MASK and is_secret_name(key):
                n = used.get(key, 0)
                values = stored.get(key, [])
                if n >= len(values):
                    raise ConfigManagerError(f"'{key}' shows {MASK} but no stored value exists; type the value or remove the line",
                                             reason="mask_without_value")
                used[key] = n + 1
                line = body[:m.start("rest")] + values[n] + ((" " + comment) if comment else "") + line[len(body):]
        out.append(line)
    return "".join(out)


def _env_entries(text: str) -> list[tuple[int, str, str]]:
    """(line number, key, raw value text) for every assignment line."""
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        m = _ENV_LINE_RE.match(line)
        if m:
            out.append((i, m.group(2), m.group(4)))
    return out


def _env_mask_value(raw: str) -> str:
    stripped = raw.strip()
    if not stripped or stripped.startswith("#"):
        return raw
    return MASK


def _mask_env(text: str) -> tuple[str, list[str]]:
    out, masked = [], []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        m = _ENV_LINE_RE.match(body)
        if m and is_secret_name(m.group(2)) and m.group(4).strip():
            value = m.group(4)
            v, comment = (value, "")
            if not value.lstrip().startswith(("'", '"')):
                v, comment = _split_comment(value)
            if v.strip() and not is_placeholder_secret(v.strip().strip("'\"")):
                body = m.group(1) + m.group(2) + m.group(3) + MASK + ((" " + comment) if comment else "")
                masked.append(m.group(2))
        out.append(body + line[len(line.rstrip("\r\n")):])
    return "".join(out), masked


def _unmask_env(new_text: str, old_text: str | None) -> str:
    if MASK not in new_text:
        return new_text
    stored: dict[str, list[str]] = {}
    for line in (old_text or "").splitlines():
        m = _ENV_LINE_RE.match(line)
        if m and is_secret_name(m.group(2)):
            value = m.group(4)
            if not value.lstrip().startswith(("'", '"')):
                value = _split_comment(value)[0]
            stored.setdefault(m.group(2), []).append(value)
    used: dict[str, int] = {}
    out = []
    for line in new_text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        m = _ENV_LINE_RE.match(body)
        if m and is_secret_name(m.group(2)):
            v, comment = _split_comment(m.group(4))
            if v.strip() == MASK:
                key = m.group(2)
                n = used.get(key, 0)
                values = stored.get(key, [])
                if n >= len(values):
                    raise ConfigManagerError(f"{key} shows {MASK} but no stored value exists; type the value or remove the line",
                                             reason="mask_without_value")
                used[key] = n + 1
                body = m.group(1) + key + m.group(3) + values[n] + ((" " + comment) if comment else "")
        out.append(body + line[len(line.rstrip("\r\n")):])
    return "".join(out)


def mask_text(file_id: str, text: str) -> tuple[str | None, list[str]]:
    """Masked copy of a file's text, or ``None`` when a secret could not be masked reliably."""
    if file_id == "env":
        return _mask_env(text)
    masked, keys = _mask_yaml(text)
    return (masked if _masking_is_complete(masked) else None), keys


def unmask_text(file_id: str, new_text: str, old_text: str | None) -> str:
    return _unmask_env(new_text, old_text) if file_id == "env" else _unmask_yaml(new_text, old_text)


def _secret_values(file_id: str, text: str | None) -> list[str]:
    """Literal secret values in a file, used to scrub anything (errors, diffs) built from it."""
    if not text:
        return []
    if file_id == "env":
        vals = [v.strip().strip("'\"") for _, k, v in _env_entries(text) if is_secret_name(k)]
    else:
        try:
            vals = [str(v) for _, v in _secret_leaves(yaml.safe_load(text)) if v not in (None, "")]
        except yaml.YAMLError:
            vals = [_split_comment(m.group("rest") or "")[0].strip("'\"") for m in map(_YAML_KEY_LINE_RE.match, text.splitlines())
                    if m and is_secret_name(m.group("key").strip("'\""))]
    return [v for v in vals if v and v != MASK and len(v) >= 4]


def _scrub(text: str, secrets: list[str]) -> str:
    for s in sorted(set(secrets), key=len, reverse=True):
        text = text.replace(s, MASK)
    return redact_secrets(text)


# ---------------------------------------------------------------------------------------------- env helpers
def _parse_env(text: str | None) -> dict[str, str]:
    if not text:
        return {}
    return {k: v for k, v in dotenv_values(stream=io.StringIO(text)).items() if v is not None}


def effective_environ(old_file: dict[str, str], new_file: dict[str, str], base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a fresh start would see after ``.env`` changes from ``old_file`` to ``new_file``. A value that
    equals the old file's came from it and follows the edit; any other value was set outside (shell, service
    manager) and still wins, because ``load_dotenv`` never overrides the environment."""
    env = dict(os.environ if base is None else base)
    for key in set(old_file) | set(new_file):
        from_file = key not in env or env[key] == old_file.get(key)
        if not from_file:
            continue
        if key in new_file:
            env[key] = new_file[key]
        else:
            env.pop(key, None)
    return env


def _shadow_env_file(paths: SetupPaths) -> Path | None:
    """The working directory's ``.env`` that ``load_config`` loads before the one beside ``config.yaml``."""
    found = find_dotenv(usecwd=True)
    if not found:
        return None
    p = Path(found).absolute()
    return None if p == paths.env_path.absolute() else p


# ---------------------------------------------------------------------------------------------- validation
def _err(path: str, message: str, *, line: int | None = None, severity: str = "error", fix: str | None = None) -> dict[str, Any]:
    return {"path": path, "message": message, "line": line, "severity": severity, "fix": fix}


def _locate(text: str, dotted: list[str]) -> int | None:
    """1-based line of a dotted key in block YAML, or of its nearest existing parent."""
    best = None
    stack: list[tuple[int, str]] = []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _YAML_KEY_LINE_RE.match(line)
        if not m or m.group("dash"):
            continue
        indent = len(m.group("indent"))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, m.group("key").strip("'\"")))
        keys = [k for _, k in stack]
        if keys == dotted[:len(keys)]:
            best = i
            if len(keys) == len(dotted):
                return i
    return best


_FIX_HINTS = {
    "extra_forbidden": "remove it, or check the spelling against config.example.yaml",
    "literal_error": "use one of the allowed values",
    "missing": "add it",
}


def validate_config_text(text: str, *, environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Validate ``config.yaml`` text as ``load_config`` would, with actionable errors and line numbers."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    secrets = _secret_values("config", text)
    try:
        data = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        problem = getattr(exc, "problem", None) or str(exc)
        errors.append(_err("", f"YAML syntax: {_scrub(str(problem), secrets)}", line=(mark.line + 1) if mark else None,
                           fix="check indentation (spaces, not tabs) and the colon after each key"))
        return {"ok": False, "errors": errors, "warnings": warnings, "parsed": False}
    if data is None:
        data = {}
    if not isinstance(data, dict):
        errors.append(_err("", "config.yaml must be a mapping of key: value at the top level", line=1))
        return {"ok": False, "errors": errors, "warnings": warnings, "parsed": False}
    for key, hint in DEPRECATED_CONFIG_KEYS.items():
        parts = key.split(".")
        cur: Any = data
        for p in parts:
            cur = cur.get(p) if isinstance(cur, dict) else None
        if cur is not None:
            warnings.append(_err(key, f"deprecated: {hint}", line=_locate(text, parts), severity="warning"))
    for path, value in _secret_leaves(data):
        if value not in (None, "", "ollama") and not is_placeholder_secret(str(value)):
            env = ENV_SECRETS.get(path)
            warnings.append(_err(path, "a credential is stored in config.yaml", line=_locate(text, path.split(".")), severity="warning",
                                 fix=f"move it to .env as {env}" if env else "move it to .env and reference the variable instead"))
    try:
        merged = apply_env_overrides(data, environ=environ)
    except ConfigError as exc:
        errors.append(_err("TELEGRAM_ALLOWED_CHAT_ID", str(exc), fix="set a whole number in .env"))
        return {"ok": False, "errors": errors, "warnings": warnings, "parsed": True}
    vault, library = merged.get("vault_path"), merged.get("library_path")
    if not vault and not library:
        errors.append(_err("vault_path", "no vault or library configured", line=1,
                           fix="set library_path (or vault_path) here, or REELS_WIKI_LIBRARY in .env"))
        return {"ok": False, "errors": errors, "warnings": warnings, "parsed": True}
    candidate = dict(merged)
    if not vault:
        candidate["vault_path"] = str(library)
    try:
        cfg = Config.model_validate(candidate)
    except ValidationError as exc:
        for e in exc.errors():
            loc = [str(p) for p in e["loc"]]
            path = ".".join(loc)
            msg = e["msg"]
            if any(is_secret_name(p) for p in loc):
                msg = "invalid value"  # never echo a credential
            else:
                msg = _scrub(msg, secrets)
            if e["type"] == "literal_error" and "expected" in (e.get("ctx") or {}):
                msg = f"must be {e['ctx']['expected']}"
            errors.append(_err(path, msg, line=_locate(text, loc), fix=_FIX_HINTS.get(e["type"])))
        return {"ok": False, "errors": errors, "warnings": warnings, "parsed": True}
    if vault and not Path(str(cfg.vault_path)).is_dir():
        warnings.append(_err("vault_path", f"folder does not exist: {cfg.vault_path}", line=_locate(text, ["vault_path"]),
                             severity="warning", fix="create it, or run the setup wizard"))
    if cfg.library_path is not None and not cfg.library_path.is_dir():
        warnings.append(_err("library_path", f"folder does not exist: {cfg.library_path}", line=_locate(text, ["library_path"]),
                             severity="warning", fix="it is created on the first capture, or by the setup wizard"))
    return {"ok": True, "errors": errors, "warnings": warnings, "parsed": True}


def validate_env_text(text: str) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = _ENV_LINE_RE.match(line)
        if not m:
            errors.append(_err("", "not a KEY=value line", line=i, fix="use KEY=value; start comments with #"))
            continue
        key, raw = m.group(2), m.group(4)
        if key in seen:
            warnings.append(_err(key, f"also set on line {seen[key]}; the first assignment wins when loaded", line=i,
                                 severity="warning", fix="keep one assignment"))
        else:
            seen[key] = i
        value = _split_comment(raw)[0].strip() if not raw.lstrip().startswith(("'", '"')) else raw.strip()
        unq = value.strip("'\"")
        if key == "TELEGRAM_ALLOWED_CHAT_ID" and unq and not re.fullmatch(r"-?\d{1,20}", unq):
            errors.append(_err(key, "must be a whole number", line=i))
        elif is_secret_name(key) and unq and unq != MASK:
            if is_placeholder_secret(unq):
                warnings.append(_err(key, "placeholder value: counts as not set", line=i, severity="warning", fix="paste the real key"))
            elif key not in ("REELS_WIKI_HTTP_TOKEN",) and not _SECRET_VALUE_RE.fullmatch(unq):
                warnings.append(_err(key, "does not look like a key (spaces or unusual characters)", line=i, severity="warning"))
        elif key in ("REELS_WIKI_VAULT", "REELS_WIKI_LIBRARY", "REELS_WIKI_CONFIG") and unq:
            # Plain strings until the home-directory check below: no filesystem call sees a path from the request
            # before it is normalised and confirmed to sit inside the home directory.
            raw = os.path.expanduser(unq)
            if not os.path.isabs(raw):
                warnings.append(_err(key, "relative path: resolved against the folder the command runs in", line=i, severity="warning",
                                     fix="use an absolute path"))
            elif key == "REELS_WIKI_CONFIG":
                warnings.append(_err(key, "REELS_WIKI_CONFIG is read before .env files are loaded, so it has no effect here",
                                     line=i, severity="warning", fix="set it in the shell or service environment instead"))
            else:
                # Probe only folders inside the home directory: the Studio must not answer "does this path exist?"
                # for the whole filesystem. Folders elsewhere are still checked when the config loads.
                folder = os.path.normpath(raw)
                inside_home = os.path.join(os.path.normpath(os.path.expanduser("~")), "")
                if folder.startswith(inside_home) and not os.path.isdir(folder):
                    warnings.append(_err(key, f"folder does not exist: {folder}", line=i, severity="warning"))
        if key == "REELS_WIKI_HTTP_TOKEN":
            warnings.append(_err(key, "read only when the server starts", line=i, severity="warning",
                                 fix="restart reels-sync studio or serve after changing it"))
    return {"ok": not errors, "errors": errors, "warnings": warnings, "parsed": True}


# ---------------------------------------------------------------------------------------------- schema / visual editor
_HELP: dict[str, str] = {
    "vault_path": "Obsidian or Markdown notes folder. Optional when library_path is set.",
    "library_path": "Knowledge Library folder: queue, artifacts and library.sqlite. Defaults to vault_path.",
    "template_path": "Custom Jinja2 note template.",
    "allowed_folders": "Vault folders notes may be filed into (comma separated).",
    "default_folder": "Folder used when the model picks one that does not exist.",
    "delay_seconds": "Pause between reels while processing (2 or more avoids rate limits).",
    "enable_backlinks": "Add backlinks between related notes.",
    "http_access_logs": "Log every HTTP request of serve and studio.",
    "synthesis.provider": "Model provider that writes notes and knowledge items.",
    "synthesis.fallback_provider": "Provider tried when the primary one fails.",
    "synthesis.groq_model": "Groq model id for synthesis.",
    "synthesis.gemini_model": "Gemini model id for synthesis.",
    "synthesis.ollama_base_url": "OpenAI-compatible base URL of Ollama or another local server.",
    "synthesis.ollama_model": "Local model id.",
    "synthesis.max_retries": "Attempts per provider before falling back.",
    "synthesis.temperature": "Sampling temperature (0 to 2).",
    "synthesis.max_input_chars": "Longest input sent to the model; longer text is trimmed.",
    "synthesis.contract": "atomic: one note per reel. knowledge: evidence-linked knowledge items.",
    "extraction.mode": "Extraction preset.",
    "extraction.whisper_provider": "Who transcribes audio when a reel has no subtitles.",
    "extraction.enable_whisper_fallback": "Transcribe audio when the caption is short and there are no subtitles.",
    "extraction.enable_vision_fallback": "Read video frames with a vision model when there is little text.",
    "extraction.vision_model": "Gemini model for frame reading.",
    "extraction.groq_whisper_model": "Groq Whisper model id.",
    "extraction.local_whisper_model": "faster-whisper model size for local transcription.",
    "http.write_api": "Let the Studio and /v1 API change data (capture, tasks, requeue, configuration).",
    "http.config_editor": ("Who may use the Studio configuration manager: local (this computer, with the token), "
                           "remote (any client with the token) or off."),
    "mcp.write_tools": "Expose enqueue/process tools to MCP clients.",
    "mock.enabled": "Offline mock pipeline with fixtures and a canned provider.",
    "library.enabled": "Also write artifacts and evidence to library.sqlite.",
    "queue.fencing": "Fenced leases, heartbeats and scheduled retries.",
}
_AI_SECTIONS = ("ai", "synthesis", "providers", "models")


def _unwrap(tp: Any) -> tuple[Any, bool]:
    """Strip ``Optional``; returns (inner type, nullable)."""
    origin = typing.get_origin(tp)
    if origin in (Union, types.UnionType):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        nullable = len(args) != len(typing.get_args(tp))
        if len(args) == 1:
            return args[0], nullable
        return tp, nullable
    return tp, False


def _kind(tp: Any) -> tuple[str, dict[str, Any]]:
    origin = typing.get_origin(tp)
    if origin is Literal:
        return "enum", {"options": list(typing.get_args(tp))}
    if tp is bool:
        return "bool", {}
    if tp is int:
        return "int", {}
    if tp is float:
        return "float", {}
    if tp is str:
        return "str", {}
    if isinstance(tp, type) and issubclass(tp, Path):
        return "path", {}
    if origin is list and typing.get_args(tp) in ((str,),):
        return "list", {}
    return "complex", {}


def _bounds(field: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for meta in getattr(field, "metadata", []) or []:
        for attr, key in (("ge", "min"), ("gt", "min"), ("le", "max"), ("lt", "max")):
            if getattr(meta, attr, None) is not None:
                out[key] = getattr(meta, attr)
    return out


def _flatten_model(model: type[BaseModel], prefix: str = "") -> list[dict[str, Any]]:
    fields = []
    for name, f in model.model_fields.items():
        path = f"{prefix}{name}"
        if path in _HIDDEN_FIELDS:
            continue
        tp, nullable = _unwrap(f.annotation)
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            fields += _flatten_model(tp, path + ".")
            continue
        kind, extra = _kind(tp)
        default = f.get_default(call_default_factory=True) if not f.is_required() else None
        if isinstance(default, BaseModel):
            default = default.model_dump(mode="json")
        elif isinstance(default, Path):
            default = str(default)
        group = path.split(".", 1)[0] if "." in path else "general"
        fields.append({
            "path": path, "group": group, "kind": kind, "nullable": nullable, "required": f.is_required(),
            "default": default if kind != "complex" else None, "secret": is_secret_name(name),
            "description": f.description or _HELP.get(path), **extra, **_bounds(f),
            "ai": group in _AI_SECTIONS or path.startswith("extraction.") and any(t in name for t in ("whisper", "vision", "model")),
        })
    return fields


def _get(data: Any, dotted: str) -> tuple[bool, Any]:
    cur = data
    for p in dotted.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return False, None
        cur = cur[p]
    return True, cur


def _jsonable(v: Any) -> Any:
    if isinstance(v, Path):
        return str(v)
    if isinstance(v, BaseModel):
        return v.model_dump(mode="json")
    return v


def schema_view(paths: SetupPaths, runtime: Config | None) -> dict[str, Any]:
    """Fields for the visual editor: type, bounds, default, the value in config.yaml, the value the running
    server uses and the environment variable that overrides it. Secret fields are listed without values."""
    text = _read(managed_files(paths)["config"]) or ""
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        data = None
    runtime_data = runtime.model_dump(mode="json") if runtime is not None else None
    out = []
    for f in _flatten_model(Config):
        in_file, value = _get(data, f["path"]) if isinstance(data, dict) else (False, None)
        row = dict(f, in_file=in_file, value=None if f["secret"] else _jsonable(value),
                   override_env=next((v for k, v in ENV_OVERRIDES.items() if k == f["path"]), None))
        if f["kind"] == "complex":
            row["value"] = None
            row["has_value"] = in_file
        placeholder_vault = f["path"] == "vault_path" and runtime is not None and not runtime.has_vault
        if runtime_data is not None and not f["secret"] and f["kind"] != "complex" and not placeholder_vault:
            row["runtime"] = _get(runtime_data, f["path"])[1]
        if f["secret"]:
            row["set"] = bool(in_file and value)
        if isinstance(row["override_env"], str) and os.environ.get(row["override_env"]):
            row["overridden"] = True
        out.append(row)
    return {"fields": out, "config_parsed": isinstance(data, dict), "mask": MASK}


# ---------------------------------------------------------------------------------------------- in-place YAML edits
class _Unsupported(Exception):
    pass


def _yaml_lines(text: str) -> list[dict[str, Any]]:
    """Block-mapping key lines with their dotted path, line index and block end."""
    lines = text.splitlines(keepends=True)
    rows: list[dict[str, Any]] = []
    stack: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if not body.strip() or body.lstrip().startswith("#"):
            continue
        if body.startswith(("---", "...")):
            raise _Unsupported("multi-document YAML")
        m = _YAML_KEY_LINE_RE.match(body)
        indent = len(body) - len(body.lstrip(" "))
        if body[:indent].count("\t") or "\t" in body[:len(body) - len(body.lstrip())]:
            raise _Unsupported("tabs in indentation")
        if not m or m.group("dash"):
            continue  # list items and continuation lines belong to the enclosing key
        while stack and stack[-1][0] >= indent:
            stack.pop()
        key = m.group("key").strip("'\"")
        stack.append((indent, key))
        rows.append({"i": i, "indent": indent, "path": [k for _, k in stack], "rest": m.group("rest") or "", "match": m})
    for n, row in enumerate(rows):
        end = len(lines)
        for later in rows[n + 1:]:
            if later["indent"] <= row["indent"]:
                end = later["i"]
                break
        # trailing blank/comment lines belong to the next block
        while end - 1 > row["i"] and not lines[end - 1].strip():
            end -= 1
        row["end"] = end
    return rows


def _set_in_text(text: str, path: list[str], value: Any) -> str:
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    rows = _yaml_lines("".join(lines))
    rendered = _yaml_scalar_text(value)
    for row in rows:
        if row["path"] == path:
            value_part, comment = _split_comment(row["rest"])
            has_children = row["end"] > row["i"] + 1 and any(
                ln.strip() and not ln.lstrip().startswith("#") for ln in lines[row["i"] + 1:row["end"]])
            if has_children or value_part.startswith(("&", "*", "|", ">")):
                raise _Unsupported(f"{'.'.join(path)} spans several lines")
            m = row["match"]
            body = lines[row["i"]].rstrip("\r\n")
            head = body[:m.start("rest")] if m.group("rest") is not None else body.rstrip() + " "
            gap = row["rest"][len(value_part):len(row["rest"]) - len(comment)] if comment else ""
            lines[row["i"]] = head + rendered + ((gap or " ") + comment if comment else "") + "\n"
            return "".join(lines)
    # Not present: append under the deepest existing parent, creating missing parents.
    parent = None
    for depth in range(len(path) - 1, 0, -1):
        parent = next((r for r in rows if r["path"] == path[:depth]), None)
        if parent is not None:
            break
    if parent is None:
        depth = 0
        insert_at, indent = len(lines), 0
    else:
        value_part, _ = _split_comment(parent["rest"])
        if value_part and value_part not in ("{}",):
            raise _Unsupported(f"{'.'.join(path[:depth])} is not a block mapping")
        if value_part == "{}":
            m = parent["match"]
            body = lines[parent["i"]].rstrip("\r\n")
            lines[parent["i"]] = body[:m.start("rest")].rstrip() + "\n"
        children = [r for r in rows if r["path"][:depth] == path[:depth] and len(r["path"]) == depth + 1]
        indent = children[0]["indent"] if children else parent["indent"] + 2
        insert_at = parent["end"]
    new_lines = []
    for d in range(depth, len(path) - 1):
        new_lines.append(" " * (indent + 2 * (d - depth)) + path[d] + ":\n")
    new_lines.append(" " * (indent + 2 * (len(path) - 1 - depth)) + path[-1] + ": " + rendered + "\n")
    lines[insert_at:insert_at] = new_lines
    return "".join(lines)


def _unset_in_text(text: str, path: list[str]) -> str:
    lines = text.splitlines(keepends=True)
    rows = _yaml_lines(text)
    row = next((r for r in rows if r["path"] == path), None)
    if row is None:
        return text
    del lines[row["i"]:row["end"]]
    result = "".join(lines)
    if len(path) > 1:
        rows = _yaml_lines(result)
        parent = next((r for r in rows if r["path"] == path[:-1]), None)
        if parent is not None and not any(r["path"][:len(path) - 1] == path[:-1] and len(r["path"]) >= len(path) for r in rows):
            if not _split_comment(parent["rest"])[0]:
                return _unset_in_text(result, path[:-1])
    return result


def _apply_to_mapping(data: dict, changes: dict[str, Any], unset: list[str]) -> dict:
    out = json.loads(json.dumps(data, default=str))
    for dotted, value in changes.items():
        cur = out
        parts = dotted.split(".")
        for p in parts[:-1]:
            if not isinstance(cur.get(p), dict):
                cur[p] = {}
            cur = cur[p]
        cur[parts[-1]] = value
    for dotted in unset:
        parts = dotted.split(".")
        chain = [out]
        for p in parts[:-1]:
            nxt = chain[-1].get(p) if isinstance(chain[-1], dict) else None
            if not isinstance(nxt, dict):
                break
            chain.append(nxt)
        else:
            chain[-1].pop(parts[-1], None)
            for depth in range(len(parts) - 1, 0, -1):
                if chain[depth] == {}:
                    chain[depth - 1].pop(parts[depth - 1], None)
    return out


_FIELD_PATHS_CACHE: dict[str, dict[str, Any]] = {}


def _field_index() -> dict[str, dict[str, Any]]:
    if not _FIELD_PATHS_CACHE:
        _FIELD_PATHS_CACHE.update({f["path"]: f for f in _flatten_model(Config)})
    return _FIELD_PATHS_CACHE


def apply_changes(text: str, changes: Any) -> tuple[str, bool]:
    """Apply visual-editor changes (``{"set": {path: value}, "unset": [path]}``) to ``config.yaml`` text. Edits lines
    in place so comments and order stay; falls back to a clean re-dump (``comments_kept=False``) when the file's
    layout is too unusual to edit safely. Returns ``(new text, comments_kept)``."""
    if not isinstance(changes, dict):
        raise ConfigManagerError("changes must be an object with 'set' and/or 'unset'", reason="invalid_changes")
    to_set = changes.get("set") or {}
    to_unset = changes.get("unset") or []
    if not isinstance(to_set, dict) or not isinstance(to_unset, list) or not all(isinstance(u, str) for u in to_unset):
        raise ConfigManagerError("'set' must be an object and 'unset' a list of setting names", reason="invalid_changes")
    index = _field_index()
    for path in list(to_set) + to_unset:
        f = index.get(path)
        if f is None:
            raise ConfigManagerError(f"unknown setting '{path}'", reason="unknown_setting")
        if f["kind"] == "complex":
            raise ConfigManagerError(f"'{path}' is edited in the raw config.yaml editor", reason="complex_setting")
        if f["secret"]:
            raise ConfigManagerError(f"'{path}' is a credential; set it under API keys (.env)", reason="secret_setting")
    for path, value in to_set.items():
        if not (value is None or isinstance(value, (str, int, float, bool)) or
                (isinstance(value, list) and all(isinstance(v, str) for v in value))):
            raise ConfigManagerError(f"'{path}' must be a plain value", reason="invalid_changes")
    try:
        data = yaml.safe_load(text) if text.strip() else {}
    except yaml.YAMLError:
        raise ConfigManagerError("config.yaml does not parse; fix it in the raw editor first", reason="unparseable") from None
    data = data or {}
    if not isinstance(data, dict):
        raise ConfigManagerError("config.yaml must be a mapping at the top level; fix it in the raw editor", reason="unparseable")
    expected = _apply_to_mapping(data, to_set, to_unset)
    try:
        new = text
        for path, value in to_set.items():
            new = _set_in_text(new, path.split("."), value)
        for path in to_unset:
            new = _unset_in_text(new, path.split("."))
        if json.loads(json.dumps(yaml.safe_load(new) or {}, default=str)) == expected:
            return new, True
    except (_Unsupported, yaml.YAMLError):
        pass
    header = "# Written by the reels-wiki Studio configuration manager. Secrets live in .env beside this file.\n"
    return header + yaml.safe_dump(expected, sort_keys=False, allow_unicode=True), False


# ---------------------------------------------------------------------------------------------- diff, change summary
def _masked_diff(file_id: str, old: str | None, new: str, label: str, names: tuple[str, str] = ("saved", "edited")) -> str:
    old_m = mask_text(file_id, old or "")[0] if old else ""
    new_m = mask_text(file_id, new)[0]
    if old_m is None or new_m is None:
        return "(diff hidden: a credential in this file could not be masked)"
    secrets = _secret_values(file_id, old) + _secret_values(file_id, new)
    diff = difflib.unified_diff(old_m.splitlines(keepends=True), new_m.splitlines(keepends=True),
                                fromfile=f"{label} ({names[0]})", tofile=f"{label} ({names[1]})", n=2)
    return _scrub("".join(diff), secrets)


def _flat(data: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict) and v:
                out.update(_flat(v, path))
            else:
                out[path] = v
    return out


def _changed_keys(file_id: str, old: str | None, new: str) -> list[dict[str, Any]]:
    if file_id == "env":
        a, b = _parse_env(old), _parse_env(new)
    else:
        try:
            a = _flat(yaml.safe_load(old or "") or {})
            b = _flat(yaml.safe_load(new) or {})
        except yaml.YAMLError:
            return []
    rows = []
    for key in sorted(set(a) | set(b)):
        if a.get(key) == b.get(key) and (key in a) == (key in b):
            continue
        secret = is_secret_name(key.rsplit(".", 1)[-1])
        change = "added" if key not in a else "removed" if key not in b else "changed"
        rows.append({"key": key, "change": change, "secret": secret,
                     "old": None if secret else _jsonable(a.get(key)), "new": None if secret else _jsonable(b.get(key))})
    return rows


def _apply_notes(file_id: str, changed: list[dict[str, Any]], *, reloadable: bool, environ: dict[str, str]) -> dict[str, Any]:
    """What it takes for a change to apply: a Studio reload, a full restart, or a change outside reels-wiki."""
    restart_keys: list[str] = []
    shadowed: list[str] = []
    if file_id == "env":
        for row in changed:
            key = row["key"]
            if key in _PROCESS_ONLY_ENV:
                restart_keys.append(key)
            # A value set outside the .env (shell, service manager) keeps winning after the edit.
            if row.get("from_shell"):
                shadowed.append(key)
    has = bool(changed)
    return {
        "reload_applies": reloadable and has and not restart_keys,
        "restart_required": has and (bool(restart_keys) or not reloadable),
        "restart_keys": restart_keys,
        "shadowed_by_environment": shadowed,
        "other_processes": "restart any running reels-sync serve, telegram or mcp process to pick up the change" if has else None,
    }


# ---------------------------------------------------------------------------------------------- read / preview
def read_file(paths: SetupPaths, file_id: Any) -> dict[str, Any]:
    mf = _file(paths, file_id)
    text = _read(mf)
    info = _file_info(mf)
    if text is None:
        return {**info, "text": "", "raw_available": True, "masked_keys": [], "validation": None,
                "sha256": None}
    masked, keys = mask_text(mf.id, text)
    validation = validate_env_text(text) if mf.id == "env" else validate_config_text(text, environ=_preview_environ(paths, None))
    return {**info, "sha256": _sha256_text(text), "text": masked, "raw_available": masked is not None,
            "raw_hint": None if masked is not None else "a credential in this file is written in a form the editor cannot "
                                                         "mask (block scalar or anchor); move it to .env or edit the file directly",
            "masked_keys": keys, "validation": validation}


def _preview_environ(paths: SetupPaths, new_env_text: str | None) -> dict[str, str]:
    old_text = None
    try:
        old_text = _read(managed_files(paths)["env"])
    except ConfigManagerError:
        pass
    if new_env_text is None:
        return effective_environ(_parse_env(old_text), _parse_env(old_text))
    return effective_environ(_parse_env(old_text), _parse_env(new_env_text))


def _candidate(paths: SetupPaths, mf: ManagedFile, body: dict[str, Any]) -> tuple[str | None, str, bool]:
    """(current text, new unmasked text, comments kept) for a preview or save request."""
    current = _read(mf)
    if "changes" in body and body.get("changes") is not None:
        if mf.id != "config":
            raise ConfigManagerError("visual changes apply to config.yaml only", reason="invalid_changes")
        new, kept = apply_changes(current or "", body["changes"])
        return current, new, kept
    text = body.get("text")
    if not isinstance(text, str):
        raise ConfigManagerError("send 'text' (raw editor) or 'changes' (visual editor)", reason="invalid_request")
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise ConfigManagerError(f"larger than {MAX_FILE_BYTES // 1024} KB", reason="too_large")
    if "\x00" in text:
        raise ConfigManagerError("contains a NUL byte", reason="invalid_request")
    text = text.replace("\r\n", "\n")
    if text and not text.endswith("\n"):
        text += "\n"
    return current, unmask_text(mf.id, text, current), True


def preview(paths: SetupPaths, body: dict[str, Any], *, reloadable: bool = False) -> dict[str, Any]:
    """Validate an edit and show its diff without writing anything."""
    mf = _file(paths, body.get("file"))
    current, new, kept = _candidate(paths, mf, body)
    if mf.id == "env":
        validation = validate_env_text(new)
        # The env edit must also keep config.yaml valid (TELEGRAM_ALLOWED_CHAT_ID, REELS_WIKI_* overrides).
        cfg_text = _read(managed_files(paths)["config"])
        if cfg_text is not None and validation["ok"]:
            cfg_check = validate_config_text(cfg_text, environ=_preview_environ(paths, new))
            for e in cfg_check["errors"]:
                validation["errors"].append({**e, "message": "with this .env, config.yaml fails: " + e["message"]})
            validation["ok"] = not validation["errors"]
        environ = _preview_environ(paths, new)
    else:
        environ = _preview_environ(paths, None)
        validation = validate_config_text(new, environ=environ)
    changed = _changed_keys(mf.id, current, new)
    if mf.id == "env":
        old_vals = _parse_env(current)
        for row in changed:
            shell = os.environ.get(row["key"])
            row["from_shell"] = shell is not None and shell != old_vals.get(row["key"])
    return {
        "file": mf.id, "path": str(mf.path), "exists": current is not None, "current_sha256": _sha256_text(current),
        "changed": bool(changed) or (current or "") != new, "changes": changed, "diff": _masked_diff(mf.id, current, new, mf.label),
        "validation": validation, "comments_kept": kept, "apply": _apply_notes(mf.id, changed, reloadable=reloadable, environ=environ),
        "text": mask_text(mf.id, new)[0] if not kept else None,
    }


# ---------------------------------------------------------------------------------------------- history
def _history_dir(paths: SetupPaths) -> Path:
    return paths.config_path.parent / HISTORY_DIR


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _write_private(path: Path, text: str, mode: int = 0o600) -> None:
    atomic_write_text(path, text)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _ensure_history_dir(paths: SetupPaths) -> Path:
    d = _history_dir(paths)
    if d.is_symlink():
        raise ConfigRefused("the configuration history folder is a symbolic link", reason="symlink")
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _backup_current(paths: SetupPaths, mf: ManagedFile, text: str, *, reason: str, source: str) -> dict[str, Any]:
    d = _ensure_history_dir(paths)
    sha = _sha256_text(text) or ""
    vid = f"{_stamp()}-{mf.id}-{sha[:8]}"
    _write_private(d / f"{vid}.bak", text)
    entry = {"id": vid, "file": mf.id, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "sha256": sha, "size": len(text.encode("utf-8")), "reason": reason, "source": source}
    index = d / HISTORY_INDEX
    with open(index, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    try:
        os.chmod(index, 0o600)
    except OSError:
        pass
    _prune(paths, mf.id)
    return entry


def _index_entries(paths: SetupPaths) -> list[dict[str, Any]]:
    index = _history_dir(paths) / HISTORY_INDEX
    if not index.is_file() or index.is_symlink():
        return []
    out = []
    for line in index.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(e, dict) and isinstance(e.get("id"), str) and _VERSION_ID_RE.fullmatch(e["id"]) and e.get("file") in FILE_IDS:
            out.append(e)
    return out


def _prune(paths: SetupPaths, file_id: str) -> None:
    entries = _index_entries(paths)
    mine = [e for e in entries if e["file"] == file_id]
    drop = {e["id"] for e in mine[:-HISTORY_KEEP]} if len(mine) > HISTORY_KEEP else set()
    if not drop:
        return
    for vid in drop:
        try:
            (_history_dir(paths) / f"{vid}.bak").unlink()
        except OSError:
            pass
    keep = [json.dumps(e) for e in entries if e["id"] not in drop]
    _write_private(_history_dir(paths) / HISTORY_INDEX, "\n".join(keep) + "\n")


def _legacy_backups(paths: SetupPaths, file_id: str) -> list[dict[str, Any]]:
    """Backups the setup wizard (``config.yaml.bak-<stamp>``) wrote beside the file."""
    mf = managed_files(paths)[file_id]
    out = []
    for p in sorted(mf.path.parent.glob(f"{mf.path.name}.bak-*")):
        vid = f"legacy:{p.name}"
        if not _VERSION_ID_RE.fullmatch(vid) or p.is_symlink() or not p.is_file():
            continue
        st = p.stat()
        created = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds")
        out.append({"id": vid, "file": file_id, "created_at": created,
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "size": st.st_size, "reason": "setup wizard backup",
                    "source": "setup-wizard"})
    return out


def history(paths: SetupPaths, file_id: Any) -> dict[str, Any]:
    mf = _file(paths, file_id)
    versions = [e for e in _index_entries(paths) if e["file"] == mf.id and (_history_dir(paths) / f"{e['id']}.bak").is_file()]
    versions += _legacy_backups(paths, mf.id)
    versions.sort(key=lambda e: e["created_at"], reverse=True)
    current = _read(mf)
    cur_sha = _sha256_text(current)
    for v in versions:
        v["matches_current"] = v["sha256"] == cur_sha
    return {"file": mf.id, "path": str(mf.path), "current_sha256": cur_sha, "history_dir": str(_history_dir(paths)),
            "versions": versions, "keep": HISTORY_KEEP}


def _version_path(paths: SetupPaths, version_id: Any) -> tuple[ManagedFile, Path]:
    if not isinstance(version_id, str) or not _VERSION_ID_RE.fullmatch(version_id):
        raise ConfigManagerError("unknown version id", reason="invalid_version")
    if version_id.startswith("legacy:"):
        name = version_id[len("legacy:"):]
        file_id = "config" if name.startswith("config.yaml") else "env"
        mf = managed_files(paths)[file_id]
        if not name.startswith(mf.path.name + ".bak-"):
            raise ConfigNotFound("unknown version", reason="not_found")
        p = mf.path.parent / name
    else:
        file_id = version_id.split("-")[1]
        mf = managed_files(paths)[file_id]
        p = _history_dir(paths) / f"{version_id}.bak"
    # Belt and braces: the id regex already excludes separators.
    if p.resolve().parent not in (mf.path.parent.resolve(), _history_dir(paths).resolve()):
        raise ConfigManagerError("unknown version id", reason="invalid_version")
    if p.is_symlink() or not p.is_file():
        raise ConfigNotFound("that version no longer exists", reason="not_found")
    return mf, p


def version_diff(paths: SetupPaths, version_id: Any) -> dict[str, Any]:
    """Masked diff from the current file to a stored version (what a rollback would change)."""
    mf, p = _version_path(paths, version_id)
    old = p.read_text(encoding="utf-8", errors="replace")
    current = _read(mf)
    out = {"file": mf.id, "version": version_id, "current_sha256": _sha256_text(current),
           "diff": _masked_diff(mf.id, current, old, mf.label, ("current", "this version")),
           "changes": _changed_keys(mf.id, current, old)}
    out["validation"] = validate_env_text(old) if mf.id == "env" else validate_config_text(old, environ=_preview_environ(paths, None))
    return out


# ---------------------------------------------------------------------------------------------- write
def _check_preconditions(mf: ManagedFile, current: str | None, expected_sha: Any, confirm: Any) -> None:
    cur_sha = _sha256_text(current)
    if current is not None:
        if confirm is not True:
            raise ConfigConflict(f"{mf.label} exists; confirm to replace it (a backup is kept)", reason="confirm_required",
                                 current_sha256=cur_sha)
        if expected_sha != cur_sha:
            raise ConfigConflict(f"{mf.label} changed since the editor read it; reload and review again", reason="changed",
                                 current_sha256=cur_sha)
    elif expected_sha not in (None, ""):
        raise ConfigConflict(f"{mf.label} was removed since the editor read it", reason="changed", current_sha256=None)


def _write(paths: SetupPaths, mf: ManagedFile, current: str | None, new: str, *, source: str, reason: str) -> dict[str, Any]:
    backup = _backup_current(paths, mf, current, reason=reason, source=source) if current is not None else None
    mode = 0o600
    if mf.id == "config" and mf.path.is_file():
        mode = stat.S_IMODE(mf.path.stat().st_mode) & ~0o022  # keep it, but never group/other writable
    _write_private(mf.path, new, mode)
    logger.info("configuration manager wrote %s (%s, sha256 %s, backup %s)", mf.label, source,
                (_sha256_text(new) or "")[:12], backup["id"] if backup else "none: new file")
    return {"backup": backup, "sha256": _sha256_text(new)}


def _sync_process_env(old_text: str | None, new_text: str) -> dict[str, list[str]]:
    """Make this process see a saved ``.env`` the way a fresh start would (only for values that came from it)."""
    old, new = _parse_env(old_text), _parse_env(new_text)
    applied, shadowed = [], []
    for key in sorted(set(old) | set(new)):
        if old.get(key) == new.get(key):
            continue
        shell = os.environ.get(key)
        if shell is not None and shell != old.get(key):
            shadowed.append(key)
            continue
        if key in new:
            os.environ[key] = new[key]
        else:
            os.environ.pop(key, None)
        applied.append(key)
    return {"applied": applied, "shadowed_by_environment": shadowed}


def save(paths: SetupPaths, body: dict[str, Any], *, reloadable: bool = False) -> dict[str, Any]:
    """Write an edit after validation, with confirmation, sha check and a backup."""
    mf = _file(paths, body.get("file"))
    with _exclusive(paths):
        current, new, kept = _candidate(paths, mf, body)
        _check_preconditions(mf, current, body.get("expected_sha256"), body.get("confirm"))
        result = preview(paths, body, reloadable=reloadable)
        if not result["validation"]["ok"]:
            raise ConfigManagerError("the edit does not validate; nothing was written", reason="invalid",
                                     validation=result["validation"])
        if current is not None and current == new:
            return {**result, "written": False, "backup": None, "sha256": _sha256_text(current)}
        source = "studio-visual" if body.get("changes") else "studio-raw"
        written = _write(paths, mf, current, new, source=source, reason="before-save")
        env_sync = _sync_process_env(current, new) if mf.id == "env" else None
    return {**result, "written": True, **written, "env": env_sync}


def set_secret(paths: SetupPaths, body: dict[str, Any], *, reloadable: bool = False) -> dict[str, Any]:
    """Set or remove one credential in ``.env``, keeping every other line. The value is never returned."""
    key = body.get("key")
    if not isinstance(key, str) or not _ENV_KEY_RE.fullmatch(key) or key != key.upper():
        raise ConfigManagerError("key must be an UPPER_CASE environment variable name", reason="invalid_key")
    if not (is_secret_name(key) or key in KNOWN_ENV):
        raise ConfigManagerError(f"{key} is not a credential name (…_API_KEY, …_TOKEN, …_SECRET); edit it in the .env editor",
                                 reason="not_secret")
    value = body.get("value")
    remove = value is None
    if not remove:
        if not isinstance(value, str) or not value.strip():
            raise ConfigManagerError("value must be a non-empty string, or null to remove the key", reason="invalid_value")
        value = value.strip()
        if key == "TELEGRAM_ALLOWED_CHAT_ID":
            if not re.fullmatch(r"-?\d{1,20}", value):
                raise ConfigManagerError("must be a whole number", reason="invalid_value")
        elif not _SECRET_VALUE_RE.fullmatch(value):
            raise ConfigManagerError("does not look like a key (letters, digits and - _ . : / + = only)", reason="invalid_value")
    mf = managed_files(paths)["env"]
    with _exclusive(paths):
        current = _read(mf)
        _check_preconditions(mf, current, body.get("expected_sha256"), True if current is None else body.get("confirm"))
        lines = (current or "").splitlines()
        out, done = [], False
        for line in lines:
            m = _ENV_LINE_RE.match(line)
            if m and m.group(2) == key:
                if not remove and not done:
                    out.append(f"{m.group(1)}{key}={value}")
                done = True
                continue
            out.append(line)
        if not remove and not done:
            out.append(f"{key}={value}")
        new = "\n".join(out) + ("\n" if out else "")
        if current == new or (current is None and remove):
            return {"written": False, "key": key, "set": not remove, "sha256": _sha256_text(current)}
        written = _write(paths, mf, current, new, source="studio-secret", reason="before-save")
        env_sync = _sync_process_env(current, new)
    changed = [{"key": key, "change": "removed" if remove else "changed", "secret": True, "old": None, "new": None}]
    return {"written": True, "key": key, "set": not remove, **written, "env": env_sync,
            "apply": _apply_notes("env", changed, reloadable=reloadable, environ=dict(os.environ))}


def rollback(paths: SetupPaths, body: dict[str, Any], *, reloadable: bool = False) -> dict[str, Any]:
    """Restore a stored version. The current file is backed up first, so a rollback can itself be rolled back."""
    mf, p = _version_path(paths, body.get("version"))
    with _exclusive(paths):
        current = _read(mf)
        _check_preconditions(mf, current, body.get("expected_sha256"), body.get("confirm"))
        old = p.read_text(encoding="utf-8", errors="replace")
        validation = validate_env_text(old) if mf.id == "env" else validate_config_text(old, environ=_preview_environ(paths, None))
        if not validation["ok"] and body.get("allow_invalid") is not True:
            raise ConfigManagerError("that version does not validate today; send allow_invalid to restore it anyway",
                                     reason="invalid", validation=validation)
        changed = _changed_keys(mf.id, current, old)
        if current == old:
            return {"written": False, "file": mf.id, "version": body.get("version"), "sha256": _sha256_text(current)}
        written = _write(paths, mf, current, old, source="studio-rollback", reason="before-rollback")
        env_sync = _sync_process_env(current, old) if mf.id == "env" else None
    return {"written": True, "file": mf.id, "version": body.get("version"), **written, "env": env_sync, "validation": validation,
            "apply": _apply_notes(mf.id, changed, reloadable=reloadable, environ=dict(os.environ))}


# ---------------------------------------------------------------------------------------------- environment, conflicts
def _env_refs(config_text: str | None) -> set[str]:
    """Variable names referenced by ``*_env`` settings (e.g. ``ai.providers.x.api_key_env``)."""
    try:
        data = yaml.safe_load(config_text or "") or {}
    except yaml.YAMLError:
        return set()
    refs = set()
    for path, value in _flat(data).items():
        if path.rsplit(".", 1)[-1].endswith("_env") and isinstance(value, str) and _ENV_KEY_RE.fullmatch(value):
            refs.add(value)
    return refs


def environment(paths: SetupPaths) -> dict[str, Any]:
    """Variables that matter to reels-wiki, where each value comes from, and whether it is set. Credential values
    are never returned; other values are."""
    files = managed_files(paths)
    env_text = _read(files["env"])
    cfg_text = _read(files["config"])
    in_file = _parse_env(env_text)
    shadow_path = _shadow_env_file(paths)
    shadow = dict(dotenv_values(shadow_path)) if shadow_path else {}
    refs = _env_refs(cfg_text)
    names = set(KNOWN_ENV) | set(in_file) | refs | {k for k in os.environ if k.startswith("REELS_WIKI_")}
    rows = []
    for key in sorted(names):
        secret = is_secret_name(key)
        file_val = in_file.get(key)
        proc_val = os.environ.get(key)
        shadow_val = shadow.get(key)
        if proc_val is not None and file_val is not None and proc_val != file_val:
            source = "environment (overrides .env)" if shadow_val != proc_val else "working-directory .env"
        elif proc_val is not None and file_val is not None:
            source = ".env"
        elif proc_val is not None:
            source = "working-directory .env" if shadow_val is not None and shadow_val == proc_val else "environment"
        elif file_val is not None:
            source = ".env (not loaded yet)"
        else:
            source = None
        effective = proc_val if proc_val is not None else file_val
        row = {
            "key": key, "secret": secret,
            "purpose": KNOWN_ENV.get(key) or ("referenced by config.yaml" if key in refs else None),
            "in_env_file": file_val is not None, "in_process": proc_val is not None, "source": source,
            "set": bool(effective and effective.strip() and not is_placeholder_secret(effective)),
            "placeholder": bool(effective and is_placeholder_secret(effective)),
            "differs": proc_val is not None and file_val is not None and proc_val != file_val,
            "editable": True, "restart_only": key in _PROCESS_ONLY_ENV,
        }
        if not secret:
            row["file_value"] = file_val
            row["process_value"] = proc_val
        rows.append(row)
    return {"env_path": str(paths.env_path), "shadow_env_path": str(shadow_path) if shadow_path else None, "variables": rows,
            "mask": MASK}


def _norm(v: Any) -> Any:
    if isinstance(v, str):
        p = Path(v).expanduser()
        if p.is_absolute():
            return str(p.resolve(strict=False))
    return v


def conflicts(paths: SetupPaths, runtime: Config | None) -> dict[str, Any]:
    """Places where config.yaml, .env, the process environment and the running server disagree."""
    files = managed_files(paths)
    out: list[dict[str, Any]] = []
    cfg_text = _read(files["config"])
    env_text = _read(files["env"])
    in_file = _parse_env(env_text)
    try:
        data = yaml.safe_load(cfg_text or "") or {}
    except yaml.YAMLError:
        data = {}
    data = data if isinstance(data, dict) else {}

    # 1. Which config.yaml is loaded.
    candidates = [p for p in _candidate_paths(None) if p.is_file()]
    if candidates and candidates[0].absolute() != paths.config_path.absolute():
        out.append({"kind": "config_shadowed", "severity": "error", "key": "config.yaml",
                    "message": f"{candidates[0]} is loaded before the file this editor manages ({paths.config_path})",
                    "fix": "remove or rename the other file, or start reels-sync with --config pointing to the one you edit"})
    for extra in candidates[1:]:
        if extra.absolute() != paths.config_path.absolute():
            out.append({"kind": "config_ignored", "severity": "info", "key": "config.yaml",
                        "message": f"{extra} exists but is not loaded", "fix": "delete it if it is stale"})
    # 2. Environment variables that replace YAML settings.
    for field, var in ENV_OVERRIDES.items():
        env_val = os.environ.get(var) or in_file.get(var)
        if env_val and data.get(field) and _norm(env_val) != _norm(str(data[field])):
            out.append({"kind": "env_overrides_yaml", "severity": "warning", "key": field,
                        "message": f"{var} ({env_val}) replaces {field} in config.yaml ({data[field]})",
                        "fix": f"remove {var} or {field} so only one says where the data lives"})
    for field, var in ENV_SECRETS.items():
        yaml_val = data.get(field)
        env_val = os.environ.get(var) or in_file.get(var)
        if yaml_val and env_val and not is_placeholder_secret(env_val):
            same = "same value" if str(yaml_val) == env_val else "different values"
            out.append({"kind": "secret_in_both", "severity": "warning", "key": field,
                        "message": f"{field} is in config.yaml and {var} is in the environment ({same}); {var} wins",
                        "fix": f"delete {field} from config.yaml"})
    # 3. .env values hidden by the process environment (load_dotenv never overrides it).
    for key, file_val in sorted(in_file.items()):
        proc = os.environ.get(key)
        if proc is not None and proc != file_val:
            out.append({"kind": "env_file_shadowed", "severity": "warning", "key": key,
                        "message": f"{key} in .env differs from the value this process has; the process value wins"
                                   + ("" if is_secret_name(key) else f" ({proc})"),
                        "fix": f"unset {key} in the shell or service that starts reels-sync, then restart it"})
    shadow_path = _shadow_env_file(paths)
    if shadow_path:
        shadow = {k: v for k, v in dotenv_values(shadow_path).items() if v is not None}
        for key in sorted(set(shadow) & set(in_file)):
            if shadow[key] != in_file[key]:
                out.append({"kind": "env_file_duplicate", "severity": "warning", "key": key,
                            "message": f"{key} is also in {shadow_path}, which is loaded first and wins",
                            "fix": f"remove {key} from one of the two .env files"})
    # 4. Running server vs. what the files say now.
    pending: list[dict[str, Any]] = []
    if runtime is not None and cfg_text is not None:
        try:
            merged = apply_env_overrides(data, environ=effective_environ(in_file, in_file))
            if not merged.get("vault_path") and merged.get("library_path"):
                merged["vault_path"] = merged["library_path"]
            file_cfg = Config.model_validate(merged)
        except (ConfigError, ValidationError):
            file_cfg = None
        if file_cfg is not None:
            a = _flat(runtime.model_dump(mode="json", exclude=set(ENV_SECRETS)))
            b = _flat(file_cfg.model_dump(mode="json", exclude=set(ENV_SECRETS)))
            for key in sorted(set(a) | set(b)):
                if key.rsplit(".", 1)[-1] in _HIDDEN_FIELDS or is_secret_name(key.rsplit(".", 1)[-1]):
                    if a.get(key) != b.get(key):
                        pending.append({"key": key, "secret": True})
                    continue
                if a.get(key) != b.get(key) and not (key == "vault_path" and not runtime.has_vault):
                    pending.append({"key": key, "secret": False, "runtime": a.get(key), "file": b.get(key)})
            for field, var in ENV_SECRETS.items():
                if bool(getattr(runtime, field)) != bool(getattr(file_cfg, field)) or getattr(runtime, field) != getattr(file_cfg, field):
                    pending.append({"key": var, "secret": True})
        if pending:
            out.append({"kind": "runtime_stale", "severity": "info", "key": "runtime",
                        "message": f"the running server uses older values for {len(pending)} setting(s)",
                        "fix": "reload the Studio (or restart the server) to apply them"})
    return {"conflicts": out, "pending": pending, "count": len(out)}


# ---------------------------------------------------------------------------------------------- state
def state(paths: SetupPaths, runtime: Config | None) -> dict[str, Any]:
    files = managed_files(paths)
    infos = [_file_info(mf) for mf in files.values()]
    hist = _index_entries(paths)
    return {"files": infos, "history_dir": str(_history_dir(paths)), "history_count": len(hist),
            "conflicts": conflicts(paths, runtime)}


__all__ = [
    "FILE_IDS", "MASK", "ConfigConflict", "ConfigManagerError", "ConfigNotFound", "ConfigRefused", "apply_changes",
    "conflicts", "environment", "history", "mask_text", "preview", "read_file", "rollback", "save", "schema_view",
    "set_secret", "state", "unmask_text", "validate_config_text", "validate_env_text", "version_diff",
]
