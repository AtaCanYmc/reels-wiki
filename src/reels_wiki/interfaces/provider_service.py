"""AI Provider Manager backend (Studio + Setup Wizard): provider overview, connection tests, model discovery,
credential storage and safe edits of the ``ai:`` section of ``config.yaml``.

This is the stable API other Studio features (the Configuration & Environment Manager) reuse:

- ``list_credentials(paths, cfg)`` -> ``[{"env", "set", "source", "used_by"}]``. Values are never returned.
- ``set_credential(paths, env, value)`` / ``remove_credential(paths, env)``: write the ``.env`` beside
  ``config.yaml`` (backup first, mode 0600, same lock as the setup wizard). Only variable names that look like
  credentials (``*_API_KEY``, ``*_KEY``, ``*_TOKEN``, ``*_SECRET``) are accepted, so this cannot set ``PATH`` or
  ``REELS_WIKI_CONFIG``.
- ``read_ai_config(paths)`` -> ``{"ai", "sha256"}`` and ``save_ai_config(paths, ai, expected_sha256=...)``: validate
  the whole config with the new ``ai:`` section, refuse a stale hash (409), back up, write atomically.
- ``ai_overview(cfg, paths)``, ``test_provider(...)``, ``provider_models(...)``: read-only views for the Studio.

Every string that leaves this module goes through ``redact_secrets``; API keys typed into the Studio are used
for one request (tests) or written to ``.env`` and never echoed.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any

import yaml
from pydantic import ValidationError

from ..core.ai_config import PRESETS, SECRET_ENV_NAME_RE, TASKS, AIConfig, AIProviderConfig, provider_key_env, split_model_ref
from ..core.config import Config, ConfigError, is_placeholder_secret, validate_config_mapping
from ..core.utils import atomic_write_text, redact_secrets
from ..providers.adapters import (
    ChatRequest,
    ProviderAdapter,
    ProviderError,
    ResolvedProvider,
    detect_capabilities,
    error_code,
    make_adapter,
    resolve_provider,
)
from ..providers.router import discovered_models, routing_status
from .setup_service import (
    SetupConflict,
    SetupInvalid,
    SetupPaths,
    SetupRefused,
    _backup,
    _env_file_values,
    _exclusive,
    _merge_env,
    _sha256,
)

# Keys sent by people: printable, no whitespace or quotes (they would break .env parsing).
_KEY_VALUE_RE = re.compile(r"[A-Za-z0-9_\-.:/+=~]{8,2048}")
_LEGACY_ENVS = {"GROQ_API_KEY": ["groq (legacy synthesis / Whisper)"], "GEMINI_API_KEY": ["gemini (legacy synthesis / vision)"]}


# ---------------------------------------------------------------------------------------------- credentials
def _check_env_name(env: str) -> str:
    env = (env or "").strip()
    if not SECRET_ENV_NAME_RE.fullmatch(env):
        raise SetupInvalid([{"field": "env",
                             "message": "must be an environment variable name ending in _API_KEY, _KEY, _TOKEN or _SECRET"}])
    return env


def _value_present(value: str | None) -> bool:
    return bool(value and value.strip() and not is_placeholder_secret(value))


def list_credentials(paths: SetupPaths, cfg: Config | None = None) -> list[dict[str, Any]]:
    """Credential variables the configuration uses or the presets suggest. ``source`` is where the value comes
    from: ``env`` (process environment, wins), ``.env`` (file beside config.yaml) or ``None``."""
    file_values = _env_file_values(paths)
    used: dict[str, list[str]] = {k: list(v) for k, v in _LEGACY_ENVS.items()}
    if cfg is not None:
        for env, names in cfg.ai.env_vars().items():
            used.setdefault(env, []).extend(n for n in names if n not in used.get(env, []))
    for name, preset in PRESETS.items():
        if preset.api_key_env:
            used.setdefault(preset.api_key_env, [])
            if not any(name in u for u in used[preset.api_key_env]):
                used[preset.api_key_env].append(f"{name} (preset)")
    out = []
    for env in sorted(used):
        in_env, in_file = _value_present(os.environ.get(env)), _value_present(file_values.get(env))
        # load_config exports .env values to the process, so a value in .env is reported as coming from there.
        out.append({"env": env, "set": in_env or in_file, "source": ".env" if in_file else "env" if in_env else None,
                    "in_file": in_file, "used_by": used[env]})
    return out


def set_credential(paths: SetupPaths, env: str, value: str) -> dict[str, Any]:
    env = _check_env_name(env)
    value = (value or "").strip()
    if not _KEY_VALUE_RE.fullmatch(value):
        raise SetupInvalid([{"field": "value", "message": "does not look like a key (8+ characters, no spaces or quotes)"}])
    with _exclusive(paths):
        result = _merge_env(paths, {env: value})
    return {"ok": True, "env": env, "written": result["written"], "backup": result["backup"], "set": True}


def remove_credential(paths: SetupPaths, env: str) -> dict[str, Any]:
    """Delete ``env`` from ``.env`` (backup first) and from this process. A value set in the shell environment
    outside the Studio cannot be removed here; ``still_set`` says so."""
    env = _check_env_name(env)
    with _exclusive(paths):
        if not paths.env_path.is_file() or env not in _env_file_values(paths):
            return {"ok": True, "env": env, "written": False, "backup": None, "still_set": _value_present(os.environ.get(env))}
        lines = paths.env_path.read_text(encoding="utf-8").splitlines()
        keep = [ln for ln in lines if not re.match(rf"\s*(?:export\s+)?{re.escape(env)}\s*=", ln)]
        backup = _backup(paths.env_path)
        atomic_write_text(paths.env_path, "\n".join(keep) + ("\n" if keep else ""))
        try:
            os.chmod(paths.env_path, 0o600)
        except OSError:
            pass
        os.environ.pop(env, None)
    return {"ok": True, "env": env, "written": True, "backup": str(backup), "still_set": False}


# ---------------------------------------------------------------------------------------------- ai config file
def _read_yaml(paths: SetupPaths) -> dict[str, Any]:
    if not paths.config_path.is_file():
        return {}
    try:
        data = yaml.safe_load(paths.config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise SetupInvalid([{"field": "config", "message": f"config.yaml is not valid YAML: {exc}"[:300]}]) from None
    if not isinstance(data, dict):
        raise SetupInvalid([{"field": "config", "message": "config.yaml must contain a mapping"}])
    return data


def read_ai_config(paths: SetupPaths) -> dict[str, Any]:
    data = _read_yaml(paths)
    return {"ai": data.get("ai") or {}, "sha256": _sha256(paths.config_path), "config_path": str(paths.config_path)}


def validate_ai(ai: Any) -> tuple[AIConfig | None, list[dict[str, str]]]:
    if not isinstance(ai, dict):
        return None, [{"field": "ai", "message": "must be an object"}]
    try:
        return AIConfig.model_validate(ai), []
    except ValidationError as exc:
        return None, [{"field": "ai." + ".".join(str(p) for p in e["loc"]), "message": redact_secrets(e["msg"])[:300]}
                      for e in exc.errors()]


def save_ai_config(paths: SetupPaths, ai: Any, *, expected_sha256: str | None, dry_run: bool = False) -> dict[str, Any]:
    """Replace the ``ai:`` section of ``config.yaml``. Needs the hash the caller read (409 otherwise), validates the
    whole resulting config, keeps a timestamped backup and writes atomically. Other sections are kept as data;
    YAML comments are not preserved (the backup has them). ``dry_run`` validates and returns the new text."""
    model, errors = validate_ai(ai)
    if errors or model is None:
        raise SetupInvalid(errors)
    with _exclusive(paths):
        if not paths.config_path.is_file():
            raise SetupRefused("no config.yaml yet: finish the setup wizard first")
        current = _sha256(paths.config_path)
        if expected_sha256 != current:
            raise SetupConflict("changed", f"{paths.config_path} changed since it was read; reload and review again", current)
        data = _read_yaml(paths)
        clean = model.model_dump(mode="json", exclude_defaults=True)
        if clean:
            data["ai"] = clean
        else:
            data.pop("ai", None)
        try:
            validate_config_mapping(data)
        except ConfigError as exc:
            raise SetupInvalid([{"field": "config", "message": redact_secrets(str(exc))[:600]}]) from None
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        if dry_run:
            return {"ok": True, "dry_run": True, "config_preview": text}
        if paths.config_path.read_text(encoding="utf-8", errors="replace") == text:
            return {"ok": True, "written": False, "backup": None, "sha256": current, "reload": {"config": True}}
        backup = _backup(paths.config_path)
        atomic_write_text(paths.config_path, text)
        try:
            os.chmod(paths.config_path, 0o600)
        except OSError:
            pass
    return {"ok": True, "written": True, "backup": str(backup), "sha256": _sha256(paths.config_path), "reload": {"config": True}}


# ---------------------------------------------------------------------------------------------- overview
def _provider_entry(cfg: Config, name: str, tasks_using: dict[str, list[str]]) -> dict[str, Any]:
    try:
        rp = resolve_provider(cfg, name, require_key=False)
        entry = rp.public()
        entry["ready"] = rp.auth == "none" or bool(rp.api_key)
        entry["error"] = None
    except ConfigError as exc:
        entry = {"name": name, "ready": False, "error": redact_secrets(str(exc))[:300]}
    entry["configured"] = name in cfg.ai.providers
    entry["used_by"] = tasks_using.get(name, [])
    return entry


def ai_overview(cfg: Config, paths: SetupPaths | None = None) -> dict[str, Any]:
    """Everything the AI Providers panel shows. No key values, only whether each is set."""
    tasks_using: dict[str, list[str]] = {}
    for task in TASKS:
        tcfg = getattr(cfg.ai.tasks, task)
        for ref in tcfg.chain() if tcfg else []:
            tasks_using.setdefault(split_model_ref(ref)[0], []).append(task)
    names = sorted(set(cfg.ai.providers) | set(tasks_using))
    return {
        "mock": cfg.mock.enabled,
        "can_save": bool(cfg.http.write_api and not cfg.mock.enabled),
        "providers": [_provider_entry(cfg, n, tasks_using) for n in names],
        "routing": routing_status(cfg),
        "presets": [{"name": k, "label": p.label, "base_url": p.base_url, "api_key_env": p.api_key_env, "local": p.local,
                     "capabilities": sorted(p.capabilities), "docs": p.docs} for k, p in PRESETS.items()],
        "tasks": list(TASKS),
        "credentials": list_credentials(paths, cfg) if paths else None,
        "ai": cfg.ai.model_dump(mode="json", exclude_defaults=True),
        "config_sha256": _sha256(paths.config_path) if paths else None,
        "litellm_installed": _importable("litellm"),
    }


def _importable(module: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


# ---------------------------------------------------------------------------------------------- tests
def _draft_provider(cfg: Config, name: str, draft: dict[str, Any] | None, api_key: str | None) -> ResolvedProvider:
    """Resolve ``name`` from the saved config, or from an unsaved provider draft typed in the Studio."""
    if draft is not None:
        try:
            prov = AIProviderConfig.model_validate(draft)
        except ValidationError as exc:
            raise SetupInvalid([{"field": "provider." + ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
                                for e in exc.errors()]) from None
        ai = cfg.ai.model_copy(update={"providers": {**cfg.ai.providers, name: prov}})
        cfg = cfg.model_copy(update={"ai": ai})
    return resolve_provider(cfg, name, require_key=False, api_key=api_key)


def check_connection(cfg: Config, name: str, *, draft: dict[str, Any] | None = None, api_key: str | None = None,
                  model: str | None = None, deep: bool = False, adapter: ProviderAdapter | None = None) -> dict[str, Any]:
    """Connection test: list models (auth + reachability + latency), detect the model's capabilities, and with
    ``deep`` send one tiny chat request (costs a few tokens). Returns no key material."""
    if cfg.mock.enabled:
        raise SetupRefused("connection tests are off in mock mode: it makes no network calls")
    from ..core.ai_config import PROVIDER_NAME_RE

    if not PROVIDER_NAME_RE.fullmatch(name or ""):
        raise SetupInvalid([{"field": "name", "message": "lowercase letters, digits, - and _"}])
    if api_key is not None and api_key.strip() and not _KEY_VALUE_RE.fullmatch(api_key.strip()):
        raise SetupInvalid([{"field": "api_key", "message": "does not look like a key"}])
    rp = _draft_provider(cfg, name, draft, (api_key or "").strip() or None)
    out: dict[str, Any] = {"provider": name, "base_url": rp.base_url, "kind": rp.kind, "key_env": rp.api_key_env,
                           "key_set": bool(rp.api_key), "ok": False, "steps": []}
    if rp.auth != "none" and not rp.api_key:
        out["detail"] = f"{rp.api_key_env or 'API key'} is not set"
        out["steps"].append({"step": "credentials", "ok": False, "detail": out["detail"]})
        return out
    ad = adapter or make_adapter(rp)
    started = time.perf_counter()
    models: dict[str, dict[str, Any]] = {}
    try:
        models = {m.id: m.meta for m in ad.list_models()}
        list_ok, detail = True, f"{len(models)} models listed"
    except ProviderError as exc:
        list_ok, detail = False, f"{error_code(exc)}: {ad.redact(str(exc))[:300]}"
    except ConfigError as exc:
        list_ok, detail = False, f"{error_code(exc)}: {ad.redact(str(exc))[:300]}"
    ms = round((time.perf_counter() - started) * 1000)
    out["steps"].append({"step": "list models", "ok": list_ok, "latency_ms": ms, "detail": detail})
    out["latency_ms"] = ms
    out["models"] = sorted(models)[:500] if list_ok else None
    target = (model or rp.default_model or "").strip() or None
    if target:
        caps = detect_capabilities(rp, target, models.get(target))
        out["model"] = target
        out["model_listed"] = (target in models) if list_ok and models else None
        out["capabilities"] = caps.as_dict()
    if deep and target:
        started = time.perf_counter()
        try:
            probe = [{"role": "user", "content": 'Reply with the JSON {"ok": true} and nothing else.'}]
            resp = ad.chat(ChatRequest(model=target, messages=probe,
                                       temperature=0, max_tokens=20, json_mode=bool(out.get("capabilities", {}).get("json_mode"))))
            out["steps"].append({"step": "chat", "ok": True, "latency_ms": resp.latency_ms, "usage": resp.usage.as_dict(),
                                 "detail": f"answered in {resp.latency_ms} ms"})
        except (ProviderError, ConfigError) as exc:
            out["steps"].append({"step": "chat", "ok": False, "latency_ms": round((time.perf_counter() - started) * 1000),
                                 "error_code": error_code(exc), "detail": ad.redact(str(exc))[:300]})
    # Listing is optional on some servers (vLLM behind a gateway); a passing chat is enough.
    out["ok"] = all(s["ok"] for s in out["steps"]) or (deep and bool(out["steps"]) and out["steps"][-1]["ok"])
    out["detail"] = "; ".join(s["detail"] for s in out["steps"])
    return out


def provider_models(cfg: Config, name: str, *, refresh: bool = False) -> dict[str, Any]:
    rp = resolve_provider(cfg, name, require_key=False)
    ad = make_adapter(rp)
    found = discovered_models(ad, refresh=refresh)
    return {"provider": name, "models": [{"id": mid, **meta, "capabilities": detect_capabilities(rp, mid, meta).as_dict()}
                                         for mid, meta in sorted(found.items())][:1000]}


def _route_for_legacy(provider: str, ollama_model: str) -> str | None:
    """Model reference for a legacy fallback name used together with a routed primary (Setup Wizard)."""
    from ..core.config import SynthesisConfig

    d = SynthesisConfig()
    return {"groq": f"groq:{d.groq_model}", "gemini": f"gemini:{d.gemini_model}", "ollama": f"ollama:{ollama_model}"}.get(provider)


def wizard_ai_section(existing: dict[str, Any] | None, *, name: str, preset: str | None, base_url: str | None, model: str,
                      api_key_env: str | None, fallback: str, ollama_model: str) -> dict[str, Any]:
    """The ``ai:`` mapping for the Setup Wizard's "Other provider" choice: one provider plus the synthesis task
    (extraction follows it), keeping any other providers and tasks already in ``existing``."""
    ai = dict(existing or {})
    providers = dict(ai.get("providers") or {})
    entry: dict[str, Any] = dict(providers.get(name) or {})
    if preset and preset != name:
        entry["preset"] = preset
    if base_url:
        entry["base_url"] = base_url
    if api_key_env:
        entry["api_key_env"] = api_key_env
    elif preset and PRESETS.get(preset) and PRESETS[preset].api_key_env is None:
        entry.pop("api_key_env", None)
    entry["default_model"] = model
    providers[name] = entry
    ai["providers"] = providers
    tasks = dict(ai.get("tasks") or {})
    fb = _route_for_legacy(fallback, ollama_model) if fallback not in ("none", "") else None
    synthesis = {k: v for k, v in (tasks.get("synthesis") or {}).items() if k != "fallbacks"}
    tasks["synthesis"] = {**synthesis, "model": f"{name}:{model}", **({"fallbacks": [fb]} if fb else {})}
    ai["tasks"] = tasks
    return ai


def wizard_key_env(name: str, preset: str | None, api_key_env: str | None) -> str | None:
    if api_key_env:
        return api_key_env
    p = PRESETS.get(preset or name)
    if p is not None:
        return p.api_key_env
    return f"{name.upper().replace('-', '_')}_API_KEY"


__all__ = [
    "ai_overview", "list_credentials", "provider_key_env", "provider_models", "read_ai_config", "remove_credential",
    "save_ai_config", "set_credential", "check_connection", "validate_ai", "wizard_ai_section", "wizard_key_env",
]
