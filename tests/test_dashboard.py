"""Dashboard reads today's run and writes only settings, exclusion, and approval."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from good_otter.api.app import create_app
from good_otter.db.models import (
    AuditEvent,
    ConnectedAccount,
    FactCheck,
    PipelineRun,
    PipelineStageRun,
    PublishAttempt,
    Script,
    SourceAdapter,
    SourceItem,
    TopicCandidate,
    TopicScore,
    Video,
)
from good_otter.pipeline.keys import daily_idempotency_key, local_now


def _client() -> TestClient:
    return TestClient(create_app())


def _seed_today(db, monkeypatch):
    monkeypatch.setenv("MEDIA_PUBLIC_BASE_URL", "https://cdn.example.test")
    current = local_now("Asia/Kolkata")
    today = current.date()
    run = PipelineRun(
        idempotency_key=daily_idempotency_key("Asia/Kolkata", today),
        local_date=today,
        status="awaiting_approval",
    )
    db.add(run)
    db.flush()
    topic = TopicCandidate(
        run_id=run.id,
        niche_slug="aws_cloud",
        canonical_url="https://example.test/topic",
        title="Lambda timeout change",
        state="shortlist:1",
    )
    rejected = TopicCandidate(
        run_id=run.id,
        niche_slug="ai",
        canonical_url="https://example.test/rejected",
        title="Unsourced rumor",
        state="rejected:clickbait",
    )
    db.add_all([topic, rejected])
    db.flush()
    run.selected_topic_id = topic.id
    db.add(
        SourceAdapter(
            id="hackernews",
            enabled=True,
            access_kind="public",
            feed_url="https://example.test/hn",
        )
    )
    fetched = datetime(2026, 12, 12, 1, 0, tzinfo=timezone.utc)
    db.add(
        SourceItem(
            adapter_id="hackernews",
            external_id="topic-1",
            canonical_url="https://news.ycombinator.com/item?id=1",
            title="Lambda timeout change",
            fetched_at=fetched,
            topic_id=topic.id,
        )
    )
    db.add(
        TopicScore(
            topic_id=topic.id,
            freshness=80,
            audience_interest=70,
            technology_relevance=60,
            uniqueness=50,
            video_potential=40,
            total=Decimal("64.50"),
            eligible=True,
        )
    )
    db.add(FactCheck(topic_id=topic.id, verdict="fail", failure_reason="single_source"))
    db.add(
        Script(
            run_id=run.id,
            hook="One two",
            what_happened="Three four",
            why_it_matters="Five six",
            practical_example="Seven eight",
            cta="Nine ten",
        )
    )
    db.add_all(
        [
            PipelineStageRun(run_id=run.id, stage="discover", position=0, status="completed"),
            PipelineStageRun(run_id=run.id, stage="select", position=1, status="running"),
        ]
    )
    video = Video(run_id=run.id, master_object_key="videos/today.mp4")
    db.add(video)
    db.flush()
    youtube = ConnectedAccount(
        platform="youtube", external_account_id="channel-1", scopes="youtube.upload"
    )
    instagram = ConnectedAccount(
        platform="instagram", external_account_id="ig-1", scopes="instagram_basic"
    )
    db.add_all([youtube, instagram])
    db.flush()
    youtube_attempt = PublishAttempt(
        video_id=video.id,
        connected_account_id=youtube.id,
        status="manual_action_required",
    )
    instagram_attempt = PublishAttempt(
        video_id=video.id,
        connected_account_id=instagram.id,
        status="manual_link_unconfirmed",
        asserted_url="https://www.instagram.com/reel/example",
    )
    db.add_all([youtube_attempt, instagram_attempt])
    db.add(AuditEvent(run_id=run.id, stage=None, event="enqueued"))

    yesterday = today - timedelta(days=1)
    older = PipelineRun(
        idempotency_key=daily_idempotency_key("Asia/Kolkata", yesterday),
        local_date=yesterday,
        status="completed",
    )
    db.add(older)
    db.flush()
    older_topic = TopicCandidate(
        run_id=older.id,
        niche_slug="cybersecurity",
        canonical_url="https://example.test/older",
        title="Patch Tuesday note",
        state="shortlist:1",
    )
    db.add(older_topic)
    db.flush()
    older.selected_topic_id = older_topic.id
    db.add(
        TopicScore(
            topic_id=older_topic.id,
            freshness=10,
            audience_interest=10,
            technology_relevance=10,
            uniqueness=10,
            video_potential=10,
            total=Decimal("10.00"),
            eligible=True,
        )
    )
    older_video = Video(run_id=older.id, master_object_key="videos/older.mp4")
    db.add(older_video)
    db.flush()
    linkedin = ConnectedAccount(
        platform="linkedin", external_account_id="org-1", scopes="w_organization_social"
    )
    db.add(linkedin)
    db.flush()
    db.add(
        PublishAttempt(
            video_id=older_video.id,
            connected_account_id=linkedin.id,
            status="published",
            provider_post_id="urn:li:share:1234",
            confirmed_url="https://www.linkedin.com/feed/update/urn:li:share:1234",
            confirmed_at=fetched,
        )
    )
    db.commit()
    return run, youtube_attempt, instagram_attempt


def test_dashboard_shows_today_history_and_distinct_manual_states(db, monkeypatch):
    run, _, _ = _seed_today(db, monkeypatch)
    client = _client()
    body = client.get("/dashboard")
    assert body.status_code == 200
    payload = body.json()
    today = payload["today"]
    assert today["run_id"] == str(run.id)
    assert today["niche"]["slug"] == "aws_cloud"
    assert today["topic"]["title"] == "Lambda timeout change"
    assert today["sources"][0]["canonical_url"] == "https://news.ycombinator.com/item?id=1"
    assert today["sources"][0]["fetched_at"].startswith("2026-12-12T01:00:00")
    assert today["score"]["freshness"] == 80
    assert today["score"]["weights"] == {
        "freshness": 25,
        "audience_interest": 25,
        "technology_relevance": 20,
        "uniqueness": 15,
        "video_potential": 15,
    }
    assert today["score"]["total"] == "64.50"
    states = {gate["state"] for gate in today["score"]["gates"]}
    assert "rejected:clickbait" in states
    assert "fail" in states
    assert today["script"]["hook"] == "One two"
    assert today["script"]["word_count"] == 10
    assert [stage["stage"] for stage in today["stages"]] == ["discover", "select"]
    assert today["preview_url"] == "https://cdn.example.test/videos/today.mp4"
    statuses = {row["platform"]: row["status"] for row in today["publish"]}
    assert statuses["youtube"] == "manual_action_required"
    assert statuses["instagram"] == "manual_link_unconfirmed"
    assert statuses["linkedin"] is None
    assert statuses["tiktok"] is None
    assert today["audit"][0]["event"] == "enqueued"
    assert payload["history"][0]["topic"] == "Patch Tuesday note"
    assert payload["history"][0]["score_total"] == "10.00"
    confirmed = next(
        row for row in payload["history"][0]["publish"] if row["platform"] == "linkedin"
    )
    assert confirmed["status"] == "published"
    assert confirmed["confirmed_url"].endswith("urn:li:share:1234")
    fire = datetime.fromisoformat(payload["next_run_at"])
    assert fire.hour == 8 and fire.minute == 0
    assert fire > local_now("Asia/Kolkata")

    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert 'data-status="manual_action_required"' in html
    assert 'data-status="manual_link_unconfirmed"' in html
    assert "Lambda timeout change" in html
    assert "https://cdn.example.test/videos/today.mp4" in html
    assert "Word count 10" in html
    assert 'value="published"' not in html
    assert 'name="status"' not in html
    assert f'/controls/runs/{run.id}/approve' in html


def test_approve_records_the_run_and_leaves_publish_status_alone(db, monkeypatch):
    run, youtube_attempt, instagram_attempt = _seed_today(db, monkeypatch)
    client = _client()
    rejected = client.post(
        "/controls/publish",
        json={"status": "published", "attempt_id": str(youtube_attempt.id)},
    )
    assert rejected.status_code == 404
    ignored = client.post(
        f"/controls/runs/{run.id}/approve",
        json={"status": "published"},
    )
    assert ignored.status_code == 200
    assert ignored.json()["status"] == "running"
    assert ignored.json()["approved_at"]
    first_stamp = ignored.json()["approved_at"]
    again = client.post(f"/controls/runs/{run.id}/approve", json={})
    assert again.json()["approved_at"] == first_stamp

    db.expire_all()
    assert db.get(PublishAttempt, youtube_attempt.id).status == "manual_action_required"
    assert db.get(PublishAttempt, instagram_attempt.id).status == "manual_link_unconfirmed"
    stored = db.get(PipelineRun, run.id)
    assert stored.approved_at is not None
    assert stored.status == "running"
    page = client.get("/").text
    assert "Approved" in page
    assert 'data-status="manual_action_required"' in page
    assert 'data-status="manual_link_unconfirmed"' in page
    missing = client.post(
        "/controls/runs/00000000-0000-0000-0000-000000000000/approve",
        json={},
    )
    assert missing.status_code == 404


def test_schedule_exclusion_and_form_controls_use_the_scheduler(db, redis_client):
    client = TestClient(create_app(), follow_redirects=False)
    excluded = client.post("/controls/niches/aws_cloud", json={"excluded": True})
    assert excluded.status_code == 200
    assert excluded.json()["excluded"] is True
    missing = client.post("/controls/niches/not-a-niche", json={"excluded": True})
    assert missing.status_code == 404
    bad_duration = client.post(
        "/controls/schedule",
        json={"frequency": "daily", "local_time": "08:00", "target_duration_seconds": 44},
    )
    assert bad_duration.status_code == 422
    bad_frequency = client.post(
        "/controls/schedule",
        json={"frequency": "weekly", "local_time": "08:00", "target_duration_seconds": 60},
    )
    assert bad_frequency.status_code == 422
    bad_time = client.post(
        "/controls/schedule",
        json={"frequency": "daily", "local_time": "25:00", "target_duration_seconds": 60},
    )
    assert bad_time.status_code == 422

    saved = client.post(
        "/controls/schedule",
        data={"frequency": "daily", "local_time": "23:30", "target_duration_seconds": "75"},
    )
    assert saved.status_code == 303
    assert saved.headers["location"] == "/"
    settings = client.get("/settings")
    assert settings.json()["local_time"] == "23:30"
    assert settings.json()["target_duration_seconds"] == 75
    assert settings.json()["frequency"] == "daily"
    fire = datetime.fromisoformat(client.get("/dashboard").json()["next_run_at"])
    assert fire.hour == 23 and fire.minute == 30

    paused = client.post(
        "/controls/pause",
        content=b"",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert paused.status_code == 303
    assert client.get("/settings").json()["paused"] is True
    resumed = client.post("/controls/resume")
    assert resumed.status_code == 200
    assert resumed.json()["paused"] is False
    stopped = client.post(
        "/controls/emergency-stop",
        content=b"",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert stopped.status_code == 303
    refused = client.post("/runs/manual")
    assert refused.status_code == 409
    client.post("/controls/clear-emergency-stop")
    mode = client.post("/controls/mode", data={"mode": "autonomous"})
    assert mode.status_code == 303
    assert client.get("/settings").json()["mode"] == "autonomous"
    approval = client.post("/controls/mode", json={"mode": "approval"})
    assert approval.json()["mode"] == "approval"

    niches = {row["slug"]: row["excluded"] for row in client.get("/dashboard").json()["niches"]}
    assert niches["aws_cloud"] is True
    included = client.post("/controls/niches/aws_cloud", data={"excluded": "false"})
    assert included.status_code == 303
    niches = {row["slug"]: row["excluded"] for row in client.get("/dashboard").json()["niches"]}
    assert niches["aws_cloud"] is False
    manual = client.post(
        "/runs/manual",
        content=b"",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert manual.status_code == 303
    today = client.get("/dashboard").json()["today"]
    assert today["run_id"]
    assert today["status"] == "queued"


def test_dashboard_without_a_run_still_shows_the_next_fire(db):
    client = _client()
    payload = client.get("/dashboard").json()
    assert payload["today"] is None
    assert payload["next_run_at"]
    page = client.get("/").text
    assert "No run is queued for today." in page
    assert "Next run" in page
