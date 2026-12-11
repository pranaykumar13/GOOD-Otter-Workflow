"""Move the selected topic after a fact-check rejection."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.db.models import FactCheck, PipelineRun, PipelineStageRun, TopicCandidate

MAX_FACT_CHECK_REJECTIONS = 5


def advance_shortlist(session: Session, run: PipelineRun) -> str:
    """Select the next shortlist topic, or end the run.

    Returns ``next``, ``held``, or ``exhausted``. Five failed fact-checks, or a
    shortlist with nothing left, set ``no_eligible_topic`` and clear the selection.
    This does not create a video or a publish row.
    """

    failed_ids = set(
        session.scalars(
            select(FactCheck.topic_id)
            .join(TopicCandidate, TopicCandidate.id == FactCheck.topic_id)
            .where(
                TopicCandidate.run_id == run.id,
                FactCheck.verdict == "failed",
            )
            .distinct()
        ).all()
    )
    if len(failed_ids) >= MAX_FACT_CHECK_REJECTIONS:
        _end_run(run)
        return "exhausted"
    current_failed = run.selected_topic_id in failed_ids
    if run.selected_topic_id is not None and not current_failed:
        current = session.get(TopicCandidate, run.selected_topic_id)
        if current is not None and current.state.startswith("shortlist:"):
            return "held"
    nxt = _next_topic(session, run, failed_ids)
    if nxt is None:
        _end_run(run)
        return "exhausted"
    run.selected_topic_id = nxt.id
    run.updated_at = datetime.now(timezone.utc)
    session.flush()
    return "next"


def reopen_research_stages(session: Session, run_id) -> None:
    rows = session.scalars(
        select(PipelineStageRun).where(
            PipelineStageRun.run_id == run_id,
            PipelineStageRun.stage.in_(("research", "fact_check")),
        )
    ).all()
    for row in rows:
        row.status = "pending"
        row.output_hash = None


def _next_topic(session: Session, run: PipelineRun, failed_ids: set) -> TopicCandidate | None:
    topics = session.scalars(
        select(TopicCandidate).where(
            TopicCandidate.run_id == run.id,
            TopicCandidate.state.like("shortlist:%"),
        )
    ).all()

    def position(topic: TopicCandidate) -> int:
        return int(topic.state.split(":", 1)[1])

    for topic in sorted(topics, key=position):
        if topic.id not in failed_ids:
            return topic
    return None


def _end_run(run: PipelineRun) -> None:
    run.status = "no_eligible_topic"
    run.selected_topic_id = None
    run.updated_at = datetime.now(timezone.utc)
