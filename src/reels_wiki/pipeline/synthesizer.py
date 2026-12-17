"""LLM structured synthesis (Groq or Gemini) with validation-repair retries and provider fallback."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import Any, Callable, TypeVar

import httpx
from pydantic import ValidationError

from ..core.config import Config, ConfigError
from ..core.exporter import NoteContext
from ..core.knowledge import KnowledgeExtraction
from ..core.models import AtomicNoteSynthesis, RawReelArtifact, SynthesisMetrics
from ..core.utils import redact_secrets, slugify
from ..knowledge.extraction import (
    EvidenceChunk,
    EvidenceWindow,
    KnowledgeResult,
    build_evidence_window,
    finalize,
    to_atomic_note,
    validate_chunk,
)
from ..prompts import render_prompt

log = logging.getLogger("reels_wiki.ai")


def log_metrics(metrics: SynthesisMetrics, cfg: Config) -> None:
    """One processing-log line per finished synthesis/extraction: provider, model, latency, tokens, errors."""
    if not cfg.ai.log_calls:
        return
    log.info("%s done provider=%s model=%s latency_ms=%d calls=%d tokens_in=%d tokens_out=%d retries=%d%s",
             metrics.task or "synthesis", metrics.provider, metrics.model, metrics.latency_ms, metrics.calls,
             metrics.prompt_tokens, metrics.completion_tokens, metrics.retries,
             f" after_failures={len(metrics.errors)}: {' | '.join(metrics.errors)[:600]}" if metrics.errors else "")


class SynthesisError(RuntimeError):
    """All providers/retries exhausted."""


SYSTEM_PROMPT = render_prompt("synthesis_system.j2")
KNOWLEDGE_SYSTEM_PROMPT = render_prompt("knowledge_system.j2")

# JSON schema for providers that support schema-constrained decoding (Gemini). Set per request.
_RESPONSE_SCHEMA: ContextVar[dict[str, Any] | None] = ContextVar("reels_wiki_response_schema", default=None)
T = TypeVar("T")


def _schema_text() -> str:
    return json.dumps(AtomicNoteSynthesis.model_json_schema(), ensure_ascii=False, indent=1)


def build_user_prompt(
    artifact: RawReelArtifact,
    ctx: NoteContext,
    max_chars: int,
    *,
    folder_prompts: dict[str, str] | None = None,
) -> str:
    raw_sections = [
        ("Caption", artifact.caption),
        ("Subtitles / audio transcript", artifact.transcript),
        ("On-screen text & visuals (OCR/VLM)", artifact.visual_notes),
    ]
    budget = max_chars
    sections: list[tuple[str, str]] = []
    for label, text in raw_sections:
        text = (text or "").strip()
        if not text:
            continue
        text = text[: max(budget, 0)]
        budget -= len(text)
        sections.append((label, text))
    return render_prompt(
        "synthesis_user.j2",
        vault_block=ctx.prompt_block(),
        folder_prompts=folder_prompts or {},
        schema_text=_schema_text(),
        creator=artifact.creator or "unknown",
        url=artifact.url,
        duration=artifact.duration or "unknown",
        upload_date=artifact.upload_date or "unknown",
        sections=sections,
    )


# ---------------------------------------------------------------------- providers
class BaseProvider(ABC):
    """Abstract base class for LLM synthesis providers."""

    name: str

    def __init__(self) -> None:
        self._local = threading.local()
        self._local.usage = {}

    @property
    def last_usage(self) -> dict[str, int]:
        local = getattr(self, "_local", None)
        val = getattr(local, "usage", None) if local is not None else None
        return val if isinstance(val, dict) else {}

    @last_usage.setter
    def last_usage(self, value: dict[str, int]) -> None:
        if not hasattr(self, "_local"):
            self._local = threading.local()
        self._local.usage = value

    @abstractmethod
    def complete(self, system: str, user: str, cfg: Config) -> str:
        """Send system and user prompts and return the raw model response text."""

    def __call__(self, system: str, user: str, cfg: Config) -> str:
        return self.complete(system, user, cfg)


class GroqProvider(BaseProvider):
    """Groq chat-completions synthesis provider."""

    name = "groq"

    def complete(self, system: str, user: str, cfg: Config) -> str:
        try:
            from groq import Groq
        except ImportError as exc:
            raise ConfigError('groq is not installed: pip install "reels-wiki[groq]"') from exc

        client = Groq(api_key=cfg.require_key("groq"))
        resp = client.chat.completions.create(
            model=cfg.synthesis.groq_model,
            temperature=cfg.synthesis.temperature,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        )
        usage = getattr(resp, "usage", None)
        self.last_usage = (
            {
                "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
            }
            if usage
            else {}
        )
        return resp.choices[0].message.content or ""


class GeminiProvider(BaseProvider):
    """Google Gemini structured-output synthesis provider."""

    name = "gemini"

    def complete(self, system: str, user: str, cfg: Config) -> str:
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise ConfigError('google-genai is not installed: pip install "reels-wiki[gemini]"') from exc

        client = genai.Client(api_key=cfg.require_key("gemini"))
        kwargs: dict[str, Any] = dict(
            system_instruction=system,
            temperature=cfg.synthesis.temperature,
            response_mime_type="application/json",
        )
        try:  # JSON-schema-constrained decoding when the installed SDK supports it
            schema = _RESPONSE_SCHEMA.get() or AtomicNoteSynthesis.model_json_schema()
            config = types.GenerateContentConfig(**kwargs, response_json_schema=schema)
        except (TypeError, ValidationError):
            config = types.GenerateContentConfig(**kwargs)
        resp = client.models.generate_content(model=cfg.synthesis.gemini_model, contents=user, config=config)
        meta = getattr(resp, "usage_metadata", None)
        self.last_usage = (
            {
                "prompt_tokens": int(getattr(meta, "prompt_token_count", 0) or 0),
                "completion_tokens": int(getattr(meta, "candidates_token_count", 0) or 0),
                "total_tokens": int(getattr(meta, "total_token_count", 0) or 0),
            }
            if meta
            else {}
        )
        return resp.text or ""


class OllamaProvider(BaseProvider):
    """Local OpenAI-compatible (Ollama) synthesis provider."""

    name = "ollama"

    def complete(self, system: str, user: str, cfg: Config) -> str:
        url = f"{cfg.synthesis.ollama_base_url.rstrip('/')}/chat/completions"
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {cfg.synthesis.ollama_api_key}"},
            json={
                "model": cfg.synthesis.ollama_model,
                "temperature": cfg.synthesis.temperature,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
            timeout=120.0,
        )
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage") or {}
        self.last_usage = {
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
        }
        return (data["choices"][0]["message"].get("content") or "").strip()


PROVIDERS: dict[str, BaseProvider | Callable[[str, str, Config], str]] = {
    "groq": GroqProvider(),
    "gemini": GeminiProvider(),
    "ollama": OllamaProvider(),
}


def register_provider(provider: BaseProvider) -> None:
    """Register a custom ``BaseProvider`` implementation by its ``name``."""
    PROVIDERS[provider.name] = provider


def provider_chain(cfg: Config, task: str = "synthesis") -> list[str]:
    """Providers to try in order. Mock mode (Studio S3) uses only the mock provider and never a fallback.

    With ``ai.tasks.<task>`` configured (BYOK) the chain is that task's ``provider:model`` references; otherwise it
    is the legacy ``synthesis.provider`` + ``synthesis.fallback_provider`` pair. ``extraction`` falls back to the
    ``synthesis`` task's routing."""
    if cfg.mock.enabled:
        if "mock" not in PROVIDERS:
            from ..providers.mock import MockProvider  # same layer; imported lazily to avoid an import cycle

            register_provider(MockProvider())
        return ["mock"]
    routed = getattr(cfg.ai.tasks, task, None) or (cfg.ai.tasks.synthesis if task == "extraction" else None)
    if routed is not None:
        return routed.chain()
    providers: list[str] = [cfg.synthesis.provider]
    if cfg.synthesis.fallback_provider and cfg.synthesis.fallback_provider != cfg.synthesis.provider:
        providers.append(cfg.synthesis.fallback_provider)
    return providers


def parse_json_object(raw: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise json.JSONDecodeError("no JSON object found", text, 0)
    return json.loads(text[start : end + 1])


def _is_routed(provider: str) -> bool:
    """``provider:model`` references go through the BYOK router; bare names are legacy/registered providers."""
    return ":" in provider and provider not in PROVIDERS


def _provider_label(provider: str) -> str:
    return provider.split(":", 1)[0] if _is_routed(provider) else provider


def _provider_model(provider: str, cfg: Config) -> str | None:
    if _is_routed(provider):
        return provider.split(":", 1)[1]
    return getattr(cfg.synthesis, f"{provider}_model", None)


def _resolve_impl(provider: str, cfg: Config, task: str) -> BaseProvider | Callable[[str, str, Config], str]:
    if not _is_routed(provider):
        cfg.require_key(provider)
        return PROVIDERS[provider]
    from ..providers.router import routed_provider  # same layer; lazy to avoid an import cycle

    return routed_provider(cfg, provider, task)  # raises ConfigError now when the key is missing


def _run_provider(provider: str, user: str, cfg: Config) -> tuple[AtomicNoteSynthesis, SynthesisMetrics]:
    return _run_structured(provider, SYSTEM_PROMPT, user, cfg, AtomicNoteSynthesis.model_validate, task="synthesis")


def _run_structured(
    provider: str, system: str, user: str, cfg: Config, parse: Callable[[dict], T], *, task: str = "synthesis"
) -> tuple[T, SynthesisMetrics]:
    """Call ``provider`` until ``parse`` accepts its JSON, asking it to repair invalid replies."""
    impl = _resolve_impl(provider, cfg, task)
    prompt: str = user
    last_err: Exception | None = None
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    retries = 0
    latency_ms = 0
    calls = 0
    for attempt in range(1, cfg.synthesis.max_retries + 1):
        try:
            if isinstance(impl, BaseProvider):
                impl.last_usage = {}
            calls += 1
            started = time.perf_counter()
            try:
                raw = impl(system, prompt, cfg)
            finally:
                latency_ms += round((time.perf_counter() - started) * 1000)
            usage = impl.last_usage if isinstance(impl, BaseProvider) else {}
            prompt_tokens += int(usage.get("prompt_tokens", 0))
            completion_tokens += int(usage.get("completion_tokens", 0))
            total_tokens += int(usage.get("total_tokens", 0))
            parsed = parse(parse_json_object(raw))
            metrics = SynthesisMetrics(
                provider=_provider_label(provider),
                model=_provider_model(provider, cfg),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                retries=retries,
                task=task,
                latency_ms=latency_ms,
                calls=calls,
            )
            return parsed, metrics
        except (ValidationError, json.JSONDecodeError, ValueError) as exc:
            last_err = exc  # model produced bad JSON: tell it what was wrong and retry
            retries += 1
            prompt = f"{user}\n\nYour previous reply was invalid ({str(exc)[:400]}). Return corrected JSON only."
        except ConfigError:
            raise
        except Exception as exc:  # noqa: BLE001 - network/rate-limit/provider errors
            last_err = exc
            retries += 1
            if attempt < cfg.synthesis.max_retries:
                time.sleep(min(2 ** attempt, 20))
    raise SynthesisError(redact_secrets(f"{provider} failed after {cfg.synthesis.max_retries} attempts: {last_err}"))


def _chain_error(provider: str, exc: Exception) -> str:
    return redact_secrets(str(exc) if provider in str(exc) else f"{provider}: {exc}")[:400]


# ---------------------------------------------------------------------- normalisation
def normalize_synthesis(syn: AtomicNoteSynthesis, ctx: NoteContext, artifact: RawReelArtifact) -> AtomicNoteSynthesis:
    """Enforce vault rules on whatever the model returned (valid folder, ASCII slug, clean tags)."""
    if not syn.should_keep:
        return syn
    slug = slugify(syn.slug) or slugify(syn.title) or f"reel-{artifact.shortcode.lower()}"
    folder = ctx.resolve_folder(syn.target_folder) or ctx.default_folder
    tags: list[str] = []
    for tag in syn.tags:
        clean = slugify(tag.lstrip("#").replace("/", "-"))
        if clean and clean not in tags:
            tags.append(clean)
    existing, unknown = ctx.resolve_wikilinks(syn.related_wikilinks)
    # Unknown names are kept; the writer re-resolves them and renders them as plain-text "new candidates".
    return syn.model_copy(
        update={
            "slug": slug,
            "target_folder": folder,
            "tags": tags[:8],
            "related_wikilinks": existing + unknown,
            "for_future_agent": [b.strip() for b in syn.for_future_agent if b.strip()],
        }
    )


def build_knowledge_prompt(artifact: RawReelArtifact, chunk: EvidenceChunk, chunk_count: int) -> str:
    return render_prompt(
        "knowledge_user.j2",
        schema_text=json.dumps(KnowledgeExtraction.model_json_schema(), ensure_ascii=False, indent=1),
        platform=artifact.platform or "unknown",
        creator=artifact.creator or "unknown",
        title=artifact.title or "",
        duration=artifact.duration or "unknown",
        chunk_number=chunk.index + 1,
        chunk_count=chunk_count,
        evidence=chunk.render(),
    )


def _extract_chunk(provider: str, artifact: RawReelArtifact, chunk: EvidenceChunk, window: EvidenceWindow,
                   result: KnowledgeResult, cfg: Config) -> SynthesisMetrics:
    user = build_knowledge_prompt(artifact, chunk, len(window.chunks))

    def parse(raw: dict) -> dict:
        # Whole-response contract errors raise here and trigger the repair prompt; per-item problems are
        # rejected and logged by validate_chunk on the accepted response.
        KnowledgeExtraction.model_validate(raw)
        return raw

    token = _RESPONSE_SCHEMA.set(KnowledgeExtraction.model_json_schema())
    try:
        raw, metrics = _run_structured(provider, KNOWLEDGE_SYSTEM_PROMPT, user, cfg, parse, task="extraction")
    finally:
        _RESPONSE_SCHEMA.reset(token)
    validate_chunk(raw, chunk, window, result)
    return metrics


def extract_knowledge(artifact: RawReelArtifact, cfg: Config) -> tuple[KnowledgeResult, SynthesisMetrics]:
    """Run the evidence-id contract over every evidence chunk with provider fallback (KN-1)."""
    window = build_evidence_window(artifact, cfg.synthesis.max_input_chars)
    providers = provider_chain(cfg, "extraction")
    errors: list[str] = []
    for provider in providers:
        result = KnowledgeResult(source_id=window.source_id)
        total = SynthesisMetrics(provider=_provider_label(provider), model=_provider_model(provider, cfg), task="extraction",
                                 errors=list(errors))
        try:
            for chunk in window.chunks:
                m = _extract_chunk(provider, artifact, chunk, window, result, cfg)
                total.prompt_tokens += m.prompt_tokens
                total.completion_tokens += m.completion_tokens
                total.total_tokens += m.total_tokens
                total.retries += m.retries
                total.latency_ms += m.latency_ms
                total.calls += m.calls
            log_metrics(total, cfg)
            return finalize(result), total
        except (SynthesisError, ConfigError) as exc:
            errors.append(_chain_error(provider, exc))
            if cfg.ai.log_calls:
                log.warning("model failed provider=%s model=%s error=%s: %s", _provider_label(provider), _provider_model(provider, cfg),
                            getattr(exc, "code", type(exc).__name__), errors[-1])
            if getattr(exc, "stop_chain", False):
                break
    raise SynthesisError(" | ".join(errors))


def synthesize(artifact: RawReelArtifact, ctx: NoteContext, cfg: Config) -> AtomicNoteSynthesis:
    """Timed wrapper around :func:`_synthesize`; the wall-clock time is recorded as the ``synthesize`` stage."""
    t0 = time.perf_counter()
    syn = _synthesize(artifact, ctx, cfg)
    artifact.record_stage("synthesize", (time.perf_counter() - t0) * 1000)
    return syn


def _synthesize(artifact: RawReelArtifact, ctx: NoteContext, cfg: Config) -> AtomicNoteSynthesis:
    """Return a normalised synthesis. Content-free artifacts are skipped without spending an LLM call.

    With ``synthesis.contract: knowledge`` the model follows the evidence-id contract and the validated
    result is kept on ``artifact.knowledge`` for the library; the note is built by ``to_atomic_note``.
    """
    if not artifact.has_content():
        return AtomicNoteSynthesis(should_keep=False, skip_reason="No extractable content (empty caption, transcript and visuals)")
    # Without a vault there is no note to write, so the evidence-id contract is used and its items are the output.
    if cfg.synthesis.contract == "knowledge" or not cfg.has_vault:
        result, metrics = extract_knowledge(artifact, cfg)
        artifact.synthesis_metrics = metrics
        artifact.attach_knowledge(result)
        return normalize_synthesis(to_atomic_note(result), ctx, artifact)
    user = build_user_prompt(
        artifact,
        ctx,
        cfg.synthesis.max_input_chars,
        folder_prompts=cfg.synthesis.folder_prompts,
    )
    providers = provider_chain(cfg, "synthesis")
    errors: list[str] = []
    for provider in providers:
        try:
            syn, metrics = _run_provider(provider, user, cfg)
            metrics.errors = list(errors)
            artifact.synthesis_metrics = metrics
            log_metrics(metrics, cfg)
            return normalize_synthesis(syn, ctx, artifact)
        except (SynthesisError, ConfigError) as exc:
            errors.append(_chain_error(provider, exc))
            if cfg.ai.log_calls:
                log.warning("model failed provider=%s model=%s error=%s: %s", _provider_label(provider), _provider_model(provider, cfg),
                            getattr(exc, "code", type(exc).__name__), errors[-1])
            if getattr(exc, "stop_chain", False):
                break
    raise SynthesisError(" | ".join(errors))
