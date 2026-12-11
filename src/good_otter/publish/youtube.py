"""YouTube Data API upload. videos.insert succeeds only when the payload has a video id."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from good_otter.crypto import decrypt_token
from good_otter.db.models import (
    ConnectedAccount,
    PipelineRun,
    PlatformCaption,
    PublishAttempt,
    Video,
)
from good_otter.media.store import StoreUnavailable, get_store
from good_otter.pipeline.scheduler import load_settings
from good_otter.settings import youtube_client_id, youtube_client_secret, youtube_configured
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, Transport, get_transport

INSERT_METHOD = "videos.insert"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos?" + urlencode(
    {"part": "snippet,status", "uploadType": "multipart"}
)
LIST_URL = "https://www.googleapis.com/youtube/v3/videos"
SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
CONFIRMED_STATUSES = frozenset({"uploaded", "processed"})
FAILED_STATUSES = frozenset({"failed", "rejected", "deleted"})
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_BOUNDARY = "goodotter"


class ResponseLost(Exception):
    """The upload request was sent and the response did not come back."""


class YouTubeRejected(Exception):
    """The provider answered, and the answer is not a confirmed upload."""


@dataclass(frozen=True)
class PublishSummary:
    status: str
    provider_post_id: str | None = None


def publish_youtube(session: Session, run_id) -> PublishSummary:
    run = session.get(PipelineRun, run_id)
    if run is None:
        return PublishSummary("run_not_found")
    settings = load_settings(session)
    video = session.scalar(select(Video).where(Video.run_id == run.id))
    if video is None or not video.master_object_key:
        return PublishSummary("missing_master")
    caption = session.scalar(
        select(PlatformCaption).where(
            PlatformCaption.video_id == video.id,
            PlatformCaption.platform == "youtube",
        )
    )
    if caption is None or not caption.title.strip() or not caption.body.strip():
        return PublishSummary("missing_caption")
    accounts = list(
        session.scalars(select(ConnectedAccount).where(ConnectedAccount.platform == "youtube")).all()
    )
    if settings.emergency_stop:
        return _stop(session, video, accounts)
    if not accounts:
        return PublishSummary("manual_action_required")
    if settings.mode == "approval" and run.approved_at is None:
        _mark(session, video, accounts[0], "awaiting_approval")
        return PublishSummary("awaiting_approval")
    if settings.mode == "autonomous":
        accounts = [item for item in accounts if item.autonomous_opt_in_at is not None]
        if not accounts:
            return PublishSummary("not_opted_in")
    account = _ready(accounts)
    if account is None:
        _mark(session, video, accounts[0], "manual_action_required")
        return PublishSummary("manual_action_required")
    existing = session.scalar(
        select(PublishAttempt).where(
            PublishAttempt.video_id == video.id,
            PublishAttempt.connected_account_id == account.id,
        )
    )
    if existing is not None and existing.status == "published":
        return PublishSummary("published", existing.provider_post_id)
    if existing is not None and existing.status == "blocked_limit":
        return PublishSummary("blocked_limit")
    if existing is not None and existing.status in {"submit_unknown", "submitting"}:
        return _reconcile(session, existing, account, caption.title)
    if not youtube_configured():
        return PublishSummary("blocked_missing_provider")
    if _other_posts(session, run, video.id) >= settings.max_posts_per_platform_per_day:
        limited = _attempt(session, video.id, account.id)
        limited.status = "blocked_limit"
        session.flush()
        return PublishSummary("blocked_limit")
    try:
        master = get_store().get(video.master_object_key)
    except StoreUnavailable:
        return PublishSummary("missing_master")
    refresh = _refresh_token(account)
    if refresh is None:
        blocked = _attempt(session, video.id, account.id)
        blocked.status = "manual_action_required"
        session.flush()
        return PublishSummary("manual_action_required")
    transport = get_transport()
    attempt = _attempt(session, video.id, account.id)
    attempt.status = "submitting"
    session.flush()
    try:
        access = _access_token(transport, refresh)
    except (SourceUnavailable, YouTubeRejected):
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed")
    try:
        video_id = insert_video(
            transport,
            access_token=access,
            title=caption.title,
            description=caption.body,
            video=master,
        )
    except ResponseLost:
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown")
    except YouTubeRejected:
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed")
    return _confirm(session, transport, attempt, access, video_id)


def insert_video(
    transport: Transport,
    *,
    access_token: str,
    title: str,
    description: str,
    video: bytes,
) -> str:
    """POST videos.insert. An id is returned only from the provider payload."""
    metadata = {
        "snippet": {"title": title, "description": description, "categoryId": "28"},
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    encoded = json.dumps(metadata).encode()
    body = b"".join(
        [
            f"--{_BOUNDARY}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(),
            encoded,
            b"\r\n",
            f"--{_BOUNDARY}\r\nContent-Type: video/mp4\r\n\r\n".encode(),
            video,
            b"\r\n",
            f"--{_BOUNDARY}--\r\n".encode(),
        ]
    )
    try:
        response = transport.post(
            UPLOAD_URL,
            body,
            {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": f"multipart/related; boundary={_BOUNDARY}",
            },
        )
    except SourceUnavailable as exc:
        raise ResponseLost(UPLOAD_URL) from exc
    payload = _object(response)
    video_id = payload.get("id")
    if not isinstance(video_id, str) or _VIDEO_ID.fullmatch(video_id) is None:
        raise YouTubeRejected(response.status, f"{INSERT_METHOD} returned no video id")
    return video_id


def _confirm(
    session: Session,
    transport: Transport,
    attempt: PublishAttempt,
    access_token: str,
    video_id: str,
) -> PublishSummary:
    try:
        listed = _upload_status(transport, access_token=access_token, video_id=video_id)
    except ResponseLost:
        attempt.provider_post_id = video_id
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown", video_id)
    except YouTubeRejected:
        attempt.provider_post_id = video_id
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed", video_id)
    if listed in CONFIRMED_STATUSES:
        return _mark_published(session, attempt, video_id)
    attempt.provider_post_id = video_id
    attempt.confirmed_url = None
    attempt.confirmed_at = None
    attempt.status = "failed" if listed in FAILED_STATUSES else "submit_unknown"
    session.flush()
    return PublishSummary(attempt.status, video_id)


def _reconcile(
    session: Session,
    attempt: PublishAttempt,
    account: ConnectedAccount,
    title: str,
) -> PublishSummary:
    if not youtube_configured():
        return PublishSummary(attempt.status, attempt.provider_post_id)
    refresh = _refresh_token(account)
    if refresh is None:
        return PublishSummary(attempt.status, attempt.provider_post_id)
    transport = get_transport()
    try:
        access = _access_token(transport, refresh)
    except (SourceUnavailable, YouTubeRejected):
        return PublishSummary("submit_unknown", attempt.provider_post_id)
    video_id = attempt.provider_post_id
    if not video_id:
        try:
            video_id = _find_upload(transport, access_token=access, title=title)
        except (ResponseLost, YouTubeRejected):
            attempt.status = "submit_unknown"
            session.flush()
            return PublishSummary("submit_unknown")
        if video_id is None:
            attempt.status = "submit_unknown"
            session.flush()
            return PublishSummary("submit_unknown")
    return _confirm(session, transport, attempt, access, video_id)


def _access_token(transport: Transport, refresh_token: str) -> str:
    client_id = youtube_client_id() or ""
    client_secret = youtube_client_secret() or ""
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        }
    ).encode()
    response = transport.post(
        TOKEN_URL,
        body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    payload = _object(response)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise YouTubeRejected(response.status, "token response has no access token")
    return access


def _upload_status(transport: Transport, *, access_token: str, video_id: str) -> str | None:
    url = LIST_URL + "?" + urlencode({"part": "status", "id": video_id})
    try:
        response = transport.get(url, {"Authorization": f"Bearer {access_token}"})
    except SourceUnavailable as exc:
        raise ResponseLost(url) from exc
    payload = _object(response)
    items = payload.get("items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return None
    item = items[0]
    if item.get("id") != video_id:
        return None
    status = item.get("status")
    if not isinstance(status, dict):
        return None
    value = status.get("uploadStatus")
    if not isinstance(value, str):
        return None
    return value


def _find_upload(transport: Transport, *, access_token: str, title: str) -> str | None:
    url = SEARCH_URL + "?" + urlencode(
        {"part": "snippet", "forMine": "true", "type": "video", "maxResults": "5", "q": title}
    )
    try:
        response = transport.get(url, {"Authorization": f"Bearer {access_token}"})
    except SourceUnavailable as exc:
        raise ResponseLost(url) from exc
    payload = _object(response)
    items = payload.get("items")
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        snippet = item.get("snippet")
        identity = item.get("id")
        if not isinstance(snippet, dict) or not isinstance(identity, dict):
            continue
        if snippet.get("title") != title:
            continue
        found = identity.get("videoId")
        if isinstance(found, str) and _VIDEO_ID.fullmatch(found):
            return found
    return None


def _object(response: HttpResponse) -> dict:
    stripped = response.body.lstrip()[:1]
    if "html" in response.content_type.lower() or stripped == b"<":
        raise YouTubeRejected(response.status, "html")
    try:
        payload = json.loads(response.body)
    except json.JSONDecodeError as exc:
        raise YouTubeRejected(response.status, "not json") from exc
    if not isinstance(payload, dict) or response.status != 200:
        raise YouTubeRejected(response.status, "rejected")
    return payload


def _mark_published(session: Session, attempt: PublishAttempt, video_id: str) -> PublishSummary:
    attempt.provider_post_id = video_id
    attempt.confirmed_url = f"https://www.youtube.com/watch?v={video_id}"
    attempt.confirmed_at = datetime.now(timezone.utc)
    attempt.status = "published"
    session.flush()
    return PublishSummary("published", video_id)


def _stop(session: Session, video: Video, accounts: list[ConnectedAccount]) -> PublishSummary:
    if not accounts:
        return PublishSummary("blocked_emergency_stop")
    attempt = _attempt(session, video.id, accounts[0].id)
    if attempt.status == "submit_unknown":
        return PublishSummary("submit_unknown", attempt.provider_post_id)
    attempt.status = "blocked_emergency_stop"
    session.flush()
    return PublishSummary("blocked_emergency_stop")


def _ready(accounts: list[ConnectedAccount]) -> ConnectedAccount | None:
    for account in accounts:
        if _upload_scope(account.scopes) and account.token_ciphertext:
            return account
    return None


def _upload_scope(scopes: str) -> bool:
    parts = scopes.replace(",", " ").split()
    return any(part == "youtube.upload" or part.endswith("/youtube.upload") for part in parts)


def _refresh_token(account: ConnectedAccount) -> str | None:
    if not account.token_ciphertext:
        return None
    try:
        return decrypt_token(account.token_ciphertext)
    except Exception:
        return None


def _mark(session: Session, video: Video, account: ConnectedAccount, status: str) -> None:
    attempt = _attempt(session, video.id, account.id)
    if attempt.status == "published":
        return
    attempt.status = status
    session.flush()


def _attempt(session: Session, video_id, account_id) -> PublishAttempt:
    found = session.scalar(
        select(PublishAttempt).where(
            PublishAttempt.video_id == video_id,
            PublishAttempt.connected_account_id == account_id,
        )
    )
    if found is not None:
        return found
    found = PublishAttempt(
        video_id=video_id,
        connected_account_id=account_id,
        status="pending",
    )
    session.add(found)
    session.flush()
    return found


def _other_posts(session: Session, run: PipelineRun, video_id) -> int:
    count = session.scalar(
        select(func.count())
        .select_from(PublishAttempt)
        .join(ConnectedAccount, PublishAttempt.connected_account_id == ConnectedAccount.id)
        .join(Video, PublishAttempt.video_id == Video.id)
        .join(PipelineRun, Video.run_id == PipelineRun.id)
        .where(
            ConnectedAccount.platform == "youtube",
            PipelineRun.local_date == run.local_date,
            PublishAttempt.video_id != video_id,
        )
    )
    return int(count or 0)
