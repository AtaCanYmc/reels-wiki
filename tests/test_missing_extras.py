from __future__ import annotations

import sys
from pathlib import Path

import pytest

from reels_wiki.core.config import Config, ConfigError, ExtractionConfig
from reels_wiki.interfaces import mcp_server
from reels_wiki.pipeline.extractor import _transcribe_groq, _transcribe_local, _vision_notes_from_frames
from reels_wiki.pipeline.synthesizer import GeminiProvider, GroqProvider


def test_missing_groq_extra_raises_actionable_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "groq", None)
    cfg = Config(vault_path=tmp_path, groq_api_key="gsk_test")
    with pytest.raises(ConfigError, match=r"reels-wiki\[groq\]"):
        GroqProvider().complete("sys", "usr", cfg)
    sample = tmp_path / "a.m4a"
    sample.write_bytes(b"0")
    with pytest.raises(ConfigError, match=r"reels-wiki\[groq\]"):
        _transcribe_groq(sample, ExtractionConfig(), "gsk_test")


def test_missing_gemini_extra_raises_actionable_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "google", None)
    monkeypatch.setitem(sys.modules, "google.genai", None)
    cfg = Config(vault_path=tmp_path, gemini_api_key="AIza_test")
    with pytest.raises(ConfigError, match=r"reels-wiki\[gemini\]"):
        GeminiProvider().complete("sys", "usr", cfg)
    frame = tmp_path / "f.jpg"
    frame.write_bytes(b"0")
    with pytest.raises(ConfigError, match=r"reels-wiki\[gemini\]"):
        _vision_notes_from_frames([frame], cfg)


def test_missing_local_whisper_extra_raises_actionable_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    sample = tmp_path / "a.m4a"
    sample.write_bytes(b"0")
    with pytest.raises(ConfigError, match=r"reels-wiki\[local\]"):
        _transcribe_local(sample, ExtractionConfig())


def test_missing_mcp_extra_raises_actionable_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_server, "FastMCP", None)
    with pytest.raises(RuntimeError, match=r"reels-wiki\[mcp\]"):
        mcp_server.create_mcp_server(Config(vault_path=tmp_path))
