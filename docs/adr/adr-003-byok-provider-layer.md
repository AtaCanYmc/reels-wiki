# ADR-003: Provider-Independent AI Layer (Bring Your Own Key)

- **Status**: Accepted
- **Date**: 2026-12-17
- **Scope**: `core/ai_config.py`, `providers/adapters.py`, `providers/router.py`, `interfaces/provider_service.py`

## Context

Synthesis, frame reading and transcription were wired to three vendors: the Groq SDK, the Google GenAI SDK and an
Ollama endpoint, chosen with `synthesis.provider: groq | gemini | ollama`. Supporting OpenRouter, Qwen, OpenAI,
LM Studio, vLLM or a self-hosted gateway meant code changes in the pipeline. Users want to connect any compatible
cloud or local model with their own key, pick models per task, and fall back when one fails.

## Options considered

| Option | For | Against |
| :--- | :--- | :--- |
| LiteLLM as a core dependency | 100+ providers, cost tables, mature error mapping | Pulls `openai`, `tiktoken`, `tokenizers`, `huggingface-hub`, `aiohttp`, `boto3`, `jsonschema` and more into a local-first CLI (litellm 1.114.0 on PyPI, Dec 2026). Its PyPI releases 1.82.7 and 1.82.8 were backdoored in March 2026 (credential stealer), which is a direct risk for a tool that handles API keys. Fast-moving API surface |
| One SDK per vendor | Native features | Every new vendor is new code and a new dependency; does not reach arbitrary endpoints |
| In-house adapter over the OpenAI-compatible wire protocol, LiteLLM optional | No new dependency (`httpx` is already one); every listed vendor and local server speaks `/chat/completions`; small, auditable, testable offline with `httpx.MockTransport` | We maintain error mapping and capability hints ourselves |

## Decision

1. A unified `ProviderAdapter` interface (`chat`, `embed`, `transcribe`, `rerank`, `list_models`) with an
   `OpenAICompatibleAdapter` (httpx, no redirects, key sent only as configured) and an optional `LiteLLMAdapter`
   that imports `litellm` only when a provider sets `kind: litellm`. LiteLLM is not a dependency.
2. Configuration in `config.yaml` under `ai:`: named providers (`ai.providers`) and per-task routing
   (`ai.tasks.<synthesis|extraction|vision|transcription|embeddings|classification|reranking>`) with ordered
   fallbacks. Built-in presets (groq, gemini, openai, openrouter, qwen, mistral, deepseek, together, ollama,
   lmstudio, vllm) work with no provider entry.
3. Keys are referenced by environment variable name (`api_key_env`), stored in the `.env` beside `config.yaml`
   (mode 600), never accepted in YAML, never returned by the API and redacted from every error and log line.
4. Backward compatibility: with no `ai.tasks.<task>` the existing `synthesis.*` and `extraction.*` code paths run
   unchanged, including the Groq and Gemini SDK paths. Artifacts written without the new telemetry are
   byte-identical to before.
5. Errors are classified: `ProviderFatalError` (missing or rejected key, unknown model, context overflow,
   unsupported capability) skips straight to the next model; transient errors (429, 5xx, network) are retried
   first.

## Consequences

- Any OpenAI-compatible cloud or local model can be used without changes to the core.
- Capability detection is best effort (discovered `/models` metadata, then model-name hints, then presets);
  `ai.providers.<name>.models.<model>` overrides it when it is wrong.
- Token counts are estimated at 3.5 characters per token before a call; providers' own counts are recorded after.
- Embeddings, classification and reranking are routable and tested, but the built-in search still uses its
  existing local ranking; wiring them into search is follow-up work.
