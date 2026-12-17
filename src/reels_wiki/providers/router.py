"""Per-task model routing (BYOK): fallbacks, capability checks, token limits and call telemetry.

``ModelRouter(cfg)`` turns ``ai.tasks.<task>`` into an ordered list of targets (``provider:model``) and runs a
call against them until one succeeds. Every attempt is recorded as a ``CallRecord`` (task, provider, model,
latency, tokens, error class, redacted error) and, with ``ai.log_calls``, logged on ``reels_wiki.ai``. Prompts
and keys are never logged.

The synthesizer keeps its own retry/repair loop; it reaches a routed model through ``RoutedProvider``, which
is a ``BaseProvider`` that makes one attempt on one target.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypeVar

from ..core.ai_config import TASKS, AITaskConfig, split_model_ref
from ..core.config import Config, ConfigError
from ..pipeline.synthesizer import BaseProvider
from .adapters import (
    Capabilities,
    CapabilityError,
    ChatRequest,
    ChatResponse,
    EmbeddingResponse,
    ProviderAdapter,
    ProviderFatalError,
    ProviderTransientError,
    ResolvedProvider,
    TokenLimitError,
    TranscriptionResponse,
    detect_capabilities,
    error_code,
    image_part,
    make_adapter,
    resolve_provider,
)

log = logging.getLogger("reels_wiki.ai")
T = TypeVar("T")

CHARS_PER_TOKEN = 3.5  # conservative for English and Turkish BPE vocabularies; over-estimates rather than under
IMAGE_TOKENS = 1000  # rough per-image budget; providers range from ~85 to ~1500
DEFAULT_OUTPUT_RESERVE = 4096
_DISCOVERY_TTL = 3600.0
_DISCOVERY: dict[tuple[str, str | None], tuple[float, dict[str, dict[str, Any]]]] = {}
_DISCOVERY_LOCK = threading.Lock()


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text or "") / CHARS_PER_TOKEN) + 4 if text else 0


def messages_tokens(messages: list[dict[str, Any]]) -> int:
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            total += estimate_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if part.get("type") == "text":
                    total += estimate_tokens(part.get("text", ""))
                else:
                    total += IMAGE_TOKENS
    return total


@dataclass
class Target:
    ref: str
    provider: str
    model: str
    task: str
    config: AITaskConfig | None = None
    index: int = 0  # 0 = primary, n = nth fallback


@dataclass
class CallRecord:
    task: str
    provider: str
    model: str
    ok: bool
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    fallback_index: int = 0
    error_code: str | None = None
    error: str | None = None
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class RouterError(ConfigError):
    """Every target of a task failed. A ``ConfigError`` so existing callers treat it like a missing provider."""

    code = "all_failed"

    def __init__(self, task: str, records: list[CallRecord]):
        self.records = records
        detail = " | ".join(f"{r.provider}:{r.model}: {r.error}" for r in records if r.error) or "no model configured"
        super().__init__(f"ai.tasks.{task}: every model failed: {detail}"[:1500])


def discovered_models(adapter: ProviderAdapter, *, refresh: bool = False) -> dict[str, dict[str, Any]]:
    """``/models`` metadata per model id, cached per process for an hour. Failures cache an empty result."""
    p = adapter.provider
    key = (p.name, p.base_url)
    now = time.monotonic()
    with _DISCOVERY_LOCK:
        hit = _DISCOVERY.get(key)
        if hit and not refresh and now - hit[0] < _DISCOVERY_TTL:
            return hit[1]
    try:
        found = {m.id: m.meta for m in adapter.list_models()}
    except Exception:  # noqa: BLE001 - discovery is best effort
        found = {}
    with _DISCOVERY_LOCK:
        _DISCOVERY[key] = (now, found)
    return found


def clear_discovery_cache() -> None:
    with _DISCOVERY_LOCK:
        _DISCOVERY.clear()


def _truncate_messages(messages: list[dict[str, Any]], over_tokens: int) -> list[dict[str, Any]]:
    """Cut the end of the last user text to remove about ``over_tokens`` tokens (plus a margin)."""
    out = [dict(m) for m in messages]
    cut_chars = math.ceil((over_tokens + 32) * CHARS_PER_TOKEN)
    for m in reversed(out):
        if m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str) and len(content) > cut_chars:
            m["content"] = content[: len(content) - cut_chars] + "\n\n[input truncated to fit the model's context window]"
            return out
    raise TokenLimitError("prompt does not fit the context window and cannot be truncated")


class ModelRouter:
    """Routes one task to its configured models. Create one per run; it caches adapters and capabilities."""

    def __init__(self, cfg: Config, *, adapter_factory: Callable[[ResolvedProvider], ProviderAdapter] = make_adapter):
        self.cfg = cfg
        self._factory = adapter_factory
        self._adapters: dict[str, ProviderAdapter] = {}
        self.calls: list[CallRecord] = []

    # -- configuration
    def task_config(self, task: str) -> AITaskConfig | None:
        if task not in TASKS:
            raise ValueError(f"unknown task {task!r}")
        tcfg = getattr(self.cfg.ai.tasks, task)
        if tcfg is None and task == "extraction":
            tcfg = self.cfg.ai.tasks.synthesis
        return tcfg

    def is_routed(self, task: str) -> bool:
        return self.task_config(task) is not None

    def targets(self, task: str) -> list[Target]:
        tcfg = self.task_config(task)
        if tcfg is None:
            return []
        out = []
        for i, ref in enumerate(tcfg.chain()):
            provider, model = split_model_ref(ref)
            out.append(Target(ref, provider, model, task, tcfg, i))
        return out

    def target(self, task: str, ref: str) -> Target:
        for t in self.targets(task):
            if t.ref == ref:
                return t
        provider, model = split_model_ref(ref)
        return Target(ref, provider, model, task, self.task_config(task))

    def adapter(self, provider: str) -> ProviderAdapter:
        if provider not in self._adapters:
            self._adapters[provider] = self._factory(resolve_provider(self.cfg, provider))
        return self._adapters[provider]

    def capabilities(self, provider: str, model: str, *, discover: bool = False) -> Capabilities:
        adapter = self.adapter(provider)
        meta = discovered_models(adapter).get(model) if discover else None
        return detect_capabilities(adapter.provider, model, meta)

    # -- telemetry
    def _record(self, target: Target, ok: bool, *, latency_ms: int = 0, usage: dict[str, int] | None = None,
                exc: BaseException | None = None) -> CallRecord:
        u = usage or {}
        rec = CallRecord(task=target.task, provider=target.provider, model=target.model, ok=ok, latency_ms=latency_ms,
                         prompt_tokens=int(u.get("prompt_tokens", 0)), completion_tokens=int(u.get("completion_tokens", 0)),
                         total_tokens=int(u.get("total_tokens", 0)), fallback_index=target.index,
                         error_code=error_code(exc) if exc else None, error=self._safe_error(target, exc) if exc else None)
        self.calls.append(rec)
        if self.cfg.ai.log_calls:
            if ok:
                log.info("ai call ok task=%s provider=%s model=%s latency_ms=%d tokens_in=%d tokens_out=%d fallback=%d",
                         rec.task, rec.provider, rec.model, rec.latency_ms, rec.prompt_tokens, rec.completion_tokens, rec.fallback_index)
            else:
                log.warning("ai call failed task=%s provider=%s model=%s error=%s fallback=%d: %s",
                            rec.task, rec.provider, rec.model, rec.error_code, rec.fallback_index, rec.error)
        return rec

    def _safe_error(self, target: Target, exc: BaseException) -> str:
        adapter = self._adapters.get(target.provider)
        text = f"{type(exc).__name__}: {exc}" if not isinstance(exc, (ConfigError, ProviderTransientError)) else str(exc)
        if adapter is not None:
            return adapter.redact(text)[:400]
        from ..core.utils import redact_secrets

        return redact_secrets(text)[:400]

    # -- chat
    def prepare_chat(self, target: Target, messages: list[dict[str, Any]], *, json_mode: bool) -> ChatRequest:
        """Capability and token-limit checks; may truncate (``on_overflow: truncate``)."""
        tcfg = target.config
        needs_vision = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in messages)
        est = messages_tokens(messages)
        caps = self.capabilities(target.provider, target.model, discover=est > 6000)
        if needs_vision and not caps.vision:
            raise CapabilityError(f"{target.ref} is not known to accept images; set ai.providers.{target.provider}.models."
                                  f"{target.model}.vision: true if it does")
        max_out = (tcfg.max_output_tokens if tcfg else None) or caps.max_output_tokens
        if caps.context_window:
            reserve = max_out or min(DEFAULT_OUTPUT_RESERVE, caps.context_window // 4)
            budget = caps.context_window - reserve
            if est > budget:
                policy = tcfg.on_overflow if tcfg else "fallback"
                if policy == "truncate":
                    messages = _truncate_messages(messages, est - budget)
                else:
                    err = TokenLimitError(f"{target.ref}: prompt is about {est} tokens; the model accepts {budget} "
                                          f"({caps.context_window} context - {reserve} reserved for output)")
                    err.stop_chain = policy == "error"  # type: ignore[attr-defined]
                    raise err
        temperature = tcfg.temperature if tcfg and tcfg.temperature is not None else self.cfg.synthesis.temperature
        return ChatRequest(model=target.model, messages=messages, temperature=temperature, max_tokens=max_out,
                           json_mode=json_mode and caps.json_mode, params=dict(tcfg.params) if tcfg else {})

    def chat_target(self, target: Target, messages: list[dict[str, Any]], *, json_mode: bool = False) -> ChatResponse:
        """One attempt on one target, recorded."""
        try:
            adapter = self.adapter(target.provider)
            req = self.prepare_chat(target, messages, json_mode=json_mode)
            resp = adapter.chat(req)
        except Exception as exc:
            self._record(target, False, exc=exc)
            raise
        self._record(target, True, latency_ms=resp.latency_ms, usage=resp.usage.as_dict())
        return resp

    def _run_chain(self, task: str, op: Callable[[Target], T], *, attempts: int = 2) -> T:
        targets = self.targets(task)
        if not targets:
            raise RouterError(task, [])
        start = len(self.calls)
        for target in targets:
            for attempt in range(1, attempts + 1):
                try:
                    return op(target)
                except TokenLimitError as exc:
                    if getattr(exc, "stop_chain", False):
                        raise RouterError(task, self.calls[start:]) from exc
                    break
                except ConfigError:
                    break  # fatal for this model: next fallback
                except Exception:  # noqa: BLE001 - transient: retry, then next fallback
                    if attempt < attempts:
                        time.sleep(min(2 ** attempt, 8))
        raise RouterError(task, self.calls[start:])

    def chat(self, task: str, system: str | None, user: str | list[dict[str, Any]], *, json_mode: bool = False,
             attempts: int = 2) -> ChatResponse:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": user})
        return self._run_chain(task, lambda t: self.chat_target(t, messages, json_mode=json_mode), attempts=attempts)

    def vision(self, prompt: str, images: list[tuple[str | None, Path]], *, json_mode: bool = False) -> ChatResponse:
        """Images with optional labels (``F1``...) followed by the prompt, on the ``vision`` task."""
        parts: list[dict[str, Any]] = []
        for label, path in images:
            if label:
                parts.append({"type": "text", "text": label})
            parts.append(image_part(path))
        parts.append({"type": "text", "text": prompt})
        return self.chat("vision", None, parts, json_mode=json_mode)

    # -- other tasks
    def _timed(self, target: Target, fn: Callable[[ProviderAdapter], Any]) -> Any:
        try:
            out = fn(self.adapter(target.provider))
        except Exception as exc:
            self._record(target, False, exc=exc)
            raise
        usage = out.usage.as_dict() if hasattr(out, "usage") else None
        self._record(target, True, latency_ms=getattr(out, "latency_ms", 0), usage=usage)
        return out

    def embed(self, texts: list[str], *, task: str = "embeddings") -> EmbeddingResponse:
        return self._run_chain(task, lambda t: self._timed(t, lambda a: a.embed(t.model, texts, t.config.params if t.config else None)))

    def transcribe(self, path: Path, *, language: str | None = None, timed: bool = False) -> TranscriptionResponse:
        return self._run_chain("transcription", lambda t: self._timed(
            t, lambda a: a.transcribe(t.model, path, language=language, timed=timed, params=t.config.params if t.config else None)))

    def classify(self, text: str, labels: list[str], *, instruction: str = "") -> str:
        """One label from ``labels``; the model answers ``{"label": ...}``. An unknown label is a transient failure."""
        import json

        prompt = (f"{instruction}\n\n" if instruction else "") + "Labels: " + json.dumps(labels, ensure_ascii=False) + \
            '\nAnswer with JSON {"label": "<one of the labels>"} only.\n\nText:\n' + text

        def op(t: Target) -> str:
            resp = self.chat_target(t, [{"role": "user", "content": prompt}], json_mode=True)
            try:
                label = json.loads(resp.text[resp.text.find("{"): resp.text.rfind("}") + 1]).get("label")
            except (ValueError, AttributeError):
                label = None
            if label not in labels:
                raise ProviderTransientError(f"{t.ref}: answered a label outside {labels}")
            return str(label)

        return self._run_chain("classification", op)

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        """Relevance per document: the provider's ``/rerank`` endpoint, else cosine similarity of embeddings."""

        def op(t: Target) -> list[float]:
            caps = self.capabilities(t.provider, t.model)
            if caps.rerank:
                started = time.perf_counter()
                try:
                    scores = self.adapter(t.provider).rerank(t.model, query, documents, t.config.params if t.config else None)
                except Exception as exc:
                    self._record(t, False, exc=exc)
                    raise
                self._record(t, True, latency_ms=round((time.perf_counter() - started) * 1000))
                return scores
            emb = self._timed(t, lambda a: a.embed(t.model, [query, *documents], t.config.params if t.config else None))
            q, *docs = emb.vectors
            return [_cosine(q, d) for d in docs]

        return self._run_chain("reranking", op)

    def summary(self) -> dict[str, Any]:
        ok = [c for c in self.calls if c.ok]
        return {
            "calls": len(self.calls), "failed": len(self.calls) - len(ok),
            "latency_ms": sum(c.latency_ms for c in self.calls),
            "prompt_tokens": sum(c.prompt_tokens for c in ok), "completion_tokens": sum(c.completion_tokens for c in ok),
            "records": [c.as_dict() for c in self.calls],
        }


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class RoutedProvider(BaseProvider):
    """A routed ``provider:model`` seen by the synthesizer as a ``BaseProvider`` (one attempt per call)."""

    def __init__(self, router: ModelRouter, target: Target):
        super().__init__()
        self.router = router
        self.target = target
        self.name = target.ref
        self.last_latency_ms = 0

    def complete(self, system: str, user: str, cfg: Config) -> str:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        try:
            resp = self.router.chat_target(self.target, messages, json_mode=True)
        except ProviderFatalError:
            raise
        self.last_usage = resp.usage.as_dict()
        self.last_latency_ms = resp.latency_ms
        return resp.text


def routed_provider(cfg: Config, ref: str, task: str, router: ModelRouter | None = None) -> RoutedProvider:
    """Build the provider for ``ref`` and fail now (``ConfigError``) if its key is missing or its name unknown."""
    router = router or ModelRouter(cfg)
    target = router.target(task, ref)
    router.adapter(target.provider)  # resolves the connection and its key
    return RoutedProvider(router, target)


def routing_status(cfg: Config) -> dict[str, Any]:
    """Per configured task: each model in the chain with whether its provider resolves and has its key.
    Never contains key values. Unconfigured tasks report the legacy setting they fall back to."""
    legacy = {
        "synthesis": f"synthesis.provider: {cfg.synthesis.provider}" + (f" (fallback {cfg.synthesis.fallback_provider})"
                                                                         if cfg.synthesis.fallback_provider else ""),
        "extraction": "same as synthesis",
        "vision": f"gemini SDK, extraction.vision_model: {cfg.extraction.vision_model}",
        "transcription": f"extraction.whisper_provider: {cfg.extraction.whisper_provider}",
        "embeddings": "not used by the pipeline unless configured",
        "classification": "not used by the pipeline unless configured",
        "reranking": "not used by the pipeline unless configured",
    }
    out: dict[str, Any] = {}
    for task in TASKS:
        tcfg = getattr(cfg.ai.tasks, task)
        if tcfg is None:
            out[task] = {"routed": False, "legacy": legacy[task], "chain": []}
            continue
        chain = []
        for i, ref in enumerate(tcfg.chain()):
            provider, model = split_model_ref(ref)
            entry: dict[str, Any] = {"ref": ref, "provider": provider, "model": model, "fallback_index": i}
            try:
                rp = resolve_provider(cfg, provider, require_key=False)
                entry.update(key_env=rp.api_key_env, key_set=bool(rp.api_key) if rp.auth != "none" else None,
                             ready=rp.auth == "none" or bool(rp.api_key), local=rp.local, base_url=rp.base_url)
                caps = detect_capabilities(rp, model)
                entry["capabilities"] = caps.as_dict()
            except ConfigError as exc:
                entry.update(ready=False, error=str(exc)[:300])
            chain.append(entry)
        out[task] = {"routed": True, "chain": chain, "ready": any(e.get("ready") for e in chain),
                     "on_overflow": tcfg.on_overflow, "max_output_tokens": tcfg.max_output_tokens}
    return out


__all__ = [
    "routing_status",
    "CallRecord", "ModelRouter", "RoutedProvider", "RouterError", "Target", "clear_discovery_cache", "discovered_models",
    "estimate_tokens", "messages_tokens", "routed_provider",
]
