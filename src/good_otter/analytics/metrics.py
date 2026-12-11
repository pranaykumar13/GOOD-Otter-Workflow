"""Counts read from a provider payload. Missing fields stay unset."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

FORMULA = "interactions_over_views_v1"
_SIX = Decimal("0.000001")


@dataclass
class Metrics:
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None
    retention: Decimal | None = None
    impression_count: Decimal | None = None
    platform_engagement: Decimal | None = None


def count(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.isdigit():
        number = int(value)
    else:
        return None
    if number < 0 or number > 2_147_483_647:
        return None
    return number


def decimal_value(value) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        number = Decimal(str(value))
    except Exception:
        return None
    if not number.is_finite():
        return None
    return number.quantize(_SIX, rounding=ROUND_HALF_UP)


def interactions_over_views(
    views: int | None,
    likes: int | None,
    comments: int | None,
    shares: int | None,
) -> tuple[Decimal | None, str | None]:
    """Sum the interaction counts the product actually returned, then divide by views."""
    if views is None or views <= 0:
        return None, None
    parts = [item for item in (likes, comments, shares) if item is not None]
    if not parts:
        return None, None
    value = (Decimal(sum(parts)) / Decimal(views)).quantize(_SIX, rounding=ROUND_HALF_UP)
    return value, FORMULA
