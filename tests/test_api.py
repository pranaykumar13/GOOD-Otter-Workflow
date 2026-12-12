from fastapi.testclient import TestClient

from good_otter.api.app import create_app
from good_otter.db.models import PipelineSettings


def test_host_entrypoint_exposes_the_fastapi_app():
    from app import app
    from fastapi import FastAPI

    assert isinstance(app, FastAPI)


def test_root_entry_signs_in_without_the_project_on_disk():
    import subprocess
    import sys

    script = """
import builtins
import sys

sys.path = [entry for entry in sys.path if not entry.rstrip("/").endswith("/src")]
import app
from fastapi.testclient import TestClient

real_import = builtins.__import__

def guarded(name, *args, **kwargs):
    if name == "good_otter" or name.startswith("good_otter."):
        raise AssertionError(name)
    return real_import(name, *args, **kwargs)

builtins.__import__ = guarded
client = TestClient(app.app)
page = client.get("/")
assert page.status_code == 401, page.status_code
assert "Sign in to open this page." in page.text
assert "FUNCTION_INVOCATION_FAILED" not in page.text
health = client.get("/health")
assert health.status_code == 200
assert health.json() == {"status": "ok"}
signed = client.get("/", headers={"x-cursor-identity": "not-a-token"})
assert signed.status_code == 401
assert "Sign in to open this page." in signed.text
"""
    completed = subprocess.run([sys.executable, "-c", script], cwd="/workspace", capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_health_and_manual_run_are_idempotent(db, redis_client):
    client = TestClient(create_app())
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    settings = client.get("/settings")
    assert settings.json()["mode"] == "approval"
    assert settings.json()["timezone"] == "Asia/Kolkata"
    assert settings.json()["emergency_stop"] is False

    first = client.post("/runs/manual")
    second = client.post("/runs/manual")
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["run_id"] == second.json()["run_id"]
    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert first.json()["idempotency_key"].startswith("daily:Asia/Kolkata:")


def test_emergency_stop_endpoint_rejects_manual_run(db, redis_client):
    client = TestClient(create_app())
    stopped = client.post("/controls/emergency-stop")
    assert stopped.status_code == 200
    assert stopped.json()["emergency_stop"] is True
    rejected = client.post("/runs/manual")
    assert rejected.status_code == 409
    cleared = client.post("/controls/clear-emergency-stop")
    assert cleared.json()["emergency_stop"] is False
    mode = client.post("/controls/mode", json={"mode": "autonomous"})
    assert mode.json()["mode"] == "autonomous"
    paused = client.post("/controls/pause")
    assert paused.json()["paused"] is True
    resumed = client.post("/controls/resume")
    assert resumed.json()["paused"] is False


def test_manual_run_still_saves_when_redis_is_down(db, monkeypatch):
    import redis

    def down(*args, **kwargs):
        raise redis.ConnectionError("refused")

    monkeypatch.setattr("good_otter.pipeline.scheduler.lock_held", down)
    monkeypatch.setattr("good_otter.pipeline.scheduler.enqueue_job", down)
    client = TestClient(create_app())
    started = client.post(
        "/runs/manual",
        content=b"",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert started.status_code == 303
    today = client.get("/dashboard").json()["today"]
    assert today["status"] == "queued"
    assert today["run_id"]


def test_published_home_without_a_viewer_does_not_start_node_or_the_database(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")

    def explode(headers):
        raise AssertionError(headers)

    monkeypatch.setattr("good_otter.api.app.lookup_viewer", explode)
    monkeypatch.setattr("good_otter.api.app.ensure_schema", explode)
    client = TestClient(create_app())
    page = client.get("/")
    assert page.status_code == 401
    assert "Sign in to open this page." in page.text
    assert "FUNCTION_INVOCATION_FAILED" not in page.text


def test_control_routes_refuse_an_unverified_caller(db, monkeypatch):
    client = TestClient(create_app())
    forged = client.get("/settings", headers={"x-cursor-identity": "not-a-token"})
    assert forged.status_code == 401
    assert forged.json()["detail"] == "Sign in to open this page."

    monkeypatch.setenv("CURSOR_APP_ID", "app-test")
    missing = client.get("/dashboard")
    assert missing.status_code == 401
    posted = client.post("/controls/pause")
    assert posted.status_code == 401
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


def test_preview_does_not_read_or_change_the_pipeline(db, monkeypatch):
    monkeypatch.setattr(
        "good_otter.api.app.lookup_viewer",
        lambda headers: {
            "verified": True,
            "reason": None,
            "kind": "person",
            "stage": "preview",
        },
    )
    client = TestClient(create_app())
    page = client.get("/", headers={"accept": "text/html"})
    assert page.status_code == 403
    assert "not connected to the live pipeline" in page.text
    paused = client.post("/controls/pause")
    assert paused.status_code == 403
    db.expire_all()
    assert db.get(PipelineSettings, 1).paused is False
