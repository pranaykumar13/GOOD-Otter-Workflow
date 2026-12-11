"""Instagram media insights. saved is not a share, and insights have no retention curve."""

from __future__ import annotations

import json
from urllib.parse import urlencode

from good_otter.analytics.metrics import Metrics, count
from good_otter.settings import meta_app_id, meta_app_secret
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import Transport

GRAPH = "https://graph.facebook.com/v21.0"
_INSIGHTS = ("views", "likes", "comments", "shares")


def insights_scope(scopes: str) -> bool:
    names = {part.rsplit("/", 1)[-1] for part in scopes.replace(",", " ").split() if part}
    return "instagram_manage_insights" in names


def fetch_instagram(transport: Transport, refresh_token: str, media_id: str) -> Metrics:
    access = _access_token(transport, refresh_token)
    url = f"{GRAPH}/{media_id}/insights?" + urlencode({"metric": ",".join(_INSIGHTS)})
    payload = _json(transport.get(url, {"Authorization": f"Bearer {access}"}))
    data = payload.get("data")
    if not isinstance(data, list):
        return Metrics()
    found: dict[str, int | None] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if name not in _INSIGHTS:
            continue
        values = item.get("values")
        if not isinstance(values, list) or not values or not isinstance(values[0], dict):
            continue
        found[name] = count(values[0].get("value"))
    return Metrics(
        views=found.get("views"),
        likes=found.get("likes"),
        comments=found.get("comments"),
        shares=found.get("shares"),
    )


def _access_token(transport: Transport, refresh_token: str) -> str:
    body = urlencode(
        {
            "grant_type": "fb_exchange_token",
            "client_id": meta_app_id() or "",
            "client_secret": meta_app_secret() or "",
            "fb_exchange_token": refresh_token,
        }
    ).encode()
    response = transport.post(
        f"{GRAPH}/oauth/access_token",
        body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    payload = _json(response)
    access = payload.get("access_token")
    if not isinstance(access, str) or not access.strip():
        raise SourceUnavailable(GRAPH)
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
