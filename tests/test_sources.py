from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select

from good_otter.agents.trend_discovery import TrendDiscoveryAgent
from good_otter.db.models import PipelineRun, SourceAdapter, SourceItem, TopicCandidate
from good_otter.pipeline.results import StageContext, StageStatus
from good_otter.sources.catalog import (
    CATALOG,
    DISABLED_ADAPTER_IDS,
    PUBLIC_ADAPTER_IDS,
    seed_source_adapters,
)
from good_otter.sources.discover import _fetch, discover
from good_otter.sources.http import HttpResponse, reset_transport, use_transport
from good_otter.sources.parse import parse_feed
from good_otter.sources.url import host_of

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


class MapTransport:
    def __init__(self, responses: dict[str, HttpResponse]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(url)
        if url not in self.responses:
            if url.startswith("https://api.github.com/search/repositories?"):
                return HttpResponse(
                    status=200,
                    url=url,
                    content_type="application/json",
                    body=b'{"items":[]}',
                )
            raise AssertionError(f"unexpected fetch {url}")
        return self.responses[url]

    def post(
        self,
        url: str,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        self.calls.append(url)
        raise AssertionError(f"unexpected post {url}")


def _response(path: Path, content_type: str, url: str | None = None) -> HttpResponse:
    return HttpResponse(
        status=200,
        url=url or "https://example.invalid/feed",
        content_type=content_type,
        body=path.read_bytes(),
    )


def _run(db) -> PipelineRun:
    run = PipelineRun(
        id=uuid4(),
        idempotency_key=f"daily:Asia/Kolkata:test-{uuid4()}",
        local_date=NOW.date(),
        status="queued",
    )
    db.add(run)
    db.commit()
    return run


def _enable_only(db, *adapter_ids: str) -> None:
    seed_source_adapters(db.connection())
    db.flush()
    allowed = set(adapter_ids)
    for row in db.scalars(select(SourceAdapter)).all():
        row.enabled = row.id in allowed
    db.commit()


def test_registered_adapters_match_the_catalog(db):
    seed_source_adapters(db.connection())
    db.commit()
    rows = {row.id: row for row in db.scalars(select(SourceAdapter)).all()}
    assert set(rows) == {spec.id for spec in CATALOG}
    for adapter_id in DISABLED_ADAPTER_IDS:
        assert rows[adapter_id].enabled is False
    for adapter_id in PUBLIC_ADAPTER_IDS:
        assert rows[adapter_id].enabled is True
    assert rows["github_search_recent"].access_kind == "github_search"


def test_rss_stores_excerpt_clusters_duplicates_and_skips_off_host_links(db):
    run = _run(db)
    _enable_only(db, "aws_whats_new")
    feed_url = "https://aws.amazon.com/about-aws/whats-new/recent/feed/"
    transport = MapTransport(
        {
            feed_url: _response(
                FIXTURES / "aws_whats_new.xml",
                "application/rss+xml",
                feed_url,
            )
        }
    )
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert summary.disabled == ()
    assert summary.topic_count == 1
    assert summary.item_count == 2
    items = db.scalars(select(SourceItem).where(SourceItem.adapter_id == "aws_whats_new")).all()
    assert len(items) == 2
    assert {item.canonical_url for item in items} == {
        "https://aws.amazon.com/about-aws/whats-new/recent/example"
    }
    assert {item.description for item in items} == {"A short feed description."}
    stored = " ".join(item.description or "" for item in items)
    assert "FULL_ARTICLE_MARKER" not in stored
    assert "<" not in stored
    assert all(item.published_at is not None for item in items)
    topics = db.scalars(select(TopicCandidate).where(TopicCandidate.run_id == run.id)).all()
    assert len(topics) == 1
    assert {item.topic_id for item in items} == {topics[0].id}


def test_html_response_disables_that_adapter_and_keeps_the_other(db):
    run = _run(db)
    _enable_only(db, "aws_whats_new", "openai_news")
    aws_url = "https://aws.amazon.com/about-aws/whats-new/recent/feed/"
    openai_url = "https://openai.com/news/rss.xml"
    transport = MapTransport(
        {
            aws_url: _response(FIXTURES / "not_a_feed.html", "text/html", aws_url),
            openai_url: _response(FIXTURES / "openai_news.xml", "application/rss+xml", openai_url),
        }
    )
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert summary.disabled == ("aws_whats_new",)
    aws = db.get(SourceAdapter, "aws_whats_new")
    openai = db.get(SourceAdapter, "openai_news")
    assert aws is not None and aws.enabled is False
    assert openai is not None and openai.enabled is True
    titles = set(db.scalars(select(SourceItem.title)).all())
    assert titles == {"OpenAI publishes a note"}
    description = db.scalar(select(SourceItem.description))
    assert description == "Plain excerpt from the feed."
    assert "<p>" not in (description or "")
    assert db.scalar(select(func.count()).select_from(SourceItem).where(SourceItem.adapter_id == "aws_whats_new")) == 0


def test_disabled_adapters_are_not_fetched(db):
    run = _run(db)
    _enable_only(db)
    transport = MapTransport({})
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert summary.item_count == 0
    assert transport.calls
    assert all(url.startswith("https://api.github.com/search/repositories?") for url in transport.calls)
    for adapter_id in ("reddit_tech", "product_hunt", "search_trends"):
        row = db.get(SourceAdapter, adapter_id)
        assert row is not None and row.enabled is False
        assert adapter_id in summary.skipped
    github = db.get(SourceAdapter, "github_search_recent")
    assert github is not None and github.enabled is True


def test_hacker_news_stores_score_and_canonical_story_url(db):
    run = _run(db)
    _enable_only(db, "hacker_news")
    root = "https://hacker-news.firebaseio.com/v0"
    transport = MapTransport(
        {
            f"{root}/topstories.json": _response(
                FIXTURES / "hn_topstories.json",
                "application/json",
                f"{root}/topstories.json",
            ),
            f"{root}/beststories.json": _response(
                FIXTURES / "hn_beststories.json",
                "application/json",
                f"{root}/beststories.json",
            ),
            f"{root}/item/501.json": _response(
                FIXTURES / "hn_item_501.json",
                "application/json",
                f"{root}/item/501.json",
            ),
        }
    )
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert summary.disabled == ()
    item = db.scalar(select(SourceItem).where(SourceItem.adapter_id == "hacker_news"))
    assert item is not None
    assert item.external_id == "501"
    assert item.title == "Example database launch"
    assert item.canonical_url == "https://example.com/db"
    assert item.audience_count == 42
    assert item.published_at is not None
    assert "utm_source" not in item.canonical_url


def test_every_feed_on_an_adapter_is_fetched_before_the_item_cap():
    spec = next(item for item in CATALOG if item.id == "google_ai")
    old_items = "".join(
        f"""<item>
          <title>Old story {index}</title>
          <link>https://blog.google/old-{index}</link>
          <guid>old-{index}</guid>
          <pubDate>Wed, 01 Jan 2020 00:00:00 GMT</pubDate>
          <description>Old note.</description>
        </item>"""
        for index in range(30)
    )
    first = f'<?xml version="1.0"?><rss version="2.0"><channel>{old_items}</channel></rss>'.encode()
    second = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><item>
  <title>DeepMind note</title>
  <link>https://deepmind.google/blog/example</link>
  <guid>dm</guid>
  <pubDate>Fri, 11 Dec 2026 00:00:00 GMT</pubDate>
  <description>Recent note.</description>
</item></channel></rss>"""
    third = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><item>
  <title>Cloud note</title>
  <link>https://cloud.google.com/blog/example</link>
  <guid>cloud</guid>
  <pubDate>Fri, 11 Dec 2026 00:00:00 GMT</pubDate>
  <description>Recent cloud note.</description>
</item></channel></rss>"""
    bodies = (first, second, third)
    transport = MapTransport(
        {
            feed.url: HttpResponse(
                status=200,
                url=feed.url,
                content_type="application/rss+xml",
                body=bodies[index],
            )
            for index, feed in enumerate(spec.feeds)
        }
    )
    documents = _fetch(spec, transport, now=NOW, since=NOW - timedelta(hours=168))
    assert transport.calls == [feed.url for feed in spec.feeds]
    assert [item.title for item in documents] == ["DeepMind note", "Cloud note"]


def test_google_cloud_blog_keeps_links_on_the_publisher_site():
    feed = next(
        endpoint
        for spec in CATALOG
        if spec.id == "google_ai"
        for endpoint in spec.feeds
        if endpoint.url == "https://cloudblog.withgoogle.com/rss/"
    )
    body = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><item>
  <title>Cloud note</title>
  <link>https://cloud.google.com/blog/example</link>
  <pubDate>Fri, 11 Dec 2026 00:00:00 GMT</pubDate>
  <description>Short note.</description>
</item></channel></rss>"""
    response = HttpResponse(status=200, url=feed.url, content_type="application/xml", body=body)
    documents = parse_feed(
        "google_ai",
        response,
        set(feed.allowed_hosts) | {host_of(feed.url)},
    )
    assert [item.canonical_url for item in documents] == ["https://cloud.google.com/blog/example"]


def test_atom_feed_parses_summary_without_html():
    url = "https://docs.cloud.google.com/feeds/gcp-release-notes.xml"
    response = _response(FIXTURES / "gcp_release_notes.xml", "text/xml", url)
    documents = parse_feed(
        "cloud_data",
        response,
        {"docs.cloud.google.com", "cloud.google.com"},
    )
    assert len(documents) == 1
    assert documents[0].title == "BigQuery change"
    assert documents[0].description == "A short release summary."
    assert documents[0].canonical_url == "https://docs.cloud.google.com/feeds/example-note"


def test_agent_completes_from_recorded_feeds(db):
    run = _run(db)
    _enable_only(db, "openai_news")
    openai_url = "https://openai.com/news/rss.xml"
    token = use_transport(
        MapTransport(
            {
                openai_url: _response(
                    FIXTURES / "openai_news.xml",
                    "application/rss+xml",
                    openai_url,
                )
            }
        )
    )
    try:
        result = TrendDiscoveryAgent().run(StageContext(run_id=run.id, stage="discover"))
    finally:
        reset_transport(token)
    assert result.status is StageStatus.COMPLETED
    assert result.reason == "items:1"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(SourceItem)) == 1
