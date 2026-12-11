"""Lazy Redis client. Jobs and locks use decoded strings."""

from __future__ import annotations

import redis

from good_otter.settings import redis_url

_client: redis.Redis | None = None
_url: str | None = None


def get_redis() -> redis.Redis:
    global _client, _url
    url = redis_url()
    if _client is None or _url != url:
        _client = redis.Redis.from_url(url, decode_responses=True)
        _url = url
    return _client
