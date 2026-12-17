"""AI Provider Manager: credential storage, ai: section edits, connection tests, the /v1/ai routes and the Setup
Wizard's "other provider" choice. Secrets must never come back in a response, a file other than .env, or a log."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import test_setup_wizard as sw
import yaml

from reels_wiki.core.config import load_config
from reels_wiki.interfaces import provider_service, setup_service
from reels_wiki.interfaces.setup_service import SetupConflict, SetupInvalid, SetupPaths, apply_setup, credential_requirements
from reels_wiki.providers.adapters import OpenAICompatibleAdapter
from reels_wiki.providers.router import clear_discovery_cache

_call, _draft, _serve, _stop = sw._call, sw._draft, sw._serve, sw._stop
home = sw.home  # shared fixtures: an empty HOME and the wizard's config/.env pair
paths = sw.paths

SECRET = "sk-or-v1-managertestkey0123456789"
_EXTRA_ENV = ("OPENROUTER_API_KEY", "MYLAB_API_KEY", "DASHSCOPE_API_KEY")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    for var in _EXTRA_ENV:
        monkeypatch.delenv(var, raising=False)
    clear_discovery_cache()
    yield
    for var in _EXTRA_ENV:
        os.environ.pop(var, None)


def _write_config(paths: SetupPaths, home: Path, ai: dict[str, Any] | None = None, **extra: Any) -> None:
    lib = home / "lib"
    lib.mkdir(exist_ok=True)
    data: dict[str, Any] = {"library_path": str(lib), **extra}
    if ai:
        data["ai"] = ai
    paths.config_path.parent.mkdir(parents=True, exist_ok=True)
    paths.config_path.write_text("# my comment\n" + yaml.safe_dump(data), encoding="utf-8")


# ---------------------------------------------------------------------------------------------- credentials
def test_credentials_are_written_to_env_listed_without_values_and_removed(home: Path, paths: SetupPaths) -> None:
    _write_config(paths, home, {"providers": {"mylab": {"base_url": "https://lab.test/v1", "api_key_env": "MYLAB_API_KEY"}}})
    paths.env_path.write_text("KEEP=1\n", encoding="utf-8")
    out = provider_service.set_credential(paths, "MYLAB_API_KEY", SECRET)
    assert out == {"ok": True, "env": "MYLAB_API_KEY", "written": True, "backup": out["backup"], "set": True}
    assert SECRET not in json.dumps(out) and out["backup"]
    text = paths.env_path.read_text(encoding="utf-8")
    assert "KEEP=1" in text and f"MYLAB_API_KEY={SECRET}" in text
    if sys.platform != "win32":
        assert stat.S_IMODE(paths.env_path.stat().st_mode) == 0o600
    cfg = load_config(path=paths.config_path, require_vault=False)
    creds = {c["env"]: c for c in provider_service.list_credentials(paths, cfg)}
    assert creds["MYLAB_API_KEY"]["set"] and creds["MYLAB_API_KEY"]["used_by"] == ["mylab"]
    assert "OPENROUTER_API_KEY" in creds and not creds["OPENROUTER_API_KEY"]["set"]
    assert SECRET not in json.dumps(creds)
    gone = provider_service.remove_credential(paths, "MYLAB_API_KEY")
    assert gone["written"] and "MYLAB_API_KEY" not in paths.env_path.read_text(encoding="utf-8")
    assert "MYLAB_API_KEY" not in os.environ


@pytest.mark.parametrize("env", ["PATH", "REELS_WIKI_CONFIG", "lower_api_key", "X;Y_API_KEY", ""])
def test_only_credential_variable_names_can_be_written(home: Path, paths: SetupPaths, env: str) -> None:
    with pytest.raises(SetupInvalid):
        provider_service.set_credential(paths, env, SECRET)


@pytest.mark.parametrize("value", ["short", "has space key 123", 'quote"key12345', "new\nLINE_API_KEY=x"])
def test_bad_key_values_are_refused_without_echo(home: Path, paths: SetupPaths, value: str) -> None:
    with pytest.raises(SetupInvalid) as exc:
        provider_service.set_credential(paths, "MYLAB_API_KEY", value)
    assert value not in json.dumps(exc.value.errors)


# ---------------------------------------------------------------------------------------------- ai: section
def test_ai_section_save_validates_backs_up_and_refuses_stale_hash(home: Path, paths: SetupPaths) -> None:
    _write_config(paths, home)
    read = provider_service.read_ai_config(paths)
    ai = {"tasks": {"synthesis": {"model": "openrouter:qwen/qwen3", "fallbacks": ["ollama:llama3.1:8b"]}}}
    with pytest.raises(SetupConflict):
        provider_service.save_ai_config(paths, ai, expected_sha256="0" * 64)
    with pytest.raises(SetupInvalid) as bad:
        provider_service.save_ai_config(paths, {"tasks": {"synthesis": {"model": "nowhere:x"}}}, expected_sha256=read["sha256"])
    assert bad.value.errors[0]["field"].startswith("ai")
    preview = provider_service.save_ai_config(paths, ai, expected_sha256=read["sha256"], dry_run=True)
    assert "openrouter:qwen/qwen3" in preview["config_preview"] and provider_service.read_ai_config(paths)["ai"] == {}
    saved = provider_service.save_ai_config(paths, ai, expected_sha256=read["sha256"])
    assert saved["written"] and Path(saved["backup"]).read_text(encoding="utf-8").startswith("# my comment")
    cfg = load_config(path=paths.config_path, require_vault=False)
    assert cfg.ai.tasks.synthesis is not None and cfg.ai.tasks.synthesis.model == "openrouter:qwen/qwen3"
    assert cfg.library_path is not None  # other sections kept


# ---------------------------------------------------------------------------------------------- connection test
def test_connection_test_uses_a_draft_and_returns_no_key(home: Path, paths: SetupPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_config(paths, home)
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "lab-7b", "max_model_len": 32768}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}],
                                         "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}})

    monkeypatch.setattr(OpenAICompatibleAdapter, "transport", httpx.MockTransport(handler))
    cfg = load_config(path=paths.config_path, require_vault=False)
    out = provider_service.check_connection(cfg, "mylab", draft={"base_url": "https://lab.test/v1", "api_key_env": "MYLAB_API_KEY"},
                                            api_key=SECRET, model="lab-7b", deep=True)
    assert out["ok"] and out["models"] == ["lab-7b"] and out["capabilities"]["context_window"] == 32768
    assert out["steps"][1]["usage"]["total_tokens"] == 12
    assert SECRET not in json.dumps(out) and seen[0].headers["Authorization"] == f"Bearer {SECRET}"
    missing = provider_service.check_connection(cfg, "mylab", draft={"base_url": "https://lab.test/v1", "api_key_env": "MYLAB_API_KEY"})
    assert not missing["ok"] and missing["detail"] == "MYLAB_API_KEY is not set"


def test_connection_test_reports_rejected_key_redacted(home: Path, paths: SetupPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_config(paths, home)
    monkeypatch.setattr(OpenAICompatibleAdapter, "transport", httpx.MockTransport(
        lambda req: httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {SECRET}"}})))
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    cfg = load_config(path=paths.config_path, require_vault=False)
    out = provider_service.check_connection(cfg, "openrouter")
    assert not out["ok"] and out["steps"][0]["detail"].startswith("auth:") and SECRET not in json.dumps(out)


# ---------------------------------------------------------------------------------------------- HTTP routes
def test_ai_routes_need_token_write_api_and_never_return_secrets(home: Path, paths: SetupPaths) -> None:
    _write_config(paths, home, {"providers": {"mylab": {"base_url": "https://lab.test/v1", "api_key_env": "MYLAB_API_KEY"}}})
    cfg = load_config(path=paths.config_path, require_vault=False)
    srv = _serve(cfg, paths)
    port = srv.server_address[1]
    try:
        assert _call(port, "GET", "/v1/ai/overview", token=None)[0] == 401
        status, body = _call(port, "GET", "/v1/ai/overview")
        assert status == 200 and body["providers"][0]["name"] == "mylab" and not body["providers"][0]["key_set"]
        status, body = _call(port, "POST", "/v1/ai/credentials", {"env": "MYLAB_API_KEY", "value": SECRET})
        assert status == 403 and "write API disabled" in body["error"]
        assert _call(port, "POST", "/v1/ai/test", {"name": "mylab"}, origin="https://evil.example")[0] == 403
    finally:
        _stop(srv)
    _write_config(paths, home, {"providers": {"mylab": {"base_url": "https://lab.test/v1", "api_key_env": "MYLAB_API_KEY"}}},
                  http={"write_api": True})
    cfg = load_config(path=paths.config_path, require_vault=False)
    srv = _serve(cfg, paths)
    port = srv.server_address[1]
    try:
        status, body = _call(port, "POST", "/v1/ai/credentials", {"env": "MYLAB_API_KEY", "value": SECRET})
        assert status == 200 and body["written"] and not body["restart_required"] and SECRET not in json.dumps(body)
        status, body = _call(port, "GET", "/v1/ai/overview")
        assert body["providers"][0]["key_set"] and SECRET not in json.dumps(body)
        sha = _call(port, "GET", "/v1/ai/config")[1]["sha256"]
        ai = {"providers": {"mylab": {"base_url": "https://lab.test/v1", "api_key_env": "MYLAB_API_KEY"}},
              "tasks": {"synthesis": {"model": "mylab:lab-7b"}}}
        status, body = _call(port, "POST", "/v1/ai/config", {"ai": ai, "expected_sha256": "stale"})
        assert status == 409
        status, body = _call(port, "POST", "/v1/ai/config", {"ai": ai, "expected_sha256": sha})
        assert status == 200 and body["written"] and body["restart_required"]
        bad = {"ai": {"tasks": {"synthesis": {"model": "x"}}}, "expected_sha256": body["sha256"]}
        status, body = _call(port, "POST", "/v1/ai/config", bad)
        assert status == 400 and body["errors"]
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------------------------- setup wizard
def test_wizard_custom_provider_writes_ai_section_and_key(home: Path, paths: SetupPaths) -> None:
    draft = _draft(providers={"synthesis": "custom", "custom_name": "qwen", "custom_model": "qwen-plus", "fallback": "ollama"},
                   secrets={"custom_api_key": SECRET})
    creds = credential_requirements(draft.providers, paths, draft.secrets)
    assert creds[0] == {"key": "DASHSCOPE_API_KEY", "required": True, "reasons": ["qwen writes the notes and items"], "set": True}
    result = apply_setup(paths, draft)
    assert result["ok"] and result["env"]["keys"] == ["DASHSCOPE_API_KEY"]
    assert SECRET not in paths.config_path.read_text(encoding="utf-8")
    cfg = load_config(path=paths.config_path, require_vault=False)
    assert cfg.ai.tasks.synthesis is not None
    assert cfg.ai.tasks.synthesis.chain() == ["qwen:qwen-plus", "ollama:llama3.1:8b"]
    state = setup_service.setup_state(paths)
    assert state["status"] == "complete" and state["summary"]["synthesis_provider"] == "qwen:qwen-plus"
    again = state["draft"]
    assert again["providers"]["synthesis"] == "custom" and again["providers"]["custom_model"] == "qwen-plus"
    assert again["ai"]["tasks"]["synthesis"]["model"] == "qwen:qwen-plus"
    assert SECRET not in json.dumps(state)


def test_wizard_keeps_existing_ai_section_when_saving_a_legacy_provider(home: Path, paths: SetupPaths) -> None:
    ai = {"providers": {"mylab": {"base_url": "https://lab.test/v1", "auth": "none"}}, "tasks": {"embeddings": {"model": "mylab:bge-m3"}}}
    draft = _draft(ai=ai)
    apply_setup(paths, draft)
    cfg = load_config(path=paths.config_path, require_vault=False)
    assert cfg.ai.tasks.embeddings is not None and cfg.ai.tasks.embeddings.model == "mylab:bge-m3"
    assert cfg.synthesis.provider == "groq"


def test_wizard_custom_local_server_needs_no_key(home: Path, paths: SetupPaths) -> None:
    draft = _draft(providers={"synthesis": "custom", "custom_name": "lmstudio", "custom_model": "qwen2.5-7b-instruct"})
    assert credential_requirements(draft.providers, paths) == []
    draft = _draft(providers={"synthesis": "custom", "custom_name": "box", "custom_base_url": "http://127.0.0.1:8000/v1",
                              "custom_model": "m"})
    assert credential_requirements(draft.providers, paths) == []
    bad = _draft(providers={"synthesis": "custom", "custom_name": "box", "custom_model": ""})
    errors = setup_service.validate_draft(bad, paths)["errors"]
    assert {e["field"] for e in errors} == {"providers.custom_base_url", "providers.custom_model"}
