"""Idempotency keys for the civil date in the configured timezone."""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo


def as_utc(now: datetime | None = None) -> datetime:
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def local_now(timezone_name: str, now: datetime | None = None) -> datetime:
    return as_utc(now).astimezone(ZoneInfo(timezone_name))


def daily_idempotency_key(timezone_name: str, local_date: date) -> str:
    return f"daily:{timezone_name}:{local_date.isoformat()}"


def parse_local_time(value: str) -> tuple[int, int]:
    hour_text, minute_text = value.split(":", maxsplit=1)
    hour, minute = int(hour_text), int(minute_text)
    if hour > 23 or minute > 59:
        raise ValueError(f"invalid local time {value}")
    return hour, minute
