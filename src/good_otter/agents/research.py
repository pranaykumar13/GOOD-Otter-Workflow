"""Record short attributed excerpts for the selected topic."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus
from good_otter.research.notes import research_topic


class ResearchAgent(Boundary):
    name = "research"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = research_topic(session, ctx.run_id)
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
        return StageResult(status=StageStatus.COMPLETED, reason=f"citations:{summary.citation_count}")
