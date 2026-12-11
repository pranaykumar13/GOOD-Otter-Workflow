import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from good_otter.crypto import encrypt_token
from good_otter.db.models import (
    ConnectedAccount,
    PipelineRun,
    PlatformCaption,
    PublishAttempt,
    Video,
)
from good_otter.media.store import MemoryStore, reset_store, use_store
from good_otter.pipeline.scheduler import load_settings
from good_otter.publish.youtube import UPLOAD_URL, publish_youtube
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, reset_transport, use_transport

FIXTURES = Path(__file__).parent / "fixtures" / "youtube"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
TOKEN_URL = "https://oauth2.googleapis.com/token"
LIST_ROOT = "https://www.googleapis.com/youtube/v3/videos"
SEARCH_ROOT = "https://www.googleapis.com/youtube/v3/search"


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
        for prefix, response in mapping.items():
            if url.startswith(prefix):
                return response
        raise AssertionError(url)


def _json(name: str, url: str, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, url=url, content_type="application/json", body=(FIXTURES / name).read_bytes())


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "yt-client")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "yt-secret")


def _package(db, *, scopes: str = "youtube.upload", token: str | None = "refresh-token", approved: bool = True, opt_in: datetime | None = None) -> tuple[PipelineRun, Video]:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:youtube-{uuid4()}",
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
    db.add(PlatformCaption(video_id=video.id, platform="youtube", title="AWS launched storage", body="A short description"))
    if scopes is not None:
        db.add(
            ConnectedAccount(
                platform="youtube",
                external_account_id=f"channel-{uuid4()}",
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


def _success_transport(list_name: str = "list_processed.json") -> FixtureTransport:
    return FixtureTransport(
        posts={
            TOKEN_URL: _json("token.json", TOKEN_URL),
            UPLOAD_URL: _json("insert.json", UPLOAD_URL),
        },
        gets={LIST_ROOT: _json(list_name, LIST_ROOT)},
    )


def test_published_requires_insert_id_and_list_status(db, configured):
    run, video = _package(db)
    store = _store_for(video)
    transport = _success_transport()
    store_token = use_store(store)
    transport_token = use_transport(transport)
    try:
        result = publish_youtube(db, run.id)
        again = publish_youtube(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "published"
    assert result.provider_post_id == "vid-123"
    assert again.status == "published"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "published"
    assert stored.provider_post_id == "vid-123"
    assert stored.confirmed_url == "https://www.youtube.com/watch?v=vid-123"
    assert stored.confirmed_at is not None
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 1
    posts = [url for method, url, _body in transport.calls if method == "POST"]
    assert posts.count(UPLOAD_URL) == 1
    upload = next(body for method, url, body in transport.calls if url == UPLOAD_URL)
    assert upload is not None
    assert b"AWS launched storage" in upload
    assert b"fake-mp4" in upload
    assert any(url.startswith(LIST_ROOT) for method, url, _body in transport.calls if method == "GET")
    assert db.get(PipelineRun, run.id).status == "running"


def test_list_failure_does_not_publish_after_insert(db, configured):
    run, video = _package(db)
    transport = FixtureTransport(
        posts={
            TOKEN_URL: _json("token.json", TOKEN_URL),
            UPLOAD_URL: _json("insert.json", UPLOAD_URL),
        },
        gets={LIST_ROOT: _json("list_failed.json", LIST_ROOT)},
    )
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_youtube(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    assert result.provider_post_id == "vid-123"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None
    assert stored.confirmed_url is None


@pytest.mark.parametrize("list_name", ["list_uploaded.json", "list_processed.json"])
def test_uploaded_and_processed_both_confirm(db, configured, list_name):
    run, video = _package(db)
    transport = _success_transport(list_name)
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_youtube(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "published"
    payload = json.loads((FIXTURES / list_name).read_text())
    assert payload["items"][0]["status"]["uploadStatus"] in {"uploaded", "processed"}


def test_insert_without_an_id_is_not_success(db, configured):
    run, video = _package(db)
    transport = FixtureTransport(
        posts={
            TOKEN_URL: _json("token.json", TOKEN_URL),
            UPLOAD_URL: _json("insert_no_id.json", UPLOAD_URL),
        },
        gets={},
    )
    store_token = use_store(_store_for(video))
    transport_token = use_transport(transport)
    try:
        result = publish_youtube(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert result.status == "failed"
    assert result.provider_post_id is None
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "failed"
    assert stored.confirmed_at is None
    assert not any(method == "GET" for method, _url, _body in transport.calls)


def test_lost_response_is_reconciled_by_a_later_read(db, configured):
    run, video = _package(db)
    lost = FixtureTransport(
        posts={TOKEN_URL: _json("token.json", TOKEN_URL)},
        gets={},
        lose=(UPLOAD_URL,),
    )
    store_token = use_store(_store_for(video))
    lost_token = use_transport(lost)
    try:
        first = publish_youtube(db, run.id)
    finally:
        reset_transport(lost_token)
    assert first.status == "submit_unknown"
    assert first.provider_post_id is None
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "submit_unknown"
    assert stored.confirmed_at is None
    found = FixtureTransport(
        posts={TOKEN_URL: _json("token.json", TOKEN_URL)},
        gets={
            SEARCH_ROOT: _json("search.json", SEARCH_ROOT),
            LIST_ROOT: _json("list_processed.json", LIST_ROOT),
        },
    )
    found_token = use_transport(found)
    try:
        second = publish_youtube(db, run.id)
    finally:
        reset_store(store_token)
        reset_transport(found_token)
    assert second.status == "published"
    assert second.provider_post_id == "vid-123"
    db.expire_all()
    rows = list(db.scalars(select(PublishAttempt)).all())
    assert len(rows) == 1
    assert rows[0].status == "published"
    assert rows[0].confirmed_url == "https://www.youtube.com/watch?v=vid-123"
    assert not any(url.startswith("https://www.googleapis.com/upload/") for _method, url, _body in found.calls)


def test_missing_scope_writes_manual_action_required(db, configured):
    run, _video = _package(db, scopes="youtube.readonly")
    transport = _success_transport()
    token = use_transport(transport)
    try:
        result = publish_youtube(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "manual_action_required"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "manual_action_required"
    assert stored.provider_post_id is None
    assert transport.calls == []


def test_missing_account_is_manual_action_required_without_a_post(db, configured):
    run, _video = _package(db, scopes=None)
    result = publish_youtube(db, run.id)
    assert result.status == "manual_action_required"
    assert db.scalar(select(func.count()).select_from(PublishAttempt)) == 0


def test_unapproved_run_does_not_call_youtube(db, configured):
    run, _video = _package(db, approved=False)
    transport = _success_transport()
    token = use_transport(transport)
    try:
        result = publish_youtube(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "awaiting_approval"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "awaiting_approval"
    assert transport.calls == []


def test_autonomous_mode_requires_opt_in(db, configured):
    settings = load_settings(db)
    settings.mode = "autonomous"
    db.commit()
    withheld, _video = _package(db, approved=False)
    transport = _success_transport()
    token = use_transport(transport)
    try:
        skipped = publish_youtube(db, withheld.id)
        opted, opted_video = _package(db, approved=False, opt_in=NOW)
        store_token = use_store(_store_for(opted_video))
        try:
            posted = publish_youtube(db, opted.id)
        finally:
            reset_store(store_token)
    finally:
        reset_transport(token)
    assert skipped.status == "not_opted_in"
    assert posted.status == "published"
    rows = list(db.scalars(select(PublishAttempt)).all())
    assert len(rows) == 1
    assert rows[0].video_id == opted_video.id
    assert rows[0].status == "published"


def test_emergency_stop_does_not_upload(db, configured):
    run, _video = _package(db)
    settings = load_settings(db)
    settings.emergency_stop = True
    db.commit()
    transport = _success_transport()
    token = use_transport(transport)
    try:
        result = publish_youtube(db, run.id)
    finally:
        reset_transport(token)
    assert result.status == "blocked_emergency_stop"
    stored = db.scalar(select(PublishAttempt))
    assert stored is not None
    assert stored.status == "blocked_emergency_stop"
    assert transport.calls == []


def test_second_video_on_the_same_day_is_blocked(db, configured):
    first, first_video = _package(db)
    transport = _success_transport()
    store_token = use_store(_store_for(first_video))
    transport_token = use_transport(transport)
    try:
        assert publish_youtube(db, first.id).status == "published"
        second = PipelineRun(
            idempotency_key=f"daily:Asia/Kolkata:youtube-{uuid4()}",
            local_date=NOW.date(),
            status="running",
            approved_at=NOW,
        )
        db.add(second)
        db.flush()
        video = Video(run_id=second.id, master_object_key="runs/second/master.mp4", duration_ms=45_000, music_omitted=True)
        db.add(video)
        db.flush()
        db.add(PlatformCaption(video_id=video.id, platform="youtube", title="Second title", body="Second description"))
        db.commit()
        limited = publish_youtube(db, second.id)
    finally:
        reset_store(store_token)
        reset_transport(transport_token)
    assert limited.status == "blocked_limit"
    statuses = list(db.scalars(select(PublishAttempt.status)).all())
    assert sorted(statuses) == ["blocked_limit", "published"]
    uploads = [url for method, url, _body in transport.calls if method == "POST" and url == UPLOAD_URL]
    assert uploads == [UPLOAD_URL]
