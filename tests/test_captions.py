from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from good_otter.agents.captions import PlatformCaptionAgent
from good_otter.captions.limits import exceeds_limit, utf16_len
from good_otter.captions.model import CaptionDraft, reset_model, use_model
from good_otter.db.models import (
    MediaAsset,
    PipelineRun,
    PlatformCaption,
    PublishAttempt,
    Script,
    Video,
)
from good_otter.pipeline.results import StageContext, StageStatus
from good_otter.pipeline.validate import validate_package

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


class CopyModel:
    def __init__(self, drafts: list[CaptionDraft] | None = None):
        self.drafts = drafts
        self.calls = 0
        self.sections: list[str] = []

    def captions(self, *, provider: str, api_key: str, sections: list[str]) -> list[CaptionDraft]:
        self.calls += 1
        assert provider == "test-provider"
        assert api_key == "test-key"
        self.sections = list(sections)
        if self.drafts is not None:
            return self.drafts
        hook = sections[0]
        return [
            CaptionDraft("youtube", f"<b>{hook}</b>", "AWS opened a faster storage class."),
            CaptionDraft("instagram", "", "Teams can keep the last hour of events close."),
            CaptionDraft("linkedin", "Release", "A job writes recent events to the new class."),
            CaptionDraft("tiktok", hook, ""),
        ]


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "test-provider")
    monkeypatch.setenv("LLM_API_KEY", "test-key")


def _ready(db, *, script: bool = True, video: bool = True) -> PipelineRun:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:captions-{uuid4()}",
        local_date=NOW.date(),
        status="running",
    )
    db.add(run)
    db.flush()
    if script:
        db.add(
            Script(
                run_id=run.id,
                hook="AWS launched storage",
                what_happened="The service opened a new storage class.",
                why_it_matters="Teams can keep recent data close.",
                practical_example="A job writes the last hour of events.",
                cta="Read the release note.",
            )
        )
    if video:
        video_row = Video(
            run_id=run.id,
            master_object_key=f"runs/{run.id}/master.mp4",
            thumbnail_object_key=f"runs/{run.id}/thumbnail.jpg",
            duration_ms=45_000,
            music_omitted=True,
        )
        db.add(video_row)
        db.flush()
        db.add(
            MediaAsset(
                run_id=run.id,
                video_id=video_row.id,
                kind="voiceover",
                license_kind="generated",
                object_key=f"runs/{run.id}/voiceover.wav",
                content_hash="voice-hash",
                license_ref="test-voice:voice-gen-1",
            )
        )
    db.commit()
    return run


def _context(run: PipelineRun) -> StageContext:
    return StageContext(run_id=run.id, stage="captions")


def test_missing_model_key_blocks_and_does_not_invent_captions(db):
    run = _ready(db)
    model = CopyModel()
    token = use_model(model)
    try:
        result = PlatformCaptionAgent().run(_context(run))
    finally:
        reset_model(token)
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "blocked_missing_provider"
    assert model.calls == 0
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(PlatformCaption)) == 0
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_unwired_provider_does_not_invent_captions(db, configured):
    run = _ready(db)
    result = PlatformCaptionAgent().run(_context(run))
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "provider_unavailable"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(PlatformCaption)) == 0


def test_captions_are_written_from_the_script(db, configured):
    run = _ready(db)
    model = CopyModel()
    token = use_model(model)
    try:
        first = PlatformCaptionAgent().run(_context(run))
        second = PlatformCaptionAgent().run(_context(run))
    finally:
        reset_model(token)
    assert first.status is StageStatus.COMPLETED
    assert first.reason == "captions:4"
    assert second.status is StageStatus.COMPLETED
    db.expire_all()
    rows = list(db.scalars(select(PlatformCaption).order_by(PlatformCaption.platform)).all())
    stored = {row.platform: (row.title, row.body) for row in rows}
    assert set(stored) == {"instagram", "linkedin", "tiktok", "youtube"}
    assert stored["youtube"] == ("AWS launched storage", "AWS opened a faster storage class.")
    assert stored["instagram"][1] == "Teams can keep the last hour of events close."
    assert stored["linkedin"] == ("Release", "A job writes recent events to the new class.")
    assert stored["tiktok"][0] == "AWS launched storage"
    assert model.sections[0] == "AWS launched storage"
    assert all(not exceeds_limit(platform, title, body) for platform, (title, body) in stored.items())
    assert db.scalar(select(func.count()).select_from(PlatformCaption)) == 4
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0
    assert db.get(PipelineRun, run.id).status == "running"


def test_overflow_is_stored_and_validation_blocks_publish(db, configured):
    run = _ready(db)
    title = "Y" * 101
    model = CopyModel(
        [
            CaptionDraft("youtube", title, "Short description"),
            CaptionDraft("instagram", "", "A short caption"),
            CaptionDraft("linkedin", "", "A short commentary"),
            CaptionDraft("tiktok", "A short title", ""),
        ]
    )
    token = use_model(model)
    try:
        result = PlatformCaptionAgent().run(_context(run))
    finally:
        reset_model(token)
    assert result.status is StageStatus.COMPLETED
    db.expire_all()
    stored = db.scalar(select(PlatformCaption).where(PlatformCaption.platform == "youtube"))
    assert stored is not None
    assert stored.title == title
    checked = validate_package(db, run.id)
    assert checked.run_status == "blocked"
    assert checked.reason == "caption_length"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0
    assert db.get(PipelineRun, run.id).status == "blocked"


@pytest.mark.parametrize(
    ("platform", "title", "body", "over"),
    [
        ("youtube", "Y" * 100, "D" * 5000, False),
        ("youtube", "Y" * 101, "ok", True),
        ("youtube", "ok", "D" * 5001, True),
        ("instagram", "", "I" * 2200, False),
        ("instagram", "", "I" * 2201, True),
        ("linkedin", "", "L" * 3000, False),
        ("linkedin", "", "L" * 3001, True),
        ("tiktok", "T" * 2200, "", False),
        ("tiktok", "T" * 2201, "", True),
        ("tiktok", "😀" * 1100, "", False),
        ("tiktok", "😀" * 1101, "", True),
    ],
)
def test_each_platform_limit(platform, title, body, over):
    if platform == "tiktok" and title.startswith("😀"):
        assert utf16_len(title) == (2200 if not over else 2202)
    assert exceeds_limit(platform, title, body) is over


def test_missing_script_or_video_blocks(db, configured):
    no_script = _ready(db, script=False)
    no_video = _ready(db, video=False)
    model = CopyModel()
    token = use_model(model)
    try:
        missing_script = PlatformCaptionAgent().run(_context(no_script))
        missing_video = PlatformCaptionAgent().run(_context(no_video))
    finally:
        reset_model(token)
    assert missing_script.status is StageStatus.BLOCKED
    assert missing_script.reason == "script_required"
    assert missing_video.status is StageStatus.BLOCKED
    assert missing_video.reason == "video_required"
    assert model.calls == 0
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(PlatformCaption)) == 0
