"""Today's run, history, and the next scheduled fire. This module does not publish."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.db.models import (
    AuditEvent,
    ConnectedAccount,
    FactCheck,
    Niche,
    PipelineRun,
    PipelineStageRun,
    PublishAttempt,
    Script,
    SourceItem,
    TopicCandidate,
    TopicScore,
    Video,
)
from good_otter.pipeline.keys import daily_idempotency_key, local_now, parse_local_time
from good_otter.pipeline.scheduler import load_settings
from good_otter.settings import media_public_base_url

PLATFORMS = ("youtube", "instagram", "linkedin", "tiktok")

WEIGHTS = {
    "freshness": 25,
    "audience_interest": 25,
    "technology_relevance": 20,
    "uniqueness": 15,
    "video_potential": 15,
}


def next_run_at(timezone_name: str, local_time: str, now: datetime | None = None) -> datetime:
    current = local_now(timezone_name, now)
    hour, minute = parse_local_time(local_time)
    fire = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if current >= fire:
        fire += timedelta(days=1)
    return fire


def preview_url(object_key: str | None) -> str | None:
    if not object_key:
        return None
    base = media_public_base_url()
    if not base:
        return None
    return f"{base.rstrip('/')}/{object_key}"


def dashboard(session: Session, *, now: datetime | None = None) -> dict[str, object]:
    settings = load_settings(session)
    current = local_now(settings.timezone, now)
    today_key = daily_idempotency_key(settings.timezone, current.date())
    runs = session.scalars(select(PipelineRun).order_by(PipelineRun.local_date.desc())).all()
    today = next((run for run in runs if run.idempotency_key == today_key), None)
    history = [run for run in runs if run is not today][:14]
    return {
        "settings": _settings(settings),
        "next_run_at": next_run_at(settings.timezone, settings.local_time, now).isoformat(),
        "niches": _niches(session),
        "today": _run_detail(session, today) if today is not None else None,
        "history": [_history_row(session, run) for run in history],
    }


def _settings(settings) -> dict[str, object]:
    return {
        "mode": settings.mode,
        "emergency_stop": settings.emergency_stop,
        "paused": settings.paused,
        "timezone": settings.timezone,
        "local_time": settings.local_time,
        "frequency": settings.frequency,
        "target_duration_seconds": settings.target_duration_seconds,
    }


def _niches(session: Session) -> list[dict[str, object]]:
    rows = session.scalars(select(Niche).order_by(Niche.slug)).all()
    return [{"slug": row.slug, "title": row.title, "excluded": row.excluded} for row in rows]


def _run_detail(session: Session, run: PipelineRun) -> dict[str, object]:
    topic = session.get(TopicCandidate, run.selected_topic_id) if run.selected_topic_id else None
    niche = session.get(Niche, topic.niche_slug) if topic is not None and topic.niche_slug else None
    video = session.scalar(select(Video).where(Video.run_id == run.id))
    script = session.scalar(select(Script).where(Script.run_id == run.id))
    stages = session.scalars(
        select(PipelineStageRun)
        .where(PipelineStageRun.run_id == run.id)
        .order_by(PipelineStageRun.position)
    ).all()
    audits = session.scalars(
        select(AuditEvent).where(AuditEvent.run_id == run.id).order_by(AuditEvent.at)
    ).all()
    return {
        "run_id": str(run.id),
        "local_date": run.local_date.isoformat(),
        "status": run.status,
        "approved_at": run.approved_at.isoformat() if run.approved_at else None,
        "niche": (
            {"slug": niche.slug, "title": niche.title, "excluded": niche.excluded}
            if niche is not None
            else None
        ),
        "topic": _topic(topic),
        "sources": _sources(session, topic),
        "score": _score(session, run, topic),
        "script": _script(script),
        "stages": [
            {"stage": stage.stage, "position": stage.position, "status": stage.status}
            for stage in stages
        ],
        "preview_url": preview_url(video.master_object_key) if video is not None else None,
        "publish": _publish_rows(session, video),
        "audit": [
            {
                "stage": event.stage,
                "event": event.event,
                "at": event.at.isoformat() if event.at is not None else None,
            }
            for event in audits
        ],
    }


def _topic(topic: TopicCandidate | None) -> dict[str, object] | None:
    if topic is None:
        return None
    return {
        "id": str(topic.id),
        "title": topic.title,
        "canonical_url": topic.canonical_url,
        "state": topic.state,
    }


def _sources(session: Session, topic: TopicCandidate | None) -> list[dict[str, object]]:
    if topic is None:
        return []
    items = session.scalars(
        select(SourceItem).where(SourceItem.topic_id == topic.id).order_by(SourceItem.fetched_at)
    ).all()
    return [
        {
            "adapter_id": item.adapter_id,
            "canonical_url": item.canonical_url,
            "title": item.title,
            "fetched_at": item.fetched_at.isoformat() if item.fetched_at else None,
        }
        for item in items
    ]


def _score(
    session: Session, run: PipelineRun, topic: TopicCandidate | None
) -> dict[str, object] | None:
    if topic is None:
        return None
    score = session.get(TopicScore, topic.id)
    if score is None:
        return None
    topics = session.scalars(
        select(TopicCandidate).where(TopicCandidate.run_id == run.id)
    ).all()
    gates = [
        {"gate": row.state.split(":", 1)[1], "title": row.title, "state": row.state}
        for row in topics
        if row.state.startswith("rejected:")
    ]
    check = session.scalar(select(FactCheck).where(FactCheck.topic_id == topic.id))
    if check is not None and check.failure_reason:
        gates.append(
            {"gate": check.failure_reason, "title": topic.title, "state": check.verdict}
        )
    return {
        "freshness": score.freshness,
        "audience_interest": score.audience_interest,
        "technology_relevance": score.technology_relevance,
        "uniqueness": score.uniqueness,
        "video_potential": score.video_potential,
        "weights": WEIGHTS,
        "total": _number(score.total),
        "eligible": score.eligible,
        "gates": gates,
    }


def _script(script: Script | None) -> dict[str, object] | None:
    if script is None:
        return None
    sections = {
        "hook": script.hook,
        "what_happened": script.what_happened,
        "why_it_matters": script.why_it_matters,
        "practical_example": script.practical_example,
        "cta": script.cta,
    }
    return {
        **sections,
        "word_count": sum(len(text.split()) for text in sections.values()),
    }


def _publish_rows(session: Session, video: Video | None) -> list[dict[str, object]]:
    by_platform: dict[str, PublishAttempt] = {}
    if video is not None:
        attempts = session.scalars(
            select(PublishAttempt).where(PublishAttempt.video_id == video.id)
        ).all()
        for attempt in attempts:
            account = session.get(ConnectedAccount, attempt.connected_account_id)
            if account is not None:
                by_platform[account.platform] = attempt
    rows = []
    seen = set(PLATFORMS)
    for platform in (*PLATFORMS, *(name for name in by_platform if name not in seen)):
        attempt = by_platform.get(platform)
        rows.append(
            {
                "platform": platform,
                "status": attempt.status if attempt is not None else None,
                "provider_post_id": attempt.provider_post_id if attempt is not None else None,
                "confirmed_url": attempt.confirmed_url if attempt is not None else None,
            }
        )
    return rows


def _history_row(session: Session, run: PipelineRun) -> dict[str, object]:
    topic = session.get(TopicCandidate, run.selected_topic_id) if run.selected_topic_id else None
    score = session.get(TopicScore, topic.id) if topic is not None else None
    video = session.scalar(select(Video).where(Video.run_id == run.id))
    return {
        "run_id": str(run.id),
        "local_date": run.local_date.isoformat(),
        "status": run.status,
        "topic": topic.title if topic is not None else None,
        "score_total": _number(score.total) if score is not None else None,
        "publish": _publish_rows(session, video),
    }


def _number(value: Decimal) -> str:
    return format(value, "f")
