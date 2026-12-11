"""Short-lived Redis locks. Postgres uniqueness is the durable guard."""

from __future__ import annotations

from uuid import uuid4

import redis

LOCK_PREFIX = "pipeline:lock:"
JOBS_KEY = "pipeline:jobs"
DEFAULT_LOCK_TTL_SECONDS = 30 * 60

_RELEASE_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""


def lock_name(idempotency_key: str) -> str:
    return f"{LOCK_PREFIX}{idempotency_key}"


def acquire_lock(
    client: redis.Redis,
    idempotency_key: str,
    *,
    ttl_seconds: int = DEFAULT_LOCK_TTL_SECONDS,
) -> str | None:
    token = str(uuid4())
    stored = client.set(lock_name(idempotency_key), token, nx=True, ex=ttl_seconds)
    if stored:
        return token
    return None


def refresh_lock(
    client: redis.Redis,
    idempotency_key: str,
    token: str,
    *,
    ttl_seconds: int = DEFAULT_LOCK_TTL_SECONDS,
) -> None:
    name = lock_name(idempotency_key)
    if client.get(name) == token:
        client.expire(name, ttl_seconds)


def release_lock(client: redis.Redis, idempotency_key: str, token: str) -> None:
    client.eval(_RELEASE_SCRIPT, 1, lock_name(idempotency_key), token)


def lock_held(client: redis.Redis, idempotency_key: str) -> bool:
    return bool(client.exists(lock_name(idempotency_key)))


def enqueue_job(client: redis.Redis, idempotency_key: str) -> bool:
    queued = client.lrange(JOBS_KEY, 0, -1)
    if idempotency_key in queued:
        return False
    client.rpush(JOBS_KEY, idempotency_key)
    return True


def pop_job(client: redis.Redis) -> str | None:
    value = client.lpop(JOBS_KEY)
    if value is None:
        return None
    return str(value)
