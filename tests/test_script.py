from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from good_otter.agents.script import ScriptGenerationAgent
from good_otter.agents.storyboard import StoryboardAgent
from good_otter.db.models import (
    FactCheck,
    MediaAsset,
    PipelineRun,
    PublishAttempt,
    Script,
    StoryboardScene,
    TopicCandidate,
    TopicCitation,
    Video,
)
from good_otter.pipeline.results import StageContext, StageStatus
from good_otter.scripting.model import SceneDraft, ScriptDraft, reset_model, use_model
from good_otter.scripting.write import estimate_ms
from good_otter.sources.catalog import seed_source_adapters

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


class WordsModel:
    def __init__(self, count: int, *, write_scenes: bool = True):
        self.count = count
        self.write_scenes = write_scenes
        self.calls = 0

    def script(self, *, provider: str, api_key: str, title: str, notes: list[str]) -> ScriptDraft:
        self.calls += 1
        assert provider == "test-provider"
        assert api_key == "test-key"
        assert notes
        counts = _spread(self.count)
        return ScriptDraft(
            hook=" ".join(["alpha"] * counts[0]),
            what_happened=" ".join(["beta"] * counts[1]),
            why_it_matters=" ".join(["gamma"] * counts[2]),
            practical_example=" ".join(["delta"] * counts[3]),
            cta=" ".join(["epsilon"] * counts[4]),
        )

    def scenes(self, *, provider: str, api_key: str, sections: list[str]) -> list[SceneDraft]:
        self.calls += 1
        assert provider == "test-provider"
        assert api_key == "test-key"
        if not self.write_scenes:
            return []
        return [SceneDraft(visual_prompt=f"<p>Scene {index}</p>") for index, _section in enumerate(sections, start=1)]


def _spread(count: int) -> list[int]:
    base, extra = divmod(count, 5)
    return [base + (1 if index < extra else 0) for index in range(5)]


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "test-provider")
    monkeypatch.setenv("LLM_API_KEY", "test-key")


def _ready(db, words_ready: bool = True) -> tuple[PipelineRun, TopicCandidate]:
    seed_source_adapters(db.connection())
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:script-{uuid4()}",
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
        niche_slug="aws_cloud",
    )
    db.add(topic)
    db.flush()
    run.selected_topic_id = topic.id
    db.add(
        TopicCitation(
            topic_id=topic.id,
            url=topic.canonical_url,
            quote_excerpt="AWS launched S3 Express.",
        )
    )
    if words_ready:
        db.add(FactCheck(topic_id=topic.id, verdict="passed", failure_reason=None))
    db.commit()
    return run, topic


def _context(run: PipelineRun) -> StageContext:
    return StageContext(run_id=run.id, stage="script")


def test_missing_model_key_blocks_and_does_not_invent_a_script(db):
    run, _topic = _ready(db)
    model = WordsModel(150)
    token = use_model(model)
    try:
        scripted = ScriptGenerationAgent().run(_context(run))
        boarded = StoryboardAgent().run(_context(run))
    finally:
        reset_model(token)
    assert scripted.status is StageStatus.BLOCKED
    assert scripted.reason == "blocked_missing_provider"
    assert boarded.status is StageStatus.BLOCKED
    assert boarded.reason == "blocked_missing_provider"
    assert model.calls == 0
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Script)) == 0
    assert db.scalar(select(func.count()).select_from(StoryboardScene)) == 0
    assert db.scalar(select(func.count()).select_from(Video)) == 0
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0
    assert db.scalar(select(func.count()).select_from(MediaAsset)) == 0


def test_unwired_provider_does_not_invent_a_script(db, configured):
    run, _topic = _ready(db)
    result = ScriptGenerationAgent().run(_context(run))
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "provider_unavailable"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Script)) == 0


@pytest.mark.parametrize(
    ("word_count", "accepted", "reason"),
    [
        (112, False, "speech_time_out_of_range"),
        (113, True, "speech_seconds:45.2"),
        (225, True, "speech_seconds:90.0"),
        (226, False, "speech_time_out_of_range"),
    ],
)
def test_speech_time_must_fall_between_45_and_90_seconds(db, configured, word_count, accepted, reason):
    run, _topic = _ready(db)
    token = use_model(WordsModel(word_count))
    try:
        result = ScriptGenerationAgent().run(_context(run))
    finally:
        reset_model(token)
    db.expire_all()
    stored = db.scalar(select(func.count()).select_from(Script))
    if accepted:
        assert result.status is StageStatus.COMPLETED
        assert result.reason == reason
        assert stored == 1
        boarded = _board(run)
        scenes = db.scalars(select(StoryboardScene).order_by(StoryboardScene.position)).all()
        assert boarded.status is StageStatus.COMPLETED
        assert len(scenes) == 5
        assert [scene.position for scene in scenes] == [1, 2, 3, 4, 5]
        assert sum(scene.duration_ms for scene in scenes) == estimate_ms(word_count)
        assert abs(sum(scene.duration_ms for scene in scenes) - estimate_ms(word_count)) <= 500
        script = db.scalar(select(Script))
        assert script is not None
        spoken = [script.hook, script.what_happened, script.why_it_matters, script.practical_example, script.cta]
        assert [scene.spoken_text for scene in scenes] == spoken
        assert all("<" not in scene.visual_prompt for scene in scenes)
        assert db.get(PipelineRun, run.id).status == "running"
    else:
        assert result.status is StageStatus.REJECTED
        assert result.reason == reason
        assert stored == 0
    assert db.scalar(select(func.count()).select_from(Video)) == 0
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0
    assert db.scalar(select(func.count()).select_from(MediaAsset)) == 0


def test_storyboard_without_a_script_stays_blocked(db, configured):
    run, _topic = _ready(db)
    result = StoryboardAgent().run(_context(run))
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "script_required"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(StoryboardScene)) == 0


def _board(run: PipelineRun):
    token = use_model(WordsModel(113))
    try:
        return StoryboardAgent().run(_context(run))
    finally:
        reset_model(token)
