"""Studio configuration manager: editing, validation, diff, backups, rollback, conflicts and secret protection."""
from __future__ import annotations

import http.client
import json
import logging
import os
import stat
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from reels_wiki.core.config import load_config
from reels_wiki.core.utils import is_secret_name, redact_secrets
from reels_wiki.interfaces import config_manager as cm
from reels_wiki.interfaces import setup_service
from reels_wiki.interfaces.http_server import make_http_server
from reels_wiki.interfaces.setup_service import SetupPaths

TOKEN = "cfg-test-token-0123456789abcdef"
# Windows has no POSIX permission bits: chmod only toggles read-only, so mode checks apply to POSIX only.
POSIX = os.name == "posix"
GROQ = "gsk_live_secret_value_1234567890abcd"
OPENROUTER = "sk-or-v1-abcdef0123456789abcdef0123456789"
_ENV_VARS = ("GROQ_API_KEY", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_ID", "REELS_WIKI_CONFIG",
             "REELS_WIKI_VAULT", "REELS_WIKI_LIBRARY", "REELS_WIKI_HTTP_TOKEN", "OPENROUTER_API_KEY")

CONFIG = """# my settings
library_path: {lib}  # where data lives
delay_seconds: 2.0

synthesis:
  provider: groq   # primary
  temperature: 0.2
  ollama_api_key: local-secret-abcdef
"""


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    h = tmp_path / "home"
    (h / "cwd").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.chdir(h / "cwd")
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    yield h
    for var in _ENV_VARS:
        os.environ.pop(var, None)


@pytest.fixture()
def paths(home: Path) -> SetupPaths:
    p = setup_service.default_setup_paths()
    lib = home / "lib"
    lib.mkdir()
    p.config_path.parent.mkdir(parents=True, exist_ok=True)
    p.config_path.write_text(CONFIG.format(lib=lib), encoding="utf-8")
    p.env_path.write_text(f"# keys\nGROQ_API_KEY={GROQ}\nREELS_WIKI_LIBRARY={lib}\n", encoding="utf-8")
    os.chmod(p.env_path, 0o600)
    return p


def _sha(paths: SetupPaths, fid: str) -> str:
    return cm.read_file(paths, fid)["sha256"]


# ------------------------------------------------------------------ secret protection
def test_secret_names() -> None:
    for name in ("GROQ_API_KEY", "groq_api_key", "OPENROUTER_KEY", "TELEGRAM_BOT_TOKEN", "DB_PASSWORD", "client_secret", "token"):
        assert is_secret_name(name), name
    for name in ("api_key_env", "max_tokens", "heartbeat_seconds", "REELS_WIKI_VAULT", "provider", "monkey"):
        assert not is_secret_name(name), name


def test_discovered_env_secrets_are_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER)
    monkeypatch.setenv("OLLAMA_API_KEY", "ollama")
    out = redact_secrets(f"calling with {OPENROUTER} via ollama")
    assert OPENROUTER not in out and "ollama" in out


def test_read_masks_secrets_in_both_files(paths: SetupPaths) -> None:
    env = cm.read_file(paths, "env")
    assert GROQ not in json.dumps(env) and f"GROQ_API_KEY={cm.MASK}" in env["text"]
    assert env["masked_keys"] == ["GROQ_API_KEY"]
    cfg = cm.read_file(paths, "config")
    assert "local-secret-abcdef" not in json.dumps(cfg)
    assert f"ollama_api_key: {cm.MASK}" in cfg["text"] and "# my settings" in cfg["text"]
    assert any(w["path"] == "synthesis.ollama_api_key" for w in cfg["validation"]["warnings"])


def test_unmaskable_secret_hides_raw_text(paths: SetupPaths) -> None:
    paths.config_path.write_text("library_path: /tmp/x\ngroq_api_key: |\n  gsk_block_secret_1234567890\n", encoding="utf-8")
    res = cm.read_file(paths, "config")
    assert res["raw_available"] is False and res["text"] is None
    assert "gsk_block_secret" not in json.dumps(res)


def test_save_keeps_masked_secrets(paths: SetupPaths) -> None:
    env = cm.read_file(paths, "env")
    text = env["text"] + "TELEGRAM_ALLOWED_CHAT_ID=42\n"
    res = cm.save(paths, {"file": "env", "text": text, "expected_sha256": env["sha256"], "confirm": True})
    assert res["written"] and GROQ not in json.dumps(res)
    saved = paths.env_path.read_text(encoding="utf-8")
    assert f"GROQ_API_KEY={GROQ}" in saved and "TELEGRAM_ALLOWED_CHAT_ID=42" in saved
    assert not POSIX or stat.S_IMODE(paths.env_path.stat().st_mode) == 0o600
    assert os.environ["TELEGRAM_ALLOWED_CHAT_ID"] == "42"


def test_mask_for_unknown_secret_is_refused(paths: SetupPaths) -> None:
    env = cm.read_file(paths, "env")
    with pytest.raises(cm.ConfigManagerError) as exc:
        cm.save(paths, {"file": "env", "text": env["text"] + f"OTHER_TOKEN={cm.MASK}\n", "expected_sha256": env["sha256"],
                        "confirm": True})
    assert exc.value.reason == "mask_without_value"


def test_diff_never_shows_secrets(paths: SetupPaths) -> None:
    env = cm.read_file(paths, "env")
    new = env["text"].replace(f"GROQ_API_KEY={cm.MASK}", "GROQ_API_KEY=gsk_new_secret_abcdefghijkl")
    res = cm.preview(paths, {"file": "env", "text": new})
    blob = json.dumps(res)
    assert "gsk_new_secret" not in blob and GROQ not in blob
    assert res["changes"] == [{"key": "GROQ_API_KEY", "change": "changed", "secret": True, "old": None, "new": None,
                               "from_shell": False}]


def test_set_secret_never_returns_value(paths: SetupPaths) -> None:
    sha = _sha(paths, "env")
    res = cm.set_secret(paths, {"key": "OPENROUTER_API_KEY", "value": OPENROUTER, "expected_sha256": sha, "confirm": True})
    assert res["written"] and OPENROUTER not in json.dumps(res)
    assert f"OPENROUTER_API_KEY={OPENROUTER}" in paths.env_path.read_text(encoding="utf-8")
    assert os.environ["OPENROUTER_API_KEY"] == OPENROUTER
    res = cm.set_secret(paths, {"key": "OPENROUTER_API_KEY", "value": None, "expected_sha256": res["sha256"], "confirm": True})
    assert "OPENROUTER_API_KEY" not in paths.env_path.read_text(encoding="utf-8")
    assert "OPENROUTER_API_KEY" not in os.environ
    with pytest.raises(cm.ConfigManagerError):
        cm.set_secret(paths, {"key": "PATH", "value": "x" * 10, "expected_sha256": res["sha256"], "confirm": True})
    with pytest.raises(cm.ConfigManagerError):
        cm.set_secret(paths, {"key": "X_API_KEY", "value": "has spaces in it", "expected_sha256": res["sha256"], "confirm": True})


def test_secret_set_in_shell_is_reported_as_shadowed(paths: SetupPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_from_the_shell_0987654321")
    res = cm.set_secret(paths, {"key": "GROQ_API_KEY", "value": "gsk_another_value_1234567", "expected_sha256": _sha(paths, "env"),
                                "confirm": True})
    assert res["env"]["shadowed_by_environment"] == ["GROQ_API_KEY"]
    assert os.environ["GROQ_API_KEY"] == "gsk_from_the_shell_0987654321"
    kinds = {c["kind"] for c in cm.conflicts(paths, None)["conflicts"]}
    assert "env_file_shadowed" in kinds


def test_logs_never_contain_secrets(paths: SetupPaths, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="reels_wiki")
    cm.set_secret(paths, {"key": "OPENROUTER_API_KEY", "value": OPENROUTER, "expected_sha256": _sha(paths, "env"), "confirm": True})
    assert caplog.records and OPENROUTER not in caplog.text and GROQ not in caplog.text


# ------------------------------------------------------------------ confirmation, conflicts, permissions
def test_overwrite_needs_confirmation_and_current_hash(paths: SetupPaths) -> None:
    before = paths.config_path.read_text(encoding="utf-8")
    cfg = cm.read_file(paths, "config")
    new = cfg["text"].replace("delay_seconds: 2.0", "delay_seconds: 3.0")
    with pytest.raises(cm.ConfigConflict) as exc:
        cm.save(paths, {"file": "config", "text": new, "expected_sha256": cfg["sha256"]})
    assert exc.value.reason == "confirm_required"
    with pytest.raises(cm.ConfigConflict) as exc:
        cm.save(paths, {"file": "config", "text": new, "expected_sha256": "0" * 64, "confirm": True})
    assert exc.value.reason == "changed"
    assert paths.config_path.read_text(encoding="utf-8") == before


def test_symlinked_file_is_refused(paths: SetupPaths, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.env"
    target.write_text("A=1\n", encoding="utf-8")
    paths.env_path.unlink()
    paths.env_path.symlink_to(target)
    with pytest.raises(cm.ConfigRefused):
        cm.read_file(paths, "env")


@pytest.mark.parametrize("bad", ["../etc/passwd", "/etc/passwd", "config.yaml", "", None, 3])
def test_only_approved_files(paths: SetupPaths, bad: Any) -> None:
    with pytest.raises(cm.ConfigManagerError):
        cm.read_file(paths, bad)


def test_permissions_are_reported_and_protected(paths: SetupPaths) -> None:
    os.chmod(paths.env_path, 0o644)
    info = cm._file_info(cm.managed_files(paths)["env"])
    if POSIX:
        assert info["permissions_ok"] is False and "chmod 600" in info["permission_hint"]
    else:
        assert info["permissions_ok"] is None and info["permission_hint"] is None  # not reported where it means nothing
    cm.set_secret(paths, {"key": "GEMINI_API_KEY", "value": "AIzaSyTestKey1234567890", "expected_sha256": _sha(paths, "env"),
                          "confirm": True})
    assert not POSIX or stat.S_IMODE(paths.env_path.stat().st_mode) == 0o600
    os.chmod(paths.config_path, 0o666)
    cfg = cm.read_file(paths, "config")
    cm.save(paths, {"file": "config", "changes": {"set": {"delay_seconds": 4}}, "expected_sha256": cfg["sha256"], "confirm": True})
    assert not POSIX or stat.S_IMODE(paths.config_path.stat().st_mode) == 0o644


# ------------------------------------------------------------------ validation
def test_yaml_syntax_error_has_a_line(paths: SetupPaths) -> None:
    res = cm.validate_config_text("library_path: /tmp/x\nsynthesis:\n  provider: [groq\n")
    assert not res["ok"] and res["errors"][0]["line"] and "YAML syntax" in res["errors"][0]["message"]


def test_schema_errors_are_actionable(paths: SetupPaths) -> None:
    text = "library_path: /tmp/x\nsynthesis:\n  provider: openai\n  temprature: 1\n"
    res = cm.validate_config_text(text)
    by_path = {e["path"]: e for e in res["errors"]}
    assert by_path["synthesis.provider"]["line"] == 3 and "groq" in by_path["synthesis.provider"]["message"]
    assert by_path["synthesis.temprature"]["line"] == 4 and by_path["synthesis.temprature"]["fix"]


def test_invalid_edit_is_not_written(paths: SetupPaths) -> None:
    before = paths.config_path.read_text(encoding="utf-8")
    cfg = cm.read_file(paths, "config")
    with pytest.raises(cm.ConfigManagerError) as exc:
        cm.save(paths, {"file": "config", "text": cfg["text"] + "unknown_key: 1\n", "expected_sha256": cfg["sha256"], "confirm": True})
    assert exc.value.reason == "invalid" and exc.value.extra["validation"]["errors"]
    assert paths.config_path.read_text(encoding="utf-8") == before


def test_env_validation(paths: SetupPaths) -> None:
    res = cm.validate_env_text("GOOD=1\nnot a line\nTELEGRAM_ALLOWED_CHAT_ID=abc\nGROQ_API_KEY=your_groq_api_key\nGOOD=2\n")
    assert [e["line"] for e in res["errors"]] == [2, 3]
    msgs = " ".join(w["message"] for w in res["warnings"])
    assert "placeholder" in msgs and "line 1" in msgs


def test_env_validation_probes_folders_only_under_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    outside = tmp_path / "elsewhere" / "missing"
    res = cm.validate_env_text(f"REELS_WIKI_VAULT={home / 'missing'}\nREELS_WIKI_LIBRARY={outside}\n")
    missing = [w["path"] for w in res["warnings"] if w["message"].startswith("folder does not exist")]
    assert missing == ["REELS_WIKI_VAULT"]


@pytest.mark.parametrize("text", ["A=" + " " * 50_000 + "\n!", "a: x" + " " * 50_000 + "\n!", "a:" + " " * 50_000 + "\n!"])
def test_line_patterns_stay_linear_on_long_whitespace(text: str) -> None:
    import time

    start = time.perf_counter()
    cm._ENV_LINE_RE.match(text)
    cm._YAML_KEY_LINE_RE.match(text)
    assert time.perf_counter() - start < 1.0


def test_env_edit_that_breaks_config_is_refused(paths: SetupPaths) -> None:
    env = cm.read_file(paths, "env")
    res = cm.preview(paths, {"file": "env", "text": env["text"].replace("REELS_WIKI_LIBRARY=", "#")})
    # library_path is still in config.yaml, so this remains valid
    assert res["validation"]["ok"]
    paths.config_path.write_text("delay_seconds: 2\n", encoding="utf-8")
    res = cm.preview(paths, {"file": "env", "text": env["text"].replace("REELS_WIKI_LIBRARY=", "#")})
    assert not res["validation"]["ok"] and "config.yaml fails" in res["validation"]["errors"][0]["message"]


# ------------------------------------------------------------------ visual editor
def test_visual_changes_keep_comments(paths: SetupPaths) -> None:
    text = paths.config_path.read_text(encoding="utf-8")
    new, kept = cm.apply_changes(text, {"set": {"synthesis.provider": "gemini", "queue.fencing": True, "delay_seconds": 5},
                                         "unset": ["synthesis.temperature"]})
    assert kept
    assert "provider: gemini   # primary" in new and "# my settings" in new and "# where data lives" in new
    data = yaml.safe_load(new)
    assert data["synthesis"]["provider"] == "gemini" and data["queue"] == {"fencing": True} and data["delay_seconds"] == 5
    assert "temperature" not in data["synthesis"]
    new2, kept2 = cm.apply_changes(new, {"unset": ["queue.fencing"]})
    assert kept2 and "queue" not in yaml.safe_load(new2)


def test_visual_changes_fall_back_to_a_clean_dump(paths: SetupPaths) -> None:
    text = "library_path: /tmp/x\nsynthesis: {provider: groq}\n"
    new, kept = cm.apply_changes(text, {"set": {"synthesis.temperature": 0.5}})
    assert yaml.safe_load(new)["synthesis"] == {"provider": "groq", "temperature": 0.5}
    assert kept is False


@pytest.mark.parametrize("changes,reason", [
    ({"set": {"nope.key": 1}}, "unknown_setting"),
    ({"set": {"pricing": {}}}, "complex_setting"),
    ({"set": {"synthesis.ollama_api_key": "x"}}, "secret_setting"),
    ({"set": {"delay_seconds": {"a": 1}}}, "invalid_changes"),
    ("nope", "invalid_changes"),
])
def test_visual_changes_are_checked(changes: Any, reason: str) -> None:
    with pytest.raises(cm.ConfigManagerError) as exc:
        cm.apply_changes("library_path: /tmp/x\n", changes)
    assert exc.value.reason == reason


def test_schema_lists_fields_with_runtime_values(paths: SetupPaths) -> None:
    runtime = load_config(path=paths.config_path, require_vault=False)
    view = cm.schema_view(paths, runtime)
    by_path = {f["path"]: f for f in view["fields"]}
    assert by_path["synthesis.provider"]["options"] == ["groq", "gemini", "ollama"]
    assert by_path["synthesis.provider"]["value"] == "groq" and by_path["synthesis.provider"]["ai"]
    assert by_path["synthesis.temperature"]["max"] == 2
    assert by_path["synthesis.ollama_api_key"]["secret"] and by_path["synthesis.ollama_api_key"]["value"] is None
    assert "groq_api_key" not in by_path and "schema_version" not in by_path
    assert by_path["library_path"]["override_env"] == "REELS_WIKI_LIBRARY"
    assert "local-secret-abcdef" not in json.dumps(view)


# ------------------------------------------------------------------ backups, history, rollback
def test_backup_history_and_rollback(paths: SetupPaths) -> None:
    original = paths.config_path.read_text(encoding="utf-8")
    cfg = cm.read_file(paths, "config")
    res = cm.save(paths, {"file": "config", "changes": {"set": {"delay_seconds": 9}}, "expected_sha256": cfg["sha256"], "confirm": True})
    assert res["backup"]["reason"] == "before-save"
    hist = cm.history(paths, "config")
    assert len(hist["versions"]) == 1 and hist["versions"][0]["sha256"] == cfg["sha256"]
    backup_dir = paths.config_path.parent / cm.HISTORY_DIR
    assert backup_dir.is_dir() and (not POSIX or stat.S_IMODE(backup_dir.stat().st_mode) == 0o700)
    vid = hist["versions"][0]["id"]
    diff = cm.version_diff(paths, vid)
    assert "delay_seconds: 9" in diff["diff"] and "local-secret-abcdef" not in json.dumps(diff)
    with pytest.raises(cm.ConfigConflict):
        cm.rollback(paths, {"version": vid, "expected_sha256": res["sha256"]})
    rb = cm.rollback(paths, {"version": vid, "expected_sha256": res["sha256"], "confirm": True})
    assert rb["written"] and paths.config_path.read_text(encoding="utf-8") == original
    assert len(cm.history(paths, "config")["versions"]) == 2  # the rollback backed up the edited file first


@pytest.mark.parametrize("vid", ["../../etc/passwd", "legacy:../../etc/passwd", "legacy:config.yaml.bak-../x",
                                 "20260101T000000000000Z-config-../../x", "legacy:.env.bak-20260101T000000Z/../../x", None])
def test_version_ids_cannot_traverse(paths: SetupPaths, vid: Any) -> None:
    with pytest.raises(cm.ConfigManagerError):
        cm.version_diff(paths, vid)


def test_setup_wizard_backups_are_listed(paths: SetupPaths) -> None:
    (paths.config_path.parent / "config.yaml.bak-20260101T000000Z").write_text("library_path: /tmp/old\n", encoding="utf-8")
    versions = cm.history(paths, "config")["versions"]
    assert versions[0]["id"] == "legacy:config.yaml.bak-20260101T000000Z" and versions[0]["source"] == "setup-wizard"
    assert "/tmp/old" in cm.version_diff(paths, versions[0]["id"])["diff"]


def test_history_is_pruned(paths: SetupPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cm, "HISTORY_KEEP", 3)
    for n in range(5):
        cfg = cm.read_file(paths, "config")
        cm.save(paths, {"file": "config", "changes": {"set": {"delay_seconds": 10 + n}}, "expected_sha256": cfg["sha256"], "confirm": True})
    assert len(cm.history(paths, "config")["versions"]) == 3
    assert len(list((paths.config_path.parent / cm.HISTORY_DIR).glob("*.bak"))) == 3


# ------------------------------------------------------------------ environment and conflicts
def test_environment_view(paths: SetupPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyShellKey123456789")
    rows = {r["key"]: r for r in cm.environment(paths)["variables"]}
    assert rows["GROQ_API_KEY"]["in_env_file"] and rows["GROQ_API_KEY"]["secret"] and "file_value" not in rows["GROQ_API_KEY"]
    assert rows["GEMINI_API_KEY"]["source"] == "environment" and rows["GEMINI_API_KEY"]["set"]
    assert rows["REELS_WIKI_LIBRARY"]["file_value"].endswith("lib")
    assert "AIzaSyShellKey" not in json.dumps(cm.environment(paths))


def test_conflicts(paths: SetupPaths, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    other = home / "other-lib"
    other.mkdir()
    monkeypatch.setenv("REELS_WIKI_LIBRARY", str(other))
    paths.config_path.write_text(paths.config_path.read_text(encoding="utf-8") + "groq_api_key: gsk_yaml_secret_123456789\n",
                                 encoding="utf-8")
    monkeypatch.setenv("GROQ_API_KEY", GROQ)
    runtime = load_config(path=paths.config_path, require_vault=False)
    kinds = {c["kind"] for c in cm.conflicts(paths, runtime)["conflicts"]}
    assert {"env_overrides_yaml", "secret_in_both", "env_file_shadowed"} <= kinds and "runtime_stale" not in kinds
    monkeypatch.delenv("REELS_WIKI_LIBRARY")  # the running server still uses other-lib
    res = cm.conflicts(paths, runtime)
    assert "runtime_stale" in {c["kind"] for c in res["conflicts"]}
    assert any(p["key"] == "library_path" for p in res["pending"])
    assert "gsk_yaml_secret" not in json.dumps(res) and GROQ not in json.dumps(res)


def test_shadowing_config_file_is_reported(paths: SetupPaths, home: Path) -> None:
    (home / "cwd" / "config.yaml").write_text("library_path: /tmp/x\n", encoding="utf-8")
    kinds = [c["kind"] for c in cm.conflicts(paths, None)["conflicts"]]
    assert "config_shadowed" in kinds


# ------------------------------------------------------------------ HTTP routes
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


@pytest.fixture()
def serve(paths: SetupPaths) -> Iterator[Any]:
    servers = []

    def start(extra: str = "", *, setup_mode: bool = False, reloadable: bool = False) -> int:
        if extra:
            paths.config_path.write_text(paths.config_path.read_text(encoding="utf-8") + extra, encoding="utf-8")
        cfg = None if setup_mode else load_config(path=paths.config_path, require_vault=False)
        srv = make_http_server(cfg, port=0, token=TOKEN, setup_paths=paths)
        srv.reloadable = reloadable
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv.server_address[1]

    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def test_http_read_routes_never_expose_secrets(serve: Any) -> None:
    port = serve()
    for path in ("/v1/config/state", "/v1/config/file?file=env", "/v1/config/file?file=config", "/v1/config/schema",
                 "/v1/config/environment", "/v1/config/conflicts", "/v1/config/history?file=env"):
        status, body = _call(port, "GET", path)
        assert status == 200, (path, body)
        blob = json.dumps(body)
        assert GROQ not in blob and "local-secret-abcdef" not in blob, path


def test_http_auth_origin_and_write_gates(serve: Any, paths: SetupPaths) -> None:
    port = serve()
    assert _call(port, "GET", "/v1/config/state", token=None)[0] == 401
    assert _call(port, "GET", "/v1/config/state", origin="chrome-extension://abcdefghijklmnop")[0] == 403
    assert _call(port, "GET", "/v1/config/file?file=../../etc/passwd")[0] == 400
    cfg = _call(port, "GET", "/v1/config/file?file=config")[1]
    status, body = _call(port, "POST", "/v1/config/save", {"file": "config", "text": cfg["text"], "expected_sha256": cfg["sha256"],
                                                          "confirm": True})
    assert status == 403 and "write_api" in body["hint"]
    status, body = _call(port, "POST", "/v1/config/preview", {"file": "config", "changes": {"set": {"delay_seconds": 7}}})
    assert status == 200 and "+delay_seconds: 7" in body["diff"].replace(" ", "").replace("+delay_seconds:7", "+delay_seconds: 7")


def test_http_save_flow_with_write_api(serve: Any, paths: SetupPaths) -> None:
    port = serve("http:\n  write_api: true\n")
    cfg = _call(port, "GET", "/v1/config/file?file=config")[1]
    body = {"file": "config", "changes": {"set": {"delay_seconds": 7}}, "expected_sha256": cfg["sha256"]}
    status, res = _call(port, "POST", "/v1/config/save", body)
    assert status == 409 and res["reason"] == "confirm_required"
    status, res = _call(port, "POST", "/v1/config/save", {**body, "confirm": True})
    assert status == 200 and res["written"] and res["apply"]["restart_required"]
    assert yaml.safe_load(paths.config_path.read_text(encoding="utf-8"))["delay_seconds"] == 7
    status, res = _call(port, "POST", "/v1/config/save", {**body, "confirm": True})
    assert status == 409 and res["reason"] == "changed"
    status, res = _call(port, "POST", "/v1/config/save", {"file": "config", "text": "bad: [\n", "expected_sha256": _sha(paths, "config"),
                                                         "confirm": True})
    assert status == 400 and res["validation"]["errors"]
    status, res = _call(port, "POST", "/v1/config/secrets", {"key": "OPENROUTER_API_KEY", "value": OPENROUTER,
                                                            "expected_sha256": _sha(paths, "env"), "confirm": True})
    assert status == 200 and OPENROUTER not in json.dumps(res)
    status, res = _call(port, "POST", "/v1/config/reload", {})
    assert status == 409 and res["restart_required"]


def test_http_reload_when_reloadable(serve: Any) -> None:
    port = serve("http:\n  write_api: true\n", reloadable=True)
    status, res = _call(port, "POST", "/v1/config/reload", {})
    assert status == 200 and res["reloading"]


def test_http_config_editor_off(serve: Any) -> None:
    port = serve("http:\n  config_editor: 'off'\n")
    assert _call(port, "GET", "/v1/config/state")[0] == 404


def test_http_setup_mode_can_edit(serve: Any, paths: SetupPaths) -> None:
    port = serve(setup_mode=True)
    sha = _sha(paths, "env")
    status, res = _call(port, "POST", "/v1/config/secrets", {"key": "GEMINI_API_KEY", "value": "AIzaSyTestKey1234567890",
                                                            "expected_sha256": sha, "confirm": True})
    assert status == 200 and res["written"]


def test_http_mock_sandbox_cannot_save(paths: SetupPaths, tmp_path: Path) -> None:
    from reels_wiki.interfaces import sandbox

    root = sandbox.prepare_sandbox(tmp_path / "sb")
    srv = make_http_server(sandbox.sandbox_config(root), port=0, token=TOKEN, setup_paths=paths)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, res = _call(srv.server_address[1], "POST", "/v1/config/secrets",
                            {"key": "GEMINI_API_KEY", "value": "AIzaSyTestKey1234567890", "expected_sha256": _sha(paths, "env"),
                             "confirm": True})
        assert status == 403 and "mock" in res["hint"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_config_manager_refuses_insecure_no_auth(paths: SetupPaths) -> None:
    cfg = load_config(path=paths.config_path, require_vault=False)
    srv = make_http_server(cfg, port=0, token=None, allow_insecure_no_auth=True, setup_paths=paths)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, res = _call(srv.server_address[1], "GET", "/v1/config/state", token=None)
        assert status == 403 and "token" in res["error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_remote_clients_are_refused(paths: SetupPaths) -> None:
    """A non-loopback client address is refused unless http.config_editor is remote."""
    cfg = load_config(path=paths.config_path, require_vault=False)
    srv = make_http_server(cfg, port=0, token=TOKEN, setup_paths=paths)
    handler_cls = srv.RequestHandlerClass
    sent: list[tuple[int, dict]] = []

    class Fake(handler_cls):  # type: ignore[misc, valid-type]
        def __init__(self) -> None:
            self.client_address = ("203.0.113.9", 5555)
            self.headers = {"Authorization": f"Bearer {TOKEN}"}  # type: ignore[assignment]
            self.server = srv

        def _send_json(self, status: int, payload: dict) -> None:
            sent.append((status, payload))

    assert Fake()._config_gate() is False and sent[-1][0] == 403
    srv.server_close()
