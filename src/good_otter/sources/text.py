"""Plain-text excerpts from a feed's own description. Article HTML is not kept."""

from __future__ import annotations

import re
from html import unescape

EXCERPT_LIMIT = 400


def plain_excerpt(value: str | None, *, limit: int = EXCERPT_LIMIT) -> str | None:
    if not value:
        return None
    without_tags = re.sub(r"<[^>]+>", " ", value)
    text = unescape(without_tags)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    return text[:limit]
