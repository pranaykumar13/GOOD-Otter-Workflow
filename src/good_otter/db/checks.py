"""Constraint fragments shared by the models and the schema tests."""

PUBLISH_STATUSES = (
    "pending",
    "awaiting_approval",
    "manual_action_required",
    "manual_link_unconfirmed",
    "submitting",
    "submit_unknown",
    "published",
    "failed",
    "blocked_safety",
    "blocked_emergency_stop",
    "blocked_duplicate",
    "blocked_limit",
    "blocked_missing_account",
    "blocked_missing_scope",
)

RUN_STATUSES = (
    "queued",
    "running",
    "awaiting_approval",
    "no_eligible_topic",
    "completed",
    "blocked",
    "failed",
)

STAGE_STATUSES = (
    "pending",
    "running",
    "completed",
    "rejected",
    "blocked",
    "skipped",
)

MODES = ("approval", "autonomous")


def sql_in(column: str, values: tuple[str, ...]) -> str:
    rendered = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({rendered})"
