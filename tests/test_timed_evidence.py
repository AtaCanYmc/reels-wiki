"""EV-1 (RW-301): subtitle cue times and Whisper segment times survive extraction as timed evidence.

The Groq fixture follows the OpenAI-compatible ``verbose_json`` shape. It was written by hand, not
recorded from the live API.
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from reels_wiki.core.config import Config, ExtractionConfig
from reels_wiki.knowledge.evidence import parse_vtt_segments
from reels_wiki.pipeline import extractor
from reels_wiki.pipeline.extractor import extract_reel, subtitle_to_text

FIX = Path(__file__).parent / "fixtures" / "timed"
URL = "https://www.youtube.com/shorts/abcdefghijk"
SC = "yt_abcdefghijk"
TOLERANCE_MS = 50


def _cfg(tmp_path: Path, **ext: object) -> Config:
    return Config(vault_path=tmp_path, groq_api_key="test", extraction=ExtractionConfig(**ext))  # type: ignore[arg-type]


def _close(actual: int | None, expected: int) -> bool:
    return actual is not None and abs(actual - expected) <= TOLERANCE_MS


def test_vtt_golden_cues() -> None:
    segs = parse_vtt_segments((FIX / "sample.vtt").read_text(encoding="utf-8"), language="en")
    assert [(s.start_ms, s.end_ms, s.text) for s in segs] == [
        (0, 2500, "Cache stampedes hit hot keys."),
        (2500, 6000, "Add jitter to the TTL."),  # repeated cue merged, end extended
        (3_607_250, 3_609_900, "Then lock per key."),  # hour field honoured
    ]
    assert all(s.language == "en" and s.source_type == "audio" for s in segs)


def test_srt_golden_cues() -> None:
    segs = parse_vtt_segments((FIX / "sample.srt").read_text(encoding="utf-8"))
    assert [(s.start_ms, s.end_ms) for s in segs] == [(0, 2500), (2500, 5120)]


def test_groq_verbose_json_segments_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIX / "groq_verbose.json").read_text(encoding="utf-8"))
    calls: list[dict] = []

    class FakeGroq:
        def __init__(self, api_key: str) -> None:
            self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(**payload)

    monkeypatch.setitem(sys.modules, "groq", types.SimpleNamespace(Groq=FakeGroq))
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"x")

    text, segs = extractor._transcribe_groq(audio, ExtractionConfig(), "k", timed=True)
    assert calls[-1]["response_format"] == "verbose_json"
    assert text == payload["text"].strip()
    assert [(s, e) for s, e, _ in segs] == [(0, 2480), (2480, 5120)]

    text_plain, segs_plain = extractor._transcribe_groq(audio, ExtractionConfig(), "k", timed=False)
    assert calls[-1]["response_format"] == "json"
    assert segs_plain == []


def test_local_whisper_segments_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seg = SimpleNamespace
    fake_segments = [seg(start=0.0, end=1.234, text=" Hello"), seg(start=1.234, end=2.0, text=" world ")]

    class FakeModel:
        def __init__(self, *a, **k) -> None:
            pass

        def transcribe(self, *_a, **_k):
            return iter(fake_segments), None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    monkeypatch.setattr(extractor, "_LOCAL_MODELS", {})
    text, segs = extractor._transcribe_local(tmp_path / "a.wav", ExtractionConfig(), timed=True)
    assert text == "Hello world"  # same flat text as before EV-1
    assert segs == [(0, 1234, "Hello"), (1234, 2000, "world")]


def _subtitle_info() -> dict:
    return {"description": "short", "subtitles": {"en": [{"ext": "vtt", "url": "https://cdn.example/s.vtt"}]}}


def test_extract_reel_keeps_subtitle_cue_times_when_enabled(tmp_path: Path) -> None:
    raw = (FIX / "sample.vtt").read_text(encoding="utf-8")
    with (
        patch("reels_wiki.pipeline.extractor._fetch_metadata", return_value=_subtitle_info()),
        patch("reels_wiki.pipeline.extractor._fetch_subtitle_raw", return_value=(raw, "en")),
    ):
        art = extract_reel(URL, SC, _cfg(tmp_path, timed_segments=True, mode="fast"))
    audio = [s for s in art.evidence if s.source_type == "audio"]
    assert len(audio) == 3
    assert _close(audio[1].start_ms, 2500) and _close(audio[1].end_ms, 6000)
    assert art.transcript == subtitle_to_text(raw)  # flat text unchanged


def test_extract_reel_keeps_whisper_times_when_enabled(tmp_path: Path) -> None:
    with (
        patch("reels_wiki.pipeline.extractor._fetch_metadata", return_value={"description": "short"}),
        patch("reels_wiki.pipeline.extractor._fetch_subtitle_raw", return_value=("", None)),
        patch("reels_wiki.pipeline.extractor._transcribe", return_value=("A b", "groq", [(0, 900, "A"), (900, 1800, "b")])),
    ):
        art = extract_reel(URL, SC, _cfg(tmp_path, timed_segments=True, enable_vision_fallback=False))
    audio = [s for s in art.evidence if s.source_type == "audio"]
    assert [(s.start_ms, s.end_ms, s.text) for s in audio] == [(0, 900, "A"), (900, 1800, "b")]
    assert "caption" in [s.source_type for s in art.evidence]  # untimed segments sort after timed ones
    assert art.transcript == "A b"


def test_flag_off_output_is_unchanged(tmp_path: Path) -> None:
    raw = (FIX / "sample.vtt").read_text(encoding="utf-8")
    flat = subtitle_to_text(raw)
    with (
        patch("reels_wiki.pipeline.extractor._fetch_metadata", return_value=_subtitle_info()),
        patch("reels_wiki.pipeline.extractor._fetch_subtitles", return_value=flat),
        patch("reels_wiki.pipeline.extractor._fetch_subtitle_raw") as raw_fetch,
    ):
        art = extract_reel(URL, SC, _cfg(tmp_path, mode="fast"))
    raw_fetch.assert_not_called()
    assert art.transcript == flat
    audio = [s for s in art.evidence if s.source_type == "audio"]
    assert len(audio) == 1 and audio[0].start_ms is None and audio[0].text == flat
