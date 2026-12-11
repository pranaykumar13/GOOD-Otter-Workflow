"""FastAPI shell for health and pipeline controls. It cannot mark a post published."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from good_otter.db.session import get_session
from good_otter.pipeline.scheduler import (
    EmergencyStopActive,
    enqueue,
    load_settings,
    set_emergency_stop,
    set_mode,
    set_paused,
)
from good_otter.redis_client import get_redis


class ModeBody(BaseModel):
    mode: str


def _settings_payload(session: Session) -> dict[str, object]:
    settings = load_settings(session)
    return {
        "mode": settings.mode,
        "emergency_stop": settings.emergency_stop,
        "paused": settings.paused,
        "timezone": settings.timezone,
        "local_time": settings.local_time,
        "frequency": settings.frequency,
        "target_duration_seconds": settings.target_duration_seconds,
        "max_age_hours": settings.max_age_hours,
        "max_posts_per_platform_per_day": settings.max_posts_per_platform_per_day,
    }


def create_app() -> FastAPI:
    app = FastAPI(title="GOOD Otter", version="0.1.0")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/settings")
    def read_settings() -> dict[str, object]:
        session = get_session()
        try:
            return _settings_payload(session)
        finally:
            session.close()

    @app.post("/controls/pause")
    def pause() -> dict[str, object]:
        session = get_session()
        try:
            set_paused(session, get_redis(), True)
            return _settings_payload(session)
        finally:
            session.close()

    @app.post("/controls/resume")
    def resume() -> dict[str, object]:
        session = get_session()
        try:
            set_paused(session, get_redis(), False)
            return _settings_payload(session)
        finally:
            session.close()

    @app.post("/controls/emergency-stop")
    def emergency_stop() -> dict[str, object]:
        session = get_session()
        try:
            set_emergency_stop(session, True)
            return _settings_payload(session)
        finally:
            session.close()

    @app.post("/controls/clear-emergency-stop")
    def clear_emergency_stop() -> dict[str, object]:
        session = get_session()
        try:
            set_emergency_stop(session, False)
            return _settings_payload(session)
        finally:
            session.close()

    @app.post("/controls/mode")
    def change_mode(body: ModeBody) -> dict[str, object]:
        session = get_session()
        try:
            try:
                set_mode(session, body.mode)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return _settings_payload(session)
        finally:
            session.close()

    @app.post("/runs/manual")
    def manual_run() -> dict[str, object]:
        session = get_session()
        try:
            try:
                result = enqueue(session, get_redis(), trigger="manual")
            except EmergencyStopActive as exc:
                raise HTTPException(status_code=409, detail="emergency_stop") from exc
            return {
                "run_id": str(result.run_id),
                "created": result.created,
                "idempotency_key": result.idempotency_key,
                "queued": result.queued,
            }
        finally:
            session.close()

    return app
