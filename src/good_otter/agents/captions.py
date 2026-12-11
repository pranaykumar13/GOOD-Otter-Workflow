"""Write one caption row per platform. A missing model key does not invent text."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.captions.write import write_captions
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus


class PlatformCaptionAgent(Boundary):
    name = "captions"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = write_captions(session, ctx.run_id)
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
        return StageResult(status=StageStatus.COMPLETED, reason=f"captions:{summary.caption_count}")
