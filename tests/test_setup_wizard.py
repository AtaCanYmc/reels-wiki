"""Studio setup wizard: first-run detection, safe config writes, validation, redaction and the HTTP routes."""
from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from reels_wiki.core.config import is_placeholder_secret, load_config
from reels_wiki.interfaces import sandbox, setup_service
from reels_wiki.interfaces.cli import _VAULT_FREE_COMMANDS
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.interfaces.setup_service import (
    SetupBusy,
    SetupConflict,
    SetupDraft,
    SetupInvalid,
    SetupPaths,
    SetupRefused,
    apply_setup,
    check_dir,
    check_provider,
    credential_requirements,
    parse_draft,
    setup_state,
    validate_draft,
)

TOKEN = "setup-test-token-1234"
KEY = "gsk_wizardtestkey_0123456789"
_ENV_VARS = ("GROQ_API_KEY", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_ID", "REELS_WIKI_CONFIG",
             "REELS_WIKI_VAULT", "REELS_WIKI_LIBRARY", "REELS_WIKI_HTTP_TOKEN")


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An empty home and working folder, with no reels-wiki variables, so nothing real is read or written."""
    h = tmp_path / "home"
    (h / "cwd").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.chdir(h / "cwd")
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    yield h
    for var in _ENV_VARS:  # apply_setup exports saved keys to this process; keep tests independent
        os.environ.pop(var, None)


@pytest.fixture()
def paths(home: Path) -> SetupPaths:
    return setup_service.default_setup_paths()


def _draft(**kw: Any) -> SetupDraft:
    base: dict[str, Any] = {"mode": "quick", "storage": {"kind": "library", "library_path": "~/lib"},
                            "providers": {"synthesis": "groq", "whisper": "off"}}
    for k, v in kw.items():
        base[k] = {**base.get(k, {}), **v} if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return parse_draft(base)


def _call(port: int, method: str, path: str, body: dict | None = None, *, token: str | None = TOKEN,
          origin: str | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if origin is not None:
        headers["Origin"] = origin
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    if payload is not None:
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


def _serve(cfg: Any, paths: SetupPaths, *, reloadable: bool = False) -> Any:
    srv = make_http_server(cfg, port=0, token=TOKEN, setup_paths=paths)
    srv.reloadable = reloadable
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _stop(srv: Any) -> None:
    srv.shutdown()
    srv.server_close()


# ------------------------------------------------------------------ fresh / existing / incomplete / invalid
def test_fresh_install_detected_and_saved(home: Path, paths: SetupPaths) -> None:
    assert paths.config_path == home / ".config" / "reels-wiki" / "config.yaml"
    assert setup_state(paths)["status"] == "fresh"
    res = apply_setup(paths, _draft(secrets={"groq_api_key": KEY}))
    assert res["config_written"] and res["env"]["keys"] == ["GROQ_API_KEY"]
    lib = home / "lib"
    assert (lib / "sources" / "library.sqlite").is_file() and (lib / "inbox").is_dir()
    assert paths.record_path.is_file()
    state = setup_state(paths)
    assert state["status"] == "complete" and state["missing"] == []
    cfg = load_config(path=paths.config_path)
    assert cfg.library_root == lib.resolve() and not cfg.has_vault and cfg.groq_api_key == KEY
    if sys.platform != "win32":
        assert (paths.env_path.stat().st_mode & 0o777) == 0o600


def test_existing_install_is_never_overwritten_without_confirmation(home: Path, paths: SetupPaths) -> None:
    apply_setup(paths, _draft(secrets={"groq_api_key": KEY}))
    original = paths.config_path.read_text(encoding="utf-8")
    sha = setup_state(paths)["config_sha256"]
    again = apply_setup(paths, _draft())  # same settings: idempotent, nothing rewritten or backed up
    assert not again["config_written"] and again["config_backup"] is None and not again["env"]["written"]
    changed = _draft(providers={"synthesis": "gemini"})
    with pytest.raises(SetupConflict) as exc:
        apply_setup(paths, changed)
    assert exc.value.reason == "exists"
    with pytest.raises(SetupConflict) as exc:
        apply_setup(paths, changed, overwrite=True, expected_config_sha256="0" * 64)
    assert exc.value.reason == "changed"
    assert paths.config_path.read_text(encoding="utf-8") == original
    res = apply_setup(paths, changed, overwrite=True, expected_config_sha256=sha)
    assert res["config_written"] and Path(res["config_backup"]).read_text(encoding="utf-8") == original
    assert yaml.safe_load(paths.config_path.read_text(encoding="utf-8"))["synthesis"]["provider"] == "gemini"


def test_incomplete_install_lists_what_is_missing(home: Path, paths: SetupPaths) -> None:
    paths.config_path.parent.mkdir(parents=True)
    paths.config_path.write_text(f"library_path: {home / 'gone'}\nsynthesis:\n  provider: groq\n", encoding="utf-8")
    state = setup_state(paths)
    assert state["status"] == "incomplete"
    items = {m["item"] for m in state["missing"]}
    assert items == {"library folder", "GROQ_API_KEY"}
    assert state["draft"]["storage"]["library_path"] == str((home / "gone").resolve())
    # Recovery: saving the same settings creates what is missing and keeps the user's file as it was written.
    res = apply_setup(paths, parse_draft({**state["draft"], "secrets": {"groq_api_key": KEY}}), overwrite=True,
                      expected_config_sha256=state["config_sha256"])
    assert res["state"]["status"] == "complete" and (home / "gone").is_dir()


def test_invalid_configuration_is_reported_and_replaceable(home: Path, paths: SetupPaths) -> None:
    paths.config_path.parent.mkdir(parents=True)
    paths.config_path.write_text("library_path: [unclosed\n", encoding="utf-8")
    state = setup_state(paths)
    assert state["status"] == "invalid" and "Invalid YAML" in state["config_error"]
    paths.config_path.write_text("library_path: /tmp/x\nnot_a_key: 1\n", encoding="utf-8")
    assert setup_state(paths)["status"] == "invalid"
    res = apply_setup(paths, _draft(), overwrite=True, expected_config_sha256=setup_state(paths)["config_sha256"])
    assert "not_a_key" in Path(res["config_backup"]).read_text(encoding="utf-8")
    assert setup_state(paths)["status"] in ("complete", "incomplete")


# ------------------------------------------------------------------ credentials
def test_missing_credentials_are_required_or_optional_by_workflow(paths: SetupPaths) -> None:
    providers = _draft(providers={"synthesis": "groq", "fallback": "gemini", "whisper": "groq", "vision": True}).providers
    creds = {c["key"]: c for c in credential_requirements(providers, paths)}
    assert creds["GROQ_API_KEY"]["required"] and not creds["GROQ_API_KEY"]["set"]
    assert not creds["GEMINI_API_KEY"]["required"]
    ollama = credential_requirements(_draft(providers={"synthesis": "ollama", "whisper": "local"}).providers, paths)
    assert ollama == []
    v = validate_draft(_draft(), paths)
    assert v["ok"] and any("GROQ_API_KEY" in w for w in v["warnings"])


def test_placeholder_keys_count_as_missing(home: Path, paths: SetupPaths) -> None:
    assert is_placeholder_secret("your_groq_api_key") and not is_placeholder_secret(KEY)
    apply_setup(paths, _draft())
    paths.env_path.write_text("GROQ_API_KEY=your_groq_api_key\n", encoding="utf-8")
    assert {m["item"] for m in setup_state(paths)["missing"]} == {"GROQ_API_KEY"}
    assert load_config(path=paths.config_path).groq_api_key is None


def test_env_merge_keeps_other_lines_and_backs_up(home: Path, paths: SetupPaths) -> None:
    paths.config_path.parent.mkdir(parents=True)
    paths.env_path.write_text("# my notes\nOTHER=keep-me\nGROQ_API_KEY=old_value_123456\n", encoding="utf-8")
    res = apply_setup(paths, _draft(secrets={"groq_api_key": KEY, "telegram_allowed_chat_id": "-100123"}))
    text = paths.env_path.read_text(encoding="utf-8")
    assert "# my notes" in text and "OTHER=keep-me" in text and f"GROQ_API_KEY={KEY}" in text and "old_value" not in text
    assert "TELEGRAM_ALLOWED_CHAT_ID=-100123" in text
    assert "old_value_123456" in Path(res["env"]["backup"]).read_text(encoding="utf-8")


def test_bad_secret_values_are_rejected_without_echo(paths: SetupPaths) -> None:
    with pytest.raises(SetupInvalid) as exc:
        apply_setup(paths, _draft(secrets={"groq_api_key": "has space and\nnewline", "telegram_allowed_chat_id": "abc"}))
    fields = {e["field"] for e in exc.value.errors}
    assert fields == {"secrets.groq_api_key", "secrets.telegram_allowed_chat_id"}
    assert "has space" not in json.dumps(exc.value.errors)
    with pytest.raises(SetupInvalid) as exc:
        parse_draft({"secrets": {"groq_api_key": ["sk-secret-list"]}})
    assert "sk-secret-list" not in json.dumps(exc.value.errors)


# ------------------------------------------------------------------ paths
@pytest.mark.parametrize("raw,needle", [
    ("relative/lib", "absolute"),
    ("~/a/../b", "'..'"),
    ("~", "home folder"),
    (Path.home().anchor, "root"),  # "/" on POSIX, "C:\\" on Windows
    ("", "choose a folder"),
])
def test_invalid_storage_paths_are_refused(home: Path, raw: str, needle: str) -> None:
    path, errors = check_dir(raw, "storage.library_path", must_exist=False)
    assert path is None and needle in errors[0]["message"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX system folders")
def test_system_folders_and_files_are_refused(home: Path) -> None:
    assert "system folder" in check_dir("/etc/reels", "f", must_exist=False)[1][0]["message"]
    f = home / "afile"
    f.write_text("x", encoding="utf-8")
    assert "file" in check_dir(str(f), "f", must_exist=False)[1][0]["message"]
    assert "does not exist" in check_dir(str(home / "nope"), "f", must_exist=True)[1][0]["message"]


def test_obsidian_vault_must_exist_and_is_preserved(home: Path, paths: SetupPaths) -> None:
    v = validate_draft(_draft(storage={"kind": "obsidian", "notes_path": "~/vault"}), paths)
    assert not v["ok"] and v["errors"][0]["field"] == "storage.notes_path"
    vault = home / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    note = vault / "ideas" / "note.md"
    note.parent.mkdir()
    note.write_text("---\nstatus: inbox\n---\nmine\n", encoding="utf-8")
    (vault / "_index.md").write_text("index\n", encoding="utf-8")
    before = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}
    apply_setup(paths, _draft(storage={"kind": "obsidian", "notes_path": "~/vault"}))
    for p, content in before.items():
        assert p.read_bytes() == content
    cfg = load_config(path=paths.config_path)
    assert cfg.has_vault and cfg.vault_path == vault.resolve() and cfg.library.enabled


# ------------------------------------------------------------------ sandbox
def test_sandbox_setup_never_touches_the_real_config(home: Path, paths: SetupPaths) -> None:
    res = apply_setup(paths, parse_draft({"mode": "sandbox", "sandbox_path": "~/sb"}))
    assert res["mode"] == "sandbox" and not res["config_written"] and res["reload"] == {"sandbox": str((home / "sb").resolve())}
    assert sandbox.is_sandbox(home / "sb") and not paths.config_path.parent.exists()
    busy = home / "busy"
    busy.mkdir()
    (busy / "data.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(SetupInvalid):
        apply_setup(paths, parse_draft({"mode": "sandbox", "sandbox_path": "~/busy"}))
    assert (busy / "data.txt").read_text(encoding="utf-8") == "keep"
    with pytest.raises(SetupRefused):
        check_provider(paths, "groq", api_key=KEY, offline=True)


# ------------------------------------------------------------------ provider test
def test_provider_check_uses_the_key_without_returning_it(paths: SetupPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    seen: dict[str, Any] = {}

    def fake_get(url: str, headers: dict[str, str], timeout: float, follow_redirects: bool) -> httpx.Response:
        seen.update(url=url, headers=headers, follow_redirects=follow_redirects)
        status = 200 if headers.get("Authorization") == f"Bearer {KEY}" else 401
        return httpx.Response(status, json={"data": [{"id": "m1"}, {"id": "m2"}]})

    monkeypatch.setattr(httpx, "get", fake_get)
    ok = check_provider(paths, "groq", api_key=KEY)
    assert ok["ok"] and ok["models"] == 2 and KEY not in json.dumps(ok) and seen["follow_redirects"] is False
    bad = check_provider(paths, "groq", api_key="gsk_wrong_key_123456")
    assert not bad["ok"] and "401" in bad["detail"]
    assert check_provider(paths, "gemini")["detail"] == "GEMINI_API_KEY is not set"
    with pytest.raises(SetupInvalid):
        check_provider(paths, "ollama", ollama_base_url="file:///etc/passwd")


# ------------------------------------------------------------------ verification
def test_verify_runs_an_offline_sample_without_touching_the_library(home: Path, paths: SetupPaths) -> None:
    apply_setup(paths, _draft(secrets={"groq_api_key": KEY}))
    lib_files = sorted(p.relative_to(home) for p in (home / "lib").rglob("*"))
    out = setup_service.verify_install(paths)
    assert out["ok"], out
    assert out["sample"]["ok"] and out["sample"]["items"] > 0 and out["doctor"]["python"]["ok"]
    assert sorted(p.relative_to(home) for p in (home / "lib").rglob("*")) == lib_files


# ------------------------------------------------------------------ concurrency
def test_concurrent_saves_are_serialized(home: Path, paths: SetupPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    real = setup_service._init_storage
    entered = threading.Event()

    def slow_init(cfg: Any) -> list[str]:
        entered.set()
        time.sleep(0.4)
        return real(cfg)

    monkeypatch.setattr(setup_service, "_init_storage", slow_init)
    results: list[Any] = []

    def run() -> None:
        try:
            results.append(apply_setup(paths, _draft()))
        except SetupBusy as exc:
            results.append(exc)

    first = threading.Thread(target=run)
    first.start()
    assert entered.wait(5)
    run()
    first.join()
    assert sum(isinstance(r, SetupBusy) for r in results) == 1
    assert sum(isinstance(r, dict) and r["ok"] for r in results) == 1


def test_a_setup_lock_held_by_another_process_refuses(paths: SetupPaths) -> None:
    from filelock import FileLock

    paths.lock_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(paths.lock_path)), pytest.raises(SetupBusy):
        apply_setup(paths, _draft())


# ------------------------------------------------------------------ HTTP routes
def test_setup_mode_serves_only_the_wizard_and_reloads_after_saving(home: Path, paths: SetupPaths) -> None:
    srv = _serve(None, paths, reloadable=True)
    port = srv.server_address[1]
    try:
        assert _call(port, "GET", "/v1/setup/state", token=None)[0] == 401
        status, state = _call(port, "GET", "/v1/setup/state")
        assert status == 200 and state["setup_mode"] and state["can_save"] and state["status"] == "fresh"
        assert _call(port, "GET", "/v1/queue/jobs")[0] == 503
        assert _call(port, "POST", "/v1/captures", {"url": "x"})[0] == 503
        assert _call(port, "GET", "/v1/setup/diagnostics")[1]["checks"]
        draft = {"mode": "quick", "storage": {"kind": "library", "library_path": "~/lib"},
                 "providers": {"synthesis": "groq", "whisper": "off"}, "secrets": {"groq_api_key": KEY}}
        assert _call(port, "POST", "/v1/setup/apply", {"draft": draft}, origin="https://evil.example")[0] == 403
        status, v = _call(port, "POST", "/v1/setup/validate", {"draft": draft})
        assert status == 200 and v["validation"]["ok"] and KEY not in json.dumps(v)
        status, bad = _call(port, "POST", "/v1/setup/validate", {"draft": {**draft, "storage": {"library_path": "rel"}}})
        assert status == 200 and bad["validation"]["errors"][0]["field"] == "storage.library_path"
        status, res = _call(port, "POST", "/v1/setup/apply", {"draft": draft}, origin=f"http://127.0.0.1:{port}")
        assert status == 200 and res["reloading"] and not res["restart_required"], res
        assert KEY not in json.dumps(res)
        for _ in range(50):
            if srv.reload_request is not None:
                break
            time.sleep(0.05)
        assert srv.reload_request == {"config": True}
    finally:
        srv.server_close()


def test_reopening_from_settings_follows_the_write_gate(home: Path, paths: SetupPaths) -> None:
    apply_setup(paths, _draft(secrets={"groq_api_key": KEY}))
    cfg = load_config(path=paths.config_path)
    srv = _serve(cfg, paths)
    port = srv.server_address[1]
    try:
        status, state = _call(port, "GET", "/v1/setup/state")
        assert status == 200 and not state["setup_mode"] and not state["can_save"] and state["status"] == "complete"
        assert state["draft"]["storage"]["library_path"] == str((home / "lib").resolve())
        assert "secrets" not in state["draft"] and KEY not in json.dumps(state)
        status, body = _call(port, "POST", "/v1/setup/apply", {"draft": state["draft"]})
        assert status == 403 and "studio --setup" in body["hint"]
        assert _call(port, "GET", "/v1/system/health")[0] == 200
    finally:
        _stop(srv)
    cfg.http.write_api = True
    srv = _serve(cfg, paths)
    port = srv.server_address[1]
    try:
        status, res = _call(port, "POST", "/v1/setup/apply", {"draft": state["draft"]})
        assert status == 200 and not res["config_written"] and res["restart_required"] is True
    finally:
        _stop(srv)


def test_mock_sandbox_studio_refuses_to_change_the_real_setup(home: Path, paths: SetupPaths) -> None:
    cfg = sandbox.sandbox_config(sandbox.prepare_sandbox(home / "sb"))
    srv = _serve(cfg, paths)
    port = srv.server_address[1]
    try:
        status, body = _call(port, "POST", "/v1/setup/apply", {"draft": {"mode": "quick"}})
        assert status == 409 and "mock sandbox" in body["error"]
        status, body = _call(port, "POST", "/v1/setup/providers/test", {"provider": "groq", "api_key": KEY})
        assert status == 409 and not paths.config_path.exists()
    finally:
        _stop(srv)


def test_library_only_servers_start_and_vault_routes_refuse(home: Path, paths: SetupPaths) -> None:
    assert {"serve", "studio", "mcp"} <= _VAULT_FREE_COMMANDS
    apply_setup(paths, _draft())
    srv = _serve(load_config(path=paths.config_path), paths)
    port = srv.server_address[1]
    try:
        assert _call(port, "GET", "/search?q=redis")[0] == 409
        assert _call(port, "POST", "/digest", {})[0] == 409
        assert not list((home / "lib").glob("*.md"))
    finally:
        _stop(srv)
