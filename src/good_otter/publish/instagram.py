"""Instagram Reels content publishing. media_publish succeeds only when the payload has an id."""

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
from good_otter.settings import media_public_base_url, meta_app_id, meta_app_secret, meta_configured
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, Transport, get_transport

GRAPH = "https://graph.facebook.com/v21.0"
PROFESSIONAL = frozenset({"BUSINESS", "MEDIA_CREATOR"})
_IG_ID = re.compile(r"^[0-9]{5,32}$")
_REQUIRED_SCOPES = frozenset({"instagram_content_publish", "instagram_basic"})


class ResponseLost(Exception):
    """The publish request was sent and the response did not come back."""


class InstagramRejected(Exception):
    """The provider answered, and the answer is not a confirmed Reel."""


@dataclass(frozen=True)
class PublishSummary:
    status: str
    provider_post_id: str | None = None


def publish_instagram(session: Session, run_id) -> PublishSummary:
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
            PlatformCaption.platform == "instagram",
        )
    )
    if caption is None or not caption.body.strip():
        return PublishSummary("missing_caption")
    accounts = list(
        session.scalars(select(ConnectedAccount).where(ConnectedAccount.platform == "instagram")).all()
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
        return _reconcile(session, existing, account)
    if not meta_configured():
        return PublishSummary("blocked_missing_provider")
    media_url = _media_url(video.master_object_key)
    if media_url is None:
        return PublishSummary("missing_media_url")
    if _other_posts(session, run, video.id) >= settings.max_posts_per_platform_per_day:
        limited = _attempt(session, video.id, account.id)
        limited.status = "blocked_limit"
        session.flush()
        return PublishSummary("blocked_limit")
    try:
        get_store().get(video.master_object_key)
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
    except (SourceUnavailable, InstagramRejected):
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed")
    try:
        if not _professional(transport, access, account.external_account_id):
            attempt.status = "manual_action_required"
            session.flush()
            return PublishSummary("manual_action_required")
        if not _under_cap(transport, access, account.external_account_id):
            attempt.status = "blocked_limit"
            session.flush()
            return PublishSummary("blocked_limit")
        container_id = _create_container(
            transport,
            access_token=access,
            ig_id=account.external_account_id,
            video_url=media_url,
            caption=caption.body,
        )
        if not _container_finished(transport, access, container_id):
            attempt.status = "manual_action_required"
            session.flush()
            return PublishSummary("manual_action_required")
        media_id = publish_media(
            transport,
            access_token=access,
            ig_id=account.external_account_id,
            creation_id=container_id,
        )
    except ResponseLost:
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown")
    except InstagramRejected:
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed")
    return _confirm(session, transport, attempt, access, media_id)


def publish_media(
    transport: Transport,
    *,
    access_token: str,
    ig_id: str,
    creation_id: str,
) -> str:
    """POST media_publish. An id is returned only from the provider payload."""
    response = _post(
        transport,
        _path(f"{ig_id}/media_publish"),
        urlencode({"creation_id": creation_id}).encode(),
        access_token,
    )
    payload = _object(response)
    media_id = payload.get("id")
    if not isinstance(media_id, str) or _IG_ID.fullmatch(media_id) is None:
        raise InstagramRejected(response.status, "media_publish returned no media id")
    return media_id


def _confirm(
    session: Session,
    transport: Transport,
    attempt: PublishAttempt,
    access_token: str,
    media_id: str,
) -> PublishSummary:
    try:
        permalink = _read_media(transport, access_token, media_id)
    except ResponseLost:
        attempt.provider_post_id = media_id
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown", media_id)
    except InstagramRejected:
        attempt.provider_post_id = media_id
        attempt.confirmed_url = None
        attempt.confirmed_at = None
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed", media_id)
    if permalink is None:
        attempt.provider_post_id = media_id
        attempt.confirmed_url = None
        attempt.confirmed_at = None
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown", media_id)
    return _mark_published(session, attempt, media_id, permalink)


def _reconcile(session: Session, attempt: PublishAttempt, account: ConnectedAccount) -> PublishSummary:
    media_id = attempt.provider_post_id
    if not media_id or not meta_configured():
        return PublishSummary("submit_unknown", media_id)
    refresh = _refresh_token(account)
    if refresh is None:
        return PublishSummary("submit_unknown", media_id)
    transport = get_transport()
    try:
        access = _access_token(transport, refresh)
    except (SourceUnavailable, InstagramRejected):
        return PublishSummary("submit_unknown", media_id)
    return _confirm(session, transport, attempt, access, media_id)


def _access_token(transport: Transport, stored_token: str) -> str:
    body = urlencode(
        {
            "grant_type": "fb_exchange_token",
            "client_id": meta_app_id() or "",
            "client_secret": meta_app_secret() or "",
            "fb_exchange_token": stored_token,
        }
    ).encode()
    response = _post(transport, f"{GRAPH}/oauth/access_token", body, None)
    payload = _object(response)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise InstagramRejected(response.status, "token response has no access token")
    return access


def _professional(transport: Transport, access_token: str, ig_id: str) -> bool:
    if _IG_ID.fullmatch(ig_id) is None:
        return False
    payload = _object(_get(transport, _path(ig_id, {"fields": "id,account_type"}), access_token))
    if payload.get("id") != ig_id:
        return False
    return payload.get("account_type") in PROFESSIONAL


def _under_cap(transport: Transport, access_token: str, ig_id: str) -> bool:
    payload = _object(
        _get(
            transport,
            _path(f"{ig_id}/content_publishing_limit", {"fields": "quota_usage,config"}),
            access_token,
        )
    )
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise InstagramRejected(200, "content_publishing_limit is unreadable")
    usage = data[0].get("quota_usage")
    config = data[0].get("config")
    total = config.get("quota_total") if isinstance(config, dict) else None
    if not isinstance(usage, int) or not isinstance(total, int):
        raise InstagramRejected(200, "content_publishing_limit is unreadable")
    return usage < total


def _create_container(
    transport: Transport,
    *,
    access_token: str,
    ig_id: str,
    video_url: str,
    caption: str,
) -> str:
    body = urlencode(
        {"media_type": "REELS", "video_url": video_url, "caption": caption}
    ).encode()
    response = _post(transport, _path(f"{ig_id}/media"), body, access_token)
    payload = _object(response)
    container_id = payload.get("id")
    if not isinstance(container_id, str) or _IG_ID.fullmatch(container_id) is None:
        raise InstagramRejected(response.status, "container response has no id")
    return container_id


def _container_finished(transport: Transport, access_token: str, container_id: str) -> bool:
    payload = _object(_get(transport, _path(container_id, {"fields": "id,status_code"}), access_token))
    if "id" in payload and payload.get("id") != container_id:
        return False
    return payload.get("status_code") == "FINISHED"


def _read_media(transport: Transport, access_token: str, media_id: str) -> str | None:
    payload = _object(_get(transport, _path(media_id, {"fields": "id,permalink"}), access_token))
    if payload.get("id") != media_id:
        return None
    permalink = payload.get("permalink")
    if not isinstance(permalink, str) or not permalink.startswith("https://www.instagram.com/"):
        return None
    return permalink


def _post(transport: Transport, url: str, body: bytes, access_token: str | None) -> HttpResponse:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    try:
        return transport.post(url, body, headers)
    except SourceUnavailable as exc:
        raise ResponseLost(url) from exc


def _get(transport: Transport, url: str, access_token: str) -> HttpResponse:
    try:
        return transport.get(url, {"Authorization": f"Bearer {access_token}"})
    except SourceUnavailable as exc:
        raise ResponseLost(url) from exc


def _object(response: HttpResponse) -> dict:
    stripped = response.body.lstrip()[:1]
    if "html" in response.content_type.lower() or stripped == b"<":
        raise InstagramRejected(response.status, "html")
    try:
        payload = json.loads(response.body)
    except json.JSONDecodeError as exc:
        raise InstagramRejected(response.status, "not json") from exc
    if not isinstance(payload, dict) or response.status != 200:
        raise InstagramRejected(response.status, "rejected")
    return payload


def _path(path: str, query: dict[str, str] | None = None) -> str:
    url = f"{GRAPH}/{path}"
    if not query:
        return url
    return url + "?" + urlencode(query)


def _media_url(object_key: str) -> str | None:
    base = media_public_base_url()
    if base is None:
        return None
    return f"{base.rstrip('/')}/{object_key}"


def _mark_published(session: Session, attempt: PublishAttempt, media_id: str, permalink: str) -> PublishSummary:
    attempt.provider_post_id = media_id
    attempt.confirmed_url = permalink
    attempt.confirmed_at = datetime.now(timezone.utc)
    attempt.status = "published"
    session.flush()
    return PublishSummary("published", media_id)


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
        if _publish_scope(account.scopes) and account.token_ciphertext and _IG_ID.fullmatch(account.external_account_id):
            return account
    return None


def _publish_scope(scopes: str) -> bool:
    names = {part.rsplit("/", 1)[-1] for part in scopes.replace(",", " ").split() if part}
    return _REQUIRED_SCOPES <= names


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
    found = PublishAttempt(video_id=video_id, connected_account_id=account_id, status="pending")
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
            ConnectedAccount.platform == "instagram",
            PipelineRun.local_date == run.local_date,
            PublishAttempt.video_id != video_id,
        )
    )
    return int(count or 0)
