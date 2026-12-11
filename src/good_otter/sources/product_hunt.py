"""Product Hunt official GraphQL API. Called only after commercial-use permission."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from good_otter.settings import product_hunt_credentials
from good_otter.sources.errors import NotAFeed
from good_otter.sources.http import Transport
from good_otter.sources.json_body import read_json
from good_otter.sources.parse import SourceDocument
from good_otter.sources.text import plain_excerpt
from good_otter.sources.url import canonicalize

TOKEN_URL = "https://api.producthunt.com/v2/oauth/token"
GRAPHQL_URL = "https://api.producthunt.com/v2/api/graphql"
ADAPTER_ID = "product_hunt"
_QUERY = """
query Featured($postedAfter: DateTime!) {
  posts(first: 30, featured: true, postedAfter: $postedAfter, order: VOTES) {
    edges {
      node {
        id
        name
        tagline
        url
        votesCount
        commentsCount
        createdAt
      }
    }
  }
}
"""


def fetch_product_hunt(
    transport: Transport,
    *,
    since: datetime,
    limit: int,
) -> list[SourceDocument]:
    credentials = product_hunt_credentials()
    if credentials is None:
        raise NotAFeed(ADAPTER_ID, TOKEN_URL, "missing credentials")
    client_id, client_secret = credentials
    access_token = _access_token(transport, client_id, client_secret)
    body = json.dumps(
        {"query": _QUERY, "variables": {"postedAfter": since.astimezone(timezone.utc).isoformat()}}
    ).encode()
    payload = read_json(
        ADAPTER_ID,
        transport.post(
            GRAPHQL_URL,
            body,
            {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
        ),
    )
    if not isinstance(payload, dict) or payload.get("errors"):
        raise NotAFeed(ADAPTER_ID, GRAPHQL_URL, "not a post list")
    posts = payload.get("data")
    if not isinstance(posts, dict):
        raise NotAFeed(ADAPTER_ID, GRAPHQL_URL, "not a post list")
    connection = posts.get("posts")
    if not isinstance(connection, dict) or not isinstance(connection.get("edges"), list):
        raise NotAFeed(ADAPTER_ID, GRAPHQL_URL, "not a post list")
    documents: list[SourceDocument] = []
    for edge in connection["edges"]:
        if not isinstance(edge, dict) or not isinstance(edge.get("node"), dict):
            continue
        node = edge["node"]
        title = node.get("name")
        link = node.get("url")
        if not isinstance(title, str) or not title.strip():
            continue
        if not isinstance(link, str) or not link.strip():
            continue
        published_at = _created(node.get("createdAt"))
        if published_at is not None and published_at < since:
            continue
        documents.append(
            SourceDocument(
                external_id=str(node.get("id")),
                title=title.strip(),
                canonical_url=canonicalize(link),
                description=plain_excerpt(node.get("tagline") if isinstance(node.get("tagline"), str) else None),
                published_at=published_at,
                audience_count=node.get("votesCount") if isinstance(node.get("votesCount"), int) else None,
            )
        )
        if len(documents) >= limit:
            break
    return documents


def _access_token(transport: Transport, client_id: str, client_secret: str) -> str:
    body = json.dumps(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        }
    ).encode()
    payload = read_json(
        ADAPTER_ID,
        transport.post(
            TOKEN_URL,
            body,
            {"Content-Type": "application/json", "Accept": "application/json"},
        ),
    )
    if not isinstance(payload, dict):
        raise NotAFeed(ADAPTER_ID, TOKEN_URL, "not a token response")
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise NotAFeed(ADAPTER_ID, TOKEN_URL, "not a token response")
    return token


def _created(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
