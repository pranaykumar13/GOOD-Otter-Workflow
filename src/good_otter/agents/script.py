"""Write the five spoken sections. A script outside 45–90 seconds is rejected."""

from __future__ import annotations

from decimal import Decimal

from good_otter.agents.base import Boundary
from good_otter.db.session import get_session
from good_otter.pipeline.results import StageContext, StageResult, StageStatus
from good_otter.scripting.write import write_script


class ScriptGenerationAgent(Boundary):
    name = "script"

    def run(self, ctx: StageContext) -> StageResult:
        session = get_session()
        try:
            summary = write_script(session, ctx.run_id)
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
        seconds = summary.speech_seconds or Decimal(0)
        rendered = format(seconds.quantize(Decimal("0.1")), "f")
        return StageResult(status=StageStatus.COMPLETED, reason=f"speech_seconds:{rendered}")
