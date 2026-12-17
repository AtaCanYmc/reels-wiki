"""Studio S3: mock mode runs the whole pipeline on fixtures with a canned provider, offline, in a sandbox."""
from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest

from reels_wiki.core.config import Config, ConfigError
from reels_wiki.core.egress import OfflineModeError, offline_guard, offline_guard_active
from reels_wiki.extractors.fixture import BUNDLED, bundled_urls, fixture_artifact
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.interfaces import cli, sandbox, studio_api
from reels_wiki.library import api
from reels_wiki.library.store import LibraryStore
from reels_wiki.pipeline.runner import process_queue, reprocess
from reels_wiki.pipeline.synthesizer import provider_chain
from reels_wiki.providers.mock import MockProvider, knowledge_reply


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)


def _sandbox_cfg(tmp_path: Path) -> Config:
    root = sandbox.prepare_sandbox(tmp_path / "sb")
    return sandbox.sandbox_config(root)


def test_full_pipeline_offline_in_mock_mode(tmp_path: Path) -> None:
    cfg = _sandbox_cfg(tmp_path)
    seeded = sandbox.seed_sandbox(cfg)
    assert seeded["enqueued"] == len(BUNDLED)
    with offline_guard() as blocked:
        summary = process_queue(cfg=cfg)
    assert blocked == []  # nothing even tried to leave the machine
    assert summary["failed"] == 0, summary["results"]
    assert summary["processed"] == len(BUNDLED) - 1 and summary["skipped"] == 1  # MOCKemptyAA has no content
    store = LibraryStore(cfg.library_root)
    counts = store.counts()
    assert counts["sources"] == len(BUNDLED) and counts["knowledge_items"] >= 15
    runs = api.list_runs(store, "ig:MOCKtrRedis")
    assert runs is not None
    assert {r["kind"] for r in runs["runs"]} == {"extract", "synthesize"}
    synth = [r for r in runs["runs"] if r["kind"] == "synthesize"]
    assert synth and synth[0]["tokens_in"] > 0 and synth[0]["tokens_out"] > 0 and synth[0]["rejection_count"] == 0
    source = api.get_source(store, "ig:MOCKtrRedis")
    assert source is not None and {e["modality"] for e in source["evidence"]} >= {"caption", "transcript", "ocr", "visual"}
    timed = [e for e in source["evidence"] if e["timing_source"] == "whisper"]
    assert timed and timed[0]["start_ms"] == 0
    assert not offline_guard_active()


def test_reprocess_in_mock_mode_reuses_artifacts(tmp_path: Path) -> None:
    cfg = _sandbox_cfg(tmp_path)
    sandbox.seed_sandbox(cfg)
    process_queue(cfg=cfg)
    result = reprocess(cfg, ["MOCKenPromp"])
    assert result["processed"] == 1 and result["failed"] == 0


def test_mock_ignores_fallback_and_needs_no_keys(tmp_path: Path) -> None:
    cfg = Config.model_validate({"vault_path": tmp_path, "synthesis": {"provider": "groq", "fallback_provider": "gemini"},
                                 "mock": {"enabled": True}})
    assert provider_chain(cfg) == ["mock"]
    assert cfg.require_key("mock") == "mock"
    off = Config.model_validate({"vault_path": tmp_path, "synthesis": {"provider": "groq", "fallback_provider": "gemini"}})
    assert provider_chain(off) == ["groq", "gemini"]


def test_offline_guard_blocks_remote_and_allows_loopback() -> None:
    orig = (socket.socket.connect, socket.getaddrinfo)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)  # nothing accepts, so the backlog must hold every loopback connection below (macOS, Windows)
    port = srv.getsockname()[1]
    try:
        with offline_guard() as blocked:
            with pytest.raises(OfflineModeError):
                socket.create_connection(("example.com", 443), timeout=1)
            raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            with pytest.raises(OfflineModeError):
                raw.connect(("93.184.216.34", 80))
            raw.close()
            with offline_guard():  # re-entrant
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    pass
            with socket.create_connection(("localhost", port), timeout=1):
                pass
            assert set(blocked) == {"example.com", "93.184.216.34"}
        assert (socket.socket.connect, socket.getaddrinfo) == orig
    finally:
        srv.close()


def test_offline_guard_fails_a_job_that_reaches_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _sandbox_cfg(tmp_path)
    QueueManager(cfg.library_root).enqueue("https://www.instagram.com/reel/MOCKtrRedis/")

    def leaky(url: str, shortcode: str, c: Config):
        socket.create_connection(("api.groq.com", 443), timeout=1)

    monkeypatch.setattr("reels_wiki.extractors.fixture.fixture_artifact", leaky)
    summary = process_queue(cfg=cfg)
    assert summary["failed"] == 1 and "offline" in summary["results"][0]["error"]


def test_fixture_sources(tmp_path: Path) -> None:
    cfg = Config.model_validate({"vault_path": tmp_path, "mock": {"enabled": True}})
    art = fixture_artifact("https://www.instagram.com/reel/MOCKtrKahve/", "MOCKtrKahve", cfg)
    assert art.title == "V60 ile filtre kahve" and art.steps_used == ["fixture"] and art.has_content()
    gen = fixture_artifact("https://www.instagram.com/reel/ZZZZZZZZZZZ/", "ZZZZZZZZZZZ", cfg)
    again = fixture_artifact("https://www.instagram.com/reel/ZZZZZZZZZZZ/", "ZZZZZZZZZZZ", cfg)
    assert gen.has_content() and gen.evidence == again.evidence and gen.caption == again.caption
    assert gen.run is not None and gen.run.kind == "extract" and gen.run.run_id != (again.run.run_id if again.run else None)
    custom_dir = tmp_path / "fx"
    custom_dir.mkdir()
    (custom_dir / "CUSTOMcode1.json").write_text(json.dumps({"shortcode": "x", "url": "u", "caption": "custom caption"}), encoding="utf-8")
    cfg2 = Config.model_validate({"vault_path": tmp_path, "mock": {"enabled": True, "fixtures_path": str(custom_dir)}})
    custom = fixture_artifact("https://www.instagram.com/reel/CUSTOMcode1/", "CUSTOMcode1", cfg2)
    assert custom.caption == "custom caption" and custom.shortcode == "CUSTOMcode1"
    assert len(bundled_urls()) == len(BUNDLED)
    assert all(QueueManager(tmp_path).enqueue(u)["result"] == "enqueued" for u in bundled_urls())


def test_mock_provider_replies() -> None:
    user = "## Evidence\nE1 [caption] Add 10 percent jitter.\nE2 [transcript 00:00-00:04] Run redis-cli --latency.\n"
    reply = knowledge_reply(user)
    assert reply["keep"] and [i["evidence_refs"] for i in reply["items"]] == [["E1"], ["E2"]]
    assert reply["items"][0]["statement"] == "Add 10 percent jitter."
    assert knowledge_reply("## Evidence\n")["keep"] is False
    prov = MockProvider()
    out = json.loads(prov.complete("sys", "plain prompt", Config(vault_path=Path("."))))
    assert out["should_keep"] and out["title"].startswith("Mock note")
    assert prov.last_usage["total_tokens"] > 0


def test_prepare_sandbox_protects_real_folders(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "notes.md").write_text("mine", encoding="utf-8")
    with pytest.raises(ConfigError):
        sandbox.prepare_sandbox(real)
    sb = sandbox.prepare_sandbox(tmp_path / "new")
    assert sandbox.is_sandbox(sb) and sandbox.prepare_sandbox(sb) == sb  # reusable
    cfg = sandbox.sandbox_config(sb)
    assert cfg.has_vault is False and cfg.mock.enabled and cfg.queue.fencing and cfg.synthesis.contract == "knowledge"


def test_studio_reports_mock_mode(tmp_path: Path) -> None:
    cfg = _sandbox_cfg(tmp_path)
    prov = studio_api.system_providers(cfg)
    assert prov["mock"]["enabled"] and prov["paid_calls_possible"] is False and prov["synthesis"][0]["name"] == "mock"
    health = studio_api.system_health(cfg)
    assert health["settings"]["mock_enabled"] and health["settings"]["sandbox"]
    assert any("Mock mode is on" in h for h in health["hints"])


def test_cli_studio_mock_seeds_processes_and_serves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    served: dict = {}
    monkeypatch.setattr(cli, "run_http_server", lambda cfg, host, port: served.update(cfg=cfg, host=host, port=port))
    sb = tmp_path / "sb"
    assert cli.main(["studio", "--mock", "--sandbox", str(sb), "--process", "--port", "9999"]) == 0
    out = capsys.readouterr().out
    assert "enqueued 7" in out and "Processed 6" in out
    assert served["port"] == 9999 and served["cfg"].mock.enabled and sandbox.is_sandbox(sb)
    assert cli.main(["studio", "--mock", "--sandbox", str(sb), "--no-seed"]) == 0
    assert "enqueued 0" in capsys.readouterr().out


def test_guard_is_thread_shared(tmp_path: Path) -> None:
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            socket.getaddrinfo("example.org", 80)
        except OfflineModeError as exc:
            errors.append(exc)

    with offline_guard():
        t = threading.Thread(target=worker)
        t.start()
        t.join()
    assert len(errors) == 1
