from fastapi.testclient import TestClient

from good_otter.api.app import create_app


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
