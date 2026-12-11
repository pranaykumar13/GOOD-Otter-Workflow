"""Generate voice and scene stills. A missing provider does not finish the stage."""

from __future__ import annotations

from good_otter.agents.base import Boundary
from good_otter.db.session import get_session
from good_otter.media.generate import generate_media
from good_otter.pipeline.results import StageContext, StageResult, StageStatus


class MediaGenerationAgent(Boundary):
    name = "media_generation"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = generate_media(session, ctx.run_id)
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
        return StageResult(status=StageStatus.COMPLETED, reason=f"assets:{summary.asset_count}")
