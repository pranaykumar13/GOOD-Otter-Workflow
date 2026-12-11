"""Fetch public feeds and the Hacker News API, then cluster stories for this run."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.db.models import PipelineRun
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus
from good_otter.sources.discover import discover
from good_otter.sources.http import get_transport


class TrendDiscoveryAgent(Boundary):
    name = "trend_discovery"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            run = session.get(PipelineRun, ctx.run_id)
            if run is None:
                return StageResult(status=StageStatus.BLOCKED, reason="run_not_found")
            summary = discover(session, ctx.run_id, get_transport())
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return StageResult(
            status=StageStatus.COMPLETED,
            reason=f"items:{summary.item_count}",
        )
