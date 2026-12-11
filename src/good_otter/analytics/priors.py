"""Recount selection priors from snapshots whose engagement is non-null."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.db.models import (
    AnalyticsSnapshot,
    PipelineRun,
    PublishAttempt,
    SelectionPrior,
    TopicCandidate,
    Video,
)

_SIX = Decimal("0.000001")


def update_selection_priors(session: Session) -> None:
    rows = session.execute(
        select(TopicCandidate.niche_slug, AnalyticsSnapshot.engagement)
        .join(PublishAttempt, AnalyticsSnapshot.publish_attempt_id == PublishAttempt.id)
        .join(Video, PublishAttempt.video_id == Video.id)
        .join(PipelineRun, Video.run_id == PipelineRun.id)
        .join(TopicCandidate, PipelineRun.selected_topic_id == TopicCandidate.id)
        .where(AnalyticsSnapshot.engagement.is_not(None))
    ).all()
    grouped: dict[str, list[Decimal]] = {}
    for slug, engagement in rows:
        if not slug or engagement is None:
            continue
        grouped.setdefault(slug, []).append(Decimal(engagement))
    existing = {row.niche_slug: row for row in session.scalars(select(SelectionPrior)).all()}
    for slug, values in grouped.items():
        prior = existing.get(slug)
        if prior is None:
            prior = SelectionPrior(niche_slug=slug, sample_size=0)
            session.add(prior)
        prior.sample_size = len(values)
        prior.median_engagement = _median(values)
    for slug, prior in existing.items():
        if slug not in grouped:
            prior.sample_size = 0
            prior.median_engagement = None
    session.flush()


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        chosen = ordered[mid]
    else:
        chosen = (ordered[mid - 1] + ordered[mid]) / Decimal(2)
    return chosen.quantize(_SIX, rounding=ROUND_HALF_UP)
