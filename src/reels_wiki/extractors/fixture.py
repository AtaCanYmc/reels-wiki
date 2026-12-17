"""Fixture extractor for mock mode (Studio S3): returns stored artifacts instead of downloading anything.

With ``mock.enabled`` the pipeline calls :func:`fixture_artifact` in place of yt-dlp, Whisper and vision. It
looks for ``<mock.fixtures_path>/<shortcode>.json`` first (any artifact JSON, V1 to V3), then the bundled
synthetic set below, and finally builds a small deterministic artifact from the shortcode, so any URL that
was enqueued in mock mode can be processed. Nothing here touches the network.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Literal

from ..core.config import Config
from ..core.models import EvidenceSegment, RawReelArtifact
from ..knowledge.evidence import new_extract_run, source_id_for

# (modality, start_ms, end_ms, text, language). Times are None for untimed caption text.
_Seg = tuple[str, int | None, int | None, str, str | None]

BUNDLED: dict[str, dict[str, Any]] = {
    "MOCKtrRedis": {
        "title": "Redis önbellek ipuçları", "creator": "mock_backend_tr", "duration": 28.0, "upload_date": "20261201",
        "segments": [
            ("caption", None, None, "Redis önbelleğinde TTL'e jitter ekleyin, sıcak anahtarlar aynı anda düşmesin. #redis #önbellek", "tr"),
            ("transcript", 0, 4200, "Bütün anahtarlara aynı TTL'i verirseniz hepsi aynı saniyede düşer.", "tr"),
            ("transcript", 4200, 9800, "TTL değerine yüzde 10 rastgele jitter ekleyin.", "tr"),
            ("transcript", 9800, 16500, "Gecikmeyi ölçmek için redis-cli --latency komutunu çalıştırın.", "tr"),
            ("ocr", 11000, None, "redis-cli --latency -h 127.0.0.1", None),
            ("visual", 20000, None, "Ekranda 3 farklı TTL grafiği karşılaştırılıyor.", "tr"),
        ],
    },
    "MOCKenPromp": {
        "title": "Three prompt patterns that cut tokens", "creator": "mock_ai_en", "duration": 41.5, "upload_date": "20261203",
        "segments": [
            ("caption", None, None, "Three prompt patterns that cut token usage by about 40 percent.", "en"),
            ("transcript", 0, 6000, "First, put the stable instructions at the top so prompt caching can reuse them.", "en"),
            ("transcript", 6000, 15000, "Second, ask for JSON with a schema instead of free text.", "en"),
            ("transcript", 15000, 27000, "Third, summarize long chat history every 20 turns.", "en"),
            ("ocr", 8000, None, "response_format: json_schema", None),
        ],
    },
    "MOCKtrKahve": {
        "title": "V60 ile filtre kahve", "creator": "mock_kahve", "duration": 35.0, "upload_date": "20261205",
        "segments": [
            ("caption", None, None, "V60 tarifi: 15 gram kahve, 250 ml su, 93 derece. KAHVE DEMLEME rehberi.", "tr"),
            ("transcript", 0, 7000, "Önce filtreyi sıcak suyla ıslatın, kağıt tadı gitsin.", "tr"),
            ("transcript", 7000, 15000, "Kahveyi 30 saniye demlendirin, buna blooming deniyor.", "tr"),
            ("transcript", 15000, 30000, "Kalan suyu üç seferde dairesel dökün; toplam süre 3 dakika olsun.", "tr"),
            ("visual", 12000, None, "Terazide 15.0 g ve zamanlayıcıda 00:30 görünüyor.", "tr"),
        ],
    },
    "MOCKenDesig": {
        "title": "Bento grid landing page", "creator": "mock_design", "duration": 19.0, "upload_date": "20261207",
        "segments": [
            ("caption", None, None, "Bento grid layout for a SaaS landing page, inspired by product dashboards.", "en"),
            ("visual", 2000, None, "A 4 by 3 grid of rounded cards with one large hero card.", "en"),
            ("visual", 9000, None, "Cards use a 12 px radius and a soft 1 px border.", "en"),
            ("ocr", 9000, None, "Figma: Auto layout, gap 16", None),
        ],
    },
    "yt_MOCKytShort": {
        "title": "Git bisect in 30 seconds", "creator": "mock_dev_yt", "duration": 30.0, "upload_date": "20261209",
        "segments": [
            ("caption", None, None, "Find the commit that broke your build with git bisect.", "en"),
            ("transcript", 0, 9000, "Run git bisect start, then mark the current commit bad.", "en"),
            ("transcript", 9000, 20000, "Mark a known good tag, and git halves the range each step.", "en"),
            ("transcript", 20000, 29000, "With 1000 commits you need about 10 steps.", "en"),
        ],
    },
    "tt_7000000000000000001": {
        "title": "İstanbul'da hafta sonu rotası", "creator": "mock_gezi", "duration": 24.0, "upload_date": "20261211",
        "segments": [
            ("caption", None, None, "Kadıköy, Moda ve Yeldeğirmeni: İSTANBUL'da yürüyerek bir hafta sonu rotası.", "tr"),
            ("transcript", 0, 8000, "Sabah Kadıköy çarşısında kahvaltı yapın.", "tr"),
            ("transcript", 8000, 18000, "Öğleden sonra Moda sahilinde yürüyün, gün batımını kaçırmayın.", "tr"),
            ("visual", 15000, None, "Moda sahilinde gün batımı ve vapur.", "tr"),
        ],
    },
    "MOCKemptyAA": {"title": None, "creator": "mock_empty", "duration": 7.0, "upload_date": "20261213", "segments": []},
}

_SOURCE_TYPE = {"caption": "caption", "transcript": "audio", "subtitle": "audio", "ocr": "visual", "visual": "visual"}
_PRODUCER = {"caption": "metadata", "transcript": "mock-whisper", "subtitle": "subtitles", "ocr": "mock-vision", "visual": "mock-vision"}


def bundled_urls() -> list[str]:
    """Canonical URLs of the bundled fixtures, for seeding a sandbox queue."""
    out = []
    for code in BUNDLED:
        if code.startswith("yt_"):
            out.append(f"https://www.youtube.com/shorts/{code.removeprefix('yt_')}")
        elif code.startswith("tt_"):
            out.append(f"https://www.tiktok.com/@mock/video/{code.removeprefix('tt_')}")
        else:
            out.append(f"https://www.instagram.com/reel/{code}/")
    return out


def _platform(shortcode: str) -> str:
    return "youtube" if shortcode.startswith("yt_") else "tiktok" if shortcode.startswith("tt_") else "instagram"


def _segment(shortcode: str, n: int, seg: _Seg) -> EvidenceSegment:
    modality, start, end, text, lang = seg
    timing = "none" if start is None else ("decoder_pts" if modality in ("ocr", "visual") else "whisper")
    return EvidenceSegment(
        id=f"mock-{shortcode}-{n:03d}",
        source_type=_SOURCE_TYPE[modality],
        start_ms=start,
        end_ms=end,
        text=text,
        language=lang,
        modality=modality,
        timing_source=timing,
        frame_pts_ms=start if modality in ("ocr", "visual") else None,
        producer=_PRODUCER[modality],
        model="mock" if modality != "caption" else None,
    )


def _from_spec(url: str, shortcode: str, spec: dict[str, Any]) -> RawReelArtifact:
    segs = [_segment(shortcode, n, s) for n, s in enumerate(spec["segments"], 1)]
    caption = " ".join(s.text for s in segs if s.modality == "caption")
    transcript = " ".join(s.text for s in segs if s.modality == "transcript")
    visual = " ".join(s.text for s in segs if s.modality in ("ocr", "visual"))
    return RawReelArtifact(
        shortcode=shortcode,
        url=url,
        platform=_platform(shortcode),
        extraction_mode="offline",
        creator=spec.get("creator"),
        title=spec.get("title"),
        caption=caption,
        duration=spec.get("duration"),
        upload_date=spec.get("upload_date"),
        transcript=transcript,
        transcript_source="faster-whisper" if transcript else "none",
        visual_notes=visual,
        evidence=segs,
        steps_used=["fixture"],
        warnings=["mock mode: fixture artifact, nothing was downloaded"],
    )


def _generated(url: str, shortcode: str) -> dict[str, Any]:
    n = int(hashlib.sha256(shortcode.encode("utf-8")).hexdigest()[:4], 16) % 50 + 10
    return {
        "title": f"Mock capture {shortcode}", "creator": "mock_generated", "duration": float(n), "upload_date": "20261215",
        "segments": [
            ("caption", None, None, f"Generated mock caption for {shortcode}: keep notes short and cite evidence.", "en"),
            ("transcript", 0, n * 500, f"This generated clip lasts {n} seconds and exists only in mock mode.", "en"),
        ],
    }


# ---------------------------------------------------------------------------------------------- fault script (Studio S7)
FaultOutcome = Literal["retryable", "permanent", "slow"]
FAULT_OUTCOMES: tuple[str, ...] = ("retryable", "permanent", "slow")
MAX_FAULT_TIMES = 20
MAX_FAULT_DELAY_MS = 120_000
_faults_lock = threading.Lock()
_faults: dict[str, list[dict[str, Any]]] = {}


class ScriptedRetryableError(TimeoutError):
    """A scripted transient failure: ``classify_error`` treats it like a timeout (retryable)."""


class ScriptedPermanentError(ValueError):
    """A scripted permanent failure."""


def script_fault(shortcode: str, outcome: str, *, times: int = 1, delay_ms: int = 0) -> dict[str, Any]:
    """Queue ``times`` scripted outcomes for the next extractions of ``shortcode`` (in this process only)."""
    if outcome not in FAULT_OUTCOMES:
        raise ValueError(f"unknown outcome {outcome!r}; expected one of {', '.join(FAULT_OUTCOMES)}")
    if not shortcode or not isinstance(shortcode, str):
        raise ValueError("a shortcode is required")
    if not 1 <= int(times) <= MAX_FAULT_TIMES:
        raise ValueError(f"'times' must be between 1 and {MAX_FAULT_TIMES}")
    if outcome == "slow" and not 1 <= int(delay_ms) <= MAX_FAULT_DELAY_MS:
        raise ValueError(f"'delay_ms' must be between 1 and {MAX_FAULT_DELAY_MS} for a slow outcome")
    entry = {"outcome": outcome, "delay_ms": int(delay_ms) if outcome == "slow" else 0}
    with _faults_lock:
        _faults.setdefault(shortcode, []).extend(dict(entry) for _ in range(int(times)))
    return scripted_faults()


def scripted_faults() -> dict[str, list[dict[str, Any]]]:
    with _faults_lock:
        return {sc: [dict(e) for e in entries] for sc, entries in _faults.items() if entries}


def clear_faults() -> None:
    with _faults_lock:
        _faults.clear()


def _apply_fault(shortcode: str) -> None:
    with _faults_lock:
        queue = _faults.get(shortcode)
        entry = queue.pop(0) if queue else None
        if queue is not None and not queue:
            _faults.pop(shortcode, None)
    if entry is None:
        return
    if entry["outcome"] == "retryable":
        raise ScriptedRetryableError(f"mock: scripted retryable failure for {shortcode}")
    if entry["outcome"] == "permanent":
        raise ScriptedPermanentError(f"mock: scripted permanent failure for {shortcode}")
    time.sleep(entry["delay_ms"] / 1000)  # slow: the lease keeper keeps heartbeating meanwhile


def fixture_artifact(url: str, shortcode: str, cfg: Config) -> RawReelArtifact:
    """The artifact for ``shortcode`` from the configured fixtures folder, the bundled set, or a generated one.

    A fault scripted with :func:`script_fault` for this shortcode is applied first.
    """
    _apply_fault(shortcode)
    folder = cfg.mock.fixtures_path
    art: RawReelArtifact | None = None
    if folder is not None:
        path = Path(folder) / f"{shortcode}.json"
        if path.is_file():
            loaded = RawReelArtifact.model_validate_json(path.read_text(encoding="utf-8"))
            art = loaded.model_copy(update={"shortcode": shortcode, "url": url, "steps_used": ["fixture"], "source_id": None,
                                            "run": None})
    if art is None:
        art = _from_spec(url, shortcode, BUNDLED.get(shortcode) or _generated(url, shortcode))
    # Same provenance as a real extraction: a fresh extract run, written when artifacts.write_version is 3.
    art.source_id = source_id_for(shortcode)
    art.run = new_extract_run(art, f"run_{int(time.time() * 1000):012x}{secrets.token_hex(7)}")
    return art


__all__ = [
    "BUNDLED", "FAULT_OUTCOMES", "ScriptedPermanentError", "ScriptedRetryableError", "bundled_urls", "clear_faults",
    "fixture_artifact", "script_fault", "scripted_faults",
]
