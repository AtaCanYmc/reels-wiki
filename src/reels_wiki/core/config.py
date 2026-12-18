"""YAML + .env configuration loader with validation."""
from __future__ import annotations

import os
import re
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml
from dotenv import find_dotenv, load_dotenv
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator, model_validator

from .ai_config import AIConfig

CONFIG_SCHEMA_VERSION = 1
DEPRECATED_CONFIG_KEYS: dict[str, str] = {}


class ConfigError(RuntimeError):
    """Raised for missing/invalid configuration or secrets."""


class ExtractionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["fast", "balanced", "deep", "offline", "custom"] = "balanced"
    min_caption_chars: int = Field(150, ge=0)
    min_transcript_chars: int = Field(40, ge=0)
    enable_whisper_fallback: bool = True
    whisper_provider: Literal["groq", "local"] = "groq"
    groq_whisper_model: str = "whisper-large-v3-turbo"
    local_whisper_model: str = "small"
    whisper_language: str | None = None
    enable_vision_fallback: bool = True
    vision_frames: int = Field(4, ge=1, le=12)
    vision_model: str = "gemini-2.5-flash"
    cookies_file: Path | None = None
    cookies_from_browser: str | None = None
    ffmpeg_path: str = "ffmpeg"
    # EV-1: keep subtitle cue and Whisper segment times as timed evidence. Off by default for one release.
    timed_segments: bool = False

    @field_validator("cookies_file")
    @classmethod
    def _expand_cookies(cls, v: Path | None) -> Path | None:
        return v.expanduser() if v else v


class SynthesisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["groq", "gemini", "ollama"] = "groq"
    groq_model: str = "openai/gpt-oss-120b"
    gemini_model: str = "gemini-2.5-flash"
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "llama3.1:8b"
    ollama_api_key: str = "ollama"
    fallback_provider: Literal["groq", "gemini", "ollama"] | None = None
    max_retries: int = Field(3, ge=1, le=8)
    temperature: float = Field(0.2, ge=0, le=2)
    max_input_chars: int = Field(12000, ge=1000)
    folder_prompts: dict[str, str] = Field(default_factory=dict)
    # "atomic" is today's note prompt; "knowledge" is the evidence-id contract (KN-1). Atomic stays the
    # default until the library MVP gate.
    contract: Literal["atomic", "knowledge"] = "atomic"


class QueueConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Fenced leases, heartbeats and retry scheduling (RW-201/RW-202). Off by default for one release.
    fencing: bool = False
    lease_ttl_seconds: int = Field(120, ge=10, le=3600)
    heartbeat_seconds: int = Field(40, ge=1, le=1200)

    @model_validator(mode="after")
    def _heartbeat_below_ttl(self) -> "QueueConfig":
        if self.heartbeat_seconds * 2 > self.lease_ttl_seconds:
            raise ValueError("queue.heartbeat_seconds must be at most half of queue.lease_ttl_seconds")
        return self


class ArtifactsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # AR-3: 2 writes today's format; 3 writes Artifact V3 and keeps a pre-V3 copy under sources/reels/.versions/.
    write_version: Literal[2, 3] = 2


class LibraryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # LB-1: dual-write artifacts and evidence to <library_root>/sources/library.sqlite. Off by default for one release.
    enabled: bool = False


class HttpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Studio S4: the /v1 write routes (capture, background tasks, requeue) are off unless this is true. They also
    # need the API token and refuse any non-loopback Origin, so a browser extension cannot call them.
    write_api: bool = False
    # Studio configuration manager (/v1/config/*). local: loopback clients with the API token only. remote: any
    # client with the token (the server must be bound beyond loopback, which already requires REELS_WIKI_HTTP_TOKEN).
    # off: the routes answer 404. Saving also needs write_api (or the setup wizard's --setup mode).
    config_editor: Literal["local", "remote", "off"] = Field(
        "local", description="Who may use the Studio configuration manager: local, remote (with the token) or off.")


class McpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # AR-7: the MCP server exposes read-only tools unless this is true. Write tools (enqueue, import, process,
    # reprocess) act on the configured library and vault only; no tool takes a per-call vault_path.
    write_tools: bool = False


class MockConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Studio S3: run the pipeline on fixture artifacts with a canned provider. Nothing is downloaded, no model
    # API is called, fallback providers are ignored and any non-loopback connection fails the run.
    enabled: bool = False
    # Folder of artifact JSON files named <shortcode>.json; bundled synthetic fixtures are used when unset.
    fixtures_path: Path | None = None

    @field_validator("fixtures_path")
    @classmethod
    def _expand_fixtures(cls, v: Path | None) -> Path | None:
        return v.expanduser() if v else v


class ModelPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Studio S8: USD per million tokens. Only synthesis calls report token counts, so only they are priced.
    input_usd_per_mtok: float = Field(0.0, ge=0)
    output_usd_per_mtok: float = Field(0.0, ge=0)


def run_cost_micros(pricing: dict[str, ModelPrice], provider: str | None, model: str | None,
                    tokens_in: int, tokens_out: int) -> int:
    """Cost of one run in micro-dollars. Looked up as ``provider:model``, then ``model``, then ``provider``;
    zero when no entry matches, so an unpriced run never shows a made-up cost."""
    keys = [f"{provider}:{model}" if provider and model else None, model, provider]
    price = next((pricing[k] for k in keys if k and k in pricing), None)
    if price is None:
        return 0
    # tokens * USD per 1e6 tokens * 1e6 micro-dollars per USD = tokens * USD-per-Mtok
    return round(tokens_in * price.input_usd_per_mtok + tokens_out * price.output_usd_per_mtok)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    # Root of the Obsidian vault that Markdown notes are written to. Optional when library_path is set:
    # capture and queue commands then work without a vault (AR-1).
    vault_path: Path
    # Root of the local library: queue, artifacts and indexes under sources/ and inbox/. Defaults to vault_path.
    library_path: Path | None = None
    template_path: Path | None = None
    allowed_folders: list[str] | None = None
    default_folder: str | None = None
    delay_seconds: float = Field(2.0, ge=0)
    enable_backlinks: bool = False
    http_access_logs: bool = True
    extraction: ExtractionConfig = Field(default_factory=lambda: ExtractionConfig())
    synthesis: SynthesisConfig = Field(default_factory=lambda: SynthesisConfig())
    queue: QueueConfig = Field(default_factory=lambda: QueueConfig())
    artifacts: ArtifactsConfig = Field(default_factory=lambda: ArtifactsConfig())
    library: LibraryConfig = Field(default_factory=lambda: LibraryConfig())
    http: HttpConfig = Field(default_factory=lambda: HttpConfig())
    mcp: McpConfig = Field(default_factory=lambda: McpConfig())
    mock: MockConfig = Field(default_factory=lambda: MockConfig())
    # Studio S8: per-model token prices for run cost. Empty means every run costs 0.
    pricing: dict[str, ModelPrice] = Field(default_factory=dict)
    # BYOK: named provider connections and per-task model routing. Empty keeps the synthesis.* / extraction.* behaviour.
    ai: AIConfig = Field(default_factory=lambda: AIConfig(), description="Provider-independent AI providers and per-task models.")

    # Secrets: populated from the environment / .env, never required in YAML.
    groq_api_key: str | None = Field(default=None, repr=False)
    gemini_api_key: str | None = Field(default=None, repr=False)
    telegram_bot_token: str | None = Field(default=None, repr=False)
    telegram_allowed_chat_id: int | None = None

    @field_validator("allowed_folders", mode="before")
    @classmethod
    def _coerce_allowed_folders(cls, v: object) -> object:
        if isinstance(v, str):
            parts = [p.strip() for p in v.split(",") if p.strip()]
            return parts or None
        return v

    @field_validator("vault_path")
    @classmethod
    def _expand_vault(cls, v: Path) -> Path:
        return v.expanduser().resolve()

    @field_validator("library_path")
    @classmethod
    def _expand_library(cls, v: Path | None) -> Path | None:
        return v.expanduser().resolve() if v else v

    _vault_configured: bool = PrivateAttr(default=True)

    @property
    def library_root(self) -> Path:
        """Where capture and processing data live (``sources/``, ``inbox/``). Defaults to the vault root."""
        return self.library_path or self.vault_path

    @property
    def has_vault(self) -> bool:
        """``False`` when only ``library_path`` was configured, so there is no vault to write notes to."""
        return self._vault_configured

    def require_vault(self, what: str) -> Path:
        if not self._vault_configured:
            raise ConfigError(f"{what} writes or reads Obsidian notes and needs vault_path (only library_path is set)")
        return self.vault_path

    @field_validator("template_path")
    @classmethod
    def _expand_template(cls, v: Path | None) -> Path | None:
        return v.expanduser().resolve() if v else v

    def require_key(self, provider: str) -> str:
        if provider == "mock":
            return "mock"
        if provider == "ollama":
            return self.synthesis.ollama_api_key
        key = {"groq": self.groq_api_key, "gemini": self.gemini_api_key}.get(provider)
        if not key:
            env = {"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY"}[provider]
            raise ConfigError(f"{env} is not set (add it to .env or the environment)")
        return key


def _candidate_paths(explicit: Path | None) -> list[Path]:
    out: list[Path] = []
    if explicit:
        out.append(Path(explicit).expanduser())
    if os.environ.get("REELS_WIKI_CONFIG"):
        out.append(Path(os.environ["REELS_WIKI_CONFIG"]).expanduser())
    out.append(Path.cwd() / "config.yaml")
    out.append(Path.home() / ".config" / "reels-wiki" / "config.yaml")
    return out


def config_target_path(explicit: Path | str | None = None) -> Path:
    """Where a setup tool should write ``config.yaml``: the file ``load_config`` would read if one exists, else the
    explicit path, ``$REELS_WIKI_CONFIG`` or the per-user ``~/.config/reels-wiki/config.yaml``."""
    candidates = _candidate_paths(Path(explicit) if explicit else None)
    for cand in candidates:
        if cand.is_file():
            return cand
    if explicit:
        return Path(explicit).expanduser()
    if os.environ.get("REELS_WIKI_CONFIG"):
        return Path(os.environ["REELS_WIKI_CONFIG"]).expanduser()
    return Path.home() / ".config" / "reels-wiki" / "config.yaml"


# ``reels-sync init`` writes these stand-ins for keys the user skipped; they are not credentials.
# The suffix is checked with ``endswith`` so the pattern has no ambiguous repetition (no ReDoS).
_PLACEHOLDER_SECRET_RE = re.compile(r"your_[a-z0-9_]*")


def is_placeholder_secret(value: str | None) -> bool:
    if not value:
        return False
    text = str(value).strip().lower()
    return bool(_PLACEHOLDER_SECRET_RE.fullmatch(text)) and text.endswith(("key", "token"))


def _has_dotted_key(data: dict, dotted: str) -> bool:
    cur: object = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def _warn_deprecated_keys(data: dict) -> None:
    for key, hint in DEPRECATED_CONFIG_KEYS.items():
        if _has_dotted_key(data, key):
            warnings.warn(
                f"Config key '{key}' is deprecated and will be removed in a future release: {hint}",
                DeprecationWarning,
                stacklevel=3,
            )


def validate_config_mapping(data: dict) -> Config:
    """Validate a config mapping as ``load_config`` does once YAML and environment are merged. Without
    ``vault_path`` the library path stands in for it and ``Config.has_vault`` is ``False`` (AR-1)."""
    data = dict(data)
    vault, library = data.get("vault_path"), data.get("library_path")
    if not vault:
        if not library:
            raise ConfigError(
                "No vault or library configured: set vault_path or library_path in config.yaml, "
                "REELS_WIKI_VAULT or REELS_WIKI_LIBRARY, or pass --vault"
            )
        data["vault_path"] = str(library)  # placeholder only; vault commands refuse to run
    try:
        _warn_deprecated_keys(data)
        cfg = Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration:\n{exc}") from exc
    cfg._vault_configured = bool(vault)
    return cfg


# Environment variables that replace a YAML setting (``ENV_OVERRIDES``) or fill a secret that YAML may omit.
ENV_OVERRIDES: dict[str, str] = {"vault_path": "REELS_WIKI_VAULT", "library_path": "REELS_WIKI_LIBRARY"}
ENV_SECRETS: dict[str, str] = {
    "groq_api_key": "GROQ_API_KEY",
    "gemini_api_key": "GEMINI_API_KEY",
    "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
}


def apply_env_overrides(data: dict, *, vault_override: Path | str | None = None,
                        environ: Mapping[str, str] | None = None) -> dict:
    """Merge environment values into a parsed YAML mapping the way ``load_config`` does. ``environ`` defaults to
    ``os.environ``; the Studio configuration manager passes a candidate environment to preview an edit."""
    env = os.environ if environ is None else environ
    data = dict(data)
    vault = vault_override or env.get("REELS_WIKI_VAULT") or data.get("vault_path")
    library = env.get("REELS_WIKI_LIBRARY") or data.get("library_path")
    if library:
        data["library_path"] = str(library)
    if vault:
        data["vault_path"] = str(vault)
    else:
        data.pop("vault_path", None)
    for key, var in ENV_SECRETS.items():
        if env.get(var) and not is_placeholder_secret(env[var]):
            data[key] = env[var]
    chat = (env.get("TELEGRAM_ALLOWED_CHAT_ID") or "").strip()
    if chat:
        try:
            data["telegram_allowed_chat_id"] = int(chat)
        except ValueError as exc:
            raise ConfigError("TELEGRAM_ALLOWED_CHAT_ID must be an integer") from exc
    return data


def load_config(
    path: Path | str | None = None,
    *,
    vault_override: Path | str | None = None,
    require_vault: bool = True,
) -> Config:
    """Load config from YAML (first of: explicit path, $REELS_WIKI_CONFIG, ./config.yaml, ~/.config/...) + env."""
    load_dotenv(find_dotenv(usecwd=True), override=False)

    explicit = Path(path) if path else None
    if explicit and not explicit.expanduser().is_file():
        raise ConfigError(f"Config file not found: {explicit}")

    data: dict = {}
    for cand in _candidate_paths(explicit):
        if cand.is_file():
            # The .env beside the config file (where reels-sync init and the Studio setup wizard write it) fills
            # in what the working directory's .env and the environment left unset.
            if (cand.parent / ".env").is_file():
                load_dotenv(cand.parent / ".env", override=False)
            try:
                data = yaml.safe_load(cand.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError as exc:
                raise ConfigError(f"Invalid YAML in {cand}: {exc}") from exc
            if not isinstance(data, dict):
                raise ConfigError(f"{cand} must contain a YAML mapping at the top level")
            break

    cfg = validate_config_mapping(apply_env_overrides(data, vault_override=vault_override))
    if require_vault and cfg.has_vault and not cfg.vault_path.is_dir():
        raise ConfigError(f"Vault directory does not exist: {cfg.vault_path}")
    if require_vault and cfg.library_path is not None and not cfg.library_path.is_dir():
        raise ConfigError(f"Library directory does not exist: {cfg.library_path}")
    return cfg
