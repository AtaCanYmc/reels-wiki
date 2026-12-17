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


# ---------------------------------------------------------------------- EV-3 per-frame vision evidence
SHOWINFO_STDERR = (
    "[Parsed_showinfo_1 @ 0x55] config in time_base: 1/15360, frame_rate: 30/1\n"
    "[Parsed_showinfo_1 @ 0x55] n:   0 pts: 115200 pts_time:7.5     duration: 512 fmt:yuv420p\n"
)


def test_showinfo_pts_parsing() -> None:
    assert extractor.parse_showinfo_pts_ms(SHOWINFO_STDERR) == 7500
    assert extractor.parse_showinfo_pts_ms("no frame info") is None


def test_extract_timed_frames_reports_decoder_time(tmp_path: Path) -> None:
    def fake_run(cmd, **_kwargs):
        out = Path(cmd[-1])
        out.write_bytes(b"jpg")
        idx = int(out.stem.split("_")[1])
        actual = [2.04, 7.5][idx]  # the decoder lands on keyframes near the requested seek points
        return SimpleNamespace(returncode=0, stderr=f"n:   0 pts: 1 pts_time:{actual}\n")

    with (
        patch("reels_wiki.pipeline.extractor._ffmpeg", return_value="ffmpeg"),
        patch("reels_wiki.pipeline.extractor.subprocess.run", side_effect=fake_run) as run,
    ):
        frames = extractor.extract_timed_frames(tmp_path / "v.mp4", tmp_path, 2, 10.0, ExtractionConfig())
    assert [(pts, req) for _p, pts, req in frames] == [(2040, 2500), (7500, 7500)]
    cmd = run.call_args_list[0].args[0]
    assert "-copyts" in cmd and any("showinfo" in part for part in cmd)


def test_frame_note_json_is_validated() -> None:
    raw = json.dumps([
        {"frame_index": 2, "ocr_text": "redis-cli --latency", "description": "terminal"},
        {"frame_index": 1, "ocr_text": "", "description": "speaker"},
    ])
    assert extractor._parse_frame_notes(raw, 2) == [(1, "", "speaker"), (2, "redis-cli --latency", "terminal")]
    for bad in ('[{"frame_index": 3}]', '[{"frame_index": 1}, {"frame_index": 1}]', '{"x": 1}', '"text"', "not json"):
        with pytest.raises(ValueError):
            extractor._parse_frame_notes(bad, 2)


def test_vision_frame_notes_use_one_labelled_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []
    frames = []
    for i in range(3):
        f = tmp_path / f"f{i}.jpg"
        f.write_bytes(b"jpg")
        frames.append((f, [1000, None, 9000][i]))

    class Models:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(text=json.dumps([
                {"frame_index": 1, "ocr_text": "Step 1", "description": ""},
                {"frame_index": 2, "ocr_text": "", "description": ""},
                {"frame_index": 3, "ocr_text": "Step 3", "description": "diagram"},
            ]))

    types_mod = SimpleNamespace(
        Part=SimpleNamespace(from_bytes=lambda data, mime_type: ("img", mime_type)),
        GenerateContentConfig=lambda **kw: kw,
    )
    genai_mod = SimpleNamespace(Client=lambda api_key: SimpleNamespace(models=Models()), types=types_mod)
    google_mod = types.ModuleType("google")
    google_mod.genai = genai_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google", google_mod)
    monkeypatch.setitem(sys.modules, "google.genai", genai_mod)
    monkeypatch.setitem(sys.modules, "google.genai.types", types_mod)

    cfg = Config(vault_path=tmp_path, gemini_api_key="k")
    notes = extractor._vision_frame_notes(frames, cfg)
    assert len(calls) == 1
    contents = calls[0]["contents"]
    assert [c for c in contents if isinstance(c, str) and c.startswith("F")][:3] == ["F1", "F2", "F3"]
    assert calls[0]["config"] == {"response_mime_type": "application/json"}
    assert notes == [(1000, "Step 1"), (9000, "Step 3 diagram")]  # empty frame dropped


def test_extract_reel_keeps_frame_times_when_enabled(tmp_path: Path) -> None:
    with (
        patch("reels_wiki.pipeline.extractor._fetch_metadata", return_value={"description": "", "duration": 10}),
        patch("reels_wiki.pipeline.extractor._fetch_subtitle_raw", return_value=("", None)),
        patch("reels_wiki.pipeline.extractor._timed_vision_notes", return_value=[(2040, "Step 1"), (7500, "Step 2")]),
        patch("reels_wiki.pipeline.extractor._vision_notes") as flat_vision,
    ):
        art = extract_reel(URL, SC, _cfg(tmp_path, timed_segments=True, enable_whisper_fallback=False))
    flat_vision.assert_not_called()
    visual = [s for s in art.evidence if s.source_type == "visual"]
    assert [(s.start_ms, s.text) for s in visual] == [(2040, "Step 1"), (7500, "Step 2")]
    assert art.visual_notes == "Step 1\nStep 2"
    assert all(s.start_ms is not None for s in visual)
