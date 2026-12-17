"""Unified provider adapter interface (BYOK) and its OpenAI-compatible and LiteLLM implementations.

An adapter speaks one wire protocol for one resolved provider connection. It makes exactly one request per call
(retries and fallbacks belong to the router and the synthesizer), measures latency, normalises token usage and
maps failures onto a small error taxonomy:

- ``ProviderFatalError`` (a ``ConfigError``): retrying the same model cannot help (missing or rejected key,
  unknown model, prompt over the context window, unsupported capability). The synthesizer moves to the next
  model in the chain at once.
- ``ProviderTransientError``: rate limits, 5xx and network errors. Retried with backoff, then the next model.

Every error message passes through ``redact_secrets`` with the provider's own key, so neither logs nor API
responses can carry it.
"""
from __future__ import annotations

import base64
import mimetypes
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from ..core.ai_config import PRESETS, AIConfig, AIProviderConfig, ModelCapabilities, provider_key_env
from ..core.config import Config, ConfigError, is_placeholder_secret
from ..core.utils import redact_secrets


class ProviderError(RuntimeError):
    """Base for adapter failures. ``code`` is a stable machine-readable class shown in logs and the Studio."""

    code = "provider_error"


class ProviderTransientError(ProviderError):
    code = "transient"


class ProviderFatalError(ConfigError):
    """Not worth retrying on the same model. A ``ConfigError`` so the existing synthesizer skips to the fallback."""

    code = "fatal"


class ProviderAuthError(ProviderFatalError):
    code = "auth"


class ModelNotFoundError(ProviderFatalError):
    code = "model_not_found"


class TokenLimitError(ProviderFatalError):
    code = "context_overflow"


class CapabilityError(ProviderFatalError):
    code = "unsupported"


class MissingCredentialError(ProviderFatalError):
    code = "missing_key"


def error_code(exc: BaseException) -> str:
    return getattr(exc, "code", None) or type(exc).__name__


# ---------------------------------------------------------------------------------------------- resolution
@dataclass
class ResolvedProvider:
    """A provider connection with defaults filled in. ``api_key`` never appears in ``repr`` or ``public()``."""

    name: str
    kind: str
    base_url: str | None
    api_key_env: str | None
    auth: str
    auth_header: str
    headers: dict[str, str]
    query_params: dict[str, str]
    params: dict[str, Any]
    timeout: float
    local: bool
    preset: str | None
    label: str
    default_model: str | None
    capabilities: ModelCapabilities
    models: dict[str, ModelCapabilities]
    preset_capabilities: frozenset[str]
    api_key: str | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name, "kind": self.kind, "label": self.label, "preset": self.preset, "base_url": self.base_url,
            "api_key_env": self.api_key_env, "key_set": bool(self.api_key), "auth": self.auth, "local": self.local,
            "headers": sorted(self.headers), "params": sorted(self.params), "timeout_seconds": self.timeout,
            "default_model": self.default_model,
        }


def _legacy_key(cfg: Config, env: str | None) -> str | None:
    # Config already holds GROQ_API_KEY / GEMINI_API_KEY from the environment or .env (load_config).
    return {"GROQ_API_KEY": cfg.groq_api_key, "GEMINI_API_KEY": cfg.gemini_api_key}.get(env or "")


def resolve_provider(cfg: Config, name: str, *, require_key: bool = True, api_key: str | None = None) -> ResolvedProvider:
    """Merge preset defaults, ``ai.providers[name]`` and legacy settings (``synthesis.ollama_base_url``)."""
    ai: AIConfig = cfg.ai
    prov = ai.providers.get(name)
    if prov is None and name not in PRESETS:
        raise ProviderFatalError(f"unknown AI provider {name!r}: add it under ai.providers or use one of {', '.join(sorted(PRESETS))}")
    prov = prov or AIProviderConfig()
    preset_name = prov.preset or (name if name in PRESETS else None)
    preset = PRESETS.get(preset_name) if preset_name else None
    base_url = prov.base_url or (preset.base_url if preset else None)
    if name == "ollama" and not prov.base_url:
        base_url = cfg.synthesis.ollama_base_url.rstrip("/")  # keep the legacy setting authoritative
    env = provider_key_env(ai, name)
    key = (api_key or "").strip() or None
    if key is None and env:
        key = _legacy_key(cfg, env) or os.environ.get(env, "").strip() or None
        if key and is_placeholder_secret(key):
            key = None
    if name == "ollama" and key is None and cfg.synthesis.ollama_api_key not in ("", "ollama"):
        key = cfg.synthesis.ollama_api_key
    auth = prov.auth or ("bearer" if (key or env) else "none")
    if auth != "none" and not key and require_key:
        raise MissingCredentialError(f"{env or 'an API key'} is not set for AI provider {name!r} (add it to .env or the environment)")
    return ResolvedProvider(
        name=name, kind=prov.kind, base_url=base_url, api_key_env=env, auth=auth, auth_header=prov.auth_header,
        headers=dict(prov.headers), query_params=dict(prov.query_params), params=dict(prov.params), timeout=prov.timeout_seconds,
        local=bool(preset and preset.local) or _is_loopback(base_url), preset=preset_name,
        label=prov.label or (preset.label if preset else name), default_model=prov.default_model,
        capabilities=prov.capabilities, models=dict(prov.models),
        preset_capabilities=preset.capabilities if preset else frozenset({"chat", "json_mode"}), api_key=key,
    )


def _is_loopback(url: str | None) -> bool:
    if not url:
        return False
    host = httpx.URL(url).host
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


# ---------------------------------------------------------------------------------------------- capabilities
# Name hints for models whose provider does not describe them. Explicit config always wins.
_HINTS: dict[str, tuple[str, ...]] = {
    "vision": ("vision", "-vl", "vl-", "llava", "pixtral", "gpt-4o", "gpt-4.1", "gpt-5", "gemini", "claude", "llama-4", "gemma-3",
               "minicpm-v", "moondream", "qwen2.5vl", "qwen3-vl"),
    "embeddings": ("embed", "bge-", "e5-", "gte-", "nomic-embed", "mxbai"),
    "transcription": ("whisper", "transcribe", "speech"),
    "rerank": ("rerank",),
}


@dataclass
class Capabilities:
    chat: bool = True
    json_mode: bool = True
    vision: bool = False
    embeddings: bool = False
    transcription: bool = False
    rerank: bool = False
    context_window: int | None = None
    max_output_tokens: int | None = None
    sources: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("chat", "json_mode", "vision", "embeddings", "transcription", "rerank",
                                                "context_window", "max_output_tokens")} | {"sources": dict(self.sources)}


def detect_capabilities(provider: ResolvedProvider, model: str, discovered: dict[str, Any] | None = None) -> Capabilities:
    """Precedence, lowest first: preset defaults, model-name hints, discovered ``/models`` metadata, provider
    overrides, per-model overrides. ``sources`` says where each value came from."""
    caps = Capabilities()
    lname = model.lower()
    is_special = any(h in lname for key in ("embeddings", "transcription", "rerank") for h in _HINTS[key])
    for cap in ("chat", "json_mode", "vision", "embeddings", "transcription", "rerank"):
        value = cap in provider.preset_capabilities and cap in ("chat", "json_mode")
        src = "preset" if value else "default"
        if any(h in lname for h in _HINTS.get(cap, ())):
            value, src = True, "name"
        setattr(caps, cap, value)
        caps.sources[cap] = src
    if is_special:
        caps.chat = caps.json_mode = False
        caps.sources["chat"] = caps.sources["json_mode"] = "name"
    for key, value in (discovered or {}).items():
        if value is not None and hasattr(caps, key) and key != "sources":
            setattr(caps, key, value)
            caps.sources[key] = "discovered"
    for layer, src in ((provider.capabilities, "provider"), (provider.models.get(model), "model")):
        if layer is None:
            continue
        for key, value in layer.model_dump().items():
            if value is not None:
                setattr(caps, key, value)
                caps.sources[key] = src
    return caps


def _model_meta(entry: dict[str, Any]) -> dict[str, Any]:
    """Context window from the shapes providers use in ``/models`` (OpenRouter, Groq, vLLM, Together)."""
    meta: dict[str, Any] = {}
    for key in ("context_length", "context_window", "max_model_len", "max_context_length", "input_token_limit", "inputTokenLimit"):
        value = entry.get(key)
        if isinstance(value, int) and value > 0:
            meta["context_window"] = value
            break
    top = entry.get("top_provider")
    if isinstance(top, dict) and isinstance(top.get("max_completion_tokens"), int):
        meta["max_output_tokens"] = top["max_completion_tokens"]
    arch = entry.get("architecture")
    if isinstance(arch, dict) and isinstance(arch.get("input_modalities"), list):
        meta["vision"] = "image" in arch["input_modalities"]
    return meta


# ---------------------------------------------------------------------------------------------- requests
@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens, "total_tokens": self.total_tokens}


@dataclass
class ChatRequest:
    model: str
    messages: list[dict[str, Any]]
    temperature: float | None = None
    max_tokens: int | None = None
    json_mode: bool = False
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatResponse:
    text: str
    usage: Usage
    latency_ms: int
    model: str
    finish_reason: str | None = None
    json_mode_used: bool = False


@dataclass
class EmbeddingResponse:
    vectors: list[list[float]]
    usage: Usage
    latency_ms: int
    model: str


@dataclass
class TranscriptionResponse:
    text: str
    segments: list[dict[str, Any]]
    latency_ms: int
    model: str


@dataclass
class ModelInfo:
    id: str
    meta: dict[str, Any] = field(default_factory=dict)


def image_part(path: Path, label: str | None = None) -> dict[str, Any]:
    """An OpenAI-style ``image_url`` content part with the image inlined as a data URL."""
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


class ProviderAdapter(ABC):
    """One wire protocol for one provider connection. Subclass and pass to ``register_adapter_kind``."""

    kind: str = ""

    def __init__(self, provider: ResolvedProvider):
        self.provider = provider

    def redact(self, text: str) -> str:
        return redact_secrets(text, [self.provider.api_key] if self.provider.api_key else None)

    @abstractmethod
    def chat(self, req: ChatRequest) -> ChatResponse: ...

    def embed(self, model: str, texts: list[str], params: dict[str, Any] | None = None) -> EmbeddingResponse:
        raise CapabilityError(f"{self.provider.name} ({self.kind}) does not support embeddings")

    def transcribe(self, model: str, path: Path, *, language: str | None = None, timed: bool = False,
                   params: dict[str, Any] | None = None) -> TranscriptionResponse:
        raise CapabilityError(f"{self.provider.name} ({self.kind}) does not support transcription")

    def rerank(self, model: str, query: str, documents: list[str], params: dict[str, Any] | None = None) -> list[float]:
        raise CapabilityError(f"{self.provider.name} ({self.kind}) does not support reranking")

    def list_models(self) -> list[ModelInfo]:
        raise CapabilityError(f"{self.provider.name} ({self.kind}) cannot list models")


class OpenAICompatibleAdapter(ProviderAdapter):
    """``/chat/completions``, ``/embeddings``, ``/audio/transcriptions``, ``/rerank`` and ``/models`` over httpx.

    ``transport`` is for tests (``httpx.MockTransport``); production uses the default transport. Redirects are
    not followed, so a key is never forwarded to another host."""

    kind = "openai_compatible"
    transport: httpx.BaseTransport | None = None

    def __init__(self, provider: ResolvedProvider, transport: httpx.BaseTransport | None = None):
        super().__init__(provider)
        if not provider.base_url:
            raise ProviderFatalError(f"AI provider {provider.name!r} has no base_url")
        self._transport = transport or type(self).transport
        self._json_mode_ok: dict[str, bool] = {}

    # -- plumbing
    def _headers(self, json_body: bool = True) -> dict[str, str]:
        h = dict(self.provider.headers)
        if json_body:
            h["Content-Type"] = "application/json"
        key = self.provider.api_key
        if key and self.provider.auth == "bearer":
            h["Authorization"] = f"Bearer {key}"
        elif key and self.provider.auth == "header":
            h[self.provider.auth_header] = key
        return h

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self.provider.timeout, follow_redirects=False, transport=self._transport,
                            params=self.provider.query_params or None)

    def _url(self, path: str) -> str:
        return f"{(self.provider.base_url or '').rstrip('/')}/{path.lstrip('/')}"

    def _request(self, method: str, path: str, **kwargs: Any) -> tuple[Any, int]:
        started = time.perf_counter()
        try:
            with self._client() as client:
                resp = client.request(method, self._url(path), **kwargs)
        except httpx.TimeoutException as exc:
            msg = f"{self.provider.name}: timed out after {self.provider.timeout:g}s ({type(exc).__name__})"
            raise ProviderTransientError(self.redact(msg)) from None
        except httpx.HTTPError as exc:
            raise ProviderTransientError(self.redact(f"{self.provider.name}: connection failed: {type(exc).__name__}: {exc}")) from None
        ms = round((time.perf_counter() - started) * 1000)
        if resp.status_code >= 400:
            raise self._http_error(resp)
        try:
            return resp.json(), ms
        except ValueError:
            raise ProviderTransientError(f"{self.provider.name}: HTTP {resp.status_code} response is not JSON") from None

    def _http_error(self, resp: httpx.Response) -> Exception:
        try:
            body = resp.json()
            err = body.get("error", body) if isinstance(body, dict) else body
            detail = err.get("message") if isinstance(err, dict) else str(err)
        except ValueError:
            detail = resp.text
        detail = self.redact(str(detail or "").strip())[:300]
        msg = f"{self.provider.name}: HTTP {resp.status_code}" + (f": {detail}" if detail else "")
        low = detail.lower()
        if resp.status_code in (401, 403):
            return ProviderAuthError(msg + f" (check {self.provider.api_key_env or 'the API key'})")
        if resp.status_code == 413 or any(s in low for s in ("context length", "context_length", "maximum context", "too many tokens",
                                                             "prompt is too long", "reduce the length", "context window")):
            return TokenLimitError(msg)
        if resp.status_code == 404 or "model_not_found" in low or ("model" in low and "not found" in low) or "does not exist" in low:
            return ModelNotFoundError(msg)
        if resp.status_code in (408, 409, 425, 429) or resp.status_code >= 500:
            return ProviderTransientError(msg)
        return ProviderFatalError(msg)

    # -- operations
    def chat(self, req: ChatRequest) -> ChatResponse:
        body: dict[str, Any] = {**self.provider.params, **req.params, "model": req.model, "messages": req.messages}
        if req.temperature is not None:
            body.setdefault("temperature", req.temperature)
        if req.max_tokens:
            body.setdefault("max_tokens", req.max_tokens)
        use_json = req.json_mode and self._json_mode_ok.get(req.model, True)
        if use_json:
            body.setdefault("response_format", {"type": "json_object"})
        try:
            data, ms = self._request("POST", "chat/completions", json=body, headers=self._headers())
        except ProviderFatalError as exc:
            # Some servers reject response_format; ask once more without it and remember (capability downgrade).
            if use_json and not isinstance(exc, (ProviderAuthError, TokenLimitError, ModelNotFoundError)) and "response_format" in str(exc):
                self._json_mode_ok[req.model] = False
                body.pop("response_format", None)
                data, ms = self._request("POST", "chat/completions", json=body, headers=self._headers())
                use_json = False
            else:
                raise
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderTransientError(f"{self.provider.name}: response has no choices[0].message") from None
        if isinstance(content, list):  # content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        u = data.get("usage") or {}
        usage = Usage(int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), int(u.get("total_tokens") or 0))
        if not usage.total_tokens:
            usage.total_tokens = usage.prompt_tokens + usage.completion_tokens
        return ChatResponse(text=str(content).strip(), usage=usage, latency_ms=ms, model=str(data.get("model") or req.model),
                            finish_reason=choice.get("finish_reason"), json_mode_used=use_json)

    def embed(self, model: str, texts: list[str], params: dict[str, Any] | None = None) -> EmbeddingResponse:
        body = {**(params or {}), "model": model, "input": texts}
        data, ms = self._request("POST", "embeddings", json=body, headers=self._headers())
        rows = sorted(data.get("data") or [], key=lambda r: r.get("index", 0))
        vectors = [list(map(float, r.get("embedding") or [])) for r in rows]
        if len(vectors) != len(texts):
            raise ProviderTransientError(f"{self.provider.name}: embeddings returned {len(vectors)} vectors for {len(texts)} inputs")
        u = data.get("usage") or {}
        usage = Usage(int(u.get("prompt_tokens") or 0), 0, int(u.get("total_tokens") or u.get("prompt_tokens") or 0))
        return EmbeddingResponse(vectors=vectors, usage=usage, latency_ms=ms, model=model)

    def transcribe(self, model: str, path: Path, *, language: str | None = None, timed: bool = False,
                   params: dict[str, Any] | None = None) -> TranscriptionResponse:
        form: dict[str, Any] = {**{k: str(v) for k, v in (params or {}).items()}, "model": model,
                                "response_format": "verbose_json" if timed else "json", "temperature": "0"}
        if language:
            form["language"] = language
        files = {"file": (path.name, path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream")}
        data, ms = self._request("POST", "audio/transcriptions", data=form, files=files, headers=self._headers(json_body=False))
        if isinstance(data, str):
            return TranscriptionResponse(text=data.strip(), segments=[], latency_ms=ms, model=model)
        return TranscriptionResponse(text=str(data.get("text") or "").strip(), segments=list(data.get("segments") or []) if timed else [],
                                     latency_ms=ms, model=model)

    def rerank(self, model: str, query: str, documents: list[str], params: dict[str, Any] | None = None) -> list[float]:
        body = {**(params or {}), "model": model, "query": query, "documents": documents}
        data, _ms = self._request("POST", "rerank", json=body, headers=self._headers())
        scores = [0.0] * len(documents)
        for row in data.get("results") or data.get("data") or []:
            idx = row.get("index")
            if isinstance(idx, int) and 0 <= idx < len(documents):
                scores[idx] = float(row.get("relevance_score", row.get("score", 0.0)) or 0.0)
        return scores

    def list_models(self) -> list[ModelInfo]:
        data, _ms = self._request("GET", "models", headers=self._headers(json_body=False))
        rows = data.get("data") if isinstance(data, dict) else data
        if rows is None and isinstance(data, dict):
            rows = data.get("models")  # Ollama's native shape
        out = []
        for row in rows or []:
            if isinstance(row, dict):
                mid = str(row.get("id") or row.get("name") or "").removeprefix("models/")
                if mid:
                    out.append(ModelInfo(mid, _model_meta(row)))
        return out


class LiteLLMAdapter(ProviderAdapter):
    """Optional bridge to LiteLLM for providers with no OpenAI-compatible endpoint. Not a dependency: it is
    imported only when a provider uses ``kind: litellm``. Model ids are LiteLLM's (``bedrock/...``, ``azure/...``)."""

    kind = "litellm"

    def _lib(self):
        try:
            import litellm
        except ImportError as exc:
            raise ProviderFatalError("kind: litellm needs `pip install litellm` (not installed)") from exc
        return litellm

    def _common(self) -> dict[str, Any]:
        out: dict[str, Any] = {"timeout": self.provider.timeout}
        if self.provider.base_url:
            out["api_base"] = self.provider.base_url
        if self.provider.api_key:
            out["api_key"] = self.provider.api_key
        if self.provider.headers:
            out["extra_headers"] = dict(self.provider.headers)
        return out

    def _wrap(self, fn: Callable[[], Any]) -> tuple[Any, int]:
        started = time.perf_counter()
        try:
            out = fn()
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001 - LiteLLM raises its own hierarchy; map by name
            name = type(exc).__name__
            msg = self.redact(f"{self.provider.name}: {name}: {exc}")[:400]
            if "Authentication" in name or "PermissionDenied" in name:
                raise ProviderAuthError(msg) from None
            if "ContextWindow" in name:
                raise TokenLimitError(msg) from None
            if "NotFound" in name:
                raise ModelNotFoundError(msg) from None
            if "BadRequest" in name or "UnsupportedParams" in name:
                raise ProviderFatalError(msg) from None
            raise ProviderTransientError(msg) from None
        return out, round((time.perf_counter() - started) * 1000)

    def chat(self, req: ChatRequest) -> ChatResponse:
        lib = self._lib()
        kwargs = {**self._common(), **self.provider.params, **req.params, "model": req.model, "messages": req.messages}
        if req.temperature is not None:
            kwargs.setdefault("temperature", req.temperature)
        if req.max_tokens:
            kwargs.setdefault("max_tokens", req.max_tokens)
        if req.json_mode:
            kwargs.setdefault("response_format", {"type": "json_object"})
        resp, ms = self._wrap(lambda: lib.completion(**kwargs))
        choice = resp["choices"][0] if isinstance(resp, dict) else resp.choices[0]
        message = choice["message"] if isinstance(choice, dict) else choice.message
        content = message["content"] if isinstance(message, dict) else message.content
        u = (resp.get("usage") if isinstance(resp, dict) else getattr(resp, "usage", None)) or {}
        get = (lambda k: u.get(k)) if isinstance(u, dict) else (lambda k: getattr(u, k, 0))
        usage = Usage(int(get("prompt_tokens") or 0), int(get("completion_tokens") or 0), int(get("total_tokens") or 0))
        return ChatResponse(text=str(content or "").strip(), usage=usage, latency_ms=ms, model=req.model, json_mode_used=req.json_mode)

    def embed(self, model: str, texts: list[str], params: dict[str, Any] | None = None) -> EmbeddingResponse:
        lib = self._lib()
        resp, ms = self._wrap(lambda: lib.embedding(**self._common(), **(params or {}), model=model, input=texts))
        rows = resp["data"] if isinstance(resp, dict) else resp.data
        vectors = [list(r["embedding"] if isinstance(r, dict) else r.embedding) for r in rows]
        return EmbeddingResponse(vectors=vectors, usage=Usage(), latency_ms=ms, model=model)


ADAPTER_KINDS: dict[str, type[ProviderAdapter]] = {
    "openai_compatible": OpenAICompatibleAdapter,
    "litellm": LiteLLMAdapter,
}


def register_adapter_kind(kind: str, cls: type[ProviderAdapter]) -> None:
    """Plug in another wire protocol without touching the core. ``ai.providers.<name>.kind`` must still be one of
    the kinds the config schema accepts, so a plugin usually subclasses and replaces an existing kind."""
    ADAPTER_KINDS[kind] = cls


def make_adapter(provider: ResolvedProvider) -> ProviderAdapter:
    cls = ADAPTER_KINDS.get(provider.kind)
    if cls is None:
        raise ProviderFatalError(f"no adapter for kind {provider.kind!r}")
    return cls(provider)


__all__ = [
    "ADAPTER_KINDS", "Capabilities", "CapabilityError", "ChatRequest", "ChatResponse", "EmbeddingResponse", "LiteLLMAdapter",
    "MissingCredentialError", "ModelInfo", "ModelNotFoundError", "OpenAICompatibleAdapter", "ProviderAdapter", "ProviderAuthError",
    "ProviderError", "ProviderFatalError", "ProviderTransientError", "ResolvedProvider", "TokenLimitError", "TranscriptionResponse",
    "Usage", "detect_capabilities", "error_code", "image_part", "make_adapter", "register_adapter_kind", "resolve_provider",
]
