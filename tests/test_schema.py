from datetime import date, datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from good_otter.crypto import decrypt_token, encrypt_token
from good_otter.db.models import ConnectedAccount, PipelineRun, PublishAttempt, Video
from good_otter.db.seed import NICHES


def test_defaults_and_niches(db):
    settings = db.execute(text("SELECT * FROM pipeline_settings WHERE id = 1")).mappings().one()
    assert settings["mode"] == "approval"
    assert settings["emergency_stop"] is False
    assert settings["paused"] is False
    assert settings["timezone"] == "Asia/Kolkata"
    assert settings["local_time"] == "08:00"
    assert settings["frequency"] == "daily"
    assert settings["target_duration_seconds"] == 60
    assert settings["max_age_hours"] == 168
    assert settings["max_posts_per_platform_per_day"] == 1
    assert settings["product_hunt_commercial_use"] is False
    stored = {row.slug for row in db.execute(text("SELECT slug FROM niches"))}
    assert stored == {slug for slug, _title in NICHES}
    assert len(stored) == 9


def test_required_tables_uniques_and_trgm(db):
    inspector = inspect(db.get_bind())
    tables = set(inspector.get_table_names())
    expected = {
        "pipeline_settings",
        "pipeline_runs",
        "niches",
        "source_adapters",
        "source_items",
        "topic_candidates",
        "topic_scores",
        "pipeline_stage_runs",
        "topic_citations",
        "fact_checks",
        "scripts",
        "storyboards",
        "storyboard_scenes",
        "media_assets",
        "videos",
        "platform_captions",
        "tiktok_consents",
        "connected_accounts",
        "publish_attempts",
        "analytics_snapshots",
        "selection_priors",
        "audit_events",
    }
    assert expected <= tables
    unique_names = {
        item["name"]
        for table in expected
        for item in inspector.get_unique_constraints(table)
    }
    assert "source_items_adapter_external_key" in unique_names
    assert "publish_attempts_video_account_key" in unique_names
    assert "connected_accounts_platform_external_key" in unique_names
    assert "scripts_run_id_key" in unique_names
    assert "videos_run_id_key" in unique_names
    assert "tiktok_consents_video_id_key" in unique_names
    run_indexes = {item["name"] for item in inspector.get_indexes("pipeline_runs")}
    assert "pipeline_runs_idempotency_key_key" in run_indexes or any(
        item["column_names"] == ["idempotency_key"] and item["unique"]
        for item in inspector.get_indexes("pipeline_runs")
    )
    score_pk = inspector.get_pk_constraint("topic_scores")["constrained_columns"]
    assert score_pk == ["topic_id"]
    extension = db.execute(text("SELECT extname FROM pg_extension WHERE extname = 'pg_trgm'")).scalar_one()
    assert extension == "pg_trgm"
    index_def = db.execute(
        text("SELECT indexdef FROM pg_indexes WHERE indexname = 'topic_candidates_title_trgm'")
    ).scalar_one()
    assert "gin_trgm_ops" in index_def


def test_duration_outside_bounds_is_rejected(db):
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE pipeline_settings SET target_duration_seconds = 10 WHERE id = 1"))
        db.commit()
    db.rollback()


def test_token_ciphertext_round_trip(db):
    secret = "test-only-encryption-key"
    account = ConnectedAccount(
        platform="youtube",
        external_account_id="channel-1",
        scopes="youtube.upload",
        token_ciphertext=encrypt_token("refresh-token", secret=secret),
    )
    db.add(account)
    db.commit()
    stored = db.get(ConnectedAccount, account.id)
    assert stored is not None
    assert stored.token_ciphertext is not None
    assert b"refresh-token" not in stored.token_ciphertext
    assert decrypt_token(stored.token_ciphertext, secret=secret) == "refresh-token"


def test_published_row_requires_provider_confirmation(db):
    run = PipelineRun(
        id=uuid4(),
        idempotency_key="daily:Asia/Kolkata:1999-01-01",
        local_date=date(1999, 1, 1),
        status="queued",
    )
    db.add(run)
    db.flush()
    video = Video(run_id=run.id, music_omitted=True)
    account = ConnectedAccount(platform="youtube", external_account_id="channel-2", scopes="")
    db.add_all([video, account])
    db.flush()
    db.add(
        PublishAttempt(
            video_id=video.id,
            connected_account_id=account.id,
            status="published",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    db.add(run)
    db.add(video)
    db.add(account)
    db.flush()
    db.add(
        PublishAttempt(
            video_id=video.id,
            connected_account_id=account.id,
            status="published",
            provider_post_id="provider-1",
            confirmed_url="https://example.invalid/watch",
            confirmed_at=datetime.now(timezone.utc),
        )
    )
    db.commit()
    stored = db.execute(text("SELECT status, provider_post_id FROM publish_attempts")).one()
    assert stored.status == "published"
    assert stored.provider_post_id == "provider-1"
