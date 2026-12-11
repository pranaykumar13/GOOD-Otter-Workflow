"""Read a JSON API body. An HTML page is not a document."""

from __future__ import annotations

import json

from good_otter.sources.errors import NotAFeed
from good_otter.sources.http import HttpResponse
from good_otter.sources.parse import looks_like_html


def read_json(adapter_id: str, response: HttpResponse) -> object:
    if response.status != 200 or looks_like_html(response):
        raise NotAFeed(adapter_id, response.url, "not json")
    try:
        return json.loads(response.body)
    except json.JSONDecodeError as exc:
        raise NotAFeed(adapter_id, response.url, "not json") from exc
