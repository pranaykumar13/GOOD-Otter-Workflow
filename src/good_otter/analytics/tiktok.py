"""TikTok video.list counts. Watch rate comes only from the Business API."""

from __future__ import annotations

import json
from urllib.parse import urlencode

from good_otter.analytics.metrics import Metrics, count, decimal_value
from good_otter.settings import tiktok_client_key, tiktok_client_secret
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import Transport

API = "https://open.tiktokapis.com"
TOKEN_URL = f"{API}/v2/oauth/token/"
LIST_URL = f"{API}/v2/video/list/?fields=id,view_count,like_count,comment_count,share_count"
BUSINESS_URL = "https://business-api.tiktok.com/open_api/v1.3/business/video/list/"


def list_scope(scopes: str) -> bool:
    return "video.list" in _names(scopes)


def business_scope(scopes: str) -> bool:
    return "business.video.list" in _names(scopes)


def fetch_tiktok(
    transport: Transport,
    refresh_token: str,
    video_id: str,
    business_id: str,
    scopes: str,
) -> Metrics:
    access = _access_token(transport, refresh_token)
    metrics = _video_list(transport, access, video_id) if list_scope(scopes) else Metrics()
    if business_scope(scopes):
        try:
            metrics.retention = _watch_rate(transport, access, business_id, video_id)
        except SourceUnavailable:
            metrics.retention = None
    return metrics


def _video_list(transport: Transport, access_token: str, video_id: str) -> Metrics:
    response = transport.post(
        LIST_URL,
        json.dumps({"filters": {"video_ids": [video_id]}}).encode(),
        {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
    )
    payload = _json(response)
    videos = payload.get("data", {}).get("videos") if isinstance(payload.get("data"), dict) else None
    if not isinstance(videos, list):
        return Metrics()
    for video in videos:
        if isinstance(video, dict) and str(video.get("id")) == video_id:
            return Metrics(
                views=count(video.get("view_count")),
                likes=count(video.get("like_count")),
                comments=count(video.get("comment_count")),
                shares=count(video.get("share_count")),
            )
    return Metrics()


def _watch_rate(transport: Transport, access_token: str, business_id: str, video_id: str):
    url = BUSINESS_URL + "?" + urlencode(
        {
            "business_id": business_id,
            "fields": '["item_id","full_video_watched_rate"]',
            "filters": json.dumps({"video_ids": [video_id]}),
        }
    )
    response = transport.get(url, {"Access-Token": access_token})
    payload = _json(response)
    if payload.get("code") != 0:
        return None
    videos = payload.get("data", {}).get("videos") if isinstance(payload.get("data"), dict) else None
    if not isinstance(videos, list):
        return None
    for video in videos:
        if isinstance(video, dict) and str(video.get("item_id")) == video_id:
            return decimal_value(video.get("full_video_watched_rate"))
    return None


def _access_token(transport: Transport, refresh_token: str) -> str:
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_key": tiktok_client_key() or "",
            "client_secret": tiktok_client_secret() or "",
        }
    ).encode()
    response = transport.post(
        TOKEN_URL,
        body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    payload = _json(response)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise SourceUnavailable(TOKEN_URL)
    return access


def _json(response) -> dict:
    if response.status != 200:
        raise SourceUnavailable(response.url)
    try:
        payload = json.loads(response.body or b"null")
    except json.JSONDecodeError as exc:
        raise SourceUnavailable(response.url) from exc
    if not isinstance(payload, dict):
        raise SourceUnavailable(response.url)
    error = payload.get("error")
    if isinstance(error, dict) and error.get("code") not in {None, "ok"}:
        raise SourceUnavailable(response.url)
    return payload


def _names(scopes: str) -> set[str]:
    return {part.rsplit("/", 1)[-1] for part in scopes.replace(",", " ").split() if part}
