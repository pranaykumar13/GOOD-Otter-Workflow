from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text

from good_otter.db.models import PipelineRun, PipelineStageRun
from good_otter.pipeline.locks import JOBS_KEY, acquire_lock, release_lock
from good_otter.pipeline.orchestrator import advance
from good_otter.pipeline.scheduler import EmergencyStopActive, enqueue, set_emergency_stop, set_paused, tick
from good_otter.pipeline.stages import STAGES
from good_otter.worker import process_one

KOLKATA = ZoneInfo("Asia/Kolkata")
AFTER = datetime(2026, 12, 11, 8, 30, tzinfo=KOLKATA)
BEFORE = datetime(2026, 12, 11, 7, 59, tzinfo=KOLKATA)


def _stage(db, run_id, name: str) -> PipelineStageRun:
    stage = db.scalar(
        select(PipelineStageRun).where(
            PipelineStageRun.run_id == run_id,
            PipelineStageRun.stage == name,
        )
    )
    assert stage is not None
    return stage


def test_duplicate_manual_enqueue_keeps_one_run(db, redis_client):
    first = enqueue(db, redis_client, trigger="manual", now=AFTER)
    second = enqueue(db, redis_client, trigger="manual", now=AFTER)
    assert first.created is True
    assert second.created is False
    assert first.run_id == second.run_id
    assert first.idempotency_key == "daily:Asia/Kolkata:2026-12-11"
    assert db.scalar(select(func.count()).select_from(PipelineRun)) == 1
    assert db.scalar(select(func.count()).select_from(PipelineStageRun)) == len(STAGES)
    assert redis_client.llen(JOBS_KEY) == 1


def test_schedule_waits_for_local_time_then_shares_the_manual_key(db, redis_client):
    assert tick(db, redis_client, now=BEFORE) is None
    assert db.scalar(select(func.count()).select_from(PipelineRun)) == 0
    scheduled = tick(db, redis_client, now=AFTER)
    manual = enqueue(db, redis_client, trigger="manual", now=AFTER)
    assert scheduled is not None
    assert scheduled.run_id == manual.run_id
    assert manual.idempotency_key == "daily:Asia/Kolkata:2026-12-11"


def test_resume_continues_the_checkpoint_and_does_not_restart(db, redis_client):
    created = enqueue(db, redis_client, trigger="manual", now=AFTER)
    claimed = advance(db, redis_client, created.run_id)
    assert claimed.action == "claimed"
    assert claimed.stage == "discover"
    assert claimed.lock_token is not None
    release_lock(redis_client, created.idempotency_key, claimed.lock_token)

    resumed = advance(db, redis_client, created.run_id)
    assert resumed.action == "resumed"
    assert resumed.stage == "discover"
    assert _stage(db, created.run_id, "select").status == "pending"
    assert resumed.lock_token is not None
    release_lock(redis_client, created.idempotency_key, resumed.lock_token)

    discover = _stage(db, created.run_id, "discover")
    discover.output_hash = "checkpoint-1"
    db.commit()
    moved = advance(db, redis_client, created.run_id)
    assert moved.action == "claimed"
    assert moved.stage == "select"
    assert _stage(db, created.run_id, "discover").status == "completed"
    assert _stage(db, created.run_id, "discover").output_hash == "checkpoint-1"
    assert db.scalar(select(func.count()).select_from(PipelineRun)) == 1


def test_emergency_stop_blocks_enqueue_and_stage_start(db, redis_client):
    set_emergency_stop(db, True)
    try:
        enqueue(db, redis_client, trigger="manual", now=AFTER)
        raise AssertionError("enqueue should have stopped")
    except EmergencyStopActive:
        pass
    assert db.scalar(select(func.count()).select_from(PipelineRun)) == 0

    set_emergency_stop(db, False)
    created = enqueue(db, redis_client, trigger="manual", now=AFTER)
    set_emergency_stop(db, True)
    stopped = advance(db, redis_client, created.run_id)
    assert stopped.action == "emergency_stop"
    statuses = set(db.scalars(select(PipelineStageRun.status)).all())
    assert statuses == {"pending"}


def test_pause_freezes_new_stages_until_resume(db, redis_client):
    set_paused(db, redis_client, True)
    created = enqueue(db, redis_client, trigger="manual", now=AFTER)
    assert created.created is True
    assert created.queued is False
    paused = advance(db, redis_client, created.run_id)
    assert paused.action == "paused"
    assert set(db.scalars(select(PipelineStageRun.status)).all()) == {"pending"}

    set_paused(db, redis_client, False)
    assert redis_client.llen(JOBS_KEY) == 1
    claimed = process_one(db, redis_client)
    assert claimed is not None
    assert claimed.action == "claimed"
    assert claimed.stage == "discover"


def test_redis_lock_and_row_lock_do_not_start_a_second_stage(db, engine, redis_client):
    created = enqueue(db, redis_client, trigger="manual", now=AFTER)
    token = acquire_lock(redis_client, created.idempotency_key)
    assert token is not None
    held = advance(db, redis_client, created.run_id)
    assert held.action == "lock_held"
    assert set(db.scalars(select(PipelineStageRun.status)).all()) == {"pending"}
    release_lock(redis_client, created.idempotency_key, token)

    with engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(
            text("SELECT id FROM pipeline_runs WHERE id = :id FOR UPDATE"),
            {"id": created.run_id},
        )
        skipped = advance(db, redis_client, created.run_id)
        assert skipped.action == "run_locked"
        transaction.rollback()
    assert set(db.scalars(select(PipelineStageRun.status)).all()) == {"pending"}
