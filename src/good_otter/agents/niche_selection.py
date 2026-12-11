"""Label, gate, and rank topics for one run. An empty shortlist ends the run."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.db.models import PipelineRun
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus
from good_otter.selection.select import select_for_run


class NicheSelectionAgent(Boundary):
    name = "niche_selection"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            run = session.get(PipelineRun, ctx.run_id)
            if run is None:
                return StageResult(status=StageStatus.BLOCKED, reason="run_not_found")
            summary = select_for_run(session, ctx.run_id)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        if summary.shortlist_count == 0:
            return StageResult(status=StageStatus.COMPLETED, reason="no_eligible_topic")
        return StageResult(
            status=StageStatus.COMPLETED,
            reason=f"shortlist:{summary.shortlist_count}",
        )
