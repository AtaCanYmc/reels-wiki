"""Provider-independent AI configuration (BYOK): named provider connections and per-task model routing.

``config.yaml`` gains an optional ``ai:`` section. Nothing here names a vendor SDK: a provider is a connection
(base URL, auth, extra headers and body parameters) spoken through an adapter *kind*, and a task picks a model on
one provider plus ordered fallbacks. Credentials are never stored in YAML: ``api_key_env`` names the environment
variable (usually set in the ``.env`` beside ``config.yaml``) that holds the key.

Backward compatibility: every task left unset here keeps today's behaviour (``synthesis.provider``,
``synthesis.fallback_provider``, ``extraction.whisper_provider``, ``extraction.vision_model``).

Model references are ``"<provider>:<model id>"``. The provider name is split at the first ``:``, so model ids may
contain ``/`` and ``:`` (``openrouter:qwen/qwen3-235b-a22b``, ``ollama:llama3.1:8b``). A provider name is either a
key of ``ai.providers`` or a built-in preset (``PRESETS``), which works with no ``ai.providers`` entry at all.

This module is part of the core layer: data and validation only, no network and no file I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TASKS: tuple[str, ...] = ("synthesis", "extraction", "vision", "transcription", "embeddings", "classification", "reranking")
TaskName = Literal["synthesis", "extraction", "vision", "transcription", "embeddings", "classification", "reranking"]

PROVIDER_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
# Names the Studio and redact_secrets treat as secret; a key must live in a variable named like one of these.
SECRET_ENV_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,95}_(?:API_KEY|KEY|TOKEN|SECRET)")
# Header names that carry credentials; their values must come from api_key_env, never from YAML.
_SECRET_HEADER_RE = re.compile(r"(?i)^(authorization|proxy-authorization|x-api-key|api-key|.*(?:token|secret|key|auth).*)$")
# Body parameters the adapter owns; ``params`` may not override them.
RESERVED_PARAMS = frozenset({"model", "messages", "input", "stream", "api_key", "query", "documents"})
_URL_RE = re.compile(r"https?://[^\s/?#]+(?:/[^\s?#]*)?")


@dataclass(frozen=True)
class Preset:
    """A known endpoint. Presets only fill defaults; every field can be overridden in ``ai.providers``."""

    label: str
    base_url: str
    api_key_env: str | None
    local: bool = False
    capabilities: frozenset[str] = field(default_factory=lambda: frozenset({"chat", "json_mode"}))
    docs: str = ""


# Base URLs from each vendor's OpenAI-compatibility documentation.
PRESETS: dict[str, Preset] = {
    "groq": Preset("Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY",
                   capabilities=frozenset({"chat", "json_mode", "transcription"}), docs="https://console.groq.com/docs/openai"),
    "gemini": Preset("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY",
                     capabilities=frozenset({"chat", "json_mode", "vision", "embeddings"}), docs="https://ai.google.dev/gemini-api/docs/openai"),
    "openai": Preset("OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY",
                     capabilities=frozenset({"chat", "json_mode", "vision", "embeddings", "transcription"})),
    "openrouter": Preset("OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
                         capabilities=frozenset({"chat", "json_mode"}), docs="https://openrouter.ai/docs"),
    "qwen": Preset("Qwen (Alibaba Cloud Model Studio)", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY",
                   capabilities=frozenset({"chat", "json_mode", "embeddings"}),
                   docs="https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope"),
    "mistral": Preset("Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY",
                       capabilities=frozenset({"chat", "json_mode", "embeddings"})),
    "deepseek": Preset("DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "together": Preset("Together AI", "https://api.together.xyz/v1", "TOGETHER_API_KEY",
                       capabilities=frozenset({"chat", "json_mode", "embeddings", "rerank"})),
    "ollama": Preset("Ollama (local)", "http://localhost:11434/v1", None, local=True,
                     capabilities=frozenset({"chat", "json_mode", "embeddings"})),
    "lmstudio": Preset("LM Studio (local)", "http://localhost:1234/v1", None, local=True,
                       capabilities=frozenset({"chat", "json_mode", "embeddings"})),
    "vllm": Preset("vLLM (local or self-hosted)", "http://localhost:8000/v1", None, local=True,
                   capabilities=frozenset({"chat", "json_mode", "embeddings", "rerank", "transcription"})),
}

CAPABILITIES: tuple[str, ...] = ("chat", "json_mode", "vision", "embeddings", "transcription", "rerank")


class ModelCapabilities(BaseModel):
    """Explicit capability overrides. ``None`` means "detect" (discovery, then name heuristics, then preset)."""

    model_config = ConfigDict(extra="forbid")

    chat: bool | None = Field(None, description="Model answers chat completions.")
    json_mode: bool | None = Field(None, description="Model honours response_format json_object; when false only the prompt asks for JSON.")
    vision: bool | None = Field(None, description="Model accepts images in chat messages.")
    embeddings: bool | None = Field(None, description="Model serves the /embeddings endpoint.")
    transcription: bool | None = Field(None, description="Model serves /audio/transcriptions.")
    rerank: bool | None = Field(None, description="Model serves a /rerank endpoint.")
    context_window: int | None = Field(None, ge=256, description="Total tokens (prompt + output) the model accepts.")
    max_output_tokens: int | None = Field(None, ge=1, description="Largest completion the model returns.")


class AIProviderConfig(BaseModel):
    """One provider connection. Without ``preset`` the provider name itself is looked up in the presets."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["openai_compatible", "litellm"] = Field(
        "openai_compatible",
        description="Adapter that talks to it. openai_compatible covers OpenAI, Groq, Gemini, OpenRouter, Qwen, Mistral, DeepSeek, "
                    "Together, Ollama, LM Studio, vLLM and any server with /chat/completions. litellm needs `pip install litellm`.")
    preset: str | None = Field(None, description="Built-in endpoint to start from (groq, gemini, openai, openrouter, qwen, mistral, "
                                                 "deepseek, together, ollama, lmstudio, vllm). Default: the provider name.")
    label: str | None = Field(None, max_length=80, description="Display name in the Studio.")
    base_url: str | None = Field(None, description="API root ending before /chat/completions, e.g. https://openrouter.ai/api/v1.")
    api_key_env: str | None = Field(None, description="Environment variable (set in .env) holding the API key, e.g. OPENROUTER_API_KEY. "
                                                      "Never put the key itself in config.yaml.")
    auth: Literal["bearer", "header", "none"] | None = Field(
        None, description="How the key is sent: bearer (Authorization: Bearer), header (auth_header: key) or none. "
                          "Default: bearer when a key is configured, else none.")
    auth_header: str = Field("Authorization", description="Header name for auth: header, e.g. x-api-key or api-key.")
    headers: dict[str, str] = Field(default_factory=dict,
                                   description="Extra non-secret headers, e.g. HTTP-Referer and X-Title for OpenRouter.")
    query_params: dict[str, str] = Field(default_factory=dict, description="Extra URL query parameters, e.g. api-version for Azure.")
    params: dict[str, Any] = Field(default_factory=dict, description="Provider-specific request body parameters added to every call "
                                                                    "(e.g. top_p, provider routing for OpenRouter, options for Ollama).")
    timeout_seconds: float = Field(120.0, gt=0, le=1800, description="HTTP timeout per request.")
    default_model: str | None = Field(None, description="Model used by Studio connection tests when none is given.")
    capabilities: ModelCapabilities = Field(default_factory=lambda: ModelCapabilities(),
                                            description="Capability overrides for every model of this provider.")
    models: dict[str, ModelCapabilities] = Field(default_factory=dict, description="Per-model capability and token-limit overrides.")

    @field_validator("api_key_env")
    @classmethod
    def _secret_env_name(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = v.strip()
        if not SECRET_ENV_NAME_RE.fullmatch(v):
            raise ValueError("must be an environment variable name ending in _API_KEY, _KEY, _TOKEN or _SECRET "
                             "(the key itself goes in .env)")
        return v

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = v.strip().rstrip("/")
        if not _URL_RE.fullmatch(v):
            raise ValueError("must be an http:// or https:// URL without query string or credentials")
        if "@" in v.split("//", 1)[1].split("/", 1)[0]:
            raise ValueError("must not contain credentials; use api_key_env")
        return v

    @field_validator("headers")
    @classmethod
    def _no_secret_headers(cls, v: dict[str, str]) -> dict[str, str]:
        for name in v:
            if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", name):
                raise ValueError(f"header name {name!r} is not valid")
            if _SECRET_HEADER_RE.match(name) and name.lower() not in ("http-referer",):
                raise ValueError(f"header {name!r} looks like a credential; use api_key_env with auth: header and auth_header: {name}")
        return v

    @field_validator("params")
    @classmethod
    def _no_reserved_params(cls, v: dict[str, Any]) -> dict[str, Any]:
        bad = sorted(set(v) & RESERVED_PARAMS)
        if bad:
            raise ValueError(f"params may not set {', '.join(bad)}; the adapter owns them")
        return v


def split_model_ref(ref: str) -> tuple[str, str]:
    """``"openrouter:qwen/qwen3"`` -> ``("openrouter", "qwen/qwen3")``. Raises ``ValueError`` on a malformed reference."""
    if not isinstance(ref, str) or ":" not in ref:
        raise ValueError(f"model reference {ref!r} must look like provider:model_id")
    provider, model = ref.split(":", 1)
    provider, model = provider.strip(), model.strip()
    if not PROVIDER_NAME_RE.fullmatch(provider) or not model or any(c.isspace() for c in model):
        raise ValueError(f"model reference {ref!r} must look like provider:model_id")
    return provider, model


class AITaskConfig(BaseModel):
    """Which model runs one task, its fallbacks and per-task parameters."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(..., description="provider:model_id, e.g. openrouter:qwen/qwen3-235b-a22b or ollama:llama3.1:8b.")
    fallbacks: list[str] = Field(default_factory=list, max_length=8, description="Tried in order when the model fails (auth, quota, "
                                                                                "outage, context overflow, invalid output after retries).")
    temperature: float | None = Field(None, ge=0, le=2, description="Overrides synthesis.temperature for this task.")
    max_output_tokens: int | None = Field(None, ge=1, description="Completion token cap sent as max_tokens.")
    params: dict[str, Any] = Field(default_factory=dict,
                                   description="Extra body parameters for this task, merged over the provider's params.")
    on_overflow: Literal["fallback", "truncate", "error"] = Field(
        "fallback", description="When the prompt exceeds the model's context window: try the next fallback, cut the prompt to fit, "
                                "or fail.")

    @field_validator("model")
    @classmethod
    def _model_ref(cls, v: str) -> str:
        split_model_ref(v)
        return v.strip()

    @field_validator("fallbacks")
    @classmethod
    def _fallback_refs(cls, v: list[str]) -> list[str]:
        for ref in v:
            split_model_ref(ref)
        return [r.strip() for r in v]

    @field_validator("params")
    @classmethod
    def _no_reserved(cls, v: dict[str, Any]) -> dict[str, Any]:
        return AIProviderConfig._no_reserved_params(v)

    def chain(self) -> list[str]:
        out: list[str] = []
        for ref in (self.model, *self.fallbacks):
            if ref not in out:
                out.append(ref)
        return out


class AITasksConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    synthesis: AITaskConfig | None = Field(None, description="Writes the atomic note (synthesis.contract: atomic). "
                                                             "Unset: synthesis.provider.")
    extraction: AITaskConfig | None = Field(None, description="Extracts evidence-cited knowledge items (knowledge contract). "
                                                              "Unset: the synthesis task, then synthesis.provider.")
    vision: AITaskConfig | None = Field(None, description="Reads video frames and carousel images. Needs a vision model. Unset: Gemini "
                                                          "SDK with extraction.vision_model.")
    transcription: AITaskConfig | None = Field(None, description="Speech to text via /audio/transcriptions (Groq, OpenAI, vLLM...). "
                                                                 "Unset: extraction.whisper_provider.")
    embeddings: AITaskConfig | None = Field(None, description="Text embeddings via /embeddings, for integrations and "
                                                              "future semantic search.")
    classification: AITaskConfig | None = Field(None, description="Short label decisions (chat model with JSON output).")
    reranking: AITaskConfig | None = Field(None, description="Orders search candidates via /rerank, or embeddings similarity when the "
                                                             "model has no rerank endpoint.")


class AIConfig(BaseModel):
    """``ai:`` section of config.yaml."""

    model_config = ConfigDict(extra="forbid")

    providers: dict[str, AIProviderConfig] = Field(default_factory=dict, description="Named provider connections (bring your own key).")
    tasks: AITasksConfig = Field(default_factory=lambda: AITasksConfig(), description="Model per task with fallbacks.")
    log_calls: bool = Field(True, description="Log one line per model call with task, provider, model, latency, tokens and error class. "
                                              "Prompts and keys are never logged.")

    @field_validator("providers")
    @classmethod
    def _names(cls, v: dict[str, AIProviderConfig]) -> dict[str, AIProviderConfig]:
        for name, prov in v.items():
            if not PROVIDER_NAME_RE.fullmatch(name):
                raise ValueError(f"provider name {name!r}: lowercase letters, digits, - and _, starting with a letter")
            preset = prov.preset or (name if name in PRESETS else None)
            if prov.preset and prov.preset not in PRESETS:
                raise ValueError(f"provider {name!r}: unknown preset {prov.preset!r} (one of {', '.join(PRESETS)})")
            if prov.kind == "openai_compatible" and not prov.base_url and preset is None:
                raise ValueError(f"provider {name!r}: set base_url (or a preset)")
        return v

    @model_validator(mode="after")
    def _refs_resolve(self) -> "AIConfig":
        for task in TASKS:
            tcfg = getattr(self.tasks, task)
            if tcfg is None:
                continue
            for ref in tcfg.chain():
                provider, _model = split_model_ref(ref)
                if provider not in self.providers and provider not in PRESETS:
                    raise ValueError(f"ai.tasks.{task}: provider {provider!r} in {ref!r} is neither in ai.providers nor a built-in preset")
        return self

    def known_providers(self) -> list[str]:
        return sorted(set(self.providers) | set(PRESETS))

    def env_vars(self) -> dict[str, list[str]]:
        """Credential variable -> provider names that use it, for every configured provider and every preset a task uses."""
        out: dict[str, list[str]] = {}
        used = set(self.providers)
        for task in TASKS:
            tcfg = getattr(self.tasks, task)
            if tcfg is not None:
                used.update(split_model_ref(r)[0] for r in tcfg.chain())
        for name in sorted(used):
            env = provider_key_env(self, name)
            if env:
                out.setdefault(env, []).append(name)
        return out


def provider_key_env(ai: AIConfig, name: str) -> str | None:
    prov = ai.providers.get(name)
    preset = PRESETS.get((prov.preset if prov else None) or name)
    if prov and prov.api_key_env:
        return prov.api_key_env
    if prov and prov.auth == "none":
        return None
    return preset.api_key_env if preset else None


__all__ = [
    "AIConfig", "AIProviderConfig", "AITaskConfig", "AITasksConfig", "CAPABILITIES", "ModelCapabilities", "PRESETS", "Preset",
    "PROVIDER_NAME_RE", "RESERVED_PARAMS", "SECRET_ENV_NAME_RE", "TASKS", "TaskName", "provider_key_env", "split_model_ref",
]
