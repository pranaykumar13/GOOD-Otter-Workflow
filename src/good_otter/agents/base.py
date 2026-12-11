"""Agent boundary. Concrete modules in this slice do not perform their later work."""

from __future__ import annotations

from good_otter.pipeline.results import StageContext, StageResult, StageStatus


class Boundary:
    name: str

    def run(self, ctx: StageContext) -> StageResult:
        return StageResult(status=StageStatus.BLOCKED, reason="not_implemented")
