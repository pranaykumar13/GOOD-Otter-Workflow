import hashlib
import struct
import subprocess
import tempfile
import zlib
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from good_otter.agents.media_generation import MediaGenerationAgent
from good_otter.db.models import (
    MediaAsset,
    PipelineRun,
    PublishAttempt,
    Script,
    Storyboard,
    StoryboardScene,
    Video,
)
from good_otter.media.providers import GeneratedMedia, reset_provider, use_provider
from good_otter.media.render import VideoRenderingService
from good_otter.media.store import MemoryStore, reset_store, use_store
from good_otter.pipeline.results import StageContext, StageStatus

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
SPOKEN = "Otter labs shipped storage"


def _png() -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    rows = b"\x00" + b"\xff\x00\x00"
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _wav(duration_ms: int) -> bytes:
    rate = 8000
    count = rate * duration_ms // 1000
    data = b"\x00\x00" * count
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(data),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        rate,
        rate * 2,
        2,
        16,
        b"data",
        len(data),
    )
    return header + data


class LabProvider:
    def __init__(self, *, stock: bool = False, license_id: str | None = "stock-lic-1"):
        self.calls = 0
        self.stock = stock
        self.license_id = license_id

    def synthesize(self, *, provider: str, api_key: str, voice_id: str, text: str, duration_ms: int) -> GeneratedMedia:
        self.calls += 1
        assert provider == "test-voice"
        assert api_key == "voice-key"
        assert voice_id == "voice-1"
        assert SPOKEN in text
        return GeneratedMedia(body=_wav(duration_ms), generation_id="voice-gen-1")

    def still(self, *, provider: str, api_key: str, prompt: str) -> GeneratedMedia:
        self.calls += 1
        assert provider == "test-image"
        assert api_key == "image-key"
        assert prompt
        if self.stock:
            return GeneratedMedia(body=_png(), generation_id="", license_kind="licensed_stock", license_id=self.license_id)
        return GeneratedMedia(body=_png(), generation_id=f"still-{prompt}")


class BoomProvider:
    def synthesize(self, **kwargs):
        raise AssertionError("voice provider called")

    def still(self, **kwargs):
        raise AssertionError("image provider called")


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("VOICE_PROVIDER", "test-voice")
    monkeypatch.setenv("VOICE_API_KEY", "voice-key")
    monkeypatch.setenv("VOICE_ID", "voice-1")
    monkeypatch.setenv("IMAGE_PROVIDER", "test-image")
    monkeypatch.setenv("IMAGE_API_KEY", "image-key")


def _run(db) -> tuple[PipelineRun, list[StoryboardScene]]:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:media-{uuid4()}",
        local_date=NOW.date(),
        status="running",
    )
    db.add(run)
    db.flush()
    script = Script(
        run_id=run.id,
        hook=SPOKEN,
        what_happened="The service opened a new class.",
        why_it_matters="Teams can keep recent data close.",
        practical_example="A job writes the last hour of events.",
        cta="Read the release note.",
    )
    db.add(script)
    db.flush()
    board = Storyboard(script_id=script.id)
    db.add(board)
    db.flush()
    scenes = []
    for position, text in enumerate((SPOKEN, "Read the release note."), start=1):
        scene = StoryboardScene(
            storyboard_id=board.id,
            position=position,
            duration_ms=1000,
            spoken_text=text,
            visual_prompt=f"Scene {position}",
        )
        db.add(scene)
        scenes.append(scene)
    db.commit()
    return run, scenes


def _context(run: PipelineRun) -> StageContext:
    return StageContext(run_id=run.id, stage="generate_media")


def test_missing_voice_provider_blocks_and_writes_no_file(db, monkeypatch):
    monkeypatch.setenv("IMAGE_PROVIDER", "test-image")
    monkeypatch.setenv("IMAGE_API_KEY", "image-key")
    run, _scenes = _run(db)
    store = MemoryStore()
    provider = BoomProvider()
    store_token = use_store(store)
    provider_token = use_provider(provider)
    try:
        result = MediaGenerationAgent().run(_context(run))
    finally:
        reset_store(store_token)
        reset_provider(provider_token)
    assert result.status is StageStatus.BLOCKED
    assert result.status is not StageStatus.COMPLETED
    assert result.reason == "blocked_missing_provider"
    assert store.objects == {}
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(MediaAsset)) == 0
    assert db.scalar(select(func.count()).select_from(Video)) == 0
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_missing_image_credentials_block_before_a_file_is_written(db, monkeypatch):
    monkeypatch.setenv("VOICE_PROVIDER", "test-voice")
    monkeypatch.setenv("VOICE_API_KEY", "voice-key")
    monkeypatch.setenv("VOICE_ID", "voice-1")
    run, _scenes = _run(db)
    store = MemoryStore()
    store_token = use_store(store)
    provider_token = use_provider(BoomProvider())
    try:
        result = MediaGenerationAgent().run(_context(run))
    finally:
        reset_store(store_token)
        reset_provider(provider_token)
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "blocked_missing_provider"
    assert store.objects == {}


def test_unwired_provider_does_not_write_a_stand_in(db, configured):
    run, _scenes = _run(db)
    store = MemoryStore()
    token = use_store(store)
    try:
        result = MediaGenerationAgent().run(_context(run))
    finally:
        reset_store(token)
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "provider_unavailable"
    assert store.objects == {}
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(MediaAsset)) == 0


def test_stock_without_a_license_id_is_not_stored(db, configured):
    run, _scenes = _run(db)
    store = MemoryStore()
    store_token = use_store(store)
    provider_token = use_provider(LabProvider(stock=True, license_id=None))
    try:
        result = MediaGenerationAgent().run(_context(run))
    finally:
        reset_store(store_token)
        reset_provider(provider_token)
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "empty_license"
    assert store.objects == {}
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(MediaAsset)) == 0


def test_generated_assets_render_without_music(db, configured):
    run, _scenes = _run(db)
    store = MemoryStore()
    _generate_and_render(db, run, store, LabProvider())
    db.expire_all()
    assets = db.scalars(select(MediaAsset)).all()
    kinds = {asset.kind for asset in assets}
    assert kinds == {"voiceover", "scene", "subtitles"}
    voice = next(asset for asset in assets if asset.kind == "voiceover")
    assert voice.license_kind == "generated"
    assert voice.license_ref == "test-voice:voice-gen-1"
    assert voice.content_hash == hashlib.sha256(store.get(voice.object_key)).hexdigest()
    scenes = [asset for asset in assets if asset.kind == "scene"]
    assert len(scenes) == 2
    assert {asset.license_kind for asset in scenes} == {"generated"}
    assert all(asset.license_ref and asset.license_ref.startswith("test-image:still-") for asset in scenes)
    video = db.scalar(select(Video))
    assert video is not None
    assert video.music_omitted is True
    assert video.duration_ms == 2000
    assert video.master_object_key == f"runs/{run.id}/master.mp4"
    assert video.thumbnail_object_key == f"runs/{run.id}/thumbnail.jpg"
    subtitles = store.get(f"runs/{run.id}/subtitles.srt").decode()
    assert SPOKEN in subtitles
    assert "Read the release note." in subtitles
    _assert_master(store.get(video.master_object_key))
    assert store.get(video.thumbnail_object_key).startswith(b"\xff\xd8")
    assert db.get(PipelineRun, run.id).status == "running"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_licensed_stock_and_licensed_music_are_rendered(db, configured):
    run, _scenes = _run(db)
    store = MemoryStore()
    store_token = use_store(store)
    provider_token = use_provider(LabProvider(stock=True, license_id="stock-lic-1"))
    try:
        generated = MediaGenerationAgent().run(_context(run))
        db.expire_all()
        scene = db.scalar(select(MediaAsset).where(MediaAsset.kind == "scene"))
        assert generated.status is StageStatus.COMPLETED
        assert scene is not None
        assert scene.license_kind == "licensed_stock"
        assert scene.license_ref == "stock-lic-1"
        db.add(
            MediaAsset(
                run_id=run.id,
                kind="music",
                license_kind="licensed_stock",
                object_key=f"runs/{run.id}/music.wav",
                content_hash="pending",
                license_ref="music-lic-1",
            )
        )
        db.commit()
        store.put(f"runs/{run.id}/music.wav", _wav(2000))
        rendered = VideoRenderingService().run(_context(run))
    finally:
        reset_store(store_token)
        reset_provider(provider_token)
    assert rendered.status is StageStatus.COMPLETED
    assert rendered.reason == "music_included"
    db.expire_all()
    video = db.scalar(select(Video))
    assert video is not None
    assert video.music_omitted is False
    _assert_master(store.get(video.master_object_key))


def test_render_refuses_an_empty_license(db):
    run, scenes = _run(db)
    store = MemoryStore()
    voice_key = f"runs/{run.id}/voiceover.wav"
    store.put(voice_key, _wav(2000))
    db.add(
        MediaAsset(
            run_id=run.id,
            kind="voiceover",
            license_kind="generated",
            object_key=voice_key,
            content_hash="voice",
            license_ref="test-voice:voice-gen-1",
        )
    )
    for scene in scenes:
        key = f"runs/{run.id}/scenes/{scene.position}.png"
        store.put(key, _png())
        db.add(
            MediaAsset(
                run_id=run.id,
                scene_id=scene.id,
                kind="scene",
                license_kind=None,
                object_key=key,
                content_hash="scene",
                license_ref=None,
            )
        )
    db.commit()
    token = use_store(store)
    try:
        result = VideoRenderingService().run(_context(run))
    finally:
        reset_store(token)
    assert result.status is StageStatus.REJECTED
    assert result.reason == "empty_license"
    assert f"runs/{run.id}/master.mp4" not in store.objects
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Video)) == 0


def test_music_without_a_license_is_omitted_and_the_render_continues(db, configured):
    run, _scenes = _run(db)
    store = MemoryStore()
    store_token = use_store(store)
    provider_token = use_provider(LabProvider())
    try:
        assert MediaGenerationAgent().run(_context(run)).status is StageStatus.COMPLETED
        db.add(
            MediaAsset(
                run_id=run.id,
                kind="music",
                license_kind=None,
                object_key=f"runs/{run.id}/music.wav",
                content_hash="none",
                license_ref=None,
            )
        )
        db.commit()
        rendered = VideoRenderingService().run(_context(run))
    finally:
        reset_store(store_token)
        reset_provider(provider_token)
    assert rendered.status is StageStatus.COMPLETED
    assert rendered.reason == "music_omitted"
    db.expire_all()
    video = db.scalar(select(Video))
    assert video is not None
    assert video.music_omitted is True


def _generate_and_render(db, run: PipelineRun, store: MemoryStore, provider: LabProvider) -> None:
    store_token = use_store(store)
    provider_token = use_provider(provider)
    try:
        generated = MediaGenerationAgent().run(_context(run))
        rendered = VideoRenderingService().run(_context(run))
    finally:
        reset_store(store_token)
        reset_provider(provider_token)
    assert generated.status is StageStatus.COMPLETED
    assert generated.reason == "assets:3"
    assert rendered.status is StageStatus.COMPLETED
    assert rendered.reason == "music_omitted"


def _assert_master(body: bytes) -> None:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as handle:
        handle.write(body)
        handle.flush()
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height",
                "-of",
                "csv=p=0",
                handle.name,
            ],
            capture_output=True,
            check=False,
            text=True,
        )
    assert probe.returncode == 0, probe.stderr
    codec, width, height = [part.strip() for part in probe.stdout.strip().split(",")]
    assert codec == "h264"
    assert width == "1080"
    assert height == "1920"
