import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from good_otter.agents import boundaries
from good_otter.logging import log_event
from good_otter.pipeline.decisions import PublishDecision, decide_publish
from good_otter.pipeline.results import (
    StageContext,
    StageResult,
    StageStatus,
    UnconfirmedPublish,
    reject_publish_completion,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "good_otter"


def test_boundaries_block_and_do_not_complete():
    ctx = StageContext(run_id=uuid4(), stage="discover")
    found = boundaries()
    assert len(found) == 10
    for boundary in found:
        result = boundary.run(ctx)
        assert isinstance(result, StageResult)
        assert result.status in set(StageStatus)
        assert result.status is not StageStatus.COMPLETED
        assert result.reason == "not_implemented"


def test_blocked_result_requires_a_reason():
    with pytest.raises(ValueError):
        StageResult(status=StageStatus.BLOCKED)


def test_publish_completion_is_refused():
    with pytest.raises(UnconfirmedPublish):
        reject_publish_completion(StageResult(status=StageStatus.COMPLETED))
    reject_publish_completion(StageResult(status=StageStatus.BLOCKED, reason="not_implemented"))


def test_mode_decisions_never_report_published():
    assert "published" not in {item.value for item in PublishDecision}
    assert (
        decide_publish(
            mode="approval",
            approved_at=None,
            account_connected=True,
            autonomous_opt_in_at=None,
        )
        is PublishDecision.AWAITING_APPROVAL
    )
    assert (
        decide_publish(
            mode="autonomous",
            approved_at=None,
            account_connected=True,
            autonomous_opt_in_at=None,
        )
        is PublishDecision.NOT_OPTED_IN
    )
    assert (
        decide_publish(
            mode="autonomous",
            approved_at=None,
            account_connected=True,
            autonomous_opt_in_at=None,
        )
        is not PublishDecision.NOT_IMPLEMENTED
    )
    opted = decide_publish(
        mode="autonomous",
        approved_at=None,
        account_connected=True,
        autonomous_opt_in_at=datetime.now(timezone.utc),
    )
    assert opted is PublishDecision.NOT_IMPLEMENTED


def test_package_has_no_http_or_publish_client():
    banned = ("httpx", "requests", "urllib", "aiohttp", "videos.insert", "graph.facebook")
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        for term in banned:
            assert term not in text, f"{path} contains {term}"
        if path.name != "checks.py":
            assert 'status="published"' not in text
            assert "status='published'" not in text


def test_log_event_is_json_and_drops_secrets(capsys):
    log_event(
        level="info",
        service="scheduler",
        event="enqueued",
        run_id=uuid4(),
        stage="discover",
        token="super-secret",
        article_body="full article",
        trigger="manual",
    )
    captured = capsys.readouterr().out
    payload = json.loads(captured.strip())
    assert payload["service"] == "scheduler"
    assert payload["event"] == "enqueued"
    assert payload["stage"] == "discover"
    assert payload["level"] == "info"
    assert payload["run_id"]
    assert payload["trigger"] == "manual"
    assert "token" not in payload
    assert "article_body" not in payload
    assert "super-secret" not in captured
