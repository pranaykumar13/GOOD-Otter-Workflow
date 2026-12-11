"""TikTok Content Posting API direct post. Published only after the status read."""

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
    TikTokConsent,
    Video,
)
from good_otter.media.store import StoreUnavailable, get_store
from good_otter.pipeline.scheduler import load_settings
from good_otter.settings import (
    media_public_base_url,
    tiktok_client_key,
    tiktok_client_secret,
    tiktok_configured,
)
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, Transport, get_transport

API = "https://open.tiktokapis.com"
TOKEN_URL = f"{API}/v2/oauth/token/"
CREATOR_URL = f"{API}/v2/post/publish/creator_info/query/"
INIT_URL = f"{API}/v2/post/publish/video/init/"
STATUS_URL = f"{API}/v2/post/publish/status/fetch/"
# This client is unaudited, so the only privacy it will send is SELF_ONLY.
_PRIVACY_SCOPE = {"SELF_ONLY": "video.publish"}
_PUBLISH_ID = re.compile(r"^v_pub_[A-Za-z0-9~._-]{8,160}$")
_POST_ID = re.compile(r"^[0-9]{15,25}$")
_USERNAME = re.compile(r"^[A-Za-z0-9._]{2,24}$")
_FAILED = frozenset({"FAILED"})
_MANUAL_CODES = frozenset(
    {
        "access_token_invalid",
        "scope_not_authorized",
        "scope_permission_missed",
        "unaudited_client_can_only_post_to_private_accounts",
        "spam_risk_too_many_posts",
        "spam_risk_user_banned_from_posting",
    }
)


class ResponseLost(Exception):
    """The TikTok request was sent and the response did not come back."""


class TikTokRejected(Exception):
    """The provider answered, and the answer is not a confirmed post."""


class PostingNotAllowed(Exception):
    """TikTok refused the call because the product, scope, or audit state does not allow it."""


@dataclass(frozen=True)
class PublishSummary:
    status: str
    provider_post_id: str | None = None
    video_url: str | None = None
    thumbnail_url: str | None = None
    caption: str | None = None


def publish_tiktok(session: Session, run_id) -> PublishSummary:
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
            PlatformCaption.platform == "tiktok",
        )
    )
    if caption is None or not caption.title.strip():
        return PublishSummary("missing_caption")
    accounts = list(
        session.scalars(select(ConnectedAccount).where(ConnectedAccount.platform == "tiktok")).all()
    )
    if settings.emergency_stop:
        return _stop(session, video, caption, accounts)
    if not accounts:
        return _done("manual_action_required", video, caption)
    if settings.mode == "approval" and run.approved_at is None:
        _mark(session, video, accounts[0], "awaiting_approval")
        return _done("awaiting_approval", video, caption)
    if settings.mode == "autonomous":
        accounts = [item for item in accounts if item.autonomous_opt_in_at is not None]
        if not accounts:
            return _done("not_opted_in", video, caption)
    consent = session.scalar(select(TikTokConsent).where(TikTokConsent.video_id == video.id))
    account = _ready(accounts, consent)
    if account is None or not _consent_allows(consent):
        _mark(session, video, accounts[0], "manual_action_required")
        return _done("manual_action_required", video, caption)
    assert consent is not None
    existing = session.scalar(
        select(PublishAttempt).where(
            PublishAttempt.video_id == video.id,
            PublishAttempt.connected_account_id == account.id,
        )
    )
    if existing is not None and existing.status == "published":
        return _done("published", video, caption, existing.provider_post_id)
    if existing is not None and existing.status == "blocked_limit":
        return _done("blocked_limit", video, caption)
    if existing is not None and existing.status in {"submit_unknown", "submitting"}:
        return _reconcile(session, existing, account, video, caption)
    if not tiktok_configured():
        return _done("blocked_missing_provider", video, caption)
    if _other_posts(session, run, video.id) >= settings.max_posts_per_platform_per_day:
        limited = _attempt(session, video.id, account.id)
        limited.status = "blocked_limit"
        session.flush()
        return _done("blocked_limit", video, caption)
    video_url = _download(video.master_object_key)
    if video_url is None:
        return _done("missing_media_url", video, caption)
    try:
        get_store().get(video.master_object_key)
    except StoreUnavailable:
        return _done("missing_master", video, caption)
    refresh = _refresh_token(account)
    if refresh is None:
        blocked = _attempt(session, video.id, account.id)
        blocked.status = "manual_action_required"
        session.flush()
        return _done("manual_action_required", video, caption)
    transport = get_transport()
    attempt = _attempt(session, video.id, account.id)
    attempt.status = "submitting"
    session.flush()
    try:
        access = _access_token(transport, refresh)
        creator = _creator(transport, access)
        if not _creator_allows(creator, consent):
            attempt.status = "manual_action_required"
            session.flush()
            return _done("manual_action_required", video, caption)
        publish_id = init_direct_post(
            transport,
            access_token=access,
            consent=consent,
            title=caption.title,
            video_url=video_url,
        )
    except PostingNotAllowed:
        attempt.status = "manual_action_required"
        session.flush()
        return _done("manual_action_required", video, caption)
    except ResponseLost:
        attempt.status = "submit_unknown"
        session.flush()
        return _done("submit_unknown", video, caption)
    except TikTokRejected:
        attempt.status = "failed"
        session.flush()
        return _done("failed", video, caption)
    return _confirm(session, transport, attempt, access, creator["creator_username"], publish_id, video, caption)


def init_direct_post(
    transport: Transport,
    *,
    access_token: str,
    consent: TikTokConsent,
    title: str,
    video_url: str,
) -> str:
    """POST video/init. A publish id is returned only from the provider payload."""
    privacy = consent.privacy_level
    if privacy != "SELF_ONLY" or consent.allow_comment is None or consent.allow_duet is None:
        raise TikTokRejected("consent")
    if consent.allow_stitch is None or consent.brand_organic is None or consent.brand_content is None:
        raise TikTokRejected("consent")
    body = {
        "post_info": {
            "title": title,
            "privacy_level": privacy,
            "disable_comment": not consent.allow_comment,
            "disable_duet": not consent.allow_duet,
            "disable_stitch": not consent.allow_stitch,
            "brand_content_toggle": consent.brand_content,
            "brand_organic_toggle": consent.brand_organic,
        },
        "source_info": {"source": "PULL_FROM_URL", "video_url": video_url},
    }
    data = _data(_send(transport, INIT_URL, json.dumps(body).encode(), access_token))
    publish_id = data.get("publish_id")
    if not isinstance(publish_id, str) or _PUBLISH_ID.fullmatch(publish_id) is None:
        raise TikTokRejected(INIT_URL)
    return publish_id


def _confirm(
    session: Session,
    transport: Transport,
    attempt: PublishAttempt,
    access_token: str,
    username: str,
    publish_id: str,
    video: Video,
    caption: PlatformCaption,
) -> PublishSummary:
    attempt.provider_post_id = publish_id
    session.flush()
    try:
        data = _data(
            _send(transport, STATUS_URL, json.dumps({"publish_id": publish_id}).encode(), access_token)
        )
    except ResponseLost:
        attempt.status = "submit_unknown"
        session.flush()
        return _done("submit_unknown", video, caption, publish_id)
    except PostingNotAllowed:
        attempt.status = "manual_action_required"
        session.flush()
        return _done("manual_action_required", video, caption, publish_id)
    except TikTokRejected:
        attempt.status = "failed"
        session.flush()
        return _done("failed", video, caption, publish_id)
    post_id = _post_id(data)
    if data.get("status") == "PUBLISH_COMPLETE" and post_id is not None and _USERNAME.fullmatch(username):
        return _mark_published(session, attempt, post_id, username, video, caption)
    attempt.confirmed_url = None
    attempt.confirmed_at = None
    attempt.status = "failed" if data.get("status") in _FAILED else "submit_unknown"
    session.flush()
    return _done(attempt.status, video, caption, publish_id)


def _reconcile(
    session: Session,
    attempt: PublishAttempt,
    account: ConnectedAccount,
    video: Video,
    caption: PlatformCaption,
) -> PublishSummary:
    stored = attempt.provider_post_id
    if not stored or _PUBLISH_ID.fullmatch(stored) is None or not tiktok_configured():
        return _done(attempt.status if attempt.status == "submit_unknown" else "submit_unknown", video, caption, stored)
    refresh = _refresh_token(account)
    if refresh is None:
        return _done("submit_unknown", video, caption, stored)
    transport = get_transport()
    try:
        access = _access_token(transport, refresh)
        creator = _creator(transport, access)
    except (TikTokRejected, PostingNotAllowed, ResponseLost):
        return _done("submit_unknown", video, caption, stored)
    username = creator.get("creator_username")
    if not isinstance(username, str):
        return _done("submit_unknown", video, caption, stored)
    return _confirm(session, transport, attempt, access, username, stored, video, caption)


def _creator(transport: Transport, access_token: str) -> dict:
    try:
        response = _send(transport, CREATOR_URL, b"{}", access_token)
    except ResponseLost as exc:
        raise TikTokRejected(CREATOR_URL) from exc
    return _data(response)


def _creator_allows(creator: dict, consent: TikTokConsent) -> bool:
    options = creator.get("privacy_level_options")
    username = creator.get("creator_username")
    if not isinstance(options, list) or consent.privacy_level not in options:
        return False
    if not isinstance(username, str) or _USERNAME.fullmatch(username) is None:
        return False
    if consent.allow_comment and creator.get("comment_disabled") is True:
        return False
    if consent.allow_duet and creator.get("duet_disabled") is True:
        return False
    if consent.allow_stitch and creator.get("stitch_disabled") is True:
        return False
    return True


def _post_id(data: dict) -> str | None:
    raw = data.get("publicaly_available_post_id")
    if not isinstance(raw, list) or not raw:
        return None
    first = raw[0]
    if isinstance(first, bool) or not isinstance(first, (str, int)):
        return None
    text = str(first).strip()
    if _POST_ID.fullmatch(text) is None:
        return None
    return text


def _access_token(transport: Transport, refresh_token: str) -> str:
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_key": tiktok_client_key() or "",
            "client_secret": tiktok_client_secret() or "",
        }
    ).encode()
    try:
        response = transport.post(
            TOKEN_URL,
            body,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
    except SourceUnavailable as exc:
        raise TikTokRejected(TOKEN_URL) from exc
    if response.status not in {200, 201}:
        raise TikTokRejected(TOKEN_URL)
    try:
        payload = json.loads(response.body or b"null")
    except json.JSONDecodeError as exc:
        raise TikTokRejected(TOKEN_URL) from exc
    if not isinstance(payload, dict):
        raise TikTokRejected(TOKEN_URL)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise TikTokRejected(TOKEN_URL)
    return access


def _send(transport: Transport, url: str, body: bytes, access_token: str) -> HttpResponse:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    try:
        response = transport.post(url, body, headers)
    except SourceUnavailable as exc:
        raise ResponseLost(url) from exc
    return response


def _data(response: HttpResponse) -> dict:
    if response.status in {401, 403}:
        raise PostingNotAllowed()
    if response.status not in {200, 201}:
        raise TikTokRejected(response.status)
    stripped = response.body.lstrip()[:1]
    if "html" in response.content_type.lower() or stripped == b"<":
        raise TikTokRejected(response.status)
    try:
        payload = json.loads(response.body or b"null")
    except json.JSONDecodeError as exc:
        raise TikTokRejected(response.status) from exc
    if not isinstance(payload, dict):
        raise TikTokRejected(response.status)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if code in _MANUAL_CODES:
        raise PostingNotAllowed()
    if code != "ok":
        raise TikTokRejected(response.status)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise TikTokRejected(response.status)
    return data


def _mark_published(
    session: Session,
    attempt: PublishAttempt,
    post_id: str,
    username: str,
    video: Video,
    caption: PlatformCaption,
) -> PublishSummary:
    attempt.provider_post_id = post_id
    attempt.confirmed_url = f"https://www.tiktok.com/@{username}/video/{post_id}"
    attempt.confirmed_at = datetime.now(timezone.utc)
    attempt.status = "published"
    session.flush()
    return _done("published", video, caption, post_id)


def _download(object_key: str | None) -> str | None:
    base = media_public_base_url()
    if not object_key or not base:
        return None
    return f"{base.rstrip('/')}/{object_key}"


def _done(
    status: str,
    video: Video,
    caption: PlatformCaption,
    provider_post_id: str | None = None,
) -> PublishSummary:
    return PublishSummary(
        status,
        provider_post_id,
        _download(video.master_object_key),
        _download(video.thumbnail_object_key),
        caption.title,
    )


def _stop(
    session: Session,
    video: Video,
    caption: PlatformCaption,
    accounts: list[ConnectedAccount],
) -> PublishSummary:
    if not accounts:
        return _done("blocked_emergency_stop", video, caption)
    attempt = _attempt(session, video.id, accounts[0].id)
    if attempt.status == "submit_unknown":
        return _done("submit_unknown", video, caption, attempt.provider_post_id)
    attempt.status = "blocked_emergency_stop"
    session.flush()
    return _done("blocked_emergency_stop", video, caption)


def _consent_allows(consent: TikTokConsent | None) -> bool:
    if consent is None or consent.privacy_level != "SELF_ONLY":
        return False
    if consent.allow_comment is None or consent.allow_duet is None or consent.allow_stitch is None:
        return False
    if consent.brand_organic is None or consent.brand_content is None:
        return False
    return consent.music_confirmation_accepted is True


def _ready(accounts: list[ConnectedAccount], consent: TikTokConsent | None) -> ConnectedAccount | None:
    privacy = consent.privacy_level if consent is not None else None
    for account in accounts:
        if account.token_ciphertext and privacy and _scope_allows(account.scopes, privacy):
            return account
    return None


def _scope_allows(scopes: str, privacy: str) -> bool:
    required = _PRIVACY_SCOPE.get(privacy)
    if required is None:
        return False
    names = {part.rsplit("/", 1)[-1] for part in scopes.replace(",", " ").split() if part}
    return required in names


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
            ConnectedAccount.platform == "tiktok",
            PipelineRun.local_date == run.local_date,
            PublishAttempt.video_id != video_id,
        )
    )
    return int(count or 0)
