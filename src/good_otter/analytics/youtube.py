"""YouTube Data API statistics, plus YouTube Analytics when that scope is granted."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import urlencode

from good_otter.analytics.metrics import Metrics, count, decimal_value
from good_otter.settings import youtube_client_id, youtube_client_secret
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import Transport

TOKEN_URL = "https://oauth2.googleapis.com/token"
LIST_URL = "https://www.googleapis.com/youtube/v3/videos"
ANALYTICS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
_ANALYTICS_SCOPE = "yt-analytics.readonly"


def analytics_scope(scopes: str) -> bool:
    names = {part.rsplit("/", 1)[-1] for part in scopes.replace(",", " ").split() if part}
    return _ANALYTICS_SCOPE in names


def fetch_youtube(transport: Transport, refresh_token: str, video_id: str, scopes: str) -> Metrics:
    access = _access_token(transport, refresh_token)
    metrics = _statistics(transport, access, video_id)
    if not analytics_scope(scopes):
        return metrics
    try:
        shares, retention = _analytics(transport, access, video_id)
    except SourceUnavailable:
        return metrics
    metrics.shares = shares
    metrics.retention = retention
    return metrics


def _access_token(transport: Transport, refresh_token: str) -> str:
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": youtube_client_id() or "",
            "client_secret": youtube_client_secret() or "",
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


def _statistics(transport: Transport, access_token: str, video_id: str) -> Metrics:
    url = LIST_URL + "?" + urlencode({"part": "statistics", "id": video_id})
    payload = _json(transport.get(url, {"Authorization": f"Bearer {access_token}"}))
    items = payload.get("items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return Metrics()
    if items[0].get("id") != video_id:
        return Metrics()
    statistics = items[0].get("statistics")
    if not isinstance(statistics, dict):
        return Metrics()
    return Metrics(
        views=count(statistics.get("viewCount")),
        likes=count(statistics.get("likeCount")),
        comments=count(statistics.get("commentCount")),
    )


def _analytics(transport: Transport, access_token: str, video_id: str) -> tuple[int | None, object]:
    end = datetime.now(timezone.utc).date().isoformat()
    url = ANALYTICS_URL + "?" + urlencode(
        {
            "ids": "channel==MINE",
            "startDate": "2020-01-01",
            "endDate": end,
            "metrics": "shares,averageViewPercentage,audienceWatchRatio",
            "filters": f"video=={video_id}",
        }
    )
    payload = _json(transport.get(url, {"Authorization": f"Bearer {access_token}"}))
    headers = payload.get("columnHeaders")
    rows = payload.get("rows")
    if not isinstance(headers, list) or not isinstance(rows, list) or not rows:
        return None, None
    names = [item.get("name") for item in headers if isinstance(item, dict)]
    row = rows[0]
    if not isinstance(row, list):
        return None, None
    values = {name: row[index] for index, name in enumerate(names) if index < len(row)}
    return count(values.get("shares")), decimal_value(values.get("averageViewPercentage"))


def _json(response) -> dict:
    if response.status != 200:
        raise SourceUnavailable(response.url)
    try:
        payload = json.loads(response.body or b"null")
    except json.JSONDecodeError as exc:
        raise SourceUnavailable(response.url) from exc
    if not isinstance(payload, dict):
        raise SourceUnavailable(response.url)
    return payload
