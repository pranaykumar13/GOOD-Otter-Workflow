from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from good_otter.crypto import encrypt_token
from good_otter.db.models import ConnectedAccount, PipelineRun, PlatformCaption, PublishAttempt, Video
from good_otter.media.store import MemoryStore, reset_store, use_store
from good_otter.pipeline.scheduler import load_settings
from good_otter.publish.instagram import GRAPH, publish_instagram
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, reset_transport, use_transport

FIXTURES = Path(__file__).parent / "fixtures" / "instagram"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
IG_ID = "1784140001"
CONTAINER_ID = "1789001001"
MEDIA_ID = "1789002002"
PUBLIC_BASE = "https://media.example.test"
SCOPES = "instagram_basic,instagram_content_publish"


class FixtureTransport:
    def __init__(self, posts: dict[str, HttpResponse], gets: dict[str, HttpResponse], lose: tuple[str, ...] = ()):
        self.posts = posts
        self.gets = gets
        self.lose = lose
        self.calls: list[tuple[str, str, bytes | None]] = []

    def post(self, url: str, body: bytes, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("POST", url, body))
        return self._match(url, self.posts)

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("GET", url, None))
        return self._match(url, self.gets)

    def _match(self, url: str, mapping: dict[str, HttpResponse]) -> HttpResponse:
        for prefix in self.lose:
            if url.startswith(prefix):
                raise SourceUnavailable(url)
        matches = [prefix for prefix in mapping if url.startswith(prefix)]
        if not matches:
            raise AssertionError(url)
        return mapping[max(matches, key=len)]


def _json(name: str, url: str) -> HttpResponse:
    return HttpResponse(status=200, url=url, content_type="application/json", body=(FIXTURES / name).read_bytes())


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("META_APP_ID", "ig-app")
    monkeypatch.setenv("META_APP_SECRET", "ig-secret")
    monkeypatch.setenv("MEDIA_PUBLIC_BASE_URL", PUBLIC_BASE)


def _package(
    db,
    *,
    scopes: str | None = SCOPES,
    token: str | None = "stored-token",
    approved: bool = True,
    opt_in: datetime | None = None,
) -> tuple[PipelineRun, Video]:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:instagram-{uuid4()}",
        local_date=NOW.date(),
        status="running",
        approved_at=NOW if approved else None,
    )
    db.add(run)
    db.flush()
    video = Video(
        run_id=run.id,
        master_object_key=f"runs/{run.id}/master.mp4",
        thumbnail_object_key=f"runs/{run.id}/thumbnail.jpg",
        duration_ms=45_000,
        music_omitted=True,
    )
    db.add(video)
    db.flush()
    db.add(PlatformCaption(video_id=video.id, platform="instagram", title="", body="A short reel caption"))
    if scopes is not None:
        db.add(
            ConnectedAccount(
                platform="instagram",
                external_account_id=IG_ID,
                scopes=scopes,
                autonomous_opt_in_at=opt_in,
                token_ciphertext=encrypt_token(token) if token else None,
            )
        )
    db.commit()
    return run, video


def _store_for(video: Video) -> MemoryStore:
    store = MemoryStore()
    store.put(video.master_object_key or "", b"fake-mp4")
    return store


def _flow(
    *,
    account: str = "account_business.json",
    limit: str = "limit_ok.json",
    status: str = "container_finished.json",
    published: str = "publish.json",
    media: str = "media.json",
    lose: tuple[str, ...] = (),
) -> FixtureTransport:
    account_url = f"{GRAPH}/{IG_ID}"
    return FixtureTransport(
        posts={
            f"{GRAPH}/oauth/access_token": _json("token.json", f"{GRAPH}/oauth/access_token"),
            f"{account_url}/media_publish": _json(published, f"{account_url}/media_publish"),
            f"{account_url}/media": _json("container.json", f"{account_url}/media"),
        },
        gets={
            f"{account_url}/content_publishing_limit": _json(limit, f"{account_url}/content_publishing_limit"),
            f"{account_url}?": _json(account, account_url),
            f"{GRAPH}/{CONTAINER_ID}": _json(status, f"{GRAPH}/{CONTAINER_ID}"),
            f"{GRAPH}/{MEDIA_ID}": _json(media, f"{GRAPH}/{MEDIA_ID}"),
        },
        lose=lose,
    )


def _posts(transport: FixtureTransport, suffix: str) -> list[str]:
    return [url for method, url, _body in transport.calls if method == "POST" and url.endswith(suffix)]


@pytest.mark.parametrize("account_name", ["account_business.json", "account_creator.json"])
def test_published_requires_media_publish_id_and_a_follow_up_read(db, configured, account_name):
    run, video = _package(db)
    transport = _flow(account=account_name)
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
        again = publish_instagram(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "published"
    assert result.provider_post_id == MEDIA_ID
    assert again.status == "published"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "published"
    assert stored.provider_post_id == MEDIA_ID
    assert stored.confirmed_url == "https://www.instagram.com/reel/AbC/"
    assert stored.confirmed_at is not None
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 1
    assert _posts(transport, "/media_publish") == [f"{GRAPH}/{IG_ID}/media_publish"]
    container = next(body for method, url, body in transport.calls if method == "POST" and url.endswith("/media"))
    assert container is not None
    posted = parse_qs(container.decode())
    assert posted["media_type"] == ["REELS"]
    assert posted["caption"] == ["A short reel caption"]
    assert posted["video_url"] == [f"{PUBLIC_BASE}/runs/{run.id}/master.mp4"]
    publish_body = next(body for method, url, body in transport.calls if url.endswith("/media_publish"))
    assert publish_body is not None
    assert parse_qs(publish_body.decode())["creation_id"] == [CONTAINER_ID]
    assert any(method == "GET" and url.startswith(f"{GRAPH}/{MEDIA_ID}") for method, url, _body in transport.calls)


def test_follow_up_read_must_return_the_same_media(db, configured):
    run, video = _package(db)
    transport = _flow(media="media_other.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "submit_unknown"
    assert result.provider_post_id == MEDIA_ID
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "submit_unknown"
    assert stored.confirmed_at is None
    assert stored.confirmed_url is None


def test_media_publish_without_an_id_is_not_success(db, configured):
    run, video = _package(db)
    transport = _flow(published="publish_no_id.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    assert result.provider_post_id is None
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None
    assert not any(method == "GET" and MEDIA_ID in url for method, url, _body in transport.calls)


def test_personal_account_stays_manual_and_does_not_publish(db, configured):
    run, video = _package(db)
    transport = _flow(account="account_personal.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "manual_action_required"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert _posts(transport, "/media") == []
    assert _posts(transport, "/media_publish") == []


def test_missing_permission_writes_manual_action_required(db, configured):
    run, _video = _package(db, scopes="instagram_basic")
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "manual_action_required"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert transport.calls == []


def test_unfinished_container_stays_manual_and_does_not_publish(db, configured):
    run, video = _package(db)
    transport = _flow(status="container_progress.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "manual_action_required"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert stored.provider_post_id is None
    assert _posts(transport, "/media") == [f"{GRAPH}/{IG_ID}/media"]
    assert _posts(transport, "/media_publish") == []


def test_publishing_cap_refuses_the_container_and_media_publish(db, configured):
    run, video = _package(db)
    transport = _flow(limit="limit_full.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "blocked_limit"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "blocked_limit"
    assert any("content_publishing_limit" in url for _method, url, _body in transport.calls)
    assert _posts(transport, "/media") == []
    assert _posts(transport, "/media_publish") == []


def test_lost_media_publish_response_is_not_published(db, configured):
    run, video = _package(db)
    transport = _flow(lose=(f"{GRAPH}/{IG_ID}/media_publish",))
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "submit_unknown"
    assert result.provider_post_id is None
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "submit_unknown"
    assert stored.confirmed_at is None


def test_unapproved_run_does_not_call_instagram(db, configured):
    run, _video = _package(db, approved=False)
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_instagram(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "awaiting_approval"
    assert transport.calls == []
