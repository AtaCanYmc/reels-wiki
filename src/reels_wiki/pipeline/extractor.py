"""Waterfall extraction: yt-dlp metadata -> audio transcript (Groq / faster-whisper) -> frame OCR (Gemini).

Media is only ever written to a ``TemporaryDirectory``; the vault receives just the JSON artifact.
"""
from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx

from ..core.config import Config, ConfigError, ExtractionConfig
from ..core.egress import safe_get
from ..core.models import ARTIFACT_SCHEMA_V2, ARTIFACT_SCHEMA_V3, V3_ARTIFACT_FIELDS, V3_EVIDENCE_FIELDS, EvidenceSegment, RawReelArtifact
from ..core.utils import atomic_write_text
from ..knowledge.evidence import fuse_evidence, new_extract_run, parse_vtt_segments, source_id_for, upgrade_artifact_v3
from ..prompts import render_prompt

GROQ_MAX_BYTES = 24 * 1024 * 1024
# (producer, model) of the last routed vision/transcription call in this context, for evidence provenance.
_ROUTED_PRODUCER: ContextVar[tuple[str, str] | None] = ContextVar("reels_wiki_routed_producer", default=None)
_AUTH_HINTS = ("login", "log in", "cookies", "rate-limit", "rate limit", "empty media response", "private", "403", "401")
_LOCAL_MODELS: dict[str, Any] = {}


class ExtractionError(RuntimeError):
    """Step 1 (metadata) failed; nothing useful can be extracted."""


# ---------------------------------------------------------------------- artifact persistence
def artifact_path(vault: Path, shortcode: str) -> Path:
    return Path(vault) / "sources" / "reels" / f"{shortcode}.json"


def artifact_backup_path(vault: Path, shortcode: str, version: int) -> Path:
    """Pre-V3 copy kept for rollback. A sub-folder, so ``sources/reels/*.json`` globs never see it."""
    return Path(vault) / "sources" / "reels" / ".versions" / f"{shortcode}.v{version}.json"


def dump_artifact(artifact: RawReelArtifact, write_version: int = ARTIFACT_SCHEMA_V2) -> str:
    """Serialize for ``write_version`` 2 (today's format, V3-only fields left out) or 3 (Artifact V3)."""
    if write_version >= ARTIFACT_SCHEMA_V3:
        return upgrade_artifact_v3(artifact).model_dump_json(indent=2) + "\n"
    exclude: dict[str, Any] = {name: True for name in V3_ARTIFACT_FIELDS}
    exclude["evidence"] = {"__all__": set(V3_EVIDENCE_FIELDS)}
    data = artifact.model_dump(mode="json", exclude=exclude)
    if data.get("schema_version", 1) >= ARTIFACT_SCHEMA_V3:
        data["schema_version"] = ARTIFACT_SCHEMA_V2
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def save_artifact(vault: Path, artifact: RawReelArtifact, *, write_version: int = ARTIFACT_SCHEMA_V2) -> Path:
    path = artifact_path(vault, artifact.shortcode)
    if write_version >= ARTIFACT_SCHEMA_V3 and path.is_file():
        try:
            old_version = int(json.loads(path.read_text(encoding="utf-8")).get("schema_version") or 1)
        except (OSError, ValueError, AttributeError):
            old_version = 1
        backup = artifact_backup_path(vault, artifact.shortcode, old_version)
        if old_version < ARTIFACT_SCHEMA_V3 and not backup.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup)
    atomic_write_text(path, dump_artifact(artifact, write_version))
    return path


def load_artifact(vault: Path, shortcode: str) -> RawReelArtifact | None:
    path = artifact_path(vault, shortcode)
    if not path.is_file():
        return None
    return RawReelArtifact.model_validate_json(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------- yt-dlp helpers
def _browser_tuple(spec: str) -> tuple[str, ...]:
    return tuple(p for p in spec.split(":", 1) if p)


def _ydl_opts(cfg: ExtractionConfig, **extra: Any) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 30,
        "retries": 3,
        "noplaylist": True,
        "playlist_items": "1",
    }
    if cfg.cookies_file:
        opts["cookiefile"] = str(cfg.cookies_file)
    elif cfg.cookies_from_browser:
        opts["cookiesfrombrowser"] = _browser_tuple(cfg.cookies_from_browser)
    opts.update(extra)
    return opts


def _flatten_info(info: dict[str, Any]) -> dict[str, Any]:
    """Carousels/multi-item posts come back as a playlist; merge the first entry over the parent."""
    entries = info.get("entries")
    if not entries:
        return info
    first = next((e for e in entries if e), None) or {}
    merged = {**first, "entries": entries}
    for key in ("description", "uploader", "channel", "title"):
        if info.get(key) and not merged.get(key):
            merged[key] = info[key]
    return merged


def _fetch_metadata(url: str, cfg: ExtractionConfig) -> dict[str, Any]:
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    try:
        with YoutubeDL(_ydl_opts(cfg, skip_download=True)) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        msg = str(exc)
        hint = ""
        if any(h in msg.lower() for h in _AUTH_HINTS):
            hint = (" Instagram likely requires a logged-in session: set extraction.cookies_file or "
                    "extraction.cookies_from_browser in config.yaml.")
        raise ExtractionError(f"yt-dlp could not read {url}: {msg[:300]}{hint}") from exc
    if not info:
        raise ExtractionError(f"yt-dlp returned no data for {url}")
    return _flatten_info(info)


def _download(url: str, outdir: Path, fmt: str, cfg: ExtractionConfig) -> Path:
    from yt_dlp import YoutubeDL

    opts = _ydl_opts(cfg, format=fmt, outtmpl=str(outdir / "%(id)s.%(ext)s"))
    with YoutubeDL(opts) as ydl:
        ydl.extract_info(url, download=True)
    files = [p for p in outdir.iterdir() if p.is_file() and not p.name.endswith((".part", ".ytdl"))]
    if not files:
        raise ExtractionError("yt-dlp downloaded no media file")
    return max(files, key=lambda p: p.stat().st_size)


# ---------------------------------------------------------------------- subtitles
_VTT_TAG = re.compile(r"<[^>]+>")


def subtitle_to_text(raw: str) -> str:
    """Strip WEBVTT/SRT headers, cue numbers, timestamps and markup; collapse repeated lines."""
    lines: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line == "WEBVTT" or line.startswith(("NOTE", "Kind:", "Language:")):
            continue
        if "-->" in line or line.isdigit():
            continue
        line = _VTT_TAG.sub("", line).strip()
        if line and (not lines or lines[-1] != line):
            lines.append(line)
    return " ".join(lines)


def _fetch_subtitle_raw(info: dict[str, Any]) -> tuple[str, str | None]:
    """Return ``(raw VTT/SRT text, language)`` of the first usable subtitle track, or ``("", None)``."""
    pools = [info.get("subtitles") or {}, info.get("automatic_captions") or {}]
    for pool in pools:
        langs = [lang for lang in ("tr", "en") if lang in pool] + [lang for lang in pool if lang not in ("tr", "en")]
        for lang in langs:
            for fmt in pool[lang]:
                if fmt.get("ext") in ("vtt", "srt") and fmt.get("url"):
                    try:
                        raw = safe_get(fmt["url"], timeout=20, max_bytes=5 * 1024 * 1024)
                        return raw.decode("utf-8", errors="replace"), lang
                    except httpx.HTTPError:
                        continue
    return "", None


def _fetch_subtitles(info: dict[str, Any]) -> str:
    raw, _lang = _fetch_subtitle_raw(info)
    return subtitle_to_text(raw) if raw else ""


# ---------------------------------------------------------------------- ffmpeg
def _ffmpeg(cfg: ExtractionConfig) -> str:
    path = shutil.which(cfg.ffmpeg_path)
    if not path:
        raise ExtractionError(f"ffmpeg not found ('{cfg.ffmpeg_path}'); install it or set extraction.ffmpeg_path")
    return path


def _compress_audio(src: Path, outdir: Path, cfg: ExtractionConfig) -> Path:
    dst = outdir / "audio_small.mp3"
    subprocess.run(
        [_ffmpeg(cfg), "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(dst)],
        check=True, timeout=300,
    )
    return dst


def extract_frames(video: Path, outdir: Path, n: int, duration: float | None, cfg: ExtractionConfig) -> list[Path]:
    """``n`` evenly spaced JPEG frames (at the centre of ``n`` equal slices of the video)."""
    ffmpeg = _ffmpeg(cfg)
    total = duration if duration and duration > 0 else _probe_duration(video, ffmpeg)
    stamps = [total * (i + 0.5) / n for i in range(n)] if total else [0.0]
    frames: list[Path] = []
    for i, ts in enumerate(stamps):
        out = outdir / f"frame_{i:02d}.jpg"
        proc = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-ss", f"{ts:.2f}", "-i", str(video),
             "-frames:v", "1", "-vf", "scale='min(960,iw)':-2", "-q:v", "3", str(out)],
            capture_output=True, timeout=120,
        )
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
            frames.append(out)
    return frames


_PTS_RE = re.compile(r"pts_time:\s*(-?\d+(?:\.\d+)?)")


def parse_showinfo_pts_ms(stderr: str) -> int | None:
    """First ``pts_time`` reported by ffmpeg's ``showinfo`` filter, in milliseconds."""
    m = _PTS_RE.search(stderr or "")
    if not m:
        return None
    return max(int(round(float(m.group(1)) * 1000)), 0)


def extract_timed_frames(
    video: Path, outdir: Path, n: int, duration: float | None, cfg: ExtractionConfig
) -> list[tuple[Path, int | None, int]]:
    """Like :func:`extract_frames`, but return ``(path, decoder_pts_ms, requested_ms)`` per frame (EV-3).

    ``-copyts`` keeps the input timeline and ``showinfo`` reports the presentation time of the frame the
    decoder actually produced, which can differ from the requested seek point (keyframes, VFR video).
    ``decoder_pts_ms`` is ``None`` when ffmpeg does not report it.
    """
    ffmpeg = _ffmpeg(cfg)
    total = duration if duration and duration > 0 else _probe_duration(video, ffmpeg)
    stamps = [total * (i + 0.5) / n for i in range(n)] if total else [0.0]
    frames: list[tuple[Path, int | None, int]] = []
    for i, ts in enumerate(stamps):
        out = outdir / f"frame_{i:02d}.jpg"
        proc = subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "info", "-copyts", "-ss", f"{ts:.3f}", "-i", str(video),
             "-frames:v", "1", "-vf", "scale='min(960,iw)':-2,showinfo", "-q:v", "3", str(out)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
            frames.append((out, parse_showinfo_pts_ms(proc.stderr), int(round(ts * 1000))))
    return frames


def _probe_duration(video: Path, ffmpeg: str) -> float | None:
    probe = shutil.which("ffprobe") or str(Path(ffmpeg).with_name("ffprobe"))
    try:
        out = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(video)],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        return float(out) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


# ---------------------------------------------------------------------- transcription
TimedText = tuple[int, int, str]  # (start_ms, end_ms, text)


def _seconds_to_ms(value: Any) -> int | None:
    try:
        return max(int(round(float(value) * 1000)), 0)
    except (TypeError, ValueError):
        return None


def _segment_field(seg: Any, name: str) -> Any:
    return seg.get(name) if isinstance(seg, dict) else getattr(seg, name, None)


def _timed_segments(raw_segments: Any) -> list[TimedText]:
    """Normalize Whisper-style segments (objects or dicts with start/end in seconds) to milliseconds."""
    out: list[TimedText] = []
    for seg in raw_segments or []:
        text = str(_segment_field(seg, "text") or "").strip()
        start = _seconds_to_ms(_segment_field(seg, "start"))
        end = _seconds_to_ms(_segment_field(seg, "end"))
        if text and start is not None and end is not None and end >= start:
            out.append((start, end, text))
    return out


def _transcribe_groq(path: Path, cfg: ExtractionConfig, api_key: str, *, timed: bool = False) -> tuple[str, list[TimedText]]:
    try:
        from groq import Groq
    except ImportError as exc:
        raise ConfigError('groq is not installed: pip install "reels-wiki[groq]"') from exc

    kwargs: dict[str, Any] = {
        "file": (path.name, path.read_bytes()),
        "model": cfg.groq_whisper_model,
        # verbose_json adds segment start/end times; plain json (the default) returns text only.
        "response_format": "verbose_json" if timed else "json",
        "temperature": 0.0,
    }
    if cfg.whisper_language:
        kwargs["language"] = cfg.whisper_language
    resp = Groq(api_key=api_key).audio.transcriptions.create(**kwargs)
    text = (getattr(resp, "text", None) or (resp if isinstance(resp, str) else "")).strip()
    segments = _timed_segments(_segment_field(resp, "segments")) if timed and not isinstance(resp, str) else []
    return text, segments


def _transcribe_local(path: Path, cfg: ExtractionConfig, *, timed: bool = False) -> tuple[str, list[TimedText]]:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise ConfigError('faster-whisper is not installed: pip install "reels-wiki[local]"') from exc
    model = _LOCAL_MODELS.get(cfg.local_whisper_model)
    if model is None:
        model = _LOCAL_MODELS[cfg.local_whisper_model] = WhisperModel(cfg.local_whisper_model, device="auto", compute_type="int8")
    segments, _info = model.transcribe(str(path), language=cfg.whisper_language, vad_filter=True)
    segs = list(segments)  # faster-whisper yields lazily; keep them so the times survive
    text = " ".join(seg.text.strip() for seg in segs).strip()
    return text, (_timed_segments(segs) if timed else [])


def _router(cfg: Config):
    from ..providers.router import ModelRouter  # same layer; lazy so the legacy path never imports it

    return ModelRouter(cfg)


def _last_ok(router: Any) -> tuple[str, str]:
    rec = next((c for c in reversed(router.calls) if c.ok), None)
    return (rec.provider, rec.model) if rec else ("unknown", "unknown")


def _transcribe_routed(audio: Path, tmp: Path, cfg: Config) -> tuple[str, str, list[TimedText]]:
    """``ai.tasks.transcription``: any OpenAI-compatible ``/audio/transcriptions`` endpoint, with fallbacks."""
    ecfg = cfg.extraction
    if audio.stat().st_size > GROQ_MAX_BYTES:  # most hosted endpoints cap uploads at 25 MB
        audio = _compress_audio(audio, tmp, ecfg)
    router = _router(cfg)
    resp = router.transcribe(audio, language=ecfg.whisper_language, timed=ecfg.timed_segments)
    producer = _last_ok(router)
    _ROUTED_PRODUCER.set(producer)
    return resp.text, producer[0], (_timed_segments(resp.segments) if ecfg.timed_segments else [])


def _transcribe(url: str, tmp: Path, cfg: Config) -> tuple[str, str, list[TimedText]]:
    ecfg = cfg.extraction
    audio = _download(url, tmp, "bestaudio[ext=m4a]/bestaudio/best", ecfg)
    if cfg.ai.tasks.transcription is not None:
        return _transcribe_routed(audio, tmp, cfg)
    if ecfg.whisper_provider == "groq":
        if audio.stat().st_size > GROQ_MAX_BYTES:
            audio = _compress_audio(audio, tmp, ecfg)
        text, segs = _transcribe_groq(audio, ecfg, cfg.require_key("groq"), timed=ecfg.timed_segments)
        return text, "groq", segs
    text, segs = _transcribe_local(audio, ecfg, timed=ecfg.timed_segments)
    return text, "faster-whisper", segs


# ---------------------------------------------------------------------- vision
def _extract_image_urls(info: dict[str, Any], limit: int) -> list[str]:
    urls: list[str] = []
    entries = info.get("entries") or [info]
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        candidate = entry.get("url") if str(entry.get("ext") or "").lower() in {"jpg", "jpeg", "png", "webp"} else None
        candidate = candidate or entry.get("thumbnail")
        if isinstance(candidate, str) and candidate.startswith("http") and candidate not in urls:
            urls.append(candidate)
            if len(urls) >= limit:
                return urls
    thumb = info.get("thumbnail")
    if isinstance(thumb, str) and thumb.startswith("http") and thumb not in urls and len(urls) < limit:
        urls.append(thumb)
    return urls


def _download_images(image_urls: list[str], outdir: Path) -> list[Path]:
    frames: list[Path] = []
    for i, img_url in enumerate(image_urls):
        try:
            content = safe_get(img_url, timeout=20)
            if content:
                out = outdir / f"slide_{i:02d}.jpg"
                out.write_bytes(content)
                frames.append(out)
        except httpx.HTTPError:
            continue
    return frames


def _vision_notes_from_frames(frames: list[Path], cfg: Config) -> str:
    if cfg.ai.tasks.vision is not None:
        router = _router(cfg)
        resp = router.vision(render_prompt("vision_ocr.j2", n=len(frames)), [(None, f) for f in frames])
        _ROUTED_PRODUCER.set(_last_ok(router))
        return resp.text.strip()
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise ConfigError('google-genai is not installed: pip install "reels-wiki[gemini]"') from exc

    parts: list[Any] = [types.Part.from_bytes(data=f.read_bytes(), mime_type="image/jpeg") for f in frames]
    parts.append(render_prompt("vision_ocr.j2", n=len(frames)))
    client = genai.Client(api_key=cfg.require_key("gemini"))
    resp = client.models.generate_content(model=cfg.extraction.vision_model, contents=parts)
    return (resp.text or "").strip()


def _vision_notes(
    url: str,
    tmp: Path,
    duration: float | None,
    cfg: Config,
    *,
    image_urls: list[str] | None = None,
) -> str:
    ecfg = cfg.extraction
    frames: list[Path] = []
    try:
        video = _download(url, tmp, "best[height<=720][ext=mp4]/best[height<=720]/best", ecfg)
        frames = extract_frames(video, tmp, ecfg.vision_frames, duration, ecfg)
    except Exception:
        if not image_urls:
            raise
        frames = _download_images(image_urls, tmp)
    if not frames and image_urls:
        frames = _download_images(image_urls, tmp)
    if not frames:
        raise ExtractionError("ffmpeg produced no frames")
    return _vision_notes_from_frames(frames, cfg)


FrameNote = tuple[int | None, str]  # (decoder pts in ms or None, note text)


def _parse_frame_notes(raw: str, n: int) -> list[tuple[int, str, str]]:
    """Validate the model's per-frame JSON: ``[{frame_index, ocr_text, description}]`` with 1-based indices."""
    data = json.loads(raw)
    if isinstance(data, dict) and "frames" in data:
        data = data["frames"]
    if not isinstance(data, list):
        raise ValueError("vision response is not a list of frames")
    out: list[tuple[int, str, str]] = []
    seen: set[int] = set()
    for entry in data:
        if not isinstance(entry, dict):
            raise ValueError("vision frame entry is not an object")
        idx = entry.get("frame_index")
        if not isinstance(idx, int) or not 1 <= idx <= n or idx in seen:
            raise ValueError(f"vision response has an invalid frame_index: {idx!r}")
        seen.add(idx)
        out.append((idx, str(entry.get("ocr_text") or "").strip(), str(entry.get("description") or "").strip()))
    return sorted(out)


def _vision_frame_notes(frames: list[tuple[Path, int | None]], cfg: Config) -> list[FrameNote]:
    """One vision call over labelled frames F1..Fn returning structured notes per frame (decision D4). Gemini SDK
    by default; ``ai.tasks.vision`` routes it to any vision model."""
    if cfg.ai.tasks.vision is not None:
        router = _router(cfg)
        labelled = [(f"F{i}", p) for i, (p, _pts) in enumerate(frames, start=1)]
        resp = router.vision(render_prompt("vision_frames.j2", n=len(frames)), labelled, json_mode=True)
        _ROUTED_PRODUCER.set(_last_ok(router))
        raw = resp.text
        start = min((i for i in (raw.find("["), raw.find("{")) if i >= 0), default=0)
        parsed = _parse_frame_notes(raw[start:] or "[]", len(frames))
        return [(frames[idx - 1][1], " ".join(t for t in (ocr, desc) if t)) for idx, ocr, desc in parsed if ocr or desc]
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise ConfigError('google-genai is not installed: pip install "reels-wiki[gemini]"') from exc

    parts: list[Any] = []
    for i, (path, _pts) in enumerate(frames, start=1):
        parts.append(f"F{i}")
        parts.append(types.Part.from_bytes(data=path.read_bytes(), mime_type="image/jpeg"))
    parts.append(render_prompt("vision_frames.j2", n=len(frames)))
    client = genai.Client(api_key=cfg.require_key("gemini"))
    resp = client.models.generate_content(
        model=cfg.extraction.vision_model,
        contents=parts,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    notes: list[FrameNote] = []
    for idx, ocr, desc in _parse_frame_notes(resp.text or "[]", len(frames)):
        text = " ".join(t for t in (ocr, desc) if t)
        if text:
            notes.append((frames[idx - 1][1], text))
    return notes


def _timed_vision_notes(
    url: str, tmp: Path, duration: float | None, cfg: Config, *, image_urls: list[str] | None = None
) -> list[FrameNote]:
    """Per-frame vision notes with decoder timestamps. Carousel images have no time (``None``)."""
    ecfg = cfg.extraction
    frames: list[tuple[Path, int | None]] = []
    try:
        video = _download(url, tmp, "best[height<=720][ext=mp4]/best[height<=720]/best", ecfg)
        frames = [(path, pts) for path, pts, _req in extract_timed_frames(video, tmp, ecfg.vision_frames, duration, ecfg)]
    except Exception:
        if not image_urls:
            raise
    if not frames and image_urls:
        frames = [(p, None) for p in _download_images(image_urls, tmp)]
    if not frames:
        raise ExtractionError("ffmpeg produced no frames")
    return _vision_frame_notes(frames, cfg)


def _infer_platform(shortcode: str) -> str:
    if shortcode.startswith("yt_"):
        return "youtube"
    if shortcode.startswith("tt_"):
        return "tiktok"
    if shortcode.startswith("local_"):
        return "local"
    return "instagram"


# ---------------------------------------------------------------------- public API
def extract_reel(url: str, shortcode: str, cfg: Config) -> RawReelArtifact:
    """Run multimodal extraction according to ``cfg.extraction.mode`` and return a :class:`RawReelArtifact`.

    In mock mode (Studio S3) a fixture artifact is returned instead and nothing is downloaded."""
    if cfg.mock.enabled:
        from ..extractors.fixture import fixture_artifact  # lazy: the extractors package imports this module

        t0 = time.perf_counter()
        fixture = fixture_artifact(url, shortcode, cfg)
        fixture.record_stage("fixture", (time.perf_counter() - t0) * 1000)
        return fixture
    ecfg = cfg.extraction
    mark = time.perf_counter()
    mode = ecfg.mode

    # Step 1: metadata & caption (free, no media download)
    info = _fetch_metadata(url, ecfg)
    caption = (info.get("description") or "").strip()
    art = RawReelArtifact(
        shortcode=shortcode,
        url=url,
        platform=_infer_platform(shortcode),
        extraction_mode=mode,
        creator=info.get("uploader") or info.get("channel") or info.get("uploader_id"),
        title=info.get("title"),
        caption=caption,
        duration=float(info["duration"]) if info.get("duration") else None,
        upload_date=info.get("upload_date"),
        steps_used=["metadata"],
    )

    def _lap(stage: str) -> None:
        nonlocal mark
        now = time.perf_counter()
        art.record_stage(stage, (now - mark) * 1000)
        mark = now

    _lap("metadata")
    timed: list[EvidenceSegment] = []
    if ecfg.timed_segments:
        raw_subs, sub_lang = _fetch_subtitle_raw(info)
        subs = subtitle_to_text(raw_subs) if raw_subs else ""
        sub_timing = "vtt" if raw_subs.lstrip("\ufeff \n").startswith("WEBVTT") else "srt"
        timed = [
            seg.model_copy(update={"modality": "subtitle", "timing_source": sub_timing, "producer": "subtitles"})
            for seg in (parse_vtt_segments(raw_subs, language=sub_lang) if raw_subs else [])
        ]
    else:
        subs = _fetch_subtitles(info)
    if subs:
        art.subtitles = subs
        art.transcript, art.transcript_source = subs, "subtitles"
        art.steps_used.append("subtitles")
    _lap("subtitles")

    # Step 2: audio transcript policy
    want_audio = False
    if ecfg.enable_whisper_fallback:
        if mode == "fast":
            want_audio = False
        elif mode == "deep":
            want_audio = not bool(art.transcript)
        elif mode == "offline":
            want_audio = (
                ecfg.whisper_provider == "local"
                and len(caption) < ecfg.min_caption_chars
                and len(art.transcript) < ecfg.min_caption_chars
            )
        else:  # balanced | custom
            want_audio = len(caption) < ecfg.min_caption_chars and len(art.transcript) < ecfg.min_caption_chars

    if want_audio:
        try:
            _ROUTED_PRODUCER.set(None)
            with tempfile.TemporaryDirectory(prefix="reels-audio-") as tmp:
                text, source, whisper_segments = _transcribe(url, Path(tmp), cfg)
            routed = _ROUTED_PRODUCER.get()
            speech_model = routed[1] if routed else ecfg.groq_whisper_model if source == "groq" else ecfg.local_whisper_model
            if text:
                art.transcript, art.transcript_source = text, source
                art.steps_used.append(f"whisper:{source}")
                timed = [
                    EvidenceSegment(id=f"aud-{i:04d}", source_type="audio", start_ms=start, end_ms=end, text=seg_text,
                                    language=ecfg.whisper_language, modality="transcript",
                                    timing_source="groq" if source == "groq" else "whisper", producer=source,
                                    model=speech_model)
                    for i, (start, end, seg_text) in enumerate(whisper_segments, start=1)
                ]
            else:
                art.warnings.append("Whisper returned an empty transcript (silent or music-only audio?)")
        except Exception as exc:  # noqa: BLE001 - degrade gracefully, keep going to step 3
            art.warnings.append(f"audio transcription failed: {type(exc).__name__}: {str(exc)[:200]}")
        _lap("whisper")

    # Step 3: frame OCR/VLM policy
    want_vision = False
    if ecfg.enable_vision_fallback:
        if mode in ("fast", "offline"):
            want_vision = False
        elif mode == "deep":
            want_vision = True
        else:  # balanced | custom
            want_vision = len(caption) < ecfg.min_caption_chars and len(art.transcript) < ecfg.min_transcript_chars

    visual: list[EvidenceSegment] = []
    if want_vision:
        image_urls = _extract_image_urls(info, ecfg.vision_frames)
        try:
            _ROUTED_PRODUCER.set(None)
            with tempfile.TemporaryDirectory(prefix="reels-video-") as tmp:
                if ecfg.timed_segments:
                    frame_notes = _timed_vision_notes(url, Path(tmp), art.duration, cfg, image_urls=image_urls)
                    notes = "\n".join(text for _pts, text in frame_notes)
                    vproducer, vmodel = _ROUTED_PRODUCER.get() or ("gemini", ecfg.vision_model)
                    visual = [
                        EvidenceSegment(id=f"vis-{i:04d}", source_type="visual", start_ms=pts, end_ms=pts, text=text,
                                        modality="visual", timing_source="decoder_pts" if pts is not None else "none",
                                        frame_pts_ms=pts, producer=vproducer, model=vmodel)
                        for i, (pts, text) in enumerate(frame_notes, start=1)
                    ]
                else:
                    notes = _vision_notes(url, Path(tmp), art.duration, cfg, image_urls=image_urls)
            if notes:
                art.visual_notes = notes
                art.steps_used.append(f"vision:{(_ROUTED_PRODUCER.get() or ('gemini',))[0]}")
        except Exception as exc:  # noqa: BLE001
            art.warnings.append(f"vision fallback failed: {type(exc).__name__}: {str(exc)[:200]}")
        _lap("vision")

    if timed or visual:
        art.evidence = _evidence_with_timed_segments(art, timed, visual)
    art.evidence = fuse_evidence(art)
    # Artifact V3 provenance; only written when artifacts.write_version is 3.
    art.source_id = source_id_for(shortcode)
    art.run = new_extract_run(art, f"run_{int(time.time() * 1000):012x}{secrets.token_hex(7)}")
    return art


def _evidence_with_timed_segments(
    art: RawReelArtifact, audio: list[EvidenceSegment], visual: list[EvidenceSegment]
) -> list[EvidenceSegment]:
    """The caption stays untimed. Timed audio (EV-1) and per-frame visual notes (EV-3) replace the flat ones."""
    out: list[EvidenceSegment] = []
    if art.caption.strip():
        out.append(EvidenceSegment(id="cap-0001", source_type="caption", text=art.caption.strip()))
    if audio:
        out.extend(audio)
    elif art.transcript.strip():
        out.append(EvidenceSegment(id="aud-0001", source_type="audio", text=art.transcript.strip()))
    if visual:
        out.extend(visual)
    elif art.visual_notes.strip():
        out.append(EvidenceSegment(id="vis-0001", source_type="visual", text=art.visual_notes.strip()))
    return out
