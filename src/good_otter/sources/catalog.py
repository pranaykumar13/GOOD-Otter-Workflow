"""Adapter catalog. Public feeds are enabled. Credentialed sources are registered and left off."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection


@dataclass(frozen=True)
class FeedEndpoint:
    url: str
    allowed_hosts: frozenset[str]


@dataclass(frozen=True)
class AdapterSpec:
    id: str
    access_kind: str
    enabled: bool
    kind: str
    feeds: tuple[FeedEndpoint, ...] = ()


def _feed(url: str, *hosts: str) -> FeedEndpoint:
    return FeedEndpoint(url=url, allowed_hosts=frozenset(hosts))


CATALOG: tuple[AdapterSpec, ...] = (
    AdapterSpec(
        id="hacker_news",
        access_kind="firebase",
        enabled=True,
        kind="hacker_news",
        feeds=(
            _feed(
                "https://hacker-news.firebaseio.com/v0/",
                "hacker-news.firebaseio.com",
                "news.ycombinator.com",
            ),
        ),
    ),
    AdapterSpec(
        id="aws_whats_new",
        access_kind="rss",
        enabled=True,
        kind="rss",
        feeds=(_feed("https://aws.amazon.com/about-aws/whats-new/recent/feed/", "aws.amazon.com"),),
    ),
    AdapterSpec(
        id="openai_news",
        access_kind="rss",
        enabled=True,
        kind="rss",
        feeds=(_feed("https://openai.com/news/rss.xml", "openai.com"),),
    ),
    AdapterSpec(
        id="google_ai",
        access_kind="rss",
        enabled=True,
        kind="rss",
        feeds=(
            _feed("https://blog.google/technology/ai/rss/", "blog.google"),
            _feed("https://deepmind.google/blog/rss.xml", "deepmind.google"),
            _feed(
                "https://cloudblog.withgoogle.com/rss/",
                "cloudblog.withgoogle.com",
                "cloud.google.com",
            ),
        ),
    ),
    AdapterSpec(
        id="microsoft",
        access_kind="rss",
        enabled=True,
        kind="rss",
        feeds=(
            _feed("https://azure.microsoft.com/en-us/blog/feed/", "azure.microsoft.com"),
            _feed("https://www.microsoft.com/en-us/research/feed/", "microsoft.com"),
        ),
    ),
    AdapterSpec(
        id="cloud_data",
        access_kind="rss",
        enabled=True,
        kind="rss",
        feeds=(
            _feed("https://aws.amazon.com/blogs/big-data/feed/", "aws.amazon.com"),
            _feed(
                "https://docs.cloud.google.com/feeds/gcp-release-notes.xml",
                "docs.cloud.google.com",
                "cloud.google.com",
            ),
            _feed("https://www.databricks.com/feed", "databricks.com"),
            _feed("https://aws.amazon.com/blogs/aws/feed/", "aws.amazon.com"),
        ),
    ),
    AdapterSpec(
        id="tech_rss",
        access_kind="rss",
        enabled=True,
        kind="rss",
        feeds=(
            _feed(
                "https://github.blog/feed/",
                "github.blog",
                "blog.github.com",
            ),
        ),
    ),
    AdapterSpec(
        id="github_search_recent",
        access_kind="github_search",
        enabled=True,
        kind="github_search",
    ),
    AdapterSpec(
        id="reddit_tech",
        access_kind="reddit_oauth",
        enabled=False,
        kind="reddit",
    ),
    AdapterSpec(
        id="product_hunt",
        access_kind="product_hunt_graphql",
        enabled=False,
        kind="product_hunt",
    ),
    AdapterSpec(
        id="search_trends",
        access_kind="google_trends_alpha",
        enabled=False,
        kind="search_trends",
    ),
)

PUBLIC_ADAPTER_IDS = tuple(spec.id for spec in CATALOG if spec.enabled)
DISABLED_ADAPTER_IDS = tuple(spec.id for spec in CATALOG if not spec.enabled)


def seed_source_adapters(connection: Connection) -> None:
    for spec in CATALOG:
        connection.execute(
            text(
                """
                INSERT INTO source_adapters (id, enabled, access_kind, feed_url)
                VALUES (:id, :enabled, :access_kind, :feed_url)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": spec.id,
                "enabled": spec.enabled,
                "access_kind": spec.access_kind,
                "feed_url": spec.feeds[0].url if spec.feeds else None,
            },
        )
