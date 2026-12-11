import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from uuid import uuid4

from sqlalchemy import func, select

from good_otter.db.models import (
    ConnectedAccount,
    MediaAsset,
    PipelineRun,
    PlatformCaption,
    PublishAttempt,
    Script,
    TopicCandidate,
    Video,
)
from good_otter.media.store import MemoryStore, reset_store, use_store
from good_otter.pipeline.scheduler import load_settings
from good_otter.pipeline.validate import validate_package

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


@lru_cache
def _movie(width: int, height: int, color: str = "black") -> bytes:
    output = f"/tmp/otter-validate-{color}-{width}x{height}.mp4"
    completed = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s={width}x{height}:r=1:d=45",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=8000:cl=mono",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-t",
            "45",
            "-shortest",
            output,
        ],
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-300:]
    with open(output, "rb") as handle:
        return handle.read()


def _package(db, *, duration_ms: int = 45_000, niche: str | None = "aws_cloud", hook: str = "AWS launched storage") -> tuple[PipelineRun, Video]:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:validate-{uuid4()}",
        local_date=NOW.date(),
        status="running",
    )
    db.add(run)
    db.flush()
    topic = TopicCandidate(
        run_id=run.id,
        title="AWS launches S3 Express",
        canonical_url="https://aws.amazon.com/blogs/aws/s3-express",
        state="shortlist:1",
        niche_slug=niche,
    )
    db.add(topic)
    db.flush()
    run.selected_topic_id = topic.id
    db.add(
        Script(
            run_id=run.id,
            hook=hook,
            what_happened="The service opened a new storage class.",
            why_it_matters="Teams can keep recent data close.",
            practical_example="A job writes the last hour of events.",
            cta="Read the release note.",
        )
    )
    video = Video(
        run_id=run.id,
        master_object_key=f"runs/{run.id}/master.mp4",
        thumbnail_object_key=f"runs/{run.id}/thumbnail.jpg",
        duration_ms=duration_ms,
        music_omitted=True,
    )
    db.add(video)
    db.flush()
    db.add(
        MediaAsset(
            run_id=run.id,
            video_id=video.id,
            kind="voiceover",
            license_kind="generated",
            object_key=f"runs/{run.id}/voiceover.wav",
            content_hash="voice-hash",
            license_ref="test-voice:voice-gen-1",
        )
    )
    db.commit()
    return run, video


def _with_master(db, run: PipelineRun, video: Video, body: bytes) -> MemoryStore:
    store = MemoryStore()
    store.put(video.master_object_key or "", body)
    return store


def _use(store: MemoryStore):
    return use_store(store)


def test_duration_failure_blocks_the_run_and_creates_no_publish_attempt(db):
    run, _video = _package(db, duration_ms=1_000)
    result = validate_package(db, run.id)
    assert result.run_status == "blocked"
    assert result.reason == "duration"
    assert db.get(PipelineRun, run.id).status == "blocked"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_approval_mode_pass_waits_for_approval(db):
    run, video = _package(db)
    store = _with_master(db, run, video, _movie(1080, 1920))
    token = _use(store)
    try:
        result = validate_package(db, run.id)
    finally:
        reset_store(token)
    assert result.run_status == "awaiting_approval"
    assert result.reason == "awaiting_approval"
    assert db.get(PipelineRun, run.id).status == "awaiting_approval"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_landscape_frame_is_rejected(db):
    run, video = _package(db)
    store = _with_master(db, run, video, _movie(1920, 1080))
    token = _use(store)
    try:
        result = validate_package(db, run.id)
    finally:
        reset_store(token)
    assert result.run_status == "blocked"
    assert result.reason == "aspect_ratio"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_caption_overflow_is_rejected_without_truncation(db):
    run, video = _package(db)
    title = "Y" * 101
    db.add(PlatformCaption(video_id=video.id, platform="youtube", title=title, body="Short description"))
    db.commit()
    result = validate_package(db, run.id)
    assert result.run_status == "blocked"
    assert result.reason == "caption_length"
    stored = db.scalar(select(PlatformCaption).where(PlatformCaption.video_id == video.id))
    assert stored is not None
    assert stored.title == title
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_duplicate_master_hash_is_rejected(db):
    first, first_video = _package(db)
    second, second_video = _package(db)
    body = _movie(1080, 1920)
    store = MemoryStore()
    store.put(first_video.master_object_key or "", body)
    store.put(second_video.master_object_key or "", body)
    token = _use(store)
    try:
        assert validate_package(db, first.id).run_status == "awaiting_approval"
        result = validate_package(db, second.id)
    finally:
        reset_store(token)
    assert result.run_status == "blocked"
    assert result.reason == "duplicate_video"
    assert db.get(PipelineRun, second.id).status == "blocked"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_sensitive_topic_and_empty_license_block_publish(db):
    sensitive, _video = _package(db, hook="This is credential theft")
    result = validate_package(db, sensitive.id)
    assert result.run_status == "blocked"
    assert result.reason == "sensitive_topic"
    unlicensed, video = _package(db)
    asset = db.scalar(select(MediaAsset).where(MediaAsset.run_id == unlicensed.id))
    assert asset is not None
    asset.license_kind = None
    asset.license_ref = None
    db.commit()
    licensed = validate_package(db, unlicensed.id)
    assert licensed.run_status == "blocked"
    assert licensed.reason == "empty_license"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0
    assert video.master_object_key


def test_cybersecurity_without_an_advisory_is_rejected(db):
    run, _video = _package(db, niche="cybersecurity", hook="A patched CVE in the library")
    result = validate_package(db, run.id)
    assert result.run_status == "blocked"
    assert result.reason == "sensitive_topic"


def test_emergency_stop_blocks_a_package_that_would_otherwise_pass(db):
    run, video = _package(db)
    settings = load_settings(db)
    settings.emergency_stop = True
    db.commit()
    store = _with_master(db, run, video, _movie(1080, 1920))
    token = _use(store)
    try:
        result = validate_package(db, run.id)
    finally:
        reset_store(token)
    assert result.run_status == "blocked"
    assert result.reason == "emergency_stop"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_autonomous_mode_proceeds_only_for_an_opted_in_account(db):
    settings = load_settings(db)
    settings.mode = "autonomous"
    db.commit()
    missing, missing_video = _package(db)
    store = MemoryStore()
    body = _movie(1080, 1920)
    store.put(missing_video.master_object_key or "", body)
    token = _use(store)
    try:
        withheld = validate_package(db, missing.id)
        account = ConnectedAccount(
            platform="youtube",
            external_account_id="channel-1",
            autonomous_opt_in_at=NOW,
        )
        db.add(account)
        db.commit()
        opted, opted_video = _package(db)
        store.put(opted_video.master_object_key or "", _movie(1080, 1920, "navy"))
        proceeded = validate_package(db, opted.id)
    finally:
        reset_store(token)
    assert withheld.run_status == "running"
    assert withheld.reason == "not_opted_in"
    assert db.get(PipelineRun, missing.id).status == "running"
    assert proceeded.run_status == "running"
    assert proceeded.reason == "opted_in"
    assert db.get(PipelineRun, opted.id).status == "running"
    attempts = db.scalars(select(PublishAttempt)).all()
    assert attempts == []
