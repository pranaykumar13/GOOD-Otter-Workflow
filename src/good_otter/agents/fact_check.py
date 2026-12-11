"""Fail closed when a spoken claim has no citation or the rumor gate fails."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus
from good_otter.research.notes import fact_check_topic


class FactCheckingAgent(Boundary):
    name = "fact_check"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = fact_check_topic(session, ctx.run_id)
            if summary.blocked_reason is None:
                session.commit()
            else:
                session.rollback()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        if summary.blocked_reason is not None:
            return StageResult(status=StageStatus.BLOCKED, reason=summary.blocked_reason)
        if summary.verdict == "failed":
            return StageResult(status=StageStatus.REJECTED, reason=summary.failure_reason)
        return StageResult(status=StageStatus.COMPLETED, reason="passed")
