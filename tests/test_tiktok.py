import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from good_otter.crypto import encrypt_token
from good_otter.db.models import (
    ConnectedAccount,
    PipelineRun,
    PlatformCaption,
    PublishAttempt,
    TikTokConsent,
    Video,
)
from good_otter.media.store import MemoryStore, reset_store, use_store
from good_otter.pipeline.scheduler import load_settings
from good_otter.publish.tiktok import CREATOR_URL, INIT_URL, STATUS_URL, TOKEN_URL, publish_tiktok
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, reset_transport, use_transport

FIXTURES = Path(__file__).parent / "fixtures" / "tiktok"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
PUBLIC_BASE = "https://media.example.test"
POST_ID = "7123456789012345678"
PUBLISH_ID = "v_pub_url~v2.7123456789012345678"
OPEN_ID = "tiktok-open-id"


class FixtureTransport:
    def __init__(self, posts: dict[str, HttpResponse], lose: tuple[str, ...] = ()):
        self.posts = posts
        self.lose = lose
        self.calls: list[tuple[str, str, bytes | None, dict[str, str]]] = []

    def post(self, url: str, body: bytes, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("POST", url, body, headers or {}))
        for prefix in self.lose:
            if url.startswith(prefix):
                raise SourceUnavailable(url)
        matches = [prefix for prefix in self.posts if url.startswith(prefix)]
        if not matches:
            raise AssertionError(url)
        return self.posts[max(matches, key=len)]

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        raise AssertionError(url)

    def put(self, url: str, body: bytes, headers: dict[str, str] | None = None) -> HttpResponse:
        raise AssertionError(url)


def _json(name: str, url: str) -> HttpResponse:
    return HttpResponse(
        status=200,
        url=url,
        content_type="application/json",
        body=(FIXTURES / name).read_bytes(),
    )


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "tt-client")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "tt-secret")
    monkeypatch.setenv("MEDIA_PUBLIC_BASE_URL", PUBLIC_BASE)


def _package(
    db,
    *,
    scopes: str | None = "video.publish",
    token: str | None = "stored-token",
    approved: bool = True,
    opt_in: datetime | None = None,
    consent: dict | None = None,
) -> tuple[PipelineRun, Video]:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:tiktok-{uuid4()}",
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
    db.add(PlatformCaption(video_id=video.id, platform="tiktok", title="A TikTok title", body=""))
    if consent is not None:
        db.add(TikTokConsent(video_id=video.id, **consent))
    if scopes is not None:
        db.add(
            ConnectedAccount(
                platform="tiktok",
                external_account_id=OPEN_ID,
                scopes=scopes,
                autonomous_opt_in_at=opt_in,
                token_ciphertext=encrypt_token(token) if token else None,
            )
        )
    db.commit()
    return run, video


def _consent(**overrides) -> dict:
    record = {
        "privacy_level": "SELF_ONLY",
        "allow_comment": True,
        "allow_duet": True,
        "allow_stitch": True,
        "brand_organic": False,
        "brand_content": False,
        "music_confirmation_accepted": True,
    }
    record.update(overrides)
    return record


def _store_for(video: Video) -> MemoryStore:
    store = MemoryStore()
    store.put(video.master_object_key or "", b"fake-mp4")
    store.put(video.thumbnail_object_key or "", b"fake-jpg")
    return store


def _flow(
    *,
    creator: str = "creator.json",
    initialized: str = "init.json",
    status: str = "status_complete.json",
    lose: tuple[str, ...] = (),
) -> FixtureTransport:
    return FixtureTransport(
        posts={
            TOKEN_URL: _json("token.json", TOKEN_URL),
            CREATOR_URL: _json(creator, CREATOR_URL),
            INIT_URL: _json(initialized, INIT_URL),
            STATUS_URL: _json(status, STATUS_URL),
        },
        lose=lose,
    )


def _posted(transport: FixtureTransport, url: str) -> list[tuple]:
    return [call for call in transport.calls if call[1] == url]


def test_default_is_manual_and_includes_the_downloadable_package(db, configured):
    run, video = _package(db)
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "manual_action_required"
    assert result.video_url == f"{PUBLIC_BASE}/{video.master_object_key}"
    assert result.thumbnail_url == f"{PUBLIC_BASE}/{video.thumbnail_object_key}"
    assert result.caption == "A TikTok title"
    assert result.provider_post_id is None
    assert transport.calls == []
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert stored.confirmed_at is None


def test_missing_account_is_manual_without_an_attempt_row(db, configured):
    run, video = _package(db, scopes=None)
    result = publish_tiktok(db, run.id)
    assert result.status == "manual_action_required"
    assert result.video_url == f"{PUBLIC_BASE}/{video.master_object_key}"
    assert result.thumbnail_url == f"{PUBLIC_BASE}/{video.thumbnail_object_key}"
    assert result.caption == "A TikTok title"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"privacy_level": None},
        {"privacy_level": "PUBLIC_TO_EVERYONE"},
        {"allow_comment": None},
        {"allow_duet": None},
        {"allow_stitch": None},
        {"brand_organic": None},
        {"brand_content": None},
        {"music_confirmation_accepted": False},
        {"music_confirmation_accepted": None},
    ],
)
def test_incomplete_consent_stays_manual(db, configured, overrides):
    run, _video = _package(db, consent=_consent(**overrides))
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "manual_action_required"
    assert result.caption == "A TikTok title"
    assert transport.calls == []
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert stored.confirmed_at is None


def test_autonomous_public_consent_does_not_call_tiktok(db, configured):
    settings = load_settings(db)
    settings.mode = "autonomous"
    db.commit()
    run, _video = _package(
        db,
        approved=False,
        opt_in=NOW,
        consent=_consent(privacy_level="PUBLIC_TO_EVERYONE"),
    )
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "manual_action_required"
    assert transport.calls == []
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert stored.confirmed_at is None


def test_missing_video_publish_scope_stays_manual(db, configured):
    run, _video = _package(db, scopes="video.upload", consent=_consent())
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "manual_action_required"
    assert transport.calls == []


@pytest.mark.parametrize(
    ("allow_comment", "allow_duet", "allow_stitch", "brand_organic", "brand_content"),
    [(True, True, True, False, False), (False, True, False, True, False)],
)
def test_published_only_after_publish_complete_and_a_post_id(
    db, configured, allow_comment, allow_duet, allow_stitch, brand_organic, brand_content
):
    run, video = _package(
        db,
        consent=_consent(
            allow_comment=allow_comment,
            allow_duet=allow_duet,
            allow_stitch=allow_stitch,
            brand_organic=brand_organic,
            brand_content=brand_content,
        ),
    )
    transport = _flow()
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
        again = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "published"
    assert result.provider_post_id == POST_ID
    assert again.status == "published"
    db.refresh(run)
    assert run.status == "running"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "published"
    assert stored.provider_post_id == POST_ID
    assert stored.confirmed_url == f"https://www.tiktok.com/@goodotter/video/{POST_ID}"
    assert stored.confirmed_at is not None
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 1
    assert len(_posted(transport, INIT_URL)) == 1
    assert len(_posted(transport, STATUS_URL)) == 1
    posted = json.loads(_posted(transport, INIT_URL)[0][2])
    assert posted["post_info"]["privacy_level"] == "SELF_ONLY"
    assert posted["post_info"]["title"] == "A TikTok title"
    assert posted["post_info"]["disable_comment"] is (not allow_comment)
    assert posted["post_info"]["disable_duet"] is (not allow_duet)
    assert posted["post_info"]["disable_stitch"] is (not allow_stitch)
    assert posted["post_info"]["brand_organic_toggle"] is brand_organic
    assert posted["post_info"]["brand_content_toggle"] is brand_content
    assert posted["source_info"] == {
        "source": "PULL_FROM_URL",
        "video_url": f"{PUBLIC_BASE}/{video.master_object_key}",
    }
    assert _posted(transport, INIT_URL)[0][3]["Authorization"] == "Bearer tt-access"
    status_body = json.loads(_posted(transport, STATUS_URL)[0][2])
    assert status_body == {"publish_id": PUBLISH_ID}
    token_body = parse_qs(_posted(transport, TOKEN_URL)[0][2].decode())
    assert token_body["grant_type"] == ["refresh_token"]
    assert token_body["client_key"] == ["tt-client"]


def test_publish_complete_without_a_post_id_is_not_published(db, configured):
    run, video = _package(db, consent=_consent())
    transport = _flow(status="status_complete_no_id.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "submit_unknown"
    assert result.provider_post_id == PUBLISH_ID
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "submit_unknown"
    assert stored.confirmed_at is None
    assert stored.confirmed_url is None


def test_success_stub_is_not_published(db, configured):
    run, video = _package(db, consent=_consent())
    transport = _flow(status="status_stub.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None
    assert stored.provider_post_id == PUBLISH_ID


def test_init_without_a_publish_id_is_not_published(db, configured):
    run, video = _package(db, consent=_consent())
    transport = _flow(initialized="init_no_id.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None
    assert stored.provider_post_id is None
    assert not _posted(transport, STATUS_URL)


def test_processing_is_not_published_until_a_later_status_read(db, configured):
    run, video = _package(db, consent=_consent())
    waiting = _flow(status="status_processing.json")
    store_token = use_store(_store_for(video))
    waiting_token = use_transport(waiting)
    try:
        first = publish_tiktok(db, run.id)
    finally:
        reset_transport(waiting_token)
    ready = _flow()
    ready_token = use_transport(ready)
    try:
        second = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(ready_token)
    assert first.status == "submit_unknown"
    assert first.provider_post_id == PUBLISH_ID
    assert second.status == "published"
    assert second.provider_post_id == POST_ID
    assert not _posted(ready, INIT_URL)
    assert json.loads(_posted(ready, STATUS_URL)[0][2]) == {"publish_id": PUBLISH_ID}
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "published"
    assert stored.confirmed_url == f"https://www.tiktok.com/@goodotter/video/{POST_ID}"


def test_failed_status_is_not_published(db, configured):
    run, video = _package(db, consent=_consent())
    transport = _flow(status="status_failed.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None


def test_creator_without_self_only_does_not_init(db, configured):
    run, video = _package(db, consent=_consent())
    transport = _flow(creator="creator_public_only.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "manual_action_required"
    assert _posted(transport, CREATOR_URL)
    assert not _posted(transport, INIT_URL)
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.confirmed_at is None


def test_disabled_interaction_does_not_init(db, configured):
    run, video = _package(db, consent=_consent(allow_comment=True))
    transport = _flow(creator="creator_comments_off.json")
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "manual_action_required"
    assert not _posted(transport, INIT_URL)


def test_unapproved_run_does_not_call_tiktok(db, configured):
    run, _video = _package(db, approved=False, consent=_consent())
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "awaiting_approval"
    assert transport.calls == []


def test_missing_tiktok_credentials_do_not_call_tiktok(db, monkeypatch):
    monkeypatch.setenv("MEDIA_PUBLIC_BASE_URL", PUBLIC_BASE)
    run, video = _package(db, consent=_consent())
    transport = _flow()
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "blocked_missing_provider"
    assert transport.calls == []
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_autonomous_self_only_without_opt_in_does_not_call_tiktok(db, configured):
    settings = load_settings(db)
    settings.mode = "autonomous"
    db.commit()
    run, _video = _package(db, approved=False, consent=_consent())
    transport = _flow()
    token = use_transport(transport)
    try:
        result = publish_tiktok(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "not_opted_in"
    assert transport.calls == []
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0
