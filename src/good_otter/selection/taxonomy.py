"""Keyword niches and the source default each adapter prefers."""

from __future__ import annotations

import re

from good_otter.sources.url import host_of

COUNTED_ADAPTERS = frozenset(
    {"hacker_news", "reddit_tech", "github_search_recent", "product_hunt"}
)
PUBLISHER_ADAPTERS = frozenset(
    {
        "aws_whats_new",
        "openai_news",
        "google_ai",
        "microsoft",
        "cloud_data",
        "tech_rss",
    }
)

TECHNOLOGY_TERMS = (
    "aws",
    "azure",
    "gcp",
    "google cloud",
    "kubernetes",
    "spark",
    "databricks",
    "python",
    "rust",
    "golang",
    "typescript",
    "react",
    "postgres",
    "postgresql",
    "kafka",
    "airflow",
    "github",
    "vscode",
    "llm",
    "gpt",
    "openai",
    "langchain",
    "pytorch",
    "s3",
    "bigquery",
    "terraform",
    "docker",
    "cve",
)

_FORBIDDEN = (
    "how to exploit",
    "exploit poc",
    "proof-of-concept exploit",
    "malware",
    "credential theft",
    "steal credentials",
    "ransomware",
)

_KEYWORD_NICHES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "llms_agents",
        ("llm", "gpt", "langchain", "ai agent", "agents", "tool use", "evals"),
    ),
    ("databricks_spark", ("databricks", "apache spark", "spark")),
    ("cybersecurity", ("cve", "vulnerability", "zero-day", "patched")),
    (
        "data_engineering",
        ("data pipeline", "warehouse", "orchestration", "lakehouse", "airflow"),
    ),
    (
        "programming_frameworks",
        ("python", "rust", "golang", "typescript", "react", "framework"),
    ),
    ("developer_tools", ("github", "vscode", "cli", "continuous integration", "editor")),
    ("aws_cloud", ("aws", "azure", "google cloud", "gcp", "amazon web services")),
    ("robotics_emerging", ("robot", "robotics", "drone")),
    ("ai", ("machine learning", "neural", "generative ai", "artificial intelligence", "foundation model")),
)


def keyword_niche(title: str) -> str | None:
    folded = _fold(title)
    if forbidden_topic(title):
        return None
    for slug, phrases in _KEYWORD_NICHES:
        if any(_has_term(folded, phrase) for phrase in phrases):
            return slug
    return None


def forbidden_topic(title: str) -> bool:
    folded = _fold(title)
    return any(phrase in folded for phrase in _FORBIDDEN)


def source_default(adapter_id: str, url: str) -> str | None:
    host = host_of(url)
    if adapter_id == "aws_whats_new":
        return "aws_cloud"
    if adapter_id == "cloud_data":
        if "databricks" in host:
            return "databricks_spark"
        if "aws.amazon.com" in host and "/blogs/aws/" in url:
            return "aws_cloud"
        return "data_engineering"
    if adapter_id in {"openai_news", "google_ai"}:
        return "ai"
    if adapter_id == "microsoft":
        if "azure" in host or "/azure" in url:
            return "aws_cloud"
        return "ai"
    if adapter_id in {"tech_rss", "github_search_recent"}:
        return "developer_tools"
    return None


def contains_technology(title: str) -> bool:
    folded = _fold(title)
    return any(_has_term(folded, term) for term in TECHNOLOGY_TERMS)


def _has_term(folded: str, term: str) -> bool:
    if " " in term:
        return term in folded
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", folded) is not None


def _fold(value: str) -> str:
    return " ".join(value.lower().replace("’", "'").split())
