from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import frontmatter

from reels_wiki.core.config import Config, ExtractionConfig
from reels_wiki.core.models import (
    ARTIFACT_SCHEMA_V2,
    AtomicNoteSynthesis,
    EvidenceSegment,
    RawReelArtifact,
)
from reels_wiki.extractors import (
    DEFAULT_EXTRACTORS,
    BaseExtractor,
    ExtractorRegistry,
    LocalMediaExtractor,
)
from reels_wiki.ingestion.queue_manager import QueueManager
from reels_wiki.knowledge import (
    format_evidence_markdown,
    fuse_evidence,
    parse_vtt_segments,
    upgrade_artifact_v2,
)
from reels_wiki.pipeline.extractor import extract_reel, load_artifact, save_artifact
from reels_wiki.providers import DEFAULT_PROVIDERS, BaseProvider, ProviderRegistry
from reels_wiki.vault.context import VaultContext
from reels_wiki.vault.writer import GENERATED_START, write_synthesis


def test_evidence_segment_timestamps_and_vtt_parsing() -> None:
    raw_vtt = (
        "WEBVTT\n\n"
        "00:00:12.500 --> 00:00:18.000\n"
        "<c>Redis</c> cache stampede prevention.\n\n"
        "00:00:18.000 --> 00:00:24.000\n"
        "Redis cache stampede prevention.\n\n"
        "00:35.000 --> 00:48.000\n"
        "Use single-flight locking with TTL jitter.\n"
    )
    segs = parse_vtt_segments(raw_vtt, language="en")
    assert len(segs) == 2  # adjacent duplicate cue collapsed
    assert segs[0].source_type == "audio"
    assert segs[0].start_ms == 12500 and segs[0].end_ms == 24000
    assert segs[0].format_timestamp() == "00:12 - 00:24"
    assert segs[1].format_timestamp() == "00:35 - 00:48"

    md = format_evidence_markdown(segs)
    assert "[00:12 - 00:24 | audio]" in md
    assert "[00:35 - 00:48 | audio]" in md


def test_artifact_v1_to_v2_upgrade_and_roundtrip(tmp_path: Path) -> None:
    v1_path = tmp_path / "sources" / "reels" / "V1ART000001.json"
    v1_path.parent.mkdir(parents=True)
    v1_path.write_text(
        '{"schema_version": 1, "shortcode": "V1ART000001", '
        '"url": "https://www.instagram.com/reel/V1ART000001/", '
        '"caption": "Short caption", "transcript": "Audio body", "visual_notes": "Slide text"}\n',
        encoding="utf-8",
    )

    loaded = load_artifact(tmp_path, "V1ART000001")
    assert loaded is not None
    assert loaded.schema_version == 1
    assert loaded.evidence == []

    v2 = upgrade_artifact_v2(loaded)
    assert v2.schema_version == ARTIFACT_SCHEMA_V2
    assert [s.source_type for s in v2.evidence] == ["caption", "audio", "visual"]

    save_artifact(tmp_path, v2)
    reloaded = load_artifact(tmp_path, "V1ART000001")
    assert reloaded is not None
    assert reloaded.schema_version == ARTIFACT_SCHEMA_V2
    assert len(reloaded.evidence) == 3


def test_extraction_modes_fast_and_deep(tmp_path: Path) -> None:
    long_caption = "A" * 300
    fake_meta = {"description": long_caption, "uploader": "dev_channel", "duration": 45.0}

    # fast mode skips Whisper and Vision even on short captions
    cfg_fast = Config(vault_path=tmp_path, extraction=ExtractionConfig(mode="fast"))
    with (
        patch("reels_wiki.pipeline.extractor._fetch_metadata", return_value={"description": "tiny"}),
        patch("reels_wiki.pipeline.extractor._fetch_subtitles", return_value=""),
        patch("reels_wiki.pipeline.extractor._transcribe") as mock_whisper,
        patch("reels_wiki.pipeline.extractor._vision_notes") as mock_vision,
    ):
        art_fast = extract_reel("https://www.instagram.com/reel/FAST0000001/", "FAST0000001", cfg_fast)
    assert art_fast.extraction_mode == "fast"
    assert art_fast.platform == "instagram"
    mock_whisper.assert_not_called()
    mock_vision.assert_not_called()
    assert len(art_fast.evidence) == 1

    # deep mode runs Whisper AND Vision even when caption is long
    cfg_deep = Config(vault_path=tmp_path, extraction=ExtractionConfig(mode="deep"))
    with (
        patch("reels_wiki.pipeline.extractor._fetch_metadata", return_value=fake_meta),
        patch("reels_wiki.pipeline.extractor._fetch_subtitles", return_value=""),
        patch("reels_wiki.pipeline.extractor._transcribe", return_value=("Spoken Redis insight", "groq", [])) as mock_w2,
        patch("reels_wiki.pipeline.extractor._vision_notes", return_value="Diagram on screen") as mock_v2,
    ):
        art_deep = extract_reel("https://www.youtube.com/shorts/abcdefghijk", "yt_abcdefghijk", cfg_deep)
    assert art_deep.extraction_mode == "deep"
    assert art_deep.platform == "youtube"
    mock_w2.assert_called_once()
    mock_v2.assert_called_once()
    assert {s.source_type for s in art_deep.evidence} == {"caption", "audio", "visual"}


def test_local_media_extractor_end_to_end_to_vault_note(tmp_path: Path) -> None:
    media = tmp_path / "redis-demo.mp4"
    media.write_bytes(b"fake-mp4-bytes")
    media.with_suffix(".vtt").write_text(
        "WEBVTT\n\n00:00:05.000 --> 00:00:15.000\nUse single-flight locks to avoid cache stampedes.\n",
        encoding="utf-8",
    )

    vault = tmp_path / "vault"
    (vault / "ideas").mkdir(parents=True)
    cfg = Config(vault_path=vault, allowed_folders=["ideas"], default_folder="ideas")

    extractor = DEFAULT_EXTRACTORS.resolve(str(media))
    assert isinstance(extractor, LocalMediaExtractor)
    art = extractor.extract(str(media), "", cfg)
    assert art.schema_version == ARTIFACT_SCHEMA_V2
    assert art.platform == "local"
    assert art.shortcode.startswith("local_")
    assert len(art.evidence) == 1
    assert art.evidence[0].format_timestamp() == "00:05 - 00:15"

    qm = QueueManager(vault)
    qm.store.upsert_job(
        __import__("reels_wiki.core.models", fromlist=["QueueItem"]).QueueItem(
            shortcode=art.shortcode, url=art.url, source="local"
        )
    )
    syn = AtomicNoteSynthesis(
        should_keep=True,
        target_folder="ideas",
        slug="single-flight-cache-locks",
        title="Single-Flight Cache Locks",
        tags=["redis"],
        for_future_agent=["Prevents thundering herd on expired keys."],
        core_insight="Use single-flight locking so only one worker recomputes expired cache entries.",
        actionable_next_step="Wrap hot cache lookups in a per-key lock.",
        related_wikilinks=[],
    )
    ctx = VaultContext.load(vault, allowed_override=["ideas"], default_folder="ideas")
    res = write_synthesis(qm, ctx, art, syn)
    note_path = vault / res["note_path"]
    assert note_path.is_file()
    raw = note_path.read_text(encoding="utf-8")
    assert GENERATED_START in raw
    assert frontmatter.load(note_path).metadata["shortcode"] == art.shortcode


def test_extractor_and_provider_registries_custom_extensions(tmp_path: Path) -> None:
    class _DummyExtractor(BaseExtractor):
        name = "custom_rss"

        def can_handle(self, source: str) -> bool:
            return source.startswith("rss://")

        def extract(self, source: str, shortcode: str, cfg: Config) -> RawReelArtifact:
            return RawReelArtifact(shortcode=shortcode, url=source, caption="RSS body")

    reg = ExtractorRegistry([LocalMediaExtractor()])
    reg.register(_DummyExtractor(), prepend=True)
    assert reg.list_names() == ["custom_rss", "local_media"]
    assert reg.resolve("rss://feed/1") is not None

    class _DummyProvider(BaseProvider):
        name = "dummy_local"

        def complete(self, system: str, user: str, cfg: Config) -> str:
            return '{"should_keep": false, "skip_reason": "dummy"}'

    preg = ProviderRegistry({})
    preg.register(_DummyProvider())
    assert "dummy_local" in preg.list_names()
    assert "groq" in DEFAULT_PROVIDERS.list_names()

    # fuse_evidence deduplicates repeated segments
    dup_seg = EvidenceSegment(id="a1", source_type="audio", start_ms=0, end_ms=1000, text="Hello")
    art = RawReelArtifact(shortcode="DUP00000001", url="https://example.com", evidence=[dup_seg, dup_seg])
    assert len(fuse_evidence(art)) == 1
