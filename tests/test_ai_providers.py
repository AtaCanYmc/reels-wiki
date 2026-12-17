"""BYOK AI layer: config schema, adapters, capability detection, routing, fallbacks, token limits, telemetry and
secret handling. Offline: every HTTP exchange goes through ``httpx.MockTransport``."""
from __future__ import annotations

import json
import logging
import sys
import types
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from reels_wiki.core.ai_config import AIConfig, split_model_ref
from reels_wiki.core.config import ConfigError, validate_config_mapping
from reels_wiki.core.models import RawReelArtifact, SynthesisMetrics
from reels_wiki.providers import adapters, router
from reels_wiki.providers.adapters import (
    ChatRequest,
    LiteLLMAdapter,
    MissingCredentialError,
    ModelNotFoundError,
    OpenAICompatibleAdapter,
    ProviderAuthError,
    ProviderTransientError,
    TokenLimitError,
    detect_capabilities,
    resolve_provider,
)
from reels_wiki.providers.router import ModelRouter, RouterError

KEY = "sk-or-v1-routertestkey0123456789"
Handler = Callable[[httpx.Request], httpx.Response]


def _cfg(tmp_path: Path, ai: dict[str, Any] | None = None, **extra: Any):
    data: dict[str, Any] = {"library_path": str(tmp_path), **extra}
    if ai is not None:
        data["ai"] = ai
    return validate_config_mapping(data)


def _chat_reply(text: str, prompt: int = 11, completion: int = 7, model: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}}
    if model:
        out["model"] = model
    return out


@pytest.fixture()
def transport(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], list[httpx.Request]]:
    """Route every OpenAI-compatible adapter through a mock handler; returns the list of requests seen."""

    def install(handler: Handler) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        def wrapped(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return handler(req)

        monkeypatch.setattr(OpenAICompatibleAdapter, "transport", httpx.MockTransport(wrapped))
        return seen

    router.clear_discovery_cache()
    return install


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "MYLAB_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)


# ---------------------------------------------------------------------------------------------- config
def test_empty_ai_section_keeps_legacy_behaviour(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    assert cfg.ai == AIConfig()
    from reels_wiki.pipeline.synthesizer import provider_chain

    assert provider_chain(cfg) == ["groq"]
    assert provider_chain(cfg, "extraction") == ["groq"]


def test_model_refs_split_at_the_first_colon() -> None:
    assert split_model_ref("ollama:llama3.1:8b") == ("ollama", "llama3.1:8b")
    assert split_model_ref("openrouter:qwen/qwen3-235b-a22b") == ("openrouter", "qwen/qwen3-235b-a22b")
    for bad in ("nocolon", ":model", "Bad:model", "x: "):
        with pytest.raises(ValueError):
            split_model_ref(bad)


@pytest.mark.parametrize(("ai", "needle"), [
    ({"tasks": {"synthesis": {"model": "nowhere:m"}}}, "neither in ai.providers nor a built-in preset"),
    ({"providers": {"lab": {"api_key_env": "sk-literal-key-123"}}}, "_API_KEY"),
    ({"providers": {"lab": {"base_url": "https://x.test/v1", "headers": {"Authorization": "Bearer abc"}}}}, "looks like a credential"),
    ({"providers": {"lab": {"base_url": "https://x.test/v1", "params": {"model": "x"}}}}, "adapter owns"),
    ({"providers": {"lab": {"base_url": "https://user:pw@x.test/v1"}}}, "credentials"),
    ({"providers": {"lab": {}}}, "set base_url"),
    ({"providers": {"Lab": {"base_url": "https://x.test/v1"}}}, "lowercase"),
    ({"providers": {"lab": {"preset": "nope"}}}, "unknown preset"),
    ({"unknown": 1}, "Extra inputs"),
])
def test_invalid_ai_config_is_rejected_with_an_actionable_message(tmp_path: Path, ai: dict, needle: str) -> None:
    with pytest.raises(ConfigError) as exc:
        _cfg(tmp_path, ai)
    assert needle in str(exc.value)


def test_routed_tasks_build_chains_and_extraction_follows_synthesis(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, {"tasks": {"synthesis": {"model": "openrouter:qwen/qwen3", "fallbacks": ["groq:llama", "openrouter:qwen/qwen3"]}}})
    from reels_wiki.pipeline.synthesizer import provider_chain

    assert provider_chain(cfg) == ["openrouter:qwen/qwen3", "groq:llama"]  # duplicates dropped
    assert provider_chain(cfg, "extraction") == ["openrouter:qwen/qwen3", "groq:llama"]
    assert cfg.ai.env_vars() == {"GROQ_API_KEY": ["groq"], "OPENROUTER_API_KEY": ["openrouter"]}


def test_ai_config_schema_has_descriptions_for_the_studio_editor() -> None:
    schema = AIConfig.model_json_schema()
    prov = schema["$defs"]["AIProviderConfig"]["properties"]
    assert all("description" in p for p in prov.values())


# ---------------------------------------------------------------------------------------------- resolution
def test_resolve_preset_custom_and_legacy_ollama(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, {"providers": {"lab": {"base_url": "http://127.0.0.1:8000/v1", "auth": "none"},
                                        "azure": {"base_url": "https://r.openai.azure.com/openai/v1", "api_key_env": "AZURE_OPENAI_API_KEY",
                                                  "auth": "header", "auth_header": "api-key"}}},
               synthesis={"ollama_base_url": "http://gpu-box:11434/v1"})
    rp = resolve_provider(cfg, "openrouter")
    assert rp.base_url == "https://openrouter.ai/api/v1" and rp.api_key == KEY and rp.auth == "bearer"
    assert KEY not in repr(rp) and "key_set" in rp.public() and KEY not in json.dumps(rp.public())
    assert resolve_provider(cfg, "ollama").base_url == "http://gpu-box:11434/v1"  # legacy setting wins
    lab = resolve_provider(cfg, "lab")
    assert lab.auth == "none" and lab.local
    with pytest.raises(MissingCredentialError, match="AZURE_OPENAI_API_KEY is not set"):
        resolve_provider(cfg, "azure")
    with pytest.raises(ConfigError, match="unknown AI provider"):
        resolve_provider(cfg, "nobody")


def test_placeholder_keys_do_not_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "your_openrouter_api_key")
    with pytest.raises(MissingCredentialError):
        resolve_provider(_cfg(tmp_path), "openrouter")


# ---------------------------------------------------------------------------------------------- adapter
def test_chat_sends_auth_params_and_reports_usage(tmp_path: Path, transport) -> None:
    cfg = _cfg(tmp_path, {"providers": {"openrouter": {"headers": {"X-Title": "reels-wiki"}, "params": {"top_p": 0.9}}}})
    seen = transport(lambda req: httpx.Response(200, json=_chat_reply('{"ok": true}', model="qwen/qwen3")))
    ad = adapters.make_adapter(resolve_provider(cfg, "openrouter"))
    resp = ad.chat(ChatRequest(model="qwen/qwen3", messages=[{"role": "user", "content": "hi"}], temperature=0.1, max_tokens=50,
                               json_mode=True, params={"seed": 7}))
    assert resp.text == '{"ok": true}' and resp.usage.total_tokens == 18 and resp.json_mode_used
    req = seen[0]
    assert str(req.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert req.headers["Authorization"] == f"Bearer {KEY}" and req.headers["X-Title"] == "reels-wiki"
    body = json.loads(req.content)
    assert body["top_p"] == 0.9 and body["seed"] == 7 and body["max_tokens"] == 50
    assert body["response_format"] == {"type": "json_object"} and body["model"] == "qwen/qwen3"


def test_header_auth_and_query_params(tmp_path: Path, transport, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azurekey0123456789")
    cfg = _cfg(tmp_path, {"providers": {"azure": {"base_url": "https://r.openai.azure.com/openai", "api_key_env": "AZURE_OPENAI_API_KEY",
                                                  "auth": "header", "auth_header": "api-key",
                                                  "query_params": {"api-version": "2024-10-21"}}}})
    seen = transport(lambda req: httpx.Response(200, json=_chat_reply("x")))
    adapters.make_adapter(resolve_provider(cfg, "azure")).chat(ChatRequest(model="gpt", messages=[{"role": "user", "content": "x"}]))
    assert seen[0].headers["api-key"] == "azurekey0123456789" and "Authorization" not in seen[0].headers
    assert seen[0].url.params["api-version"] == "2024-10-21"


@pytest.mark.parametrize(("status", "body", "exc"), [
    (401, {"error": {"message": f"Invalid API key {KEY}"}}, ProviderAuthError),
    (404, {"error": {"message": "model not found"}}, ModelNotFoundError),
    (400, {"error": {"message": "This model's maximum context length is 8192 tokens"}}, TokenLimitError),
    (429, {"error": {"message": "rate limited"}}, ProviderTransientError),
    (503, {"error": "overloaded"}, ProviderTransientError),
])
def test_http_errors_map_to_the_taxonomy_and_never_leak_the_key(tmp_path: Path, transport, status: int, body: dict, exc: type) -> None:
    transport(lambda req: httpx.Response(status, json=body))
    ad = adapters.make_adapter(resolve_provider(_cfg(tmp_path), "openrouter"))
    with pytest.raises(exc) as info:
        ad.chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}]))
    assert KEY not in str(info.value)


def test_network_errors_are_transient(tmp_path: Path, transport) -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused with {KEY}")

    transport(boom)
    ad = adapters.make_adapter(resolve_provider(_cfg(tmp_path), "openrouter"))
    with pytest.raises(ProviderTransientError) as info:
        ad.chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}]))
    assert KEY not in str(info.value)


def test_unsupported_response_format_is_retried_without_it(tmp_path: Path, transport) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "response_format" in json.loads(req.content):
            return httpx.Response(400, json={"error": {"message": "response_format is not supported by this model"}})
        return httpx.Response(200, json=_chat_reply("{}"))

    seen = transport(handler)
    ad = adapters.make_adapter(resolve_provider(_cfg(tmp_path), "openrouter"))
    resp = ad.chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}], json_mode=True))
    assert not resp.json_mode_used and len(seen) == 2
    ad.chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}], json_mode=True))
    assert len(seen) == 3  # remembered: no second rejected attempt


def test_embeddings_transcription_rerank_and_models(tmp_path: Path, transport) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": 1, "embedding": [0.0, 1.0]}, {"index": 0, "embedding": [1.0, 0.0]}],
                                             "usage": {"prompt_tokens": 4}})
        if path.endswith("/audio/transcriptions"):
            assert b"whisper-large-v3" in req.content and b'name="file"' in req.content
            return httpx.Response(200, json={"text": " hello ", "segments": [{"start": 0.0, "end": 1.5, "text": "hello"}]})
        if path.endswith("/rerank"):
            return httpx.Response(200, json={"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]})
        if path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen/qwen3", "context_length": 32768,
                                                       "architecture": {"input_modalities": ["text", "image"]}}]})
        return httpx.Response(404)

    transport(handler)
    ad = adapters.make_adapter(resolve_provider(_cfg(tmp_path), "openrouter"))
    emb = ad.embed("e", ["a", "b"])
    assert emb.vectors == [[1.0, 0.0], [0.0, 1.0]] and emb.usage.prompt_tokens == 4
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"\x00" * 10)
    tr = ad.transcribe("whisper-large-v3", audio, timed=True)
    assert tr.text == "hello" and tr.segments[0]["end"] == 1.5
    assert ad.rerank("r", "q", ["x", "y"]) == [0.1, 0.9]
    models = ad.list_models()
    assert models[0].id == "qwen/qwen3" and models[0].meta == {"context_window": 32768, "vision": True}


def test_capability_precedence(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, {"providers": {"openrouter": {"capabilities": {"context_window": 16000},
                                                       "models": {"tiny": {"json_mode": False, "context_window": 4096}}}}})
    rp = resolve_provider(cfg, "openrouter")
    caps = detect_capabilities(rp, "qwen/qwen2.5-vl-72b", {"context_window": 32768})
    assert caps.vision and caps.sources["vision"] == "name"
    assert caps.context_window == 16000 and caps.sources["context_window"] == "provider"
    tiny = detect_capabilities(rp, "tiny")
    assert not tiny.json_mode and tiny.context_window == 4096 and tiny.sources["json_mode"] == "model"
    emb = detect_capabilities(rp, "text-embedding-3-small")
    assert emb.embeddings and not emb.chat


def test_litellm_adapter_is_optional_and_maps_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path, {"providers": {"bedrock": {"kind": "litellm", "auth": "none"}}})
    rp = resolve_provider(cfg, "bedrock")
    ad = adapters.make_adapter(rp)
    assert isinstance(ad, LiteLLMAdapter)
    monkeypatch.setitem(sys.modules, "litellm", None)
    with pytest.raises(ConfigError, match="pip install litellm"):
        ad.chat(ChatRequest(model="bedrock/x", messages=[]))

    class AuthenticationError(Exception):
        pass

    calls: list[dict] = []

    def completion(**kw: Any) -> dict:
        calls.append(kw)
        if kw["model"] == "bad":
            raise AuthenticationError("denied")
        return {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}}

    monkeypatch.setitem(sys.modules, "litellm", types.SimpleNamespace(completion=completion))
    resp = ad.chat(ChatRequest(model="bedrock/x", messages=[{"role": "user", "content": "x"}], json_mode=True))
    assert resp.text == "ok" and resp.usage.total_tokens == 4 and calls[0]["response_format"] == {"type": "json_object"}
    with pytest.raises(ProviderAuthError):
        ad.chat(ChatRequest(model="bad", messages=[]))


# ---------------------------------------------------------------------------------------------- router
def _routed(tmp_path: Path, synthesis: dict[str, Any], providers: dict[str, Any] | None = None, **extra: Any):
    return _cfg(tmp_path, {"providers": providers or {}, "tasks": {"synthesis": synthesis}}, **extra)


def test_fallback_to_next_model_with_telemetry_and_redacted_logs(tmp_path: Path, transport, monkeypatch: pytest.MonkeyPatch,
                                                                 caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_routerfallbackkey123456")
    cfg = _routed(tmp_path, {"model": "openrouter:primary", "fallbacks": ["groq:backup"]})

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "openrouter.ai":
            return httpx.Response(401, json={"error": {"message": f"bad key {KEY}"}})
        return httpx.Response(200, json=_chat_reply("answer"))

    transport(handler)
    r = ModelRouter(cfg)
    with caplog.at_level(logging.INFO, logger="reels_wiki.ai"):
        resp = r.chat("synthesis", "sys", "user")
    assert resp.text == "answer"
    assert [(c.provider, c.ok, c.error_code, c.fallback_index) for c in r.calls] == [
        ("openrouter", False, "auth", 0), ("groq", True, None, 1)]
    assert r.summary()["prompt_tokens"] == 11
    assert KEY not in caplog.text and "gsk_routerfallbackkey123456" not in caplog.text
    assert "ai call ok task=synthesis provider=groq model=backup" in caplog.text


def test_every_model_failing_raises_router_error(tmp_path: Path, transport, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router.time, "sleep", lambda s: None)
    transport(lambda req: httpx.Response(503, json={"error": "down"}))
    r = ModelRouter(_routed(tmp_path, {"model": "openrouter:a", "fallbacks": ["openrouter:b"]}))
    with pytest.raises(RouterError, match="every model failed"):
        r.chat("synthesis", None, "x")
    assert len(r.calls) == 4  # two attempts each on a transient error


def test_token_limit_fallback_truncate_and_error(tmp_path: Path, transport, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_routerfallbackkey123456")
    seen = transport(lambda req: httpx.Response(200, json=_chat_reply("ok")))
    providers = {"openrouter": {"models": {"small": {"context_window": 1000}}}}
    long = "word " * 2000  # ~2900 estimated tokens

    r = ModelRouter(_routed(tmp_path, {"model": "openrouter:small", "fallbacks": ["groq:big"], "max_output_tokens": 200}, providers))
    r.chat("synthesis", None, long)
    assert r.calls[0].error_code == "context_overflow" and r.calls[1].ok and seen[-1].url.host == "api.groq.com"

    r = ModelRouter(_routed(tmp_path, {"model": "openrouter:small", "on_overflow": "truncate", "max_output_tokens": 200}, providers))
    r.chat("synthesis", None, long)
    sent = json.loads(seen[-1].content)["messages"][-1]["content"]
    assert sent.endswith("[input truncated to fit the model's context window]") and len(sent) < len(long)

    r = ModelRouter(_routed(tmp_path, {"model": "openrouter:small", "fallbacks": ["groq:big"], "on_overflow": "error"}, providers))
    with pytest.raises(RouterError):
        r.chat("synthesis", None, long)
    assert len(r.calls) == 1


def test_vision_needs_a_vision_capable_model(tmp_path: Path, transport) -> None:
    transport(lambda req: httpx.Response(200, json=_chat_reply("[]")))
    img = tmp_path / "f.jpg"
    img.write_bytes(b"\xff\xd8\xff")
    cfg = _cfg(tmp_path, {"tasks": {"vision": {"model": "openrouter:text-only", "fallbacks": ["openrouter:qwen/qwen2.5-vl-72b"]}}})
    r = ModelRouter(cfg)
    r.vision("read", [("F1", img)])
    assert r.calls[0].error_code == "unsupported" and r.calls[1].ok


def test_classify_and_rerank_via_embeddings(tmp_path: Path, transport) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": i, "embedding": v} for i, v in enumerate([[1, 0], [0, 1], [1, 0.1]])]})
        return httpx.Response(200, json=_chat_reply('{"label": "redis"}'))

    transport(handler)
    cfg = _cfg(tmp_path, {"tasks": {"classification": {"model": "openrouter:m"}, "reranking": {"model": "openrouter:text-embedding-3"}}})
    r = ModelRouter(cfg)
    assert r.classify("cache ttl", ["redis", "postgres"]) == "redis"
    scores = r.rerank("q", ["far", "near"])
    assert scores[1] > scores[0]


# ---------------------------------------------------------------------------------------------- pipeline
def _ctx(tmp_path: Path):
    from reels_wiki.vault.context import VaultContext

    (tmp_path / "_CLAUDE.md").write_text("Folders: `ideas/`.", encoding="utf-8")
    (tmp_path / "ideas").mkdir(exist_ok=True)
    return VaultContext.load(tmp_path)


def _artifact() -> RawReelArtifact:
    return RawReelArtifact(shortcode="ABCDEFGHIJK", url="https://www.instagram.com/reel/ABCDEFGHIJK/", caption="Redis TTL " * 30)


def test_synthesis_uses_routed_model_and_records_metrics(tmp_path: Path, transport, monkeypatch: pytest.MonkeyPatch) -> None:
    from reels_wiki.pipeline import synthesizer

    monkeypatch.setenv("GROQ_API_KEY", "gsk_routerfallbackkey123456")
    note = {"should_keep": True, "title": "Redis TTL", "slug": "redis-ttl", "target_folder": "", "tags": ["redis"],
            "core_insight": "Use TTL.", "for_future_agent": ["x"], "actionable_next_step": "y", "related_wikilinks": []}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "openrouter.ai":
            return httpx.Response(404, json={"error": {"message": "model not found"}})
        return httpx.Response(200, json=_chat_reply(json.dumps(note), prompt=100, completion=40))

    transport(handler)
    cfg = _routed(tmp_path, {"model": "openrouter:gone", "fallbacks": ["groq:openai/gpt-oss-120b"]}, vault_path=str(tmp_path))
    ctx = _ctx(tmp_path)
    art = _artifact()
    syn = synthesizer.synthesize(art, ctx, cfg)
    assert syn.title == "Redis TTL"
    m = art.synthesis_metrics
    assert isinstance(m, SynthesisMetrics)
    assert (m.provider, m.model, m.task, m.prompt_tokens, m.calls) == ("groq", "openai/gpt-oss-120b", "synthesis", 100, 1)
    assert m.errors and "openrouter" in m.errors[0] and "model not found" in m.errors[0]
    dumped = m.model_dump()
    assert dumped.get("latency_ms", 0) >= 0 and dumped["task"] == "synthesis" and dumped["errors"]


def test_missing_key_for_routed_model_falls_through_without_calls(tmp_path: Path, transport, monkeypatch: pytest.MonkeyPatch) -> None:
    from reels_wiki.pipeline import synthesizer

    monkeypatch.delenv("OPENROUTER_API_KEY")
    seen = transport(lambda req: httpx.Response(500))
    cfg = _routed(tmp_path, {"model": "openrouter:x"}, vault_path=str(tmp_path))
    with pytest.raises(synthesizer.SynthesisError, match="OPENROUTER_API_KEY is not set"):
        synthesizer.synthesize(_artifact(), _ctx(tmp_path), cfg)
    assert seen == []


def test_telemetry_fields_are_omitted_when_empty() -> None:
    assert set(SynthesisMetrics(provider="groq").model_dump()) == {"provider", "model", "prompt_tokens", "completion_tokens",
                                                                  "total_tokens", "retries"}


def test_routed_transcription_and_vision_in_the_extractor(tmp_path: Path, transport, monkeypatch: pytest.MonkeyPatch) -> None:
    from reels_wiki.pipeline import extractor

    monkeypatch.setenv("OPENAI_API_KEY", "sk-openaitestkey0123456789")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "spoken words", "segments": [{"start": 0, "end": 2, "text": "spoken words"}]})
        body = json.loads(req.content)
        assert body["messages"][0]["content"][0] == {"type": "text", "text": "F1"}
        assert body["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        return httpx.Response(200, json=_chat_reply('{"frames": [{"frame_index": 1, "ocr_text": "SET key", "description": "terminal"}]}'))

    transport(handler)
    cfg = _cfg(tmp_path, {"tasks": {"transcription": {"model": "openai:whisper-1"}, "vision": {"model": "openai:gpt-4o-mini"}}},
               extraction={"timed_segments": True})
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"\x00" * 16)
    monkeypatch.setattr(extractor, "_download", lambda url, tmp, fmt, ecfg: audio)
    text, source, segs = extractor._transcribe("https://x", tmp_path, cfg)
    assert (text, source, segs) == ("spoken words", "openai", [(0, 2000, "spoken words")])
    frame = tmp_path / "f.jpg"
    frame.write_bytes(b"\xff\xd8\xff")
    notes = extractor._vision_frame_notes([(frame, 1500)], cfg)
    assert notes == [(1500, "SET key terminal")]
    assert extractor._ROUTED_PRODUCER.get() == ("openai", "gpt-4o-mini")


def test_doctor_reports_routed_synthesis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from reels_wiki.interfaces.cli import run_doctor

    cfg = _routed(tmp_path, {"model": "openrouter:qwen/qwen3"}, vault_path=str(tmp_path))
    doc = run_doctor(cfg)
    assert doc["api_keys"]["ok"] and doc["api_keys"]["primary_provider"] == "openrouter:qwen/qwen3"
    assert KEY not in json.dumps(doc)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    assert not run_doctor(cfg)["api_keys"]["ok"]
