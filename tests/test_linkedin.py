import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from good_otter.crypto import encrypt_token
from good_otter.db.models import ConnectedAccount, PipelineRun, PlatformCaption, PublishAttempt, Video
from good_otter.media.store import MemoryStore, reset_store, use_store
from good_otter.publish.linkedin import API, publish_linkedin
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, reset_transport, use_transport

FIXTURES = Path(__file__).parent / "fixtures" / "linkedin"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
MASTER = b"fake-mp4"
PERSON = "urn:li:person:abc123"
ORG = "urn:li:organization:12345"
VIDEO_URN = "urn:li:video:C4E10AQHtest"
POST_URN = "urn:li:share:7123456789"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
INIT_URL = f"{API}/videos?action=initializeUpload"
FINAL_URL = f"{API}/videos?action=finalizeUpload"
UPLOAD_URL = "https://www.linkedin.com/dms-uploads/part"
POSTS_URL = f"{API}/posts"
VIDEO_URL = f"{API}/videos/{quote(VIDEO_URN, safe='')}"
POST_URL = f"{API}/posts/{quote(POST_URN, safe='')}"


class FixtureTransport:
    def __init__(
        self,
        posts: dict[str, HttpResponse],
        gets: dict[str, HttpResponse],
        puts: dict[str, HttpResponse] | None = None,
        lose: tuple[str, ...] = (),
    ):
        self.posts = posts
        self.gets = gets
        self.puts = puts or {}
        self.lose = lose
        self.calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []

    def post(self, url: str, body: bytes, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("POST", url, body, headers or {}))
        return self._match(url, self.posts)

    def put(self, url: str, body: bytes, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("PUT", url, body, headers or {}))
        return self._match(url, self.puts)

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("GET", url, None, headers or {}))
        return self._match(url, self.gets)

    def _match(self, url: str, mapping: dict[str, HttpResponse]) -> HttpResponse:
        for prefix in self.lose:
            if url.startswith(prefix):
                raise SourceUnavailable(url)
        matches = [prefix for prefix in mapping if url.startswith(prefix)]
        if not matches:
            raise AssertionError(url)
        return mapping[max(matches, key=len)]


def _json(name: str, url: str, *, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        url=url,
        content_type="application/json",
        body=(FIXTURES / name).read_bytes(),
    )


def _created(url: str, post_urn: str | None) -> HttpResponse:
    headers = {"x-restli-id": post_urn} if post_urn else {}
    return HttpResponse(status=201, url=url, content_type="application/json", body=b"", headers=headers)


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("LINKEDIN_CLIENT_ID", "li-client")
    monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "li-secret")


def _package(
    db,
    *,
    owner: str = PERSON,
    scopes: str | None = "w_member_social",
    token: str | None = "stored-token",
    approved: bool = True,
    opt_in: datetime | None = None,
) -> tuple[PipelineRun, Video]:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:linkedin-{uuid4()}",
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
    db.add(PlatformCaption(video_id=video.id, platform="linkedin", title="A title", body="A LinkedIn commentary"))
    if scopes is not None:
        db.add(
            ConnectedAccount(
                platform="linkedin",
                external_account_id=owner,
                scopes=scopes,
                autonomous_opt_in_at=opt_in,
                token_ciphertext=encrypt_token(token) if token else None,
            )
        )
    db.commit()
    return run, video


def _store_for(video: Video) -> MemoryStore:
    store = MemoryStore()
    store.put(video.master_object_key or "", MASTER)
    return store


def _flow(
    *,
    video: str = "video_available.json",
    read: str = "post.json",
    created: HttpResponse | None = None,
    initialize: HttpResponse | None = None,
    lose: tuple[str, ...] = (),
) -> FixtureTransport:
    return FixtureTransport(
        posts={
            TOKEN_URL: _json("token.json", TOKEN_URL),
            INIT_URL: initialize or _json("initialize.json", INIT_URL),
            FINAL_URL: HttpResponse(status=200, url=FINAL_URL, content_type="application/json", body=b"{}"),
            POSTS_URL: created if created is not None else _created(POSTS_URL, POST_URN),
        },
        puts={
            UPLOAD_URL: HttpResponse(
                status=201,
                url=UPLOAD_URL,
                content_type="application/octet-stream",
                body=b"",
                headers={"etag": '"part-1"'},
            )
        },
        gets={
            VIDEO_URL: _json(video, VIDEO_URL),
            POST_URL: _json(read, POST_URL),
        },
        lose=lose,
    )


def _calls(transport: FixtureTransport, method: str, url: str) -> list[tuple]:
    return [call for call in transport.calls if call[0] == method and call[1] == url]


@pytest.mark.parametrize(
    ("owner", "scopes"),
    [(PERSON, "w_member_social"), (ORG, "w_organization_social")],
)
def test_published_requires_available_video_post_urn_and_follow_up_read(db, configured, owner, scopes):
    run, video = _package(db, owner=owner, scopes=scopes)
    transport = _flow()
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
        again = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "published"
    assert result.provider_post_id == POST_URN
    assert again.status == "published"
    db.refresh(run)
    assert run.status == "running"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "published"
    assert stored.provider_post_id == POST_URN
    assert stored.confirmed_url == f"https://www.linkedin.com/feed/update/{POST_URN}"
    assert stored.confirmed_at is not None
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 1
    assert len(_calls(transport, "POST", POSTS_URL)) == 1
    assert len(_calls(transport, "POST", INIT_URL)) == 1
    initialize = json.loads(_calls(transport, "POST", INIT_URL)[0][2])
    request = initialize["initializeUploadRequest"]
    assert request["owner"] == owner
    assert request["fileSizeBytes"] == len(MASTER)
    uploaded = _calls(transport, "PUT", UPLOAD_URL)
    assert uploaded[0][2] == MASTER
    assert "Authorization" not in uploaded[0][3]
    finalized = json.loads(_calls(transport, "POST", FINAL_URL)[0][2])
    assert finalized["finalizeUploadRequest"]["uploadedPartIds"] == ["part-1"]
    assert finalized["finalizeUploadRequest"]["video"] == VIDEO_URN
    posted = json.loads(_calls(transport, "POST", POSTS_URL)[0][2])
    assert posted["commentary"] == "A LinkedIn commentary"
    assert posted["content"]["media"]["id"] == VIDEO_URN
    assert posted["lifecycleState"] == "PUBLISHED"
    assert _calls(transport, "POST", POSTS_URL)[0][3]["Authorization"] == "Bearer linked-access"
    assert _calls(transport, "GET", POST_URL)


def test_follow_up_read_must_return_the_same_post(db, configured):
    run, video = _package(db)
    transport = _flow(read="post_other.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "submit_unknown"
    assert result.provider_post_id == POST_URN
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "submit_unknown"
    assert stored.confirmed_at is None
    assert stored.confirmed_url is None


def test_posts_response_without_a_urn_is_not_published(db, configured):
    run, video = _package(db)
    transport = _flow(created=_created(POSTS_URL, None))
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None
    assert stored.provider_post_id == VIDEO_URN
    assert not _calls(transport, "GET", POST_URL)


def test_success_stub_is_not_published(db, configured):
    run, video = _package(db)
    stub = _json("success_stub.json", POSTS_URL, status=201)
    transport = _flow(created=stub)
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None


def test_processing_video_does_not_create_a_post(db, configured):
    run, video = _package(db)
    transport = _flow(video="video_processing.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "submit_unknown"
    assert result.provider_post_id == VIDEO_URN
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "submit_unknown"
    assert stored.confirmed_at is None
    assert not _calls(transport, "POST", POSTS_URL)


def test_processing_video_is_published_only_after_a_later_read_confirms_it(db, configured):
    run, video = _package(db)
    waiting = _flow(video="video_processing.json")
    store_token = use_store(_store_for(video))
    waiting_token = use_transport(waiting)
    try:
        first = publish_linkedin(db, run.id)
    finally:
        reset_transport(waiting_token)
    ready = _flow()
    ready_token = use_transport(ready)
    try:
        second = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(ready_token)
    assert first.status == "submit_unknown"
    assert second.status == "published"
    assert second.provider_post_id == POST_URN
    assert not _calls(ready, "POST", INIT_URL)
    assert _calls(ready, "GET", POST_URL)
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "published"
    assert stored.confirmed_url == f"https://www.linkedin.com/feed/update/{POST_URN}"


def test_failed_video_does_not_create_a_post(db, configured):
    run, video = _package(db)
    transport = _flow(video="video_failed.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None
    assert not _calls(transport, "POST", POSTS_URL)


def test_unapproved_product_stays_manual(db, configured):
    run, video = _package(db)
    transport = _flow(initialize=_json("denied.json", INIT_URL, status=403))
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "manual_action_required"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert stored.confirmed_at is None
    assert not _calls(transport, "PUT", UPLOAD_URL)
    assert not _calls(transport, "POST", POSTS_URL)


@pytest.mark.parametrize(
    ("owner", "scopes"),
    [
        (PERSON, "r_liteprofile"),
        (PERSON, "w_organization_social"),
        (ORG, "w_member_social"),
        (ORG, "r_organization_social"),
    ],
)
def test_missing_or_wrong_scope_stays_manual(db, configured, owner, scopes):
    run, video = _package(db, owner=owner, scopes=scopes)
    transport = _flow()
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "manual_action_required"
    assert transport.calls == []
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"


def test_unapproved_run_does_not_call_linkedin(db, configured):
    run, video = _package(db, approved=False)
    transport = _flow()
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "awaiting_approval"
    assert transport.calls == []


def test_missing_linkedin_credentials_do_not_call_linkedin(db):
    run, video = _package(db)
    transport = _flow()
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "blocked_missing_provider"
    assert transport.calls == []
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_lost_post_response_is_not_published(db, configured):
    run, video = _package(db)
    transport = _flow(lose=(POSTS_URL,))
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_linkedin(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "submit_unknown"
    assert result.provider_post_id == VIDEO_URN
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.confirmed_at is None
