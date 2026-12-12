"""Create or resume the single daily run. Manual runs use the same key."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid4

import redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from good_otter.db.models import AuditEvent, Niche, PipelineRun, PipelineSettings, PipelineStageRun
from good_otter.logging import log_event
from good_otter.pipeline.keys import daily_idempotency_key, local_now, parse_local_time
from good_otter.pipeline.locks import enqueue_job, lock_held
from good_otter.pipeline.stages import HELD_STAGES, STAGES


class EmergencyStopActive(RuntimeError):
    """Enqueue is refused while emergency stop is set."""


class UnsupportedFrequency(RuntimeError):
    """Only the daily frequency is implemented."""


@dataclass(frozen=True)
class EnqueueResult:
    run_id: UUID
    created: bool
    idempotency_key: str
    queued: bool


def load_settings(session: Session) -> PipelineSettings:
    settings = session.get(PipelineSettings, 1)
    if settings is None:
        raise RuntimeError("pipeline_settings row is missing")
    return settings


def _audit(session: Session, run_id: UUID, stage: str | None, event: str) -> None:
    session.add(AuditEvent(run_id=run_id, stage=stage, event=event))


def _incomplete(session: Session, run_id: UUID) -> bool:
    stages = session.scalars(
        select(PipelineStageRun)
        .where(PipelineStageRun.run_id == run_id)
        .order_by(PipelineStageRun.position)
    ).all()
    for stage in stages:
        if stage.status in ("completed", "skipped"):
            continue
        if stage.stage in HELD_STAGES:
            return False
        return True
    return False


def enqueue(
    session: Session,
    client: redis.Redis,
    *,
    trigger: str,
    now: datetime | None = None,
) -> EnqueueResult:
    if trigger not in ("manual", "schedule"):
        raise ValueError(f"unknown trigger {trigger}")
    settings = load_settings(session)
    if settings.emergency_stop:
        log_event(
            level="warning",
            service="scheduler",
            event="enqueue_refused",
            reason="emergency_stop",
            trigger=trigger,
        )
        raise EmergencyStopActive("emergency stop is set")
    if settings.frequency != "daily":
        raise UnsupportedFrequency(settings.frequency)

    current = local_now(settings.timezone, now)
    if trigger == "schedule":
        hour, minute = parse_local_time(settings.local_time)
        fire = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if current < fire:
            raise NotDue(settings.timezone, settings.local_time)

    key = daily_idempotency_key(settings.timezone, current.date())
    inserted = session.execute(
        pg_insert(PipelineRun)
        .values(
            id=uuid4(),
            idempotency_key=key,
            local_date=current.date(),
            status="queued",
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(PipelineRun.id)
    ).scalar_one_or_none()

    if inserted is None:
        run = session.scalar(select(PipelineRun).where(PipelineRun.idempotency_key == key))
        if run is None:
            raise RuntimeError(f"run {key} disappeared during enqueue")
        created = False
        _audit(session, run.id, None, "enqueue_resumed")
    else:
        run = session.get(PipelineRun, inserted)
        if run is None:
            raise RuntimeError(f"run {inserted} disappeared during enqueue")
        created = True
        for position, name in enumerate(STAGES):
            session.add(
                PipelineStageRun(
                    run_id=run.id,
                    stage=name,
                    position=position,
                    status="pending",
                )
            )
        _audit(session, run.id, None, "enqueued")

    run_id = run.id
    session.commit()
    should_queue = not settings.paused and (created or _incomplete(session, run_id))
    if should_queue and _redis(lambda: lock_held(client, key), False):
        should_queue = False
    queued = _redis(lambda: enqueue_job(client, key), False) if should_queue else False
    log_event(
        level="info",
        service="scheduler",
        event="enqueued" if created else "resumed",
        run_id=run_id,
        idempotency_key=key,
        trigger=trigger,
        queued=queued,
    )
    return EnqueueResult(
        run_id=run_id,
        created=created,
        idempotency_key=key,
        queued=queued,
    )


class NotDue(RuntimeError):
    def __init__(self, timezone_name: str, local_time: str) -> None:
        super().__init__(f"next fire is {local_time} {timezone_name}")
        self.timezone_name = timezone_name
        self.local_time = local_time


def tick(
    session: Session,
    client: redis.Redis,
    *,
    now: datetime | None = None,
) -> EnqueueResult | None:
    try:
        return enqueue(session, client, trigger="schedule", now=now)
    except NotDue:
        return None


def set_paused(session: Session, client: redis.Redis, paused: bool) -> PipelineSettings:
    settings = load_settings(session)
    settings.paused = paused
    session.commit()
    if not paused and not settings.emergency_stop:
        wake_incomplete_runs(session, client)
    log_event(level="info", service="scheduler", event="paused" if paused else "resumed")
    return settings


def wake_incomplete_runs(session: Session, client: redis.Redis) -> int:
    settings = load_settings(session)
    if settings.emergency_stop or settings.paused:
        return 0
    runs = session.scalars(
        select(PipelineRun).where(PipelineRun.status.in_(("queued", "running")))
    ).all()
    woken = 0
    for run in runs:
        try:
            held = lock_held(client, run.idempotency_key)
        except redis.RedisError:
            return woken
        if held:
            continue
        if not _incomplete(session, run.id):
            continue
        try:
            queued = enqueue_job(client, run.idempotency_key)
        except redis.RedisError:
            return woken
        if queued:
            woken += 1
    return woken


def _redis(action, default):
    try:
        return action()
    except redis.RedisError:
        return default


def set_emergency_stop(session: Session, active: bool) -> PipelineSettings:
    settings = load_settings(session)
    settings.emergency_stop = active
    session.commit()
    log_event(
        level="warning" if active else "info",
        service="scheduler",
        event="emergency_stop_set" if active else "emergency_stop_cleared",
    )
    return settings


def set_mode(session: Session, mode: str) -> PipelineSettings:
    if mode not in ("approval", "autonomous"):
        raise ValueError(f"unknown mode {mode}")
    settings = load_settings(session)
    settings.mode = mode
    session.commit()
    log_event(level="info", service="scheduler", event="mode_set", mode=mode)
    return settings


def set_schedule(
    session: Session,
    *,
    frequency: str,
    local_time: str,
    target_duration_seconds: int,
) -> PipelineSettings:
    if frequency != "daily":
        raise ValueError("frequency must be daily")
    parse_local_time(local_time)
    if (
        isinstance(target_duration_seconds, bool)
        or not isinstance(target_duration_seconds, int)
        or target_duration_seconds < 45
        or target_duration_seconds > 90
    ):
        raise ValueError("duration must be between 45 and 90 seconds")
    settings = load_settings(session)
    settings.frequency = frequency
    settings.local_time = local_time
    settings.target_duration_seconds = target_duration_seconds
    session.commit()
    log_event(
        level="info",
        service="scheduler",
        event="schedule_set",
        frequency=frequency,
        local_time=local_time,
        target_duration_seconds=target_duration_seconds,
    )
    return settings


def set_niche_excluded(session: Session, slug: str, excluded: bool) -> Niche:
    niche = session.get(Niche, slug)
    if niche is None:
        raise LookupError(slug)
    niche.excluded = excluded
    session.commit()
    log_event(
        level="info",
        service="scheduler",
        event="niche_excluded" if excluded else "niche_included",
        niche=slug,
    )
    return niche


def approve_run(session: Session, run_id: UUID) -> PipelineRun:
    """Record approval for one run. This does not publish."""
    run = session.get(PipelineRun, run_id)
    if run is None:
        raise LookupError(str(run_id))
    if run.approved_at is None:
        run.approved_at = datetime.now(timezone.utc)
        if run.status == "awaiting_approval":
            run.status = "running"
        session.add(AuditEvent(run_id=run.id, stage="publish", event="approved"))
        session.commit()
        log_event(level="info", service="scheduler", event="approved", run_id=run.id)
    return run
