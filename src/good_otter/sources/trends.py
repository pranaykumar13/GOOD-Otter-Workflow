"""Official Google Trends API alpha. There is no unofficial client in this module."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from good_otter.settings import google_trends_credentials
from good_otter.sources.errors import NotAFeed, SourceUnavailable
from good_otter.sources.http import Transport
from good_otter.sources.json_body import read_json
from good_otter.sources.parse import SourceDocument

FETCH_URL = "https://searchtrends.googleapis.com/v1alpha:fetchTimeSeries"
ADAPTER_ID = "search_trends"
DEFAULT_TERMS = ("large language model", "apache spark", "kubernetes")
_OPERATION = re.compile(r"^v1alpha\.[A-Za-z0-9-]+$")


def fetch_search_trends(
    transport: Transport,
    *,
    now: datetime,
    terms: tuple[str, ...] = DEFAULT_TERMS,
) -> list[SourceDocument]:
    credentials = google_trends_credentials()
    if credentials is None:
        raise NotAFeed(ADAPTER_ID, FETCH_URL, "missing credentials")
    access_token, project_id = credentials
    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-goog-user-project": project_id,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    current = now.astimezone(timezone.utc)
    end = current - timedelta(days=2)
    start = end - timedelta(days=7)
    documents: list[SourceDocument] = []
    for term in terms:
        operation = _start(transport, headers, term, start, end)
        point = _latest_point(transport, headers, operation)
        if point is None:
            continue
        published_at, scaled = point
        documents.append(
            SourceDocument(
                external_id=term,
                title=term,
                canonical_url=f"https://trends.google.com/trends/explore?q={quote(term)}&geo=US",
                description=f"Scaled search interest {scaled}",
                published_at=published_at,
                audience_count=scaled,
            )
        )
    return documents


def _start(
    transport: Transport,
    headers: dict[str, str],
    term: str,
    start: datetime,
    end: datetime,
) -> str:
    body = json.dumps(
        {
            "spec": {
                "expression": {"terms": [{"value": term, "type": "BROAD"}]},
                "geo": {"type": "GEO_TYPE_COUNTRY_OR_REGION", "code": "US"},
                "timeRange": {
                    "startTime": {"seconds": int(start.timestamp())},
                    "endTime": {"seconds": int(end.timestamp())},
                },
                "timeResolution": "DAY",
            }
        }
    ).encode()
    payload = read_json(ADAPTER_ID, transport.post(FETCH_URL, body, headers))
    if not isinstance(payload, dict):
        raise NotAFeed(ADAPTER_ID, FETCH_URL, "not an operation")
    name = payload.get("name")
    if not isinstance(name, str) or _OPERATION.fullmatch(name) is None:
        raise NotAFeed(ADAPTER_ID, FETCH_URL, "not an operation")
    return name


def _latest_point(
    transport: Transport,
    headers: dict[str, str],
    name: str,
) -> tuple[datetime, int] | None:
    url = f"https://searchtrends.googleapis.com/v1alpha/operations/{name}"
    payload = read_json(ADAPTER_ID, transport.get(url, headers))
    if not isinstance(payload, dict):
        raise NotAFeed(ADAPTER_ID, url, "not a time series")
    if payload.get("done") is False:
        raise SourceUnavailable(url)
    latest: tuple[datetime, int] | None = None
    for point in _points(payload):
        parsed = _point(point)
        if parsed is None:
            continue
        if latest is None or parsed[0] >= latest[0]:
            latest = parsed
    return latest


def _points(value: object) -> list[object]:
    if isinstance(value, dict):
        points = value.get("points")
        if isinstance(points, list):
            return points
        for child in value.values():
            found = _points(child)
            if found:
                return found
    if isinstance(value, list):
        for child in value:
            found = _points(child)
            if found:
                return found
    return []


def _point(value: object) -> tuple[datetime, int] | None:
    if not isinstance(value, dict):
        return None
    scaled = value.get("scaledSearchInterest", value.get("scaled_search_interest"))
    if isinstance(scaled, bool) or not isinstance(scaled, (int, float)):
        return None
    time_range = value.get("timeRange", value.get("time_range"))
    if not isinstance(time_range, dict):
        return None
    published_at = _time(time_range.get("endTime", time_range.get("end_time")))
    if published_at is None:
        return None
    return published_at, int(scaled)


def _time(value: object) -> datetime | None:
    if isinstance(value, str) and value:
        text = value[:10] if len(value) >= 10 and value[4] == "-" else value
        try:
            if len(text) == 10:
                return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    if isinstance(value, dict) and isinstance(value.get("seconds"), int):
        return datetime.fromtimestamp(value["seconds"], tz=timezone.utc)
    return None
