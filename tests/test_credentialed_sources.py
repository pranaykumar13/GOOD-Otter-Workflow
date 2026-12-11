import json
from datetime import datetime, timezone

from sqlalchemy import select

from good_otter.db.models import PipelineSettings, SourceAdapter, SourceItem
from good_otter.sources.discover import discover
from good_otter.sources.github_search import SEARCH_LABEL, fetch_github_search, search_url
from good_otter.sources.http import HttpResponse
from good_otter.sources.reddit import fetch_reddit
from good_otter.sources.trends import fetch_search_trends
from tests.test_sources import FIXTURES, NOW, _enable_only, _run

CREATED = "2026-12-10T00:00:00Z"


class ScriptedTransport:
    def __init__(self) -> None:
        self.gets: list[tuple[str, dict[str, str]]] = []
        self.posts: list[tuple[str, bytes, dict[str, str]]] = []
        self._get: dict[str, HttpResponse] = {}
        self._post: dict[str, HttpResponse] = {}

    def add_get(self, url: str, body: bytes, content_type: str = "application/json") -> None:
        self._get[url] = HttpResponse(status=200, url=url, content_type=content_type, body=body)

    def add_post(self, url: str, body: bytes) -> None:
        self._post[url] = HttpResponse(status=200, url=url, content_type="application/json", body=body)

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        self.gets.append((url, headers or {}))
        if url.startswith("https://api.github.com/search/repositories?") and url not in self._get:
            return HttpResponse(status=200, url=url, content_type="application/json", body=b'{"items":[]}')
        if url not in self._get:
            raise AssertionError(f"unexpected fetch {url}")
        return self._get[url]

    def post(
        self,
        url: str,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        self.posts.append((url, body, headers or {}))
        if url not in self._post:
            raise AssertionError(f"unexpected post {url}")
        return self._post[url]


def test_github_search_is_labeled_search_and_runs_without_a_token():
    url = search_url(NOW)
    assert url.startswith("https://api.github.com/search/repositories?")
    assert "sort=stars" in url
    assert "trending" not in url.lower()
    payload = {
        "items": [
            {
                "id": 77,
                "full_name": "octo/example",
                "html_url": "https://github.com/octo/example?utm_source=github",
                "description": "<p>A database tool</p>",
                "stargazers_count": 12,
                "created_at": CREATED,
            }
        ]
    }
    transport = ScriptedTransport()
    transport.add_get(url, json.dumps(payload).encode())
    documents = fetch_github_search(
        transport,
        now=NOW,
        since=datetime(2026, 12, 4, tzinfo=timezone.utc),
        limit=30,
    )
    assert transport.gets[0][1].get("Authorization") is None
    assert len(documents) == 1
    assert documents[0].title == "octo/example"
    assert documents[0].canonical_url == "https://github.com/octo/example"
    assert documents[0].description == f"{SEARCH_LABEL}: A database tool"
    assert documents[0].audience_count == 12
    assert "trending" not in (documents[0].description or "").lower()
    assert "<" not in (documents[0].description or "")


def test_github_token_is_sent_only_when_present(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "github-token")
    url = search_url(NOW)
    transport = ScriptedTransport()
    transport.add_get(url, b'{"items":[]}')
    fetch_github_search(
        transport,
        now=NOW,
        since=datetime(2026, 12, 4, tzinfo=timezone.utc),
        limit=30,
    )
    assert transport.gets[0][1]["Authorization"] == "Bearer github-token"


def test_html_search_response_disables_github_and_keeps_the_feed(db):
    run = _run(db)
    _enable_only(db, "openai_news")
    url = search_url(NOW)
    openai_url = "https://openai.com/news/rss.xml"
    transport = ScriptedTransport()
    transport.add_get(url, b"<!DOCTYPE html><html><body>nope</body></html>", "text/html")
    transport.add_get(
        openai_url,
        (FIXTURES / "openai_news.xml").read_bytes(),
        "application/rss+xml",
    )
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert "github_search_recent" in summary.disabled
    github = db.get(SourceAdapter, "github_search_recent")
    assert github is not None and github.enabled is False
    titles = set(db.scalars(select(SourceItem.title)).all())
    assert "OpenAI publishes a note" in titles


def test_missing_reddit_credentials_skip_the_adapter(db, monkeypatch):
    monkeypatch.setenv("REDDIT_CLIENT_ID", "only-id")
    run = _run(db)
    _enable_only(db)
    transport = ScriptedTransport()
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert "reddit_tech" in summary.skipped
    assert all("reddit.com" not in url for url, _headers in transport.gets)
    assert transport.posts == []
    row = db.get(SourceAdapter, "reddit_tech")
    assert row is not None and row.enabled is False


def test_reddit_oauth_listing_stores_score_and_canonical_url(monkeypatch):
    monkeypatch.setenv("REDDIT_CLIENT_ID", "reddit-id")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "reddit-secret")
    monkeypatch.setenv("REDDIT_REFRESH_TOKEN", "reddit-refresh")
    listing = {
        "data": {
            "children": [
                {
                    "data": {
                        "name": "t3_abc",
                        "title": "Example database launch",
                        "url": "https://example.com/db?utm_source=reddit",
                        "score": 15,
                        "num_comments": 3,
                        "created_utc": 1796947200,
                        "stickied": False,
                        "selftext": "<p>FULL_ARTICLE</p>",
                    }
                }
            ]
        }
    }
    transport = ScriptedTransport()
    transport.add_post(
        "https://www.reddit.com/api/v1/access_token",
        b'{"access_token":"access-1","token_type":"bearer"}',
    )
    transport.add_get(
        "https://oauth.reddit.com/r/programming/new?limit=10&raw_json=1",
        json.dumps(listing).encode(),
    )
    documents = fetch_reddit(
        transport,
        since=datetime(2026, 12, 4, tzinfo=timezone.utc),
        limit=30,
        subreddits=("programming",),
    )
    posted_url, body, headers = transport.posts[0]
    assert posted_url == "https://www.reddit.com/api/v1/access_token"
    assert b"grant_type=refresh_token" in body
    assert "reddit-secret" not in posted_url
    assert headers["Authorization"].startswith("Basic ")
    assert transport.gets[0][0].startswith("https://oauth.reddit.com/")
    assert transport.gets[0][1]["Authorization"] == "bearer access-1"
    assert documents[0].external_id == "t3_abc"
    assert documents[0].canonical_url == "https://example.com/db"
    assert documents[0].audience_count == 15
    assert documents[0].description is None
    assert "FULL_ARTICLE" not in documents[0].title
    assert "FULL_ARTICLE" not in documents[0].canonical_url


def test_product_hunt_stays_off_without_the_stored_permission(db, monkeypatch):
    monkeypatch.setenv("PRODUCTHUNT_CLIENT_ID", "ph-id")
    monkeypatch.setenv("PRODUCTHUNT_CLIENT_SECRET", "ph-secret")
    run = _run(db)
    _enable_only(db)
    transport = ScriptedTransport()
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert "product_hunt" in summary.skipped
    assert all("producthunt.com" not in url for url, _body, _headers in transport.posts)
    row = db.get(SourceAdapter, "product_hunt")
    assert row is not None and row.enabled is False


def test_product_hunt_graphql_runs_after_permission_and_credentials(db, monkeypatch):
    monkeypatch.setenv("PRODUCTHUNT_CLIENT_ID", "ph-id")
    monkeypatch.setenv("PRODUCTHUNT_CLIENT_SECRET", "ph-secret")
    run = _run(db)
    _enable_only(db)
    settings = db.get(PipelineSettings, 1)
    assert settings is not None
    settings.product_hunt_commercial_use = True
    db.commit()
    transport = ScriptedTransport()
    transport.add_post(
        "https://api.producthunt.com/v2/oauth/token",
        b'{"access_token":"ph-access","token_type":"bearer"}',
    )
    transport.add_post(
        "https://api.producthunt.com/v2/api/graphql",
        json.dumps(
            {
                "data": {
                    "posts": {
                        "edges": [
                            {
                                "node": {
                                    "id": "ph-1",
                                    "name": "Example Hunt",
                                    "tagline": "A short tagline",
                                    "url": "https://www.producthunt.com/posts/example?utm_source=ph",
                                    "votesCount": 88,
                                    "commentsCount": 4,
                                    "createdAt": CREATED,
                                }
                            }
                        ]
                    }
                }
            }
        ).encode(),
    )
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert "product_hunt" not in summary.skipped
    item = db.scalar(select(SourceItem).where(SourceItem.adapter_id == "product_hunt"))
    assert item is not None
    assert transport.posts[0][0] == "https://api.producthunt.com/v2/oauth/token"
    assert b"client_credentials" in transport.posts[0][1]
    assert "ph-secret" not in transport.posts[0][0]
    query = json.loads(transport.posts[1][1])
    assert "featured: true" in query["query"]
    assert transport.posts[1][2]["Authorization"] == "Bearer ph-access"
    assert item.title == "Example Hunt"
    assert item.description == "A short tagline"
    assert item.audience_count == 88
    assert item.canonical_url == "https://producthunt.com/posts/example"


def test_trends_stays_off_until_official_credentials_parse(db, monkeypatch):
    monkeypatch.setenv("GOOGLE_TRENDS_CREDENTIALS", "not-json")
    run = _run(db)
    _enable_only(db)
    transport = ScriptedTransport()
    summary = discover(db, run.id, transport, now=NOW)
    db.commit()
    assert "search_trends" in summary.skipped
    assert all("searchtrends.googleapis.com" not in url for url, _headers in transport.gets)
    assert all("trends.google.com" not in url for url, _headers in transport.gets)
    row = db.get(SourceAdapter, "search_trends")
    assert row is not None and row.enabled is False


def test_trends_uses_the_official_alpha_api(monkeypatch):
    monkeypatch.setenv(
        "GOOGLE_TRENDS_CREDENTIALS",
        json.dumps({"access_token": "trends-access", "project_id": "trends-project"}),
    )
    transport = ScriptedTransport()
    transport.add_post(
        "https://searchtrends.googleapis.com/v1alpha:fetchTimeSeries",
        b'{"name":"v1alpha.abc-123"}',
    )
    transport.add_get(
        "https://searchtrends.googleapis.com/v1alpha/operations/v1alpha.abc-123",
        json.dumps(
            {
                "done": True,
                "response": {
                    "points": [
                        {
                            "time_range": {
                                "start_time": "2026-12-04",
                                "end_time": "2026-12-08",
                            },
                            "search_interest": 4400.0,
                            "scaled_search_interest": 62,
                        }
                    ]
                },
            }
        ).encode(),
    )
    documents = fetch_search_trends(
        transport,
        now=NOW,
        terms=("kubernetes",),
    )
    assert transport.posts[0][0] == "https://searchtrends.googleapis.com/v1alpha:fetchTimeSeries"
    assert transport.posts[0][2]["Authorization"] == "Bearer trends-access"
    assert transport.posts[0][2]["x-goog-user-project"] == "trends-project"
    request = json.loads(transport.posts[0][1])
    assert request["spec"]["expression"]["terms"][0]["value"] == "kubernetes"
    assert all(url.startswith("https://searchtrends.googleapis.com/") for url, _headers in transport.gets)
    assert documents[0].title == "kubernetes"
    assert documents[0].audience_count == 62
    assert documents[0].description == "Scaled search interest 62"
    assert documents[0].canonical_url.startswith("https://trends.google.com/trends/explore?")
    assert all("trends.google.com" not in url for url, _headers in transport.gets)
