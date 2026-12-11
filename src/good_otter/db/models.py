"""Tables for the daily pipeline. Column names follow the architecture ER diagram."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from good_otter.db.base import Base
from good_otter.db.checks import MODES, PUBLISH_STATUSES, RUN_STATUSES, STAGE_STATUSES, sql_in


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class PipelineSettings(Base):
    __tablename__ = "pipeline_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="pipeline_settings_singleton"),
        CheckConstraint(sql_in("mode", MODES), name="pipeline_settings_mode"),
        CheckConstraint(
            "target_duration_seconds BETWEEN 45 AND 90",
            name="pipeline_settings_duration",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    emergency_stop: Mapped[bool] = mapped_column(Boolean, nullable=False)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False)
    timezone: Mapped[str] = mapped_column(Text, nullable=False)
    local_time: Mapped[str] = mapped_column(Text, nullable=False)
    frequency: Mapped[str] = mapped_column(Text, nullable=False)
    target_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    max_age_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    max_posts_per_platform_per_day: Mapped[int] = mapped_column(Integer, nullable=False)
    product_hunt_commercial_use: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class Niche(Base):
    __tablename__ = "niches"

    slug: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    excluded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="pipeline_runs_idempotency_key_key"),
        CheckConstraint(sql_in("status", RUN_STATUSES), name="pipeline_runs_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    selected_topic_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "topic_candidates.id",
            name="fk_pipeline_runs_selected_topic_id",
            use_alter=True,
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class SourceAdapter(Base):
    __tablename__ = "source_adapters"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    access_kind: Mapped[str] = mapped_column(Text, nullable=False)
    feed_url: Mapped[str | None] = mapped_column(Text, nullable=True)


class TopicCandidate(Base):
    __tablename__ = "topic_candidates"
    __table_args__ = (
        Index(
            "topic_candidates_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    niche_slug: Mapped[str | None] = mapped_column(
        Text, ForeignKey("niches.slug"), nullable=True
    )
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)


class SourceItem(Base):
    __tablename__ = "source_items"
    __table_args__ = (
        UniqueConstraint("adapter_id", "external_id", name="source_items_adapter_external_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    adapter_id: Mapped[str] = mapped_column(
        Text, ForeignKey("source_adapters.id"), nullable=False
    )
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    audience_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    topic_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("topic_candidates.id", ondelete="CASCADE"), nullable=True
    )


class TopicScore(Base):
    __tablename__ = "topic_scores"

    topic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("topic_candidates.id", ondelete="CASCADE"), primary_key=True
    )
    freshness: Mapped[int] = mapped_column(Integer, nullable=False)
    audience_interest: Mapped[int] = mapped_column(Integer, nullable=False)
    technology_relevance: Mapped[int] = mapped_column(Integer, nullable=False)
    uniqueness: Mapped[int] = mapped_column(Integer, nullable=False)
    video_potential: Mapped[int] = mapped_column(Integer, nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)


class PipelineStageRun(Base):
    __tablename__ = "pipeline_stage_runs"
    __table_args__ = (
        UniqueConstraint("run_id", "stage", name="pipeline_stage_runs_run_stage_key"),
        UniqueConstraint("run_id", "position", name="pipeline_stage_runs_run_position_key"),
        CheckConstraint(sql_in("status", STAGE_STATUSES), name="pipeline_stage_runs_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    stage: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    input_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_hash: Mapped[str | None] = mapped_column(Text, nullable=True)


class TopicCitation(Base):
    __tablename__ = "topic_citations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    topic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("topic_candidates.id", ondelete="CASCADE"), nullable=False
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    quote_excerpt: Mapped[str] = mapped_column(Text, nullable=False)


class FactCheck(Base):
    __tablename__ = "fact_checks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    topic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("topic_candidates.id", ondelete="CASCADE"), nullable=False
    )
    verdict: Mapped[str] = mapped_column(Text, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Script(Base):
    __tablename__ = "scripts"
    __table_args__ = (UniqueConstraint("run_id", name="scripts_run_id_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    hook: Mapped[str] = mapped_column(Text, nullable=False)
    what_happened: Mapped[str] = mapped_column(Text, nullable=False)
    why_it_matters: Mapped[str] = mapped_column(Text, nullable=False)
    practical_example: Mapped[str] = mapped_column(Text, nullable=False)
    cta: Mapped[str] = mapped_column(Text, nullable=False)


class Storyboard(Base):
    __tablename__ = "storyboards"
    __table_args__ = (UniqueConstraint("script_id", name="storyboards_script_id_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    script_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("scripts.id", ondelete="CASCADE"), nullable=False
    )


class StoryboardScene(Base):
    __tablename__ = "storyboard_scenes"
    __table_args__ = (
        UniqueConstraint("storyboard_id", "position", name="storyboard_scenes_position_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    storyboard_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("storyboards.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    spoken_text: Mapped[str] = mapped_column(Text, nullable=False)
    visual_prompt: Mapped[str] = mapped_column(Text, nullable=False)


class Video(Base):
    __tablename__ = "videos"
    __table_args__ = (UniqueConstraint("run_id", name="videos_run_id_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    master_object_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_object_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    music_omitted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    content_hash: Mapped[str | None] = mapped_column(Text, nullable=True)


class MediaAsset(Base):
    __tablename__ = "media_assets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    scene_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("storyboard_scenes.id", ondelete="SET NULL"), nullable=True
    )
    video_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("videos.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    license_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    license_ref: Mapped[str | None] = mapped_column(Text, nullable=True)


class PlatformCaption(Base):
    __tablename__ = "platform_captions"
    __table_args__ = (
        UniqueConstraint("video_id", "platform", name="platform_captions_video_platform_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    video_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("videos.id", ondelete="CASCADE"), nullable=False
    )
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)


class TikTokConsent(Base):
    """Per-video TikTok choices. Nothing here is filled in when the operator leaves it blank."""

    __tablename__ = "tiktok_consents"
    __table_args__ = (UniqueConstraint("video_id", name="tiktok_consents_video_id_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    video_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("videos.id", ondelete="CASCADE"), nullable=False
    )
    privacy_level: Mapped[str | None] = mapped_column(Text, nullable=True)
    allow_comment: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    allow_duet: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    allow_stitch: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    brand_organic: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    brand_content: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    music_confirmation_accepted: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class ConnectedAccount(Base):
    __tablename__ = "connected_accounts"
    __table_args__ = (
        UniqueConstraint(
            "platform",
            "external_account_id",
            name="connected_accounts_platform_external_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    external_account_id: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    autonomous_opt_in_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    token_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)


class PublishAttempt(Base):
    __tablename__ = "publish_attempts"
    __table_args__ = (
        UniqueConstraint(
            "video_id",
            "connected_account_id",
            name="publish_attempts_video_account_key",
        ),
        CheckConstraint(sql_in("status", PUBLISH_STATUSES), name="publish_attempts_status"),
        CheckConstraint(
            "status <> 'published' OR ("
            "provider_post_id IS NOT NULL AND confirmed_at IS NOT NULL "
            "AND confirmed_url IS NOT NULL)",
            name="publish_attempts_confirmed",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    video_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("videos.id", ondelete="CASCADE"), nullable=False
    )
    connected_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("connected_accounts.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    provider_post_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirmed_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    asserted_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AnalyticsSnapshot(Base):
    __tablename__ = "analytics_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    publish_attempt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("publish_attempts.id", ondelete="CASCADE"), nullable=False
    )
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shares: Mapped[int | None] = mapped_column(Integer, nullable=True)
    engagement: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    retention: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    impression_count: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    platform_engagement: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    engagement_formula: Mapped[str | None] = mapped_column(Text, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class SelectionPrior(Base):
    __tablename__ = "selection_priors"

    niche_slug: Mapped[str] = mapped_column(
        Text, ForeignKey("niches.slug"), primary_key=True
    )
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False)
    median_engagement: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=_uuid)
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False
    )
    stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    event: Mapped[str] = mapped_column(Text, nullable=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
