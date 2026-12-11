import os
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
import redis
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parents[1]

def _test_database_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/good_otter_test", parts.query, ""))


_configured_database_url = os.environ.get("DATABASE_URL", "").strip()
if not _configured_database_url:
    raise RuntimeError("DATABASE_URL is not set")
os.environ["DATABASE_URL"] = _test_database_url(_configured_database_url)
os.environ["REDIS_URL"] = "redis://127.0.0.1:6379/15"
os.environ["TOKEN_ENCRYPTION_KEY"] = "test-only-encryption-key"
for _credential_name in (
    "GITHUB_TOKEN",
    "REDDIT_CLIENT_ID",
    "REDDIT_CLIENT_SECRET",
    "REDDIT_REFRESH_TOKEN",
    "PRODUCTHUNT_CLIENT_ID",
    "PRODUCTHUNT_CLIENT_SECRET",
    "GOOGLE_TRENDS_CREDENTIALS",
    "LLM_PROVIDER",
    "LLM_API_KEY",
    "VOICE_PROVIDER",
    "VOICE_API_KEY",
    "VOICE_ID",
    "IMAGE_PROVIDER",
    "IMAGE_API_KEY",
    "S3_ENDPOINT",
    "S3_BUCKET",
    "S3_REGION",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "YOUTUBE_CLIENT_ID",
    "YOUTUBE_CLIENT_SECRET",
    "META_APP_ID",
    "META_APP_SECRET",
    "MEDIA_PUBLIC_BASE_URL",
    "LINKEDIN_CLIENT_ID",
    "LINKEDIN_CLIENT_SECRET",
    "TIKTOK_CLIENT_KEY",
    "TIKTOK_CLIENT_SECRET",
):
    os.environ.pop(_credential_name, None)

_RESET = """
TRUNCATE TABLE
    analytics_snapshots,
    publish_attempts,
    platform_captions,
    tiktok_consents,
    media_assets,
    videos,
    storyboard_scenes,
    storyboards,
    scripts,
    fact_checks,
    topic_citations,
    topic_scores,
    source_items,
    pipeline_stage_runs,
    audit_events,
    topic_candidates,
    pipeline_runs,
    connected_accounts,
    source_adapters,
    selection_priors
RESTART IDENTITY CASCADE
"""

_SETTINGS = """
UPDATE pipeline_settings SET
    mode = 'approval',
    emergency_stop = false,
    paused = false,
    timezone = 'Asia/Kolkata',
    local_time = '08:00',
    frequency = 'daily',
    target_duration_seconds = 60,
    max_age_hours = 168,
    max_posts_per_platform_per_day = 1,
    product_hunt_commercial_use = false
WHERE id = 1
"""


@pytest.fixture(scope="session")
def engine():
    from alembic import command
    from alembic.config import Config

    previous = Path.cwd()
    os.chdir(ROOT)
    try:
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    finally:
        os.chdir(previous)
    return create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


@pytest.fixture
def db(engine) -> Iterator[Session]:
    with engine.begin() as connection:
        connection.execute(text(_RESET))
        connection.execute(text(_SETTINGS))
        connection.execute(text("UPDATE niches SET excluded = false"))
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def redis_client() -> Iterator[redis.Redis]:
    client = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()
