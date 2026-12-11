"""Reddit official OAuth Data API. Listings come from oauth.reddit.com only."""

from __future__ import annotations

import base64
import re
from datetime import datetime, timezone
from urllib.parse import urlencode

from good_otter.settings import reddit_credentials
from good_otter.sources.errors import NotAFeed
from good_otter.sources.http import Transport
from good_otter.sources.json_body import read_json
from good_otter.sources.parse import SourceDocument
from good_otter.sources.url import canonicalize

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
LISTING_ROOT = "https://oauth.reddit.com"
ADAPTER_ID = "reddit_tech"
TECH_SUBREDDITS = (
    "programming",
    "MachineLearning",
    "devops",
    "dataengineering",
    "aws",
    "netsec",
)
_SUBREDDIT = re.compile(r"^[A-Za-z0-9_]{2,21}$")


def fetch_reddit(
    transport: Transport,
    *,
    since: datetime,
    limit: int,
    subreddits: tuple[str, ...] = TECH_SUBREDDITS,
) -> list[SourceDocument]:
    credentials = reddit_credentials()
    if credentials is None:
        raise NotAFeed(ADAPTER_ID, TOKEN_URL, "missing credentials")
    client_id, client_secret, refresh_token = credentials
    access_token = _access_token(transport, client_id, client_secret, refresh_token)
    documents: list[SourceDocument] = []
    for name in subreddits:
        if len(documents) >= limit:
            break
        if _SUBREDDIT.fullmatch(name) is None:
            continue
        url = f"{LISTING_ROOT}/r/{name}/new?limit=10&raw_json=1"
        payload = read_json(
            ADAPTER_ID,
            transport.get(url, {"Authorization": f"bearer {access_token}"}),
        )
        documents.extend(_listing(payload, url, since=since))
    return documents[:limit]


def _access_token(
    transport: Transport,
    client_id: str,
    client_secret: str,
    refresh_token: str,
) -> str:
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode("ascii")
    body = urlencode(
        {"grant_type": "refresh_token", "refresh_token": refresh_token}
    ).encode()
    payload = read_json(
        ADAPTER_ID,
        transport.post(
            TOKEN_URL,
            body,
            {
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        ),
    )
    if not isinstance(payload, dict):
        raise NotAFeed(ADAPTER_ID, TOKEN_URL, "not a token response")
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise NotAFeed(ADAPTER_ID, TOKEN_URL, "not a token response")
    return token


def _listing(payload: object, url: str, *, since: datetime) -> list[SourceDocument]:
    if not isinstance(payload, dict):
        raise NotAFeed(ADAPTER_ID, url, "not a listing")
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("children"), list):
        raise NotAFeed(ADAPTER_ID, url, "not a listing")
    documents: list[SourceDocument] = []
    for child in data["children"]:
        if not isinstance(child, dict) or not isinstance(child.get("data"), dict):
            continue
        post = child["data"]
        if post.get("stickied") is True:
            continue
        title = post.get("title")
        link = post.get("url")
        if not isinstance(title, str) or not title.strip():
            continue
        if not isinstance(link, str) or not link.strip():
            continue
        published_at = _created(post.get("created_utc"))
        if published_at is not None and published_at < since:
            continue
        external_id = post.get("name") if isinstance(post.get("name"), str) else post.get("id")
        if not isinstance(external_id, str) or not external_id:
            continue
        documents.append(
            SourceDocument(
                external_id=external_id,
                title=title.strip(),
                canonical_url=canonicalize(link),
                description=None,
                published_at=published_at,
                audience_count=post.get("score") if isinstance(post.get("score"), int) else None,
            )
        )
    return documents


def _created(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)
