from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from sqlalchemy import func, select

from good_otter.agents.analytics import AnalyticsAgent
from good_otter.agents.niche_selection import NicheSelectionAgent
from good_otter.analytics.collect import collect_analytics
from good_otter.analytics.priors import update_selection_priors
from good_otter.crypto import encrypt_token
from good_otter.db.models import (
    AnalyticsSnapshot,
    ConnectedAccount,
    PipelineRun,
    PublishAttempt,
    SelectionPrior,
    SourceItem,
    TopicCandidate,
    TopicScore,
    Video,
)
from good_otter.pipeline.results import StageContext, StageStatus
from good_otter.selection.select import select_for_run
from good_otter.sources.catalog import seed_source_adapters
from good_otter.sources.http import HttpResponse, reset_transport, use_transport

FIXTURES = Path(__file__).parent / "fixtures" / "analytics"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
VIDEO_ID = "abc1234567"
MEDIA_ID = "1789002002"
TIKTOK_ID = "7123456789012345678"
POST_URN = "urn:li:share:7123456789"
ORG = "urn:li:organization:12345"
PERSON = "urn:li:person:abc123"


class FixtureTransport:
    def __init__(self, posts: dict[str, HttpResponse], gets: dict[str, HttpResponse]):
        self.posts = posts
        self.gets = gets
        self.calls: list[tuple[str, str, bytes | None]] = []

    def post(self, url: str, body: bytes, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("POST", url, body))
        return self._match(url, self.posts)

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("GET", url, None))
        return self._match(url, self.gets)

    def put(self, url: str, body: bytes, headers: dict[str, str] | None = None) -> HttpResponse:
        raise AssertionError(url)

    def _match(self, url: str, mapping: dict[str, HttpResponse]) -> HttpResponse:
        matches = [prefix for prefix in mapping if url.startswith(prefix)]
        if not matches:
            raise AssertionError(url)
        return mapping[max(matches, key=len)]


def _json(name: str, url: str) -> HttpResponse:
    return HttpResponse(
        status=200,
        url=url,
        content_type="application/json",
        body=(FIXTURES / name).read_bytes(),
    )


def _run(db) -> PipelineRun:
    run = PipelineRun(
        idempotency_key=f"daily:Asia/Kolkata:analytics-{uuid4()}",
        local_date=NOW.date(),
        status="running",
    )
    db.add(run)
    db.flush()
    return run


def _account(db, platform: str, scopes: str, owner: str) -> ConnectedAccount:
    account = ConnectedAccount(
        platform=platform,
        external_account_id=owner,
        scopes=scopes,
        token_ciphertext=encrypt_token("stored-token"),
    )
    db.add(account)
    db.flush()
    return account


def _published(db, run: PipelineRun, account: ConnectedAccount, post_id: str) -> PublishAttempt:
    video = Video(
        run_id=run.id,
        master_object_key=f"runs/{run.id}/master.mp4",
        thumbnail_object_key=f"runs/{run.id}/thumbnail.jpg",
        duration_ms=45_000,
        music_omitted=True,
    )
    db.add(video)
    db.flush()
    attempt = PublishAttempt(
        video_id=video.id,
        connected_account_id=account.id,
        status="published",
        provider_post_id=post_id,
        confirmed_url=f"https://example.com/posts/{post_id}",
        confirmed_at=NOW,
    )
    db.add(attempt)
    db.flush()
    return attempt


def _collect(db, run, transport: FixtureTransport):
    token = use_transport(transport)
    try:
        summary = collect_analytics(db, run.id)
    finally:
        reset_transport(token)
    return summary


def _snapshot(db) -> AnalyticsSnapshot:
    stored = db.scalar(select(AnalyticsSnapshot))
    assert stored is not None
    return stored


def test_youtube_requests_documented_metrics_and_ignores_favorites(db, monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "yt-client")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "yt-secret")
    run = _run(db)
    account = _account(db, "youtube", "youtube.upload,yt-analytics.readonly", "channel-1")
    _published(db, run, account, VIDEO_ID)
    transport = FixtureTransport(
        posts={"https://oauth2.googleapis.com/token": _json("youtube_token.json", "https://oauth2.googleapis.com/token")},
        gets={
            "https://www.googleapis.com/youtube/v3/videos": _json("youtube_statistics.json", "https://www.googleapis.com/youtube/v3/videos"),
            "https://youtubeanalytics.googleapis.com/v2/reports": _json("youtube_analytics.json", "https://youtubeanalytics.googleapis.com/v2/reports"),
        },
    )
    summary = _collect(db, run, transport)
    assert summary.snapshot_count == 1
    stored = _snapshot(db)
    assert stored.views == 1000
    assert stored.likes == 10
    assert stored.comments == 2
    assert stored.shares == 4
    assert stored.retention == Decimal("42.5")
    assert stored.engagement == Decimal("0.016")
    assert stored.engagement_formula == "interactions_over_views_v1"
    report = next(url for method, url, _body in transport.calls if "youtubeanalytics" in url)
    query = parse_qs(urlsplit(report).query)
    assert query["metrics"] == ["shares,averageViewPercentage,audienceWatchRatio"]
    assert query["filters"] == [f"video=={VIDEO_ID}"]


def test_youtube_without_analytics_scope_leaves_shares_and_retention_null(db, monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "yt-client")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "yt-secret")
    run = _run(db)
    account = _account(db, "youtube", "youtube.upload", "channel-1")
    _published(db, run, account, VIDEO_ID)
    transport = FixtureTransport(
        posts={"https://oauth2.googleapis.com/token": _json("youtube_token.json", "https://oauth2.googleapis.com/token")},
        gets={
            "https://www.googleapis.com/youtube/v3/videos": _json("youtube_statistics.json", "https://www.googleapis.com/youtube/v3/videos"),
            "https://youtubeanalytics.googleapis.com/v2/reports": _json("youtube_analytics.json", "https://youtubeanalytics.googleapis.com/v2/reports"),
        },
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.views == 1000
    assert stored.likes == 10
    assert stored.comments == 2
    assert stored.shares is None
    assert stored.retention is None
    assert stored.engagement == Decimal("0.012")
    assert stored.engagement_formula == "interactions_over_views_v1"
    assert not any("youtubeanalytics" in url for _method, url, _body in transport.calls)


def test_youtube_views_without_interaction_counts_do_not_invent_engagement(db, monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "yt-client")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "yt-secret")
    run = _run(db)
    account = _account(db, "youtube", "youtube.upload", "channel-1")
    _published(db, run, account, VIDEO_ID)
    transport = FixtureTransport(
        posts={"https://oauth2.googleapis.com/token": _json("youtube_token.json", "https://oauth2.googleapis.com/token")},
        gets={
            "https://www.googleapis.com/youtube/v3/videos": _json(
                "youtube_statistics_views_only.json", "https://www.googleapis.com/youtube/v3/videos"
            )
        },
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.views == 1000
    assert stored.likes is None
    assert stored.comments is None
    assert stored.engagement is None
    assert stored.engagement_formula is None


def test_youtube_statistics_for_a_different_video_are_not_stored(db, monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "yt-client")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "yt-secret")
    run = _run(db)
    account = _account(db, "youtube", "youtube.upload,yt-analytics.readonly", "channel-1")
    _published(db, run, account, VIDEO_ID)
    transport = FixtureTransport(
        posts={"https://oauth2.googleapis.com/token": _json("youtube_token.json", "https://oauth2.googleapis.com/token")},
        gets={
            "https://www.googleapis.com/youtube/v3/videos": _json(
                "youtube_statistics_other.json", "https://www.googleapis.com/youtube/v3/videos"
            ),
            "https://youtubeanalytics.googleapis.com/v2/reports": _json(
                "youtube_stub.json", "https://youtubeanalytics.googleapis.com/v2/reports"
            ),
        },
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.views is None
    assert stored.likes is None
    assert stored.engagement is None
    assert stored.retention is None


def test_instagram_insights_keep_saved_out_of_shares_and_retention_null(db, monkeypatch):
    monkeypatch.setenv("META_APP_ID", "ig-app")
    monkeypatch.setenv("META_APP_SECRET", "ig-secret")
    run = _run(db)
    account = _account(db, "instagram", "instagram_basic,instagram_manage_insights", "1784140001")
    _published(db, run, account, MEDIA_ID)
    transport = FixtureTransport(
        posts={"https://graph.facebook.com/v21.0/oauth/access_token": _json("instagram_token.json", "https://graph.facebook.com/v21.0/oauth/access_token")},
        gets={f"https://graph.facebook.com/v21.0/{MEDIA_ID}/insights": _json("instagram_insights.json", "https://graph.facebook.com/insights")},
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.views == 100
    assert stored.likes == 5
    assert stored.comments == 1
    assert stored.shares == 2
    assert stored.retention is None
    assert stored.engagement == Decimal("0.08")
    insight = next(url for method, url, _body in transport.calls if "/insights" in url)
    assert parse_qs(urlsplit(insight).query)["metric"] == ["views,likes,comments,shares"]


def test_instagram_without_views_does_not_compute_engagement(db, monkeypatch):
    monkeypatch.setenv("META_APP_ID", "ig-app")
    monkeypatch.setenv("META_APP_SECRET", "ig-secret")
    run = _run(db)
    account = _account(db, "instagram", "instagram_manage_insights", "1784140001")
    _published(db, run, account, MEDIA_ID)
    transport = FixtureTransport(
        posts={"https://graph.facebook.com/v21.0/oauth/access_token": _json("instagram_token.json", "https://graph.facebook.com/v21.0/oauth/access_token")},
        gets={f"https://graph.facebook.com/v21.0/{MEDIA_ID}/insights": _json("instagram_insights_no_views.json", "https://graph.facebook.com/insights")},
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.views is None
    assert stored.likes == 5
    assert stored.retention is None
    assert stored.engagement is None
    assert stored.engagement_formula is None


def test_instagram_without_insights_scope_does_not_call_meta(db, monkeypatch):
    monkeypatch.setenv("META_APP_ID", "ig-app")
    monkeypatch.setenv("META_APP_SECRET", "ig-secret")
    run = _run(db)
    account = _account(db, "instagram", "instagram_content_publish", "1784140001")
    _published(db, run, account, MEDIA_ID)
    transport = FixtureTransport(posts={}, gets={})
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert transport.calls == []
    assert stored.views is None
    assert stored.retention is None
    assert stored.engagement is None


def test_tiktok_video_list_does_not_store_the_display_watch_rate(db, monkeypatch):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "tt-client")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "tt-secret")
    run = _run(db)
    account = _account(db, "tiktok", "video.list", "tiktok-open")
    _published(db, run, account, TIKTOK_ID)
    transport = FixtureTransport(
        posts={
            "https://open.tiktokapis.com/v2/oauth/token/": _json("tiktok_token.json", "https://open.tiktokapis.com/v2/oauth/token/"),
            "https://open.tiktokapis.com/v2/video/list/": _json("tiktok_video.json", "https://open.tiktokapis.com/v2/video/list/"),
        },
        gets={},
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.views == 80
    assert stored.likes == 3
    assert stored.comments == 1
    assert stored.shares == 1
    assert stored.retention is None
    assert stored.engagement == Decimal("0.0625")
    listed = next(url for _method, url, _body in transport.calls if "/video/list/" in url)
    assert "full_video_watched_rate" not in listed
    assert not any("business-api.tiktok.com" in url for _method, url, _body in transport.calls)


def test_tiktok_business_watch_rate_is_stored_only_for_the_same_video(db, monkeypatch):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "tt-client")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "tt-secret")
    run = _run(db)
    account = _account(db, "tiktok", "video.list,business.video.list", "tiktok-open")
    _published(db, run, account, TIKTOK_ID)
    transport = FixtureTransport(
        posts={
            "https://open.tiktokapis.com/v2/oauth/token/": _json("tiktok_token.json", "https://open.tiktokapis.com/v2/oauth/token/"),
            "https://open.tiktokapis.com/v2/video/list/": _json("tiktok_video.json", "https://open.tiktokapis.com/v2/video/list/"),
        },
        gets={
            "https://business-api.tiktok.com/open_api/v1.3/business/video/list/": _json(
                "tiktok_business.json", "https://business-api.tiktok.com/open_api/v1.3/business/video/list/"
            )
        },
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.retention == Decimal("0.42")
    assert stored.views == 80
    assert any("business-api.tiktok.com" in url for _method, url, _body in transport.calls)


def test_tiktok_without_video_list_scope_does_not_call_tiktok(db, monkeypatch):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "tt-client")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "tt-secret")
    run = _run(db)
    account = _account(db, "tiktok", "video.publish", "tiktok-open")
    _published(db, run, account, TIKTOK_ID)
    transport = FixtureTransport(posts={}, gets={})
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert transport.calls == []
    assert stored.views is None
    assert stored.retention is None
    assert stored.engagement is None


def test_linkedin_organization_keeps_views_and_retention_null(db, monkeypatch):
    monkeypatch.setenv("LINKEDIN_CLIENT_ID", "li-client")
    monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "li-secret")
    run = _run(db)
    account = _account(db, "linkedin", "w_organization_social", ORG)
    _published(db, run, account, POST_URN)
    transport = FixtureTransport(
        posts={"https://www.linkedin.com/oauth/v2/accessToken": _json("linkedin_token.json", "https://www.linkedin.com/oauth/v2/accessToken")},
        gets={
            "https://api.linkedin.com/rest/organizationalEntityShareStatistics": _json(
                "linkedin_organization.json", "https://api.linkedin.com/rest/organizationalEntityShareStatistics"
            )
        },
    )
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert stored.views is None
    assert stored.retention is None
    assert stored.likes == 7
    assert stored.comments == 2
    assert stored.shares == 1
    assert stored.impression_count == Decimal("500")
    assert stored.platform_engagement == Decimal("0.04")
    assert stored.engagement is None
    assert stored.engagement_formula is None


def test_linkedin_member_statistics_are_not_requested(db, monkeypatch):
    monkeypatch.setenv("LINKEDIN_CLIENT_ID", "li-client")
    monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "li-secret")
    run = _run(db)
    account = _account(db, "linkedin", "w_member_social", PERSON)
    _published(db, run, account, POST_URN)
    transport = FixtureTransport(posts={}, gets={})
    _collect(db, run, transport)
    stored = _snapshot(db)
    assert transport.calls == []
    assert stored.views is None
    assert stored.likes is None
    assert stored.impression_count is None
    assert stored.platform_engagement is None
    assert stored.retention is None
    assert stored.engagement is None


def test_unpublished_attempts_are_not_snapshotted(db):
    run = _run(db)
    account = _account(db, "youtube", "youtube.upload", "channel-1")
    video = Video(run_id=run.id, master_object_key="master.mp4", duration_ms=45_000, music_omitted=True)
    db.add(video)
    db.flush()
    db.add(
        PublishAttempt(
            video_id=video.id,
            connected_account_id=account.id,
            status="manual_action_required",
        )
    )
    db.flush()
    summary = collect_analytics(db, run.id)
    assert summary.snapshot_count == 0
    assert db.scalar(select(func.count()).select_from(AnalyticsSnapshot)) == 0


def test_priors_count_non_null_engagement_and_scale_only_at_five_samples(db):
    seed_source_adapters(db.connection())
    account = _account(db, "youtube", "youtube.upload", "channel-priors")
    for _index in range(4):
        sample_run = _run(db)
        topic = TopicCandidate(
            run_id=sample_run.id,
            niche_slug="aws_cloud",
            canonical_url=f"https://aws.amazon.com/blogs/aws/prior-{uuid4()}",
            title=f"prior sample {uuid4()}",
            state="discovered",
        )
        db.add(topic)
        db.flush()
        sample_run.selected_topic_id = topic.id
        attempt = _published(db, sample_run, account, f"prior-{uuid4().hex[:12]}")
        db.add(
            AnalyticsSnapshot(
                publish_attempt_id=attempt.id,
                views=100,
                likes=0,
                comments=0,
                shares=0,
                engagement=Decimal("0"),
                engagement_formula="interactions_over_views_v1",
            )
        )
    db.flush()
    update_selection_priors(db)
    prior = db.get(SelectionPrior, "aws_cloud")
    assert prior is not None
    assert prior.sample_size == 4
    assert prior.median_engagement == Decimal("0")
    scoring = _run(db)
    high, low = _scored_pair(db, scoring)
    select_for_run(db, scoring.id, now=NOW)
    db.flush()
    assert db.get(TopicScore, low.id).audience_interest == 80
    assert db.get(TopicScore, high.id).audience_interest == 100
    fifth = _run(db)
    fifth_topic = TopicCandidate(
        run_id=fifth.id,
        niche_slug="aws_cloud",
        canonical_url=f"https://aws.amazon.com/blogs/aws/prior-{uuid4()}",
        title=f"prior sample {uuid4()}",
        state="discovered",
    )
    db.add(fifth_topic)
    db.flush()
    fifth.selected_topic_id = fifth_topic.id
    fifth_attempt = _published(db, fifth, account, f"prior-{uuid4().hex[:12]}")
    db.add(
        AnalyticsSnapshot(
            publish_attempt_id=fifth_attempt.id,
            views=100,
            likes=0,
            comments=0,
            shares=0,
            engagement=Decimal("0"),
            engagement_formula="interactions_over_views_v1",
        )
    )
    db.flush()
    update_selection_priors(db)
    assert db.get(SelectionPrior, "aws_cloud").sample_size == 5
    db.commit()
    result = NicheSelectionAgent().run(StageContext(run_id=scoring.id, stage="select"))
    assert result.status is StageStatus.COMPLETED
    db.expire_all()
    assert db.get(TopicScore, low.id).audience_interest == 68
    assert db.get(TopicScore, high.id).audience_interest == 85


def test_agent_collects_published_attempts(db, monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "yt-client")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "yt-secret")
    run = _run(db)
    account = _account(db, "youtube", "youtube.upload", "channel-1")
    _published(db, run, account, VIDEO_ID)
    db.commit()
    transport = FixtureTransport(
        posts={"https://oauth2.googleapis.com/token": _json("youtube_token.json", "https://oauth2.googleapis.com/token")},
        gets={
            "https://www.googleapis.com/youtube/v3/videos": _json("youtube_statistics.json", "https://www.googleapis.com/youtube/v3/videos")
        },
    )
    token = use_transport(transport)
    try:
        result = AnalyticsAgent().run(StageContext(run_id=run.id, stage="track"))
    finally:
        reset_transport(token)
    assert result.status is StageStatus.COMPLETED
    assert result.reason == "analytics:1"
    db.expire_all()
    stored = _snapshot(db)
    assert stored.views == 1000
    assert stored.shares is None
    assert stored.retention is None


def _scored_pair(db, run: PipelineRun):
    high = _topic(
        db,
        run,
        "AWS launches S3 storage class",
        "https://aws.amazon.com/blogs/aws/s3-high",
        [("aws_whats_new", None), ("hacker_news", 10)],
    )
    low = _topic(
        db,
        run,
        "AWS launches S3 backup class",
        "https://aws.amazon.com/blogs/aws/s3-low",
        [("aws_whats_new", None), ("hacker_news", 8)],
    )
    for topic, item_id in ((high, "10"), (low, "8")):
        for item in db.scalars(select(SourceItem).where(SourceItem.topic_id == topic.id)).all():
            if item.adapter_id == "hacker_news":
                item.canonical_url = f"https://news.ycombinator.com/item?id={item_id}"
    db.flush()
    return high, low


def _topic(db, run, title, url, items):
    topic = TopicCandidate(run_id=run.id, title=title, canonical_url=url, state="discovered")
    db.add(topic)
    db.flush()
    for index, (adapter_id, count) in enumerate(items):
        db.add(
            SourceItem(
                adapter_id=adapter_id,
                external_id=f"{topic.id}-{index}",
                canonical_url=url if index == 0 else f"{url}/source-{index}",
                title=title,
                audience_count=count,
                published_at=NOW,
                topic_id=topic.id,
            )
        )
    db.flush()
    return topic
