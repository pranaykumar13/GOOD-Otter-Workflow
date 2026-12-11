"""FastAPI shell for health, the dashboard, and pipeline controls.

Nothing in this module sets a publish attempt to published.
"""

from __future__ import annotations

import asyncio
import json
import os
from html import escape
from urllib.parse import parse_qs
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from good_otter.api.identity import identity_headers, lookup_viewer
from good_otter.dashboard.page import render_dashboard
from good_otter.db.schema import ensure_schema
from good_otter.dashboard.read import dashboard
from good_otter.db.session import get_session
from good_otter.pipeline.scheduler import (
    EmergencyStopActive,
    approve_run,
    enqueue,
    load_settings,
    set_emergency_stop,
    set_mode,
    set_niche_excluded,
    set_paused,
    set_schedule,
)
from good_otter.redis_client import get_redis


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


def _form_post(request: Request) -> bool:
    return request.headers.get("content-type", "").startswith(
        "application/x-www-form-urlencoded"
    )


def _respond(request: Request, payload: dict[str, object]):
    if _form_post(request):
        return RedirectResponse("/", status_code=303)
    return payload


async def _fields(request: Request) -> dict[str, object]:
    raw = await request.body()
    if "application/json" in request.headers.get("content-type", ""):
        if not raw:
            return {}
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="expected an object")
        return payload
    parsed = parse_qs(raw.decode() or "", keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if value in ("true", "1", "on"):
        return True
    if value in ("false", "0", "off"):
        return False
    raise ValueError("excluded must be true or false")


def _duration(value: object) -> int:
    if isinstance(value, bool) or isinstance(value, float) or value is None:
        raise ValueError("duration must be between 45 and 90 seconds")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("duration must be between 45 and 90 seconds") from exc


def _published_host() -> bool:
    return bool(os.environ.get("VERCEL", "").strip() or os.environ.get("CURSOR_APP_ID", "").strip())


def _denied(request: Request, status: int, detail: str):
    headers = {"cache-control": "private, no-store"}
    accepts_html = "text/html" in request.headers.get("accept", "") or request.url.path == "/"
    if request.method in ("GET", "HEAD") and accepts_html:
        page = (
            '<!DOCTYPE html><html lang="en"><meta charset="utf-8">'
            f"<title>GOOD Otter</title><p>{escape(detail)}</p></html>"
        )
        return HTMLResponse(page, status_code=status, headers=headers)
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def create_app() -> FastAPI:
    app = FastAPI(title="GOOD Otter", version="0.1.0")

    @app.middleware("http")
    async def require_viewer(request: Request, call_next):
        if request.url.path != "/health":
            presented = identity_headers(request)
            if _published_host() and not presented:
                return _denied(request, 401, "Sign in to open this page.")
            try:
                viewer = await asyncio.to_thread(lookup_viewer, presented)
            except Exception:
                return _denied(request, 401, "Sign in to open this page.")
            if viewer.get("verified") is not True:
                detail = "Sign in to open this page."
                if viewer.get("reason") == "unavailable":
                    detail = "Sign in to open this page. The sign-in check could not run."
                return _denied(request, 401, detail)
            if viewer.get("stage") == "preview":
                return _denied(request, 403, "This preview is not connected to the live pipeline.")
            try:
                await asyncio.to_thread(ensure_schema)
            except Exception:
                return _denied(request, 503, "The pipeline database is not ready.")
        response = await call_next(request)
        if request.url.path != "/health":
            response.headers["cache-control"] = "private, no-store"
        return response

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def home() -> str:
        session = get_session()
        try:
            return render_dashboard(dashboard(session))
        finally:
            session.close()

    @app.get("/dashboard")
    def read_dashboard() -> dict[str, object]:
        session = get_session()
        try:
            return dashboard(session)
        finally:
            session.close()

    @app.get("/settings")
    def read_settings() -> dict[str, object]:
        session = get_session()
        try:
            return _settings_payload(session)
        finally:
            session.close()

    @app.post("/controls/pause")
    def pause(request: Request):
        session = get_session()
        try:
            set_paused(session, get_redis(), True)
            return _respond(request, _settings_payload(session))
        finally:
            session.close()

    @app.post("/controls/resume")
    def resume(request: Request):
        session = get_session()
        try:
            set_paused(session, get_redis(), False)
            return _respond(request, _settings_payload(session))
        finally:
            session.close()

    @app.post("/controls/emergency-stop")
    def emergency_stop(request: Request):
        session = get_session()
        try:
            set_emergency_stop(session, True)
            return _respond(request, _settings_payload(session))
        finally:
            session.close()

    @app.post("/controls/clear-emergency-stop")
    def clear_emergency_stop(request: Request):
        session = get_session()
        try:
            set_emergency_stop(session, False)
            return _respond(request, _settings_payload(session))
        finally:
            session.close()

    @app.post("/controls/mode")
    async def change_mode(request: Request):
        fields = await _fields(request)
        session = get_session()
        try:
            try:
                set_mode(session, str(fields.get("mode", "")))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return _respond(request, _settings_payload(session))
        finally:
            session.close()

    @app.post("/controls/schedule")
    async def change_schedule(request: Request):
        fields = await _fields(request)
        session = get_session()
        try:
            try:
                set_schedule(
                    session,
                    frequency=str(fields.get("frequency", "")).strip(),
                    local_time=str(fields.get("local_time", "")).strip(),
                    target_duration_seconds=_duration(fields.get("target_duration_seconds")),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return _respond(request, _settings_payload(session))
        finally:
            session.close()

    @app.post("/controls/niches/{slug}")
    async def exclude_niche(slug: str, request: Request):
        fields = await _fields(request)
        session = get_session()
        try:
            try:
                niche = set_niche_excluded(session, slug, _as_bool(fields.get("excluded")))
            except LookupError as exc:
                raise HTTPException(status_code=404, detail="niche not found") from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return _respond(
                request,
                {"slug": niche.slug, "title": niche.title, "excluded": niche.excluded},
            )
        finally:
            session.close()

    @app.post("/controls/runs/{run_id}/approve")
    def approve(run_id: UUID, request: Request):
        session = get_session()
        try:
            try:
                run = approve_run(session, run_id)
            except LookupError as exc:
                raise HTTPException(status_code=404, detail="run not found") from exc
            return _respond(
                request,
                {
                    "run_id": str(run.id),
                    "approved_at": run.approved_at.isoformat() if run.approved_at else None,
                    "status": run.status,
                },
            )
        finally:
            session.close()

    @app.post("/runs/manual")
    def manual_run(request: Request):
        session = get_session()
        try:
            try:
                result = enqueue(session, get_redis(), trigger="manual")
            except EmergencyStopActive as exc:
                raise HTTPException(status_code=409, detail="emergency_stop") from exc
            return _respond(
                request,
                {
                    "run_id": str(result.run_id),
                    "created": result.created,
                    "idempotency_key": result.idempotency_key,
                    "queued": result.queued,
                },
            )
        finally:
            session.close()

    return app
