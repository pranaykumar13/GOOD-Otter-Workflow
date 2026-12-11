"""Write scene rows whose durations sum to the script's estimated speech time."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus
from good_otter.scripting.write import write_storyboard


class StoryboardAgent(Boundary):
    name = "storyboard"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = write_storyboard(session, ctx.run_id)
            if summary.blocked_reason is None and summary.rejected_reason is None:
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
        if summary.rejected_reason is not None:
            return StageResult(status=StageStatus.REJECTED, reason=summary.rejected_reason)
        return StageResult(
            status=StageStatus.COMPLETED,
            reason=f"scenes:{summary.scene_count}",
        )
