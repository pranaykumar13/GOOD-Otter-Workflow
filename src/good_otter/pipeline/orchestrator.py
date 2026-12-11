"""Advance one run. Emergency stop and pause are read before any stage changes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.db.models import AuditEvent, PipelineRun, PipelineStageRun
from good_otter.logging import log_event
from good_otter.pipeline.locks import acquire_lock, refresh_lock, release_lock
from good_otter.pipeline.scheduler import load_settings
from good_otter.pipeline.shortlist import advance_shortlist, reopen_research_stages
from good_otter.pipeline.stages import HELD_STAGES

OPEN_STATUSES = ("pending", "running", "rejected", "blocked")


@dataclass(frozen=True)
class AdvanceResult:
    action: str
    stage: str | None
    run_id: UUID
    lock_token: str | None = None


def _audit(session: Session, run_id: UUID, stage: str | None, event: str) -> None:
    session.add(AuditEvent(run_id=run_id, stage=stage, event=event))


def _next_open(session: Session, run_id: UUID) -> PipelineStageRun | None:
    return session.execute(
        select(PipelineStageRun)
        .where(
            PipelineStageRun.run_id == run_id,
            PipelineStageRun.status.in_(OPEN_STATUSES),
        )
        .order_by(PipelineStageRun.position)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()


def advance(session: Session, client: redis.Redis, run_id: UUID) -> AdvanceResult:
    settings = load_settings(session)
    run = session.get(PipelineRun, run_id)
    if run is None:
        raise LookupError(run_id)
    idempotency_key = run.idempotency_key

    if settings.emergency_stop:
        _audit(session, run.id, None, "emergency_stop")
        session.commit()
        log_event(
            level="warning",
            service="orchestrator",
            event="emergency_stop",
            run_id=run.id,
        )
        return AdvanceResult("emergency_stop", None, run.id)

    if settings.paused:
        _audit(session, run.id, None, "paused")
        session.commit()
        log_event(level="info", service="orchestrator", event="paused", run_id=run.id)
        return AdvanceResult("paused", None, run.id)

    token = acquire_lock(client, idempotency_key)
    if token is None:
        log_event(level="info", service="orchestrator", event="lock_held", run_id=run.id)
        return AdvanceResult("lock_held", None, run.id)

    try:
        locked = session.execute(
            select(PipelineRun)
            .where(PipelineRun.id == run_id)
            .with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if locked is None:
            release_lock(client, idempotency_key, token)
            session.rollback()
            log_event(level="info", service="orchestrator", event="run_locked", run_id=run_id)
            return AdvanceResult("run_locked", None, run_id)

        while True:
            stage = _next_open(session, locked.id)
            if stage is None:
                remaining = session.scalar(
                    select(PipelineStageRun.id)
                    .where(
                        PipelineStageRun.run_id == locked.id,
                        PipelineStageRun.status.notin_(("completed", "skipped")),
                    )
                    .limit(1)
                )
                if remaining is None:
                    locked.status = "completed"
                    locked.updated_at = datetime.now(timezone.utc)
                release_lock(client, idempotency_key, token)
                session.commit()
                return AdvanceResult("idle", None, locked.id)

            if stage.stage in HELD_STAGES:
                release_lock(client, idempotency_key, token)
                session.commit()
                log_event(
                    level="info",
                    service="orchestrator",
                    event="publish_blocked",
                    run_id=locked.id,
                    stage=stage.stage,
                )
                return AdvanceResult("publish_blocked", stage.stage, locked.id)

            if stage.status == "running" and stage.output_hash:
                stage.status = "completed"
                _audit(session, locked.id, stage.stage, "stage_recovered")
                log_event(
                    level="info",
                    service="orchestrator",
                    event="stage_recovered",
                    run_id=locked.id,
                    stage=stage.stage,
                )
                session.flush()
                continue

            if stage.status == "running":
                locked.status = "running"
                locked.updated_at = datetime.now(timezone.utc)
                refresh_lock(client, idempotency_key, token)
                _audit(session, locked.id, stage.stage, "stage_resumed")
                session.commit()
                log_event(
                    level="info",
                    service="orchestrator",
                    event="stage_resumed",
                    run_id=locked.id,
                    stage=stage.stage,
                )
                return AdvanceResult("resumed", stage.stage, locked.id, token)

            if stage.status == "pending":
                stage.status = "running"
                locked.status = "running"
                locked.updated_at = datetime.now(timezone.utc)
                refresh_lock(client, idempotency_key, token)
                _audit(session, locked.id, stage.stage, "stage_claimed")
                session.commit()
                log_event(
                    level="info",
                    service="orchestrator",
                    event="stage_claimed",
                    run_id=locked.id,
                    stage=stage.stage,
                )
                return AdvanceResult("claimed", stage.stage, locked.id, token)

            if stage.status == "rejected" and stage.stage == "fact_check":
                outcome = advance_shortlist(session, locked)
                if outcome == "exhausted":
                    release_lock(client, idempotency_key, token)
                    session.commit()
                    log_event(
                        level="info",
                        service="orchestrator",
                        event="no_eligible_topic",
                        run_id=locked.id,
                        stage=stage.stage,
                    )
                    return AdvanceResult("no_eligible_topic", stage.stage, locked.id)
                reopen_research_stages(session, locked.id)
                session.flush()
                continue

            release_lock(client, idempotency_key, token)
            session.commit()
            return AdvanceResult("idle", stage.stage, locked.id)
    except Exception:
        session.rollback()
        release_lock(client, idempotency_key, token)
        raise
