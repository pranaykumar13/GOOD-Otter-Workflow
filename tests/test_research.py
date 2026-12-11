from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from good_otter.agents.fact_check import FactCheckingAgent
from good_otter.agents.research import ResearchAgent
from good_otter.db.models import (
    FactCheck,
    PipelineRun,
    PipelineStageRun,
    PublishAttempt,
    SourceItem,
    TopicCandidate,
    TopicCitation,
    Video,
)
from good_otter.pipeline.locks import release_lock
from good_otter.pipeline.orchestrator import advance
from good_otter.pipeline.results import StageContext, StageStatus
from good_otter.pipeline.scheduler import enqueue
from good_otter.pipeline.shortlist import MAX_FACT_CHECK_REJECTIONS, advance_shortlist
from good_otter.research.model import CitationDraft, SourceNote, SpokenClaim, reset_model, use_model
from good_otter.sources.catalog import seed_source_adapters

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
AFTER = datetime(2026, 12, 11, 8, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
AWS = "https://aws.amazon.com/blogs/aws/s3-express"
MARKER = "FULL_ARTICLE_MARKER"


class GroundedModel:
    def __init__(self, *, cite: bool = True, citation_url: str | None = AWS):
        self.calls = 0
        self.cite = cite
        self.citation_url = citation_url

    def citations(self, *, provider: str, api_key: str, sources: list[SourceNote]) -> list[CitationDraft]:
        self.calls += 1
        assert provider == "test-provider"
        assert api_key == "test-key"
        long_body = "<article>" + ("AWS launched S3 Express. " * 30) + f"{MARKER}</article>"
        return [
            CitationDraft(url=sources[0].url, excerpt=long_body),
            CitationDraft(url="https://evil.example/story", excerpt="Invented quote."),
        ]

    def claims(self, *, provider: str, api_key: str, notes: list[CitationDraft]) -> list[SpokenClaim]:
        self.calls += 1
        assert provider == "test-provider"
        assert api_key == "test-key"
        if not self.cite:
            return [SpokenClaim(text="AWS launched S3 Express.", citation_url=None)]
        return [SpokenClaim(text="AWS launched S3 Express.", citation_url=self.citation_url)]


class RumorProbe:
    def citations(self, *, provider: str, api_key: str, sources: list[SourceNote]) -> list[CitationDraft]:
        raise AssertionError("research model called")

    def claims(self, *, provider: str, api_key: str, notes: list[CitationDraft]) -> list[SpokenClaim]:
        raise AssertionError("fact-check model called")


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "test-provider")
    monkeypatch.setenv("LLM_API_KEY", "test-key")


def _run(db) -> PipelineRun:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:research-{id(db)}",
        local_date=NOW.date(),
        status="running",
    )
    db.add(run)
    db.flush()
    return run


def _topic(db, run: PipelineRun, position: int, url: str, adapter: str) -> TopicCandidate:
    topic = TopicCandidate(
        run_id=run.id,
        title=f"AWS launches S3 Express {position}",
        canonical_url=url,
        state=f"shortlist:{position}",
        niche_slug="aws_cloud",
    )
    db.add(topic)
    db.flush()
    db.add(
        SourceItem(
            adapter_id=adapter,
            external_id=f"{topic.id}",
            canonical_url=url,
            title=topic.title,
            description="AWS launched S3 Express.",
            published_at=NOW,
            topic_id=topic.id,
        )
    )
    db.flush()
    return topic


def _key(run: PipelineRun) -> StageContext:
    return StageContext(run_id=run.id, stage="fact_check")


def test_missing_model_key_blocks_and_writes_nothing(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    topic = _topic(db, run, 1, AWS, "aws_whats_new")
    run.selected_topic_id = topic.id
    db.commit()
    model = GroundedModel()
    token = use_model(model)
    try:
        researched = ResearchAgent().run(_key(run))
        checked = FactCheckingAgent().run(_key(run))
    finally:
        reset_model(token)
    assert researched.status is StageStatus.BLOCKED
    assert researched.reason == "blocked_missing_provider"
    assert checked.status is StageStatus.BLOCKED
    assert checked.reason == "blocked_missing_provider"
    assert model.calls == 0
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(TopicCitation)) == 0
    assert db.scalar(select(func.count()).select_from(FactCheck)) == 0
    assert db.get(PipelineRun, run.id).selected_topic_id == topic.id


def test_unwired_provider_does_not_invent_citations(db, configured):
    seed_source_adapters(db.connection())
    run = _run(db)
    topic = _topic(db, run, 1, AWS, "aws_whats_new")
    run.selected_topic_id = topic.id
    db.commit()
    result = ResearchAgent().run(_key(run))
    assert result.status is StageStatus.BLOCKED
    assert result.reason == "provider_unavailable"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(TopicCitation)) == 0


def test_research_stores_a_short_excerpt_and_drops_unknown_urls(db, configured):
    seed_source_adapters(db.connection())
    run = _run(db)
    topic = _topic(db, run, 1, AWS, "aws_whats_new")
    run.selected_topic_id = topic.id
    db.commit()
    token = use_model(GroundedModel())
    try:
        result = ResearchAgent().run(_key(run))
    finally:
        reset_model(token)
    assert result.status is StageStatus.COMPLETED
    assert result.reason == "citations:1"
    db.expire_all()
    stored = db.scalars(select(TopicCitation)).all()
    assert len(stored) == 1
    assert stored[0].url == AWS
    assert len(stored[0].quote_excerpt) <= 400
    assert "<" not in stored[0].quote_excerpt
    assert MARKER not in stored[0].quote_excerpt
    assert stored[0].quote_excerpt.startswith("AWS launched S3 Express.")


def test_missing_citation_rejects_and_the_orchestrator_selects_the_next_topic(db, redis_client, configured):
    seed_source_adapters(db.connection())
    created = enqueue(db, redis_client, trigger="manual", now=AFTER)
    run = db.get(PipelineRun, created.run_id)
    assert run is not None
    first = _topic(db, run, 1, AWS, "aws_whats_new")
    second = _topic(db, run, 2, "https://aws.amazon.com/blogs/aws/second", "aws_whats_new")
    run.selected_topic_id = first.id
    db.commit()
    token = use_model(GroundedModel(cite=False))
    try:
        researched = ResearchAgent().run(_key(run))
        checked = FactCheckingAgent().run(_key(run))
    finally:
        reset_model(token)
    assert researched.reason == "citations:1"
    assert checked.status is StageStatus.REJECTED
    assert checked.reason == "missing_citation"
    db.expire_all()
    assert db.get(PipelineRun, run.id).selected_topic_id == first.id
    _ready_for_rejection(db, run.id)
    moved = advance(db, redis_client, run.id)
    assert moved.action == "claimed"
    assert moved.stage == "research"
    assert moved.lock_token is not None
    release_lock(redis_client, run.idempotency_key, moved.lock_token)
    db.expire_all()
    refreshed = db.get(PipelineRun, run.id)
    assert refreshed is not None
    assert refreshed.selected_topic_id == second.id
    assert refreshed.status == "running"
    assert db.get(TopicCandidate, first.id).state == "rejected:fact_check"
    assert db.scalar(select(func.count()).select_from(Video)) == 0
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_rumor_gate_rejects_without_asking_the_model_to_waive_it(db, redis_client, configured):
    seed_source_adapters(db.connection())
    created = enqueue(db, redis_client, trigger="manual", now=AFTER)
    run = db.get(PipelineRun, created.run_id)
    assert run is not None
    rumor = _topic(db, run, 1, "https://www.reddit.com/r/programming/comments/abc", "reddit_tech")
    nxt = _topic(db, run, 2, AWS, "aws_whats_new")
    run.selected_topic_id = rumor.id
    db.commit()
    token = use_model(RumorProbe())
    try:
        checked = FactCheckingAgent().run(_key(run))
    finally:
        reset_model(token)
    assert checked.status is StageStatus.REJECTED
    assert checked.reason == "rumor"
    db.expire_all()
    assert db.get(TopicCandidate, rumor.id).state == "rejected:rumor"
    failure = db.scalar(select(FactCheck).where(FactCheck.topic_id == rumor.id))
    assert failure is not None
    assert failure.verdict == "failed"
    assert failure.failure_reason == "rumor"
    _ready_for_rejection(db, run.id)
    moved = advance(db, redis_client, run.id)
    assert moved.lock_token is not None
    release_lock(redis_client, run.idempotency_key, moved.lock_token)
    db.expire_all()
    assert db.get(PipelineRun, run.id).selected_topic_id == nxt.id


def test_five_rejections_end_the_run_even_when_a_topic_remains(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    topics = [_topic(db, run, position, f"{AWS}-{position}", "aws_whats_new") for position in range(1, 7)]
    run.selected_topic_id = topics[0].id
    db.flush()
    for index in range(MAX_FACT_CHECK_REJECTIONS - 1):
        _fail(db, topics[index])
        assert advance_shortlist(db, run) == "next"
        assert run.selected_topic_id == topics[index + 1].id
    _fail(db, topics[MAX_FACT_CHECK_REJECTIONS - 1])
    assert advance_shortlist(db, run) == "exhausted"
    assert run.status == "no_eligible_topic"
    assert run.selected_topic_id is None
    assert topics[5].state == "shortlist:6"
    assert db.scalar(select(func.count()).select_from(Video)) == 0
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_the_orchestrator_ends_the_run_when_the_shortlist_runs_out(db, redis_client):
    seed_source_adapters(db.connection())
    created = enqueue(db, redis_client, trigger="manual", now=AFTER)
    run = db.get(PipelineRun, created.run_id)
    assert run is not None
    only = _topic(db, run, 1, AWS, "aws_whats_new")
    run.selected_topic_id = only.id
    _fail(db, only)
    db.commit()
    _ready_for_rejection(db, run.id)
    ended = advance(db, redis_client, run.id)
    assert ended.action == "no_eligible_topic"
    assert ended.stage == "fact_check"
    db.expire_all()
    refreshed = db.get(PipelineRun, run.id)
    assert refreshed is not None
    assert refreshed.status == "no_eligible_topic"
    assert refreshed.selected_topic_id is None
    assert db.scalar(select(func.count()).select_from(Video)) == 0
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def _fail(db, topic: TopicCandidate) -> None:
    topic.state = "rejected:fact_check"
    db.add(FactCheck(topic_id=topic.id, verdict="failed", failure_reason="missing_citation"))
    db.flush()


def _ready_for_rejection(db, run_id) -> None:
    for stage in db.scalars(select(PipelineStageRun).where(PipelineStageRun.run_id == run_id)).all():
        if stage.stage in {"discover", "select", "research"}:
            stage.status = "completed"
        elif stage.stage == "fact_check":
            stage.status = "rejected"
    db.commit()
