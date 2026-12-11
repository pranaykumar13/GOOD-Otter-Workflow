"""LinkedIn organization share statistics. Impressions are not views."""

from __future__ import annotations

import json
import re
from urllib.parse import quote, urlencode

from good_otter.analytics.metrics import Metrics, count, decimal_value
from good_otter.settings import linkedin_client_id, linkedin_client_secret
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import Transport

API = "https://api.linkedin.com/rest"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
_ORG = re.compile(r"^urn:li:organization:[0-9]{2,32}$")
_POST = re.compile(r"^urn:li:(?:share|ugcPost):[0-9]{4,32}$")


def organization_readable(scopes: str, owner: str) -> bool:
    if _ORG.fullmatch(owner) is None:
        return False
    names = {part.rsplit("/", 1)[-1] for part in scopes.replace(",", " ").split() if part}
    return "r_organization_social" in names or "w_organization_social" in names


def fetch_linkedin(
    transport: Transport,
    refresh_token: str,
    owner: str,
    post_urn: str,
) -> Metrics:
    if _POST.fullmatch(post_urn) is None:
        return Metrics()
    access = _access_token(transport, refresh_token)
    query = (
        "q=organizationalEntity"
        f"&organizationalEntity={quote(owner, safe='')}"
        f"&shares=List({quote(post_urn, safe='')})"
    )
    response = transport.get(
        f"{API}/organizationalEntityShareStatistics?{query}",
        {
            "Authorization": f"Bearer {access}",
            "LinkedIn-Version": "202612",
            "X-Restli-Protocol-Version": "2.0.0",
        },
    )
    payload = _json(response)
    elements = payload.get("elements")
    if not isinstance(elements, list) or not elements or not isinstance(elements[0], dict):
        return Metrics()
    element = elements[0]
    echoed = element.get("share") or element.get("ugcPost")
    if echoed != post_urn:
        return Metrics()
    stats = element.get("totalShareStatistics")
    if not isinstance(stats, dict):
        return Metrics()
    return Metrics(
        likes=count(stats.get("likeCount")),
        comments=count(stats.get("commentCount")),
        shares=count(stats.get("shareCount")),
        impression_count=decimal_value(stats.get("impressionCount")),
        platform_engagement=decimal_value(stats.get("engagement")),
    )


def _access_token(transport: Transport, refresh_token: str) -> str:
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": linkedin_client_id() or "",
            "client_secret": linkedin_client_secret() or "",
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
    return payload
