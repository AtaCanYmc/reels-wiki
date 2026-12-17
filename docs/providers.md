[Back to Documentation](README.md)

# Providers Guide (Groq, Gemini, Ollama and any OpenAI-compatible API)

How to obtain API keys, discover supported models, and configure extraction and synthesis providers in `reels-wiki`.
Sections 1 to 3 describe the built-in settings. Section 5 describes the provider-independent `ai:` layer: bring your
own key for OpenRouter, Qwen, OpenAI, Mistral, DeepSeek, Together, LM Studio, vLLM or any OpenAI-compatible
endpoint, with a model per task and fallbacks.

## Overview

| Provider | Used For | Env Variable | Default Models |
| :--- | :--- | :--- | :--- |
| `groq` | Audio transcription + LLM synthesis | `GROQ_API_KEY` | `whisper-large-v3-turbo`, `openai/gpt-oss-120b` |
| `gemini` | Frame OCR (Vision) + LLM synthesis | `GEMINI_API_KEY` | `gemini-2.5-flash` |
| `ollama` | Offline LLM synthesis | None (local HTTP) | `llama3.1:8b` |

---

## 1. Groq

Groq runs Whisper audio transcription (`Stage 2`) and fast structured-output LLM synthesis.

### Get an API key

1. Sign in at `https://console.groq.com/keys`.
2. Click **Create API Key**, copy the generated key, and store it in `.env` (or run `reels-sync init`):

   ```env
   GROQ_API_KEY=your_groq_api_key
   ```

### Find available models

- **Docs**: Check the current model catalog at `https://console.groq.com/docs/models`.
- **Live query from your environment** (shows models enabled on your account):

  ```bash
  python -c 'import os; from dotenv import load_dotenv; from groq import Groq; load_dotenv(".env"); print(sorted(m.id for m in Groq(api_key=os.environ["GROQ_API_KEY"]).models.list().data))'
  ```

### Configure in `config.yaml`

```yaml
extraction:
  whisper_provider: groq
  groq_whisper_model: whisper-large-v3-turbo

synthesis:
  provider: groq
  groq_model: openai/gpt-oss-120b
```

---

## 2. Google Gemini

Gemini powers frame OCR (`Stage 3` Vision fallback for text-on-screen Reels and image-only `/p/` carousels) and structured JSON synthesis.

### Get an API key

1. Open Google AI Studio at `https://aistudio.google.com/apikey`.
2. Click **Create API key**, select or create a Google Cloud project, and store the key in `.env`:

   ```env
   GEMINI_API_KEY=your_gemini_api_key
   ```

### Find available models

- **Docs**: Check supported models at `https://ai.google.dev/gemini-api/docs/models`.
- **Live query from your environment**:

  ```bash
  python -c 'import os; from dotenv import load_dotenv; from google import genai; load_dotenv(".env"); print(sorted(m.name for m in genai.Client(api_key=os.environ["GEMINI_API_KEY"]).models.list()))'
  ```

### Configure in `config.yaml`

```yaml
extraction:
  enable_vision_fallback: true
  vision_model: gemini-2.5-flash

synthesis:
  provider: gemini
  gemini_model: gemini-2.5-flash
```

You can also mix providers, such as `provider: groq` with `fallback_provider: gemini` (or vice versa).

---

## 3. Local Offline (Ollama)

To synthesize notes completely offline without cloud API keys, pull a local model in Ollama and pair it with `whisper_provider: local`:

```bash
ollama pull llama3.1:8b
```

```yaml
extraction:
  whisper_provider: local
  local_whisper_model: small
  enable_vision_fallback: false

synthesis:
  provider: ollama
  ollama_base_url: http://localhost:11434/v1
  ollama_model: llama3.1:8b
  fallback_provider: null
```

---

## 4. Verify Configuration

Validate API key presence, vault permissions, `ffmpeg`, and Instagram cookies:

```bash
reels-sync doctor
reels-sync --json doctor
```

---

## 5. Any Provider, Your Own Key (`ai:`)

The `ai:` section of `config.yaml` connects any OpenAI-compatible cloud API or local inference server and picks a
model per task. Nothing in it names a vendor SDK, and nothing in the core changes when you add a provider. Every
task you leave unset keeps the `synthesis.*` and `extraction.*` behaviour above. The Studio's **AI providers** page
and the Setup Wizard's **Other** choice edit the same settings. The design is recorded in
[ADR-003](adr/adr-003-byok-provider-layer.md).

### Model references

A model is written `provider:model_id` and split at the first colon, so `openrouter:qwen/qwen3-235b-a22b`,
`ollama:llama3.1:8b` and `mylab:my-model` all work. `provider` is a key of `ai.providers` or one of the built-in
presets below, which work without an `ai.providers` entry.

| Preset | Base URL | Key variable |
| :--- | :--- | :--- |
| `groq` | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| `openai` | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `qwen` | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` |
| `mistral` | `https://api.mistral.ai/v1` | `MISTRAL_API_KEY` |
| `deepseek` | `https://api.deepseek.com/v1` | `DEEPSEEK_API_KEY` |
| `together` | `https://api.together.xyz/v1` | `TOGETHER_API_KEY` |
| `ollama` | `synthesis.ollama_base_url` (default `http://localhost:11434/v1`) | none |
| `lmstudio` | `http://localhost:1234/v1` | none |
| `vllm` | `http://localhost:8000/v1` | none |

### Tasks

| Task | Used by | When unset |
| :--- | :--- | :--- |
| `synthesis` | the atomic note (`synthesis.contract: atomic`) | `synthesis.provider` and `fallback_provider` |
| `extraction` | evidence-cited knowledge items (`contract: knowledge`, or no vault) | the `synthesis` task, then `synthesis.provider` |
| `vision` | frame and carousel reading | Gemini SDK with `extraction.vision_model` |
| `transcription` | speech to text via `/audio/transcriptions` | `extraction.whisper_provider` |
| `embeddings`, `classification`, `reranking` | the router API for integrations; the built-in search does not use them yet | not used |

Each task takes `model`, `fallbacks` (tried in order), `temperature`, `max_output_tokens`, `params` (extra body
parameters) and `on_overflow`: `fallback` (default: a prompt over the model's context window moves to the next
model), `truncate` (cut the end of the input to fit) or `error`.

### Example

```yaml
ai:
  providers:
    openrouter:
      headers: {X-Title: reels-wiki}          # non-secret headers only
      params: {provider: {sort: throughput}}   # OpenRouter-specific body parameter
    mylab:                                     # a self-hosted vLLM behind a gateway
      base_url: https://llm.example.internal/v1
      api_key_env: MYLAB_API_KEY
      models:
        my-model: {context_window: 32768, vision: false}
    azure:
      base_url: https://my-resource.openai.azure.com/openai/v1
      api_key_env: AZURE_OPENAI_API_KEY
      auth: header
      auth_header: api-key
  tasks:
    synthesis:
      model: openrouter:qwen/qwen3-235b-a22b
      fallbacks: [groq:openai/gpt-oss-120b, ollama:llama3.1:8b]
    vision:
      model: openai:gpt-4o-mini
    transcription:
      model: groq:whisper-large-v3-turbo
```

```env
OPENROUTER_API_KEY=...
MYLAB_API_KEY=...
```

### Keys and safety

- `api_key_env` names an environment variable ending in `_API_KEY`, `_KEY`, `_TOKEN` or `_SECRET`. A key in YAML,
  a credential-looking header (`Authorization`, `x-api-key`, `api-key`) or credentials in a URL are rejected.
- Keys live in the `.env` beside `config.yaml` (written with mode 600 by the Studio and the wizard, after a backup)
  or in the environment. The API reports only whether a key is set; error messages and logs are redacted.
- Redirects are not followed, so a key is never forwarded to another host.

### Capabilities, limits and fallbacks

Capabilities (chat, JSON mode, vision, embeddings, transcription, rerank, context window) are detected from the
provider's `/models` metadata, then the model name, then the preset. Set them under `ai.providers.<name>.models.<model>`
or `ai.providers.<name>.capabilities` when detection is wrong. A model that rejects `response_format` is asked again
without it, and that is remembered. A rejected key, an unknown model, a context overflow or an unsupported image
input moves to the next fallback at once; rate limits, 5xx and network errors are retried first.

### Processing logs

Every model call logs one line on `reels_wiki.ai` with task, provider, model, latency, tokens in and out, the
fallback position and, on failure, the error class and a redacted message. Synthesis runs record the same in the
artifact's `synthesis_metrics` (`task`, `latency_ms`, `calls`, `errors`) and in the library's processing-run stages.
Set `ai.log_calls: false` to turn the per-call lines off. Prompts are never logged.

### Optional LiteLLM

For a provider with no OpenAI-compatible endpoint, `kind: litellm` routes it through LiteLLM. It is not installed
with reels-wiki; install it yourself (`pip install litellm`) and pin a version you have reviewed.
