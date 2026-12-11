"""Mode checks. None of these outcomes is a confirmed publish."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum


class PublishDecision(StrEnum):
    AWAITING_APPROVAL = "awaiting_approval"
    BLOCKED_MISSING_ACCOUNT = "blocked_missing_account"
    NOT_OPTED_IN = "not_opted_in"
    NOT_IMPLEMENTED = "not_implemented"


def decide_publish(
    *,
    mode: str,
    approved_at: datetime | None,
    account_connected: bool,
    autonomous_opt_in_at: datetime | None,
) -> PublishDecision:
    if mode == "approval" and approved_at is None:
        return PublishDecision.AWAITING_APPROVAL
    if not account_connected:
        return PublishDecision.BLOCKED_MISSING_ACCOUNT
    if mode == "autonomous" and autonomous_opt_in_at is None:
        return PublishDecision.NOT_OPTED_IN
    return PublishDecision.NOT_IMPLEMENTED
