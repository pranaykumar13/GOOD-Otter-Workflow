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


def test_boundaries_block_and_do_not_complete(engine):
    ctx = StageContext(run_id=uuid4(), stage="discover")
    found = boundaries()
    assert len(found) == 11
    for boundary in found:
        result = boundary.run(ctx)
        assert isinstance(result, StageResult)
        assert result.status is not StageStatus.COMPLETED
        if boundary.name in {"trend_discovery", "niche_selection", "analytics"}:
            assert result.status is StageStatus.BLOCKED
            assert result.reason == "run_not_found"
        elif boundary.name in {"research", "fact_check", "script", "storyboard", "captions", "media_generation"}:
            assert result.status is StageStatus.BLOCKED
            assert result.reason == "blocked_missing_provider"
        elif boundary.name == "video_rendering":
            assert result.status is StageStatus.BLOCKED
            assert result.reason == "run_not_found"
        else:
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


def test_package_has_no_social_http_client():
    social = (
        "graph.instagram",
        "beautifulsoup",
        "html.parser",
        "pytrends",
    )
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        relative = path.relative_to(SRC).as_posix()
        if relative != "sources/http.py":
            assert "httpx" not in text, relative
            assert "import requests" not in text, relative
            assert "urllib.request" not in text, relative
            assert "urllib.error" not in text, relative
            assert "aiohttp" not in text, relative
        for term in social:
            assert term not in text, f"{relative} contains {term}"
        if "graph.facebook" in text:
            assert relative in {"publish/instagram.py", "analytics/instagram.py"}, relative
        if "api.linkedin.com" in text:
            assert relative in {"publish/linkedin.py", "analytics/linkedin.py"}, relative
        if "tiktok.com" in text:
            assert relative in {"publish/tiktok.py", "analytics/tiktok.py"}, relative
        if "videos.insert" in text:
            assert relative == "publish/youtube.py", relative
        if "oauth.reddit.com" in text:
            assert relative == "sources/reddit.py", relative
        if relative == "sources/github_search.py":
            assert "trending" not in text.lower()
        if relative == "sources/trends.py":
            assert "pytrends" not in text
            assert "trends.google.com/trends/api" not in text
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
