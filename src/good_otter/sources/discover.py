"""Fetch adapters that are allowed on this run and cluster stories."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.db.models import AuditEvent, SourceAdapter, SourceItem, TopicCandidate
from good_otter.logging import log_event
from good_otter.pipeline.scheduler import load_settings
from good_otter.sources.catalog import CATALOG, AdapterSpec, seed_source_adapters
from good_otter.sources.credentials import GATED_ADAPTERS, adapter_ready
from good_otter.sources.errors import NotAFeed, SourceUnavailable
from good_otter.sources.github_search import fetch_github_search
from good_otter.sources.hacker_news import fetch_hacker_news
from good_otter.sources.http import Transport
from good_otter.sources.parse import SourceDocument, parse_feed
from good_otter.sources.product_hunt import fetch_product_hunt
from good_otter.sources.reddit import fetch_reddit
from good_otter.sources.trends import fetch_search_trends
from good_otter.sources.url import host_of, normalize_title

ITEM_LIMIT = 30


@dataclass(frozen=True)
class DiscoverSummary:
    item_count: int
    topic_count: int
    disabled: tuple[str, ...]
    skipped: tuple[str, ...] = ()


def discover(
    session: Session,
    run_id: UUID,
    transport: Transport,
    *,
    now: datetime | None = None,
) -> DiscoverSummary:
    seed_source_adapters(session.connection())
    settings = load_settings(session)
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    since = current - timedelta(hours=settings.max_age_hours)
    collected: list[tuple[str, SourceDocument]] = []
    disabled: list[str] = []
    skipped: list[str] = []
    for spec in CATALOG:
        row = session.get(SourceAdapter, spec.id)
        if row is None:
            continue
        if spec.id in GATED_ADAPTERS:
            allowed, reason = adapter_ready(
                spec.id,
                commercial_use=settings.product_hunt_commercial_use,
            )
            if not allowed:
                row.enabled = False
                skipped.append(spec.id)
                log_event(
                    level="warning",
                    service="trend_discovery",
                    event="adapter_skipped",
                    run_id=run_id,
                    stage="discover",
                    adapter_id=spec.id,
                    reason=reason,
                )
                continue
            row.enabled = True
        elif not row.enabled:
            continue
        try:
            documents = _fetch(spec, transport, now=current, since=since)
        except SourceUnavailable:
            log_event(
                level="warning",
                service="trend_discovery",
                event="adapter_skipped",
                run_id=run_id,
                stage="discover",
                adapter_id=spec.id,
            )
            continue
        except NotAFeed as exc:
            row.enabled = False
            disabled.append(spec.id)
            session.add(
                AuditEvent(run_id=run_id, stage="discover", event=f"adapter_disabled:{spec.id}")
            )
            log_event(
                level="warning",
                service="trend_discovery",
                event="adapter_disabled",
                run_id=run_id,
                stage="discover",
                adapter_id=spec.id,
                reason=exc.reason,
            )
            continue
        collected.extend((spec.id, document) for document in documents)
    topics, items = _cluster(session, run_id, collected)
    log_event(
        level="info",
        service="trend_discovery",
        event="discovered",
        run_id=run_id,
        stage="discover",
        item_count=items,
        topic_count=topics,
    )
    return DiscoverSummary(
        item_count=items,
        topic_count=topics,
        disabled=tuple(disabled),
        skipped=tuple(skipped),
    )


def _fetch(
    spec: AdapterSpec,
    transport: Transport,
    *,
    now: datetime,
    since: datetime,
) -> list[SourceDocument]:
    if spec.kind == "hacker_news":
        return fetch_hacker_news(transport, since=since, limit=ITEM_LIMIT)
    if spec.kind == "github_search":
        return fetch_github_search(transport, now=now, since=since, limit=ITEM_LIMIT)
    if spec.kind == "reddit":
        return fetch_reddit(transport, since=since, limit=ITEM_LIMIT)
    if spec.kind == "product_hunt":
        return fetch_product_hunt(transport, since=since, limit=ITEM_LIMIT)
    if spec.kind == "search_trends":
        return fetch_search_trends(transport, now=now)
    if spec.kind != "rss":
        return []
    documents: list[SourceDocument] = []
    for feed in spec.feeds:
        response = transport.get(feed.url)
        allowed = set(feed.allowed_hosts)
        allowed.add(host_of(feed.url))
        allowed.add(host_of(response.url))
        documents.extend(parse_feed(spec.id, response, allowed))
    kept = [
        document
        for document in documents
        if document.published_at is None or document.published_at >= since
    ]
    return kept[:ITEM_LIMIT]


def _cluster(
    session: Session,
    run_id: UUID,
    collected: list[tuple[str, SourceDocument]],
) -> tuple[int, int]:
    groups: dict[tuple[str, str], list[tuple[str, SourceDocument]]] = {}
    for adapter_id, document in collected:
        key = (document.canonical_url, normalize_title(document.title))
        groups.setdefault(key, []).append((adapter_id, document))
    topic_count = 0
    item_count = 0
    for (canonical_url, _title_key), members in groups.items():
        candidate = TopicCandidate(
            run_id=run_id,
            canonical_url=canonical_url,
            title=members[0][1].title,
            state="discovered",
        )
        session.add(candidate)
        session.flush()
        topic_count += 1
        for adapter_id, document in members:
            exists = session.scalar(
                select(SourceItem.id).where(
                    SourceItem.adapter_id == adapter_id,
                    SourceItem.external_id == document.external_id,
                )
            )
            if exists is not None:
                continue
            session.add(
                SourceItem(
                    adapter_id=adapter_id,
                    external_id=document.external_id,
                    canonical_url=document.canonical_url,
                    title=document.title,
                    description=document.description,
                    audience_count=document.audience_count,
                    published_at=document.published_at,
                    topic_id=candidate.id,
                )
            )
            item_count += 1
    session.flush()
    return topic_count, item_count
