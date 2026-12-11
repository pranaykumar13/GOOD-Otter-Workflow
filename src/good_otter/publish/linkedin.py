"""LinkedIn Videos API and Posts API. A post is published only after the follow-up read."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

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
from good_otter.settings import linkedin_client_id, linkedin_client_secret, linkedin_configured
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import HttpResponse, Transport, get_transport

API = "https://api.linkedin.com/rest"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
LINKEDIN_VERSION = "202612"
_PERSON = re.compile(r"^urn:li:person:[A-Za-z0-9_-]{2,64}$")
_ORG = re.compile(r"^urn:li:organization:[0-9]{2,32}$")
_VIDEO = re.compile(r"^urn:li:video:[A-Za-z0-9_-]{4,128}$")
_POST = re.compile(r"^urn:li:(?:share|ugcPost):[0-9]{4,32}$")
_FAILED_VIDEO = frozenset({"PROCESSING_FAILED", "FAILED", "DELETED"})


class ResponseLost(Exception):
    """The LinkedIn request was sent and the response did not come back."""


class LinkedInRejected(Exception):
    """The provider answered, and the answer is not a confirmed post."""


class ProductNotApproved(Exception):
    """LinkedIn refused the call because the product or permission is not granted."""


@dataclass(frozen=True)
class PublishSummary:
    status: str
    provider_post_id: str | None = None


def publish_linkedin(session: Session, run_id) -> PublishSummary:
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
            PlatformCaption.platform == "linkedin",
        )
    )
    if caption is None or not caption.body.strip():
        return PublishSummary("missing_caption")
    accounts = list(
        session.scalars(select(ConnectedAccount).where(ConnectedAccount.platform == "linkedin")).all()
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
        return _reconcile(session, existing, account, caption)
    if not linkedin_configured():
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
        video_urn = _upload_video(transport, access, account.external_account_id, master)
        status = _video_status(transport, access, video_urn)
    except ProductNotApproved:
        attempt.status = "manual_action_required"
        session.flush()
        return PublishSummary("manual_action_required")
    except ResponseLost:
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown")
    except LinkedInRejected:
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed")
    if status != "AVAILABLE":
        attempt.provider_post_id = video_urn
        attempt.status = "failed" if status in _FAILED_VIDEO else "submit_unknown"
        session.flush()
        return PublishSummary(attempt.status, video_urn)
    return _publish_available(session, transport, attempt, access, account.external_account_id, caption, video_urn)


def _publish_available(
    session: Session,
    transport: Transport,
    attempt: PublishAttempt,
    access_token: str,
    owner: str,
    caption: PlatformCaption,
    video_urn: str,
) -> PublishSummary:
    try:
        post_urn = create_post(
            transport,
            access_token=access_token,
            owner=owner,
            commentary=caption.body,
            title=caption.title.strip(),
            video_urn=video_urn,
        )
    except ProductNotApproved:
        attempt.provider_post_id = video_urn
        attempt.status = "manual_action_required"
        session.flush()
        return PublishSummary("manual_action_required", video_urn)
    except ResponseLost:
        attempt.provider_post_id = video_urn
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown", video_urn)
    except LinkedInRejected:
        attempt.provider_post_id = video_urn
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed", video_urn)
    return _confirm(session, transport, attempt, access_token, post_urn)


def create_post(
    transport: Transport,
    *,
    access_token: str,
    owner: str,
    commentary: str,
    title: str,
    video_urn: str,
) -> str:
    """POST the Posts API. A URN is returned only from the provider payload or x-restli-id."""
    media: dict[str, str] = {"id": video_urn}
    if title:
        media["title"] = title
    body = {
        "author": owner,
        "commentary": commentary,
        "visibility": "PUBLIC",
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "content": {"media": media},
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    response = _send(
        transport,
        "POST",
        f"{API}/posts",
        json.dumps(body).encode(),
        access_token,
        json_body=True,
    )
    return _post_urn(response)


def _confirm(
    session: Session,
    transport: Transport,
    attempt: PublishAttempt,
    access_token: str,
    post_urn: str,
) -> PublishSummary:
    try:
        confirmed = _read_post(transport, access_token, post_urn)
    except ResponseLost:
        attempt.provider_post_id = post_urn
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown", post_urn)
    except ProductNotApproved:
        attempt.provider_post_id = post_urn
        attempt.status = "manual_action_required"
        session.flush()
        return PublishSummary("manual_action_required", post_urn)
    except LinkedInRejected:
        attempt.provider_post_id = post_urn
        attempt.confirmed_url = None
        attempt.confirmed_at = None
        attempt.status = "failed"
        session.flush()
        return PublishSummary("failed", post_urn)
    if not confirmed:
        attempt.provider_post_id = post_urn
        attempt.confirmed_url = None
        attempt.confirmed_at = None
        attempt.status = "submit_unknown"
        session.flush()
        return PublishSummary("submit_unknown", post_urn)
    return _mark_published(session, attempt, post_urn)


def _reconcile(
    session: Session,
    attempt: PublishAttempt,
    account: ConnectedAccount,
    caption: PlatformCaption,
) -> PublishSummary:
    stored = attempt.provider_post_id
    if not linkedin_configured():
        return PublishSummary(attempt.status, stored)
    refresh = _refresh_token(account)
    if refresh is None:
        return PublishSummary(attempt.status, stored)
    transport = get_transport()
    try:
        access = _access_token(transport, refresh)
    except (SourceUnavailable, LinkedInRejected, ProductNotApproved):
        return PublishSummary("submit_unknown", stored)
    if stored and _POST.fullmatch(stored):
        return _confirm(session, transport, attempt, access, stored)
    if not stored or _VIDEO.fullmatch(stored) is None:
        return PublishSummary("submit_unknown", stored)
    try:
        status = _video_status(transport, access, stored)
    except ProductNotApproved:
        attempt.status = "manual_action_required"
        session.flush()
        return PublishSummary("manual_action_required", stored)
    except (ResponseLost, LinkedInRejected):
        return PublishSummary("submit_unknown", stored)
    if status != "AVAILABLE":
        attempt.status = "failed" if status in _FAILED_VIDEO else "submit_unknown"
        session.flush()
        return PublishSummary(attempt.status, stored)
    return _publish_available(session, transport, attempt, access, account.external_account_id, caption, stored)


def _upload_video(transport: Transport, access_token: str, owner: str, master: bytes) -> str:
    started = _send(
        transport,
        "POST",
        f"{API}/videos?action=initializeUpload",
        json.dumps(
            {
                "initializeUploadRequest": {
                    "owner": owner,
                    "fileSizeBytes": len(master),
                    "uploadCaptions": False,
                    "uploadThumbnail": False,
                }
            }
        ).encode(),
        access_token,
        json_body=True,
    )
    payload = _json(started)
    value = payload.get("value")
    if not isinstance(value, dict):
        raise LinkedInRejected(started.status, "initializeUpload has no value")
    video_urn = value.get("video")
    if not isinstance(video_urn, str) or _VIDEO.fullmatch(video_urn) is None:
        raise LinkedInRejected(started.status, "initializeUpload returned no video URN")
    instructions = value.get("uploadInstructions")
    if not isinstance(instructions, list) or not instructions:
        raise LinkedInRejected(started.status, "initializeUpload returned no upload instructions")
    part_ids: list[str] = []
    for instruction in instructions:
        if not isinstance(instruction, dict):
            raise LinkedInRejected(started.status, "upload instruction is unreadable")
        upload_url = instruction.get("uploadUrl")
        first = instruction.get("firstByte")
        last = instruction.get("lastByte")
        if not isinstance(upload_url, str) or not upload_url.startswith("https://"):
            raise LinkedInRejected(started.status, "upload instruction has no URL")
        if not isinstance(first, int) or not isinstance(last, int) or first < 0 or last < first:
            raise LinkedInRejected(started.status, "upload instruction has no byte range")
        uploaded = _send(
            transport,
            "PUT",
            upload_url,
            master[first : last + 1],
            None,
            json_body=False,
        )
        if uploaded.status not in {200, 201}:
            raise LinkedInRejected(uploaded.status, "upload part was rejected")
        etag = uploaded.headers.get("etag", "").strip().strip('"')
        if not etag:
            raise LinkedInRejected(uploaded.status, "upload part returned no etag")
        part_ids.append(etag)
    upload_token = value.get("uploadToken")
    if not isinstance(upload_token, str):
        upload_token = ""
    _send(
        transport,
        "POST",
        f"{API}/videos?action=finalizeUpload",
        json.dumps(
            {
                "finalizeUploadRequest": {
                    "video": video_urn,
                    "uploadToken": upload_token,
                    "uploadedPartIds": part_ids,
                }
            }
        ).encode(),
        access_token,
        json_body=True,
    )
    return video_urn


def _video_status(transport: Transport, access_token: str, video_urn: str) -> str:
    response = _send(transport, "GET", f"{API}/videos/{quote(video_urn, safe='')}", None, access_token, json_body=False)
    payload = _json(response)
    if payload.get("id") != video_urn:
        raise LinkedInRejected(response.status, "video read returned a different id")
    status = payload.get("status")
    if not isinstance(status, str) or not status:
        raise LinkedInRejected(response.status, "video read has no status")
    return status


def _post_urn(response: HttpResponse) -> str:
    if response.status not in {200, 201}:
        raise LinkedInRejected(response.status, "posts response was rejected")
    header_id = response.headers.get("x-restli-id", "").strip()
    body_id = ""
    if response.body.strip():
        body_id_value = _json(response).get("id")
        if isinstance(body_id_value, str):
            body_id = body_id_value.strip()
    post_urn = header_id or body_id
    if _POST.fullmatch(post_urn) is None:
        raise LinkedInRejected(response.status, "posts response returned no post URN")
    return post_urn


def _read_post(transport: Transport, access_token: str, post_urn: str) -> bool:
    response = _send(transport, "GET", f"{API}/posts/{quote(post_urn, safe='')}", None, access_token, json_body=False)
    payload = _json(response)
    return payload.get("id") == post_urn


def _access_token(transport: Transport, refresh_token: str) -> str:
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": linkedin_client_id() or "",
            "client_secret": linkedin_client_secret() or "",
        }
    ).encode()
    response = _send(
        transport,
        "POST",
        TOKEN_URL,
        body,
        None,
        json_body=False,
        content_type="application/x-www-form-urlencoded",
    )
    payload = _json(response)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise LinkedInRejected(response.status, "token response has no access token")
    return access


def _send(
    transport: Transport,
    method: str,
    url: str,
    body: bytes | None,
    access_token: str | None,
    *,
    json_body: bool,
    content_type: str | None = None,
) -> HttpResponse:
    headers: dict[str, str] = {}
    if access_token and url.startswith(f"{API}/"):
        headers["Authorization"] = f"Bearer {access_token}"
        headers["LinkedIn-Version"] = LINKEDIN_VERSION
        headers["X-Restli-Protocol-Version"] = "2.0.0"
    if content_type:
        headers["Content-Type"] = content_type
    elif json_body:
        headers["Content-Type"] = "application/json"
    elif method == "PUT":
        headers["Content-Type"] = "application/octet-stream"
    try:
        if method == "GET":
            response = transport.get(url, headers)
        elif method == "PUT":
            response = transport.put(url, body or b"", headers)
        else:
            response = transport.post(url, body or b"", headers)
    except SourceUnavailable as exc:
        raise ResponseLost(url) from exc
    if response.status == 403:
        raise ProductNotApproved()
    if method == "PUT":
        return response
    if method == "POST" and url.endswith("/posts"):
        return response
    if response.status not in {200, 201}:
        raise LinkedInRejected(response.status, "rejected")
    return response


def _json(response: HttpResponse) -> dict:
    stripped = response.body.lstrip()[:1]
    if "html" in response.content_type.lower() or stripped == b"<":
        raise LinkedInRejected(response.status, "html")
    try:
        payload = json.loads(response.body or b"null")
    except json.JSONDecodeError as exc:
        raise LinkedInRejected(response.status, "not json") from exc
    if not isinstance(payload, dict):
        raise LinkedInRejected(response.status, "not an object")
    return payload


def _mark_published(session: Session, attempt: PublishAttempt, post_urn: str) -> PublishSummary:
    attempt.provider_post_id = post_urn
    attempt.confirmed_url = f"https://www.linkedin.com/feed/update/{post_urn}"
    attempt.confirmed_at = datetime.now(timezone.utc)
    attempt.status = "published"
    session.flush()
    return PublishSummary("published", post_urn)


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
        if account.token_ciphertext and _scope_matches(account.scopes, account.external_account_id):
            return account
    return None


def _scope_matches(scopes: str, owner: str) -> bool:
    names = {part.rsplit("/", 1)[-1] for part in scopes.replace(",", " ").split() if part}
    if _ORG.fullmatch(owner) and "w_organization_social" in names:
        return True
    return _PERSON.fullmatch(owner) is not None and "w_member_social" in names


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
            ConnectedAccount.platform == "linkedin",
            PipelineRun.local_date == run.local_date,
            PublishAttempt.video_id != video_id,
        )
    )
    return int(count or 0)
