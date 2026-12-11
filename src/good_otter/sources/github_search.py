"""GitHub repository search. Results are search hits from the repository search API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from good_otter.settings import github_token
from good_otter.sources.errors import NotAFeed
from good_otter.sources.http import Transport
from good_otter.sources.json_body import read_json
from good_otter.sources.parse import SourceDocument
from good_otter.sources.text import plain_excerpt
from good_otter.sources.url import canonicalize

SEARCH_URL = "https://api.github.com/search/repositories"
SEARCH_LABEL = "Search result"
ADAPTER_ID = "github_search_recent"


def search_url(now: datetime) -> str:
    day = (now.astimezone(timezone.utc) - timedelta(days=7)).date().isoformat()
    query = urlencode(
        {
            "q": f"created:>={day}",
            "sort": "stars",
            "order": "desc",
            "per_page": "30",
        }
    )
    return f"{SEARCH_URL}?{query}"


def fetch_github_search(
    transport: Transport,
    *,
    now: datetime,
    since: datetime,
    limit: int,
) -> list[SourceDocument]:
    url = search_url(now)
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = read_json(ADAPTER_ID, transport.get(url, headers))
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise NotAFeed(ADAPTER_ID, url, "not a repository search result")
    documents: list[SourceDocument] = []
    for item in payload["items"]:
        if not isinstance(item, dict):
            continue
        title = item.get("full_name")
        html_url = item.get("html_url")
        identifier = item.get("id")
        if not isinstance(identifier, int):
            continue
        if not isinstance(title, str) or not title.strip():
            continue
        if not isinstance(html_url, str) or not html_url.strip():
            continue
        published_at = _created_at(item.get("created_at"))
        if published_at is not None and published_at < since:
            continue
        excerpt = plain_excerpt(item.get("description") if isinstance(item.get("description"), str) else None)
        description = SEARCH_LABEL if excerpt is None else f"{SEARCH_LABEL}: {excerpt}"
        documents.append(
            SourceDocument(
                external_id=str(identifier),
                title=title.strip(),
                canonical_url=canonicalize(html_url),
                description=description[:400],
                published_at=published_at,
                audience_count=item.get("stargazers_count")
                if isinstance(item.get("stargazers_count"), int)
                else None,
            )
        )
        if len(documents) >= limit:
            break
    return documents


def _created_at(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
