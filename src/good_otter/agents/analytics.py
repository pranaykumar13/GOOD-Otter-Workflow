"""Read documented metrics for this run's published attempts."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.analytics.collect import collect_analytics
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus


class AnalyticsAgent(Boundary):
    name = "analytics"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = collect_analytics(session, ctx.run_id)
            if summary.blocked_reason is not None:
                session.rollback()
                return StageResult(status=StageStatus.BLOCKED, reason=summary.blocked_reason)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return StageResult(status=StageStatus.COMPLETED, reason=f"analytics:{summary.snapshot_count}")
