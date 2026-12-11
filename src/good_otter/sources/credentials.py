"""Decide which credentialed adapters may fetch on this run."""

from __future__ import annotations

from good_otter.settings import (
    google_trends_credentials,
    product_hunt_credentials,
    reddit_credentials,
)

GATED_ADAPTERS = frozenset(
    {"github_search_recent", "reddit_tech", "product_hunt", "search_trends"}
)


def adapter_ready(adapter_id: str, *, commercial_use: bool) -> tuple[bool, str | None]:
    if adapter_id == "github_search_recent":
        return True, None
    if adapter_id == "reddit_tech":
        if reddit_credentials() is None:
            return False, "missing_credentials"
        return True, None
    if adapter_id == "product_hunt":
        if not commercial_use:
            return False, "missing_commercial_permission"
        if product_hunt_credentials() is None:
            return False, "missing_credentials"
        return True, None
    if adapter_id == "search_trends":
        if google_trends_credentials() is None:
            return False, "missing_credentials"
        return True, None
    return True, None
