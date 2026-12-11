"""Worker entrypoint. Pops one idempotent job and asks the orchestrator to advance it."""

from __future__ import annotations

import time

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.db.models import PipelineRun
from good_otter.db.session import get_session
from good_otter.logging import log_event
from good_otter.pipeline.locks import pop_job
from good_otter.pipeline.orchestrator import AdvanceResult, advance
from good_otter.pipeline.scheduler import EmergencyStopActive, tick
from good_otter.redis_client import get_redis


def process_one(session: Session, client: redis.Redis) -> AdvanceResult | None:
    key = pop_job(client)
    if key is None:
        return None
    run = session.scalar(select(PipelineRun).where(PipelineRun.idempotency_key == key))
    if run is None:
        log_event(level="warning", service="worker", event="job_missing_run", idempotency_key=key)
        return None
    return advance(session, client, run.id)


def main() -> None:
    client = get_redis()
    while True:
        session = get_session()
        try:
            try:
                tick(session, client)
            except EmergencyStopActive:
                log_event(level="warning", service="worker", event="tick_stopped")
            outcome = process_one(session, client)
        finally:
            session.close()
        if outcome is None:
            time.sleep(1)


if __name__ == "__main__":
    main()
