"""Hacker News Firebase API. Story URLs may leave the API host. HTML is not a story list."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from good_otter.sources.errors import NotAFeed
from good_otter.sources.http import Transport
from good_otter.sources.parse import SourceDocument, looks_like_html
from good_otter.sources.url import canonicalize

API_ROOT = "https://hacker-news.firebaseio.com/v0"
LISTS = ("topstories", "beststories")


def fetch_hacker_news(
    transport: Transport,
    *,
    since: datetime,
    limit: int,
) -> list[SourceDocument]:
    identifiers: list[int] = []
    for name in LISTS:
        url = f"{API_ROOT}/{name}.json"
        response = transport.get(url)
        if response.status != 200 or looks_like_html(response):
            raise NotAFeed("hacker_news", url, "not json")
        try:
            payload = json.loads(response.body)
        except json.JSONDecodeError as exc:
            raise NotAFeed("hacker_news", url, "not json") from exc
        if not isinstance(payload, list):
            raise NotAFeed("hacker_news", url, "not a story list")
        for value in payload:
            if isinstance(value, int) and value not in identifiers:
                identifiers.append(value)
            if len(identifiers) >= limit:
                break
        if len(identifiers) >= limit:
            break

    documents: list[SourceDocument] = []
    for item_id in identifiers[:limit]:
        url = f"{API_ROOT}/item/{item_id}.json"
        response = transport.get(url)
        if response.status != 200 or looks_like_html(response):
            raise NotAFeed("hacker_news", url, "not json")
        try:
            item = json.loads(response.body)
        except json.JSONDecodeError as exc:
            raise NotAFeed("hacker_news", url, "not json") from exc
        if not isinstance(item, dict) or item.get("type") != "story":
            continue
        if item.get("deleted") or item.get("dead"):
            continue
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        published = _time(item.get("time"))
        if published is not None and published < since:
            continue
        story_url = item.get("url")
        if isinstance(story_url, str) and story_url.strip():
            canonical = canonicalize(story_url)
        else:
            canonical = canonicalize(f"https://news.ycombinator.com/item?id={item_id}")
        score = item.get("score")
        documents.append(
            SourceDocument(
                external_id=str(item_id),
                title=title.strip(),
                canonical_url=canonical,
                description=None,
                published_at=published,
                audience_count=score if isinstance(score, int) else None,
            )
        )
    return documents


def _time(value: object) -> datetime | None:
    if not isinstance(value, int):
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)
