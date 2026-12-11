"""Pull documented metrics for published attempts and refresh selection priors."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.analytics.instagram import fetch_instagram, insights_scope
from good_otter.analytics.linkedin import fetch_linkedin, organization_readable
from good_otter.analytics.metrics import Metrics, interactions_over_views
from good_otter.analytics.priors import update_selection_priors
from good_otter.analytics.tiktok import business_scope, fetch_tiktok, list_scope
from good_otter.analytics.youtube import analytics_scope, fetch_youtube
from good_otter.crypto import decrypt_token
from good_otter.db.models import (
    AnalyticsSnapshot,
    ConnectedAccount,
    PipelineRun,
    PublishAttempt,
    Video,
)
from good_otter.settings import (
    linkedin_configured,
    meta_configured,
    tiktok_configured,
    youtube_configured,
)
from good_otter.sources.errors import SourceUnavailable
from good_otter.sources.http import get_transport


@dataclass(frozen=True)
class AnalyticsSummary:
    snapshot_count: int = 0
    blocked_reason: str | None = None


def collect_analytics(session: Session, run_id) -> AnalyticsSummary:
    run = session.get(PipelineRun, run_id)
    if run is None:
        return AnalyticsSummary(blocked_reason="run_not_found")
    attempts = list(
        session.scalars(
            select(PublishAttempt)
            .join(Video, PublishAttempt.video_id == Video.id)
            .where(Video.run_id == run.id, PublishAttempt.status == "published")
        ).all()
    )
    for attempt in attempts:
        account = session.get(ConnectedAccount, attempt.connected_account_id)
        metrics = _metrics(account, attempt.provider_post_id or "")
        engagement, formula = interactions_over_views(
            metrics.views, metrics.likes, metrics.comments, metrics.shares
        )
        session.add(
            AnalyticsSnapshot(
                publish_attempt_id=attempt.id,
                views=metrics.views,
                likes=metrics.likes,
                comments=metrics.comments,
                shares=metrics.shares,
                engagement=engagement,
                retention=metrics.retention,
                impression_count=metrics.impression_count,
                platform_engagement=metrics.platform_engagement,
                engagement_formula=formula,
            )
        )
    update_selection_priors(session)
    session.flush()
    return AnalyticsSummary(snapshot_count=len(attempts))


def _metrics(account: ConnectedAccount | None, post_id: str) -> Metrics:
    if account is None or not account.token_ciphertext or not post_id:
        return Metrics()
    try:
        refresh = decrypt_token(account.token_ciphertext)
    except Exception:
        return Metrics()
    transport = get_transport()
    try:
        if account.platform == "youtube" and youtube_configured():
            return fetch_youtube(transport, refresh, post_id, account.scopes)
        if account.platform == "instagram" and meta_configured() and insights_scope(account.scopes):
            return fetch_instagram(transport, refresh, post_id)
        if account.platform == "tiktok" and tiktok_configured() and (
            list_scope(account.scopes) or business_scope(account.scopes)
        ):
            return fetch_tiktok(transport, refresh, post_id, account.external_account_id, account.scopes)
        if (
            account.platform == "linkedin"
            and linkedin_configured()
            and organization_readable(account.scopes, account.external_account_id)
        ):
            return fetch_linkedin(transport, refresh, account.external_account_id, post_id)
    except SourceUnavailable:
        return Metrics()
    return Metrics()
