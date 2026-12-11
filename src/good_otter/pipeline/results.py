"""Stage result contract shared by every agent and service boundary."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class StageStatus(StrEnum):
    COMPLETED = "completed"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class UnconfirmedPublish(RuntimeError):
    """Raised when code tries to treat a publish stage as finished."""


@dataclass(frozen=True)
class StageContext:
    run_id: UUID
    stage: str


@dataclass(frozen=True)
class StageResult:
    status: StageStatus
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.status is StageStatus.BLOCKED and not self.reason:
            raise ValueError("blocked status requires a reason")


def reject_publish_completion(result: StageResult) -> None:
    """This slice has no provider confirmation, so publish cannot complete."""

    if result.status is StageStatus.COMPLETED:
        raise UnconfirmedPublish(
            "publish cannot complete without a provider post id and a confirming read"
        )
