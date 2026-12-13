"""Base extractor interface, built-in extractors, and registry."""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from pathlib import Path

from ..core.config import Config
from ..core.models import ARTIFACT_SCHEMA_V2, RawReelArtifact
from ..knowledge.evidence import fuse_evidence, parse_vtt_segments
from ..pipeline.extractor import extract_reel

_LOCAL_MEDIA_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".mp3", ".m4a", ".wav", ".ogg"}


class BaseExtractor(ABC):
    """Contract for media source extractors (social URLs, local files, or third-party plugins)."""

    name: str = "base"

    @abstractmethod
    def can_handle(self, source: str) -> bool:
        """Return True when this extractor can ingest ``source``."""

    @abstractmethod
    def extract(self, source: str, shortcode: str, cfg: Config) -> RawReelArtifact:
        """Extract metadata, text, and evidence segments from ``source``."""


class YtDlpExtractor(BaseExtractor):
    """Default extractor for Instagram, YouTube Shorts, and TikTok URLs backed by yt-dlp."""

    name = "yt_dlp"

    def can_handle(self, source: str) -> bool:
        clean = (source or "").strip().lower()
        return clean.startswith(("http://", "https://"))

    def extract(self, source: str, shortcode: str, cfg: Config) -> RawReelArtifact:
        return extract_reel(source, shortcode, cfg)


class LocalMediaExtractor(BaseExtractor):
    """Offline extractor for local video/audio files with optional sidecar .vtt/.srt/.txt transcripts."""

    name = "local_media"

    def can_handle(self, source: str) -> bool:
        if not source or source.strip().lower().startswith(("http://", "https://")):
            return False
        p = Path(source).expanduser()
        return p.is_file() and p.suffix.lower() in _LOCAL_MEDIA_EXTS

    def extract(self, source: str, shortcode: str, cfg: Config) -> RawReelArtifact:
        p = Path(source).expanduser().resolve()
        key = shortcode or f"local_{hashlib.sha256(str(p).encode('utf-8')).hexdigest()[:10]}"
        transcript = ""
        transcript_source = "none"
        evidence = []
        steps = ["local_media"]

        for ext in (".vtt", ".srt", ".txt"):
            sidecar = p.with_suffix(ext)
            if sidecar.is_file():
                raw = sidecar.read_text(encoding="utf-8", errors="ignore").strip()
                if ext in (".vtt", ".srt"):
                    evidence = parse_vtt_segments(raw)
                    transcript = " ".join(seg.text for seg in evidence)
                    transcript_source = "subtitles"
                else:
                    transcript = raw
                    transcript_source = "sidecar"
                steps.append(f"sidecar:{ext.lstrip('.')}")
                break

        art = RawReelArtifact(
            schema_version=ARTIFACT_SCHEMA_V2,
            shortcode=key,
            url=p.as_uri(),
            platform="local",
            extraction_mode=cfg.extraction.mode,
            title=p.stem.replace("-", " ").replace("_", " ").strip(),
            transcript=transcript,
            transcript_source=transcript_source,
            evidence=evidence,
            steps_used=steps,
        )
        art.evidence = fuse_evidence(art)
        return art


class ExtractorRegistry:
    """Ordered registry of ``BaseExtractor`` implementations."""

    def __init__(self, extractors: list[BaseExtractor] | None = None):
        self._extractors: list[BaseExtractor] = list(extractors or [])

    def register(self, extractor: BaseExtractor, *, prepend: bool = False) -> None:
        self._extractors = [e for e in self._extractors if e.name != extractor.name]
        if prepend:
            self._extractors.insert(0, extractor)
        else:
            self._extractors.append(extractor)

    def resolve(self, source: str) -> BaseExtractor | None:
        for extractor in self._extractors:
            if extractor.can_handle(source):
                return extractor
        return None

    def list_names(self) -> list[str]:
        return [e.name for e in self._extractors]


DEFAULT_EXTRACTORS = ExtractorRegistry([LocalMediaExtractor(), YtDlpExtractor()])
