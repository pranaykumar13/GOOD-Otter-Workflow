"""Validate a rendered package. Failure blocks publish and writes no attempt."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from good_otter.db.models import (
    ConnectedAccount,
    MediaAsset,
    PipelineRun,
    PlatformCaption,
    Script,
    TopicCandidate,
    TopicCitation,
    Video,
)
from good_otter.media.providers import license_ok
from good_otter.media.store import StoreUnavailable, get_store
from good_otter.pipeline.scheduler import load_settings
from good_otter.selection.select import PRIMARY_HOSTS
from good_otter.selection.taxonomy import forbidden_topic
from good_otter.sources.url import host_of

MIN_MS = 45_000
MAX_MS = 90_000
WIDTH = 1080
HEIGHT = 1920
CAPTION_LIMITS = {
    "youtube": {"title": 100, "body": 5000, "title_utf16": False},
    "instagram": {"title": None, "body": 2200, "title_utf16": False},
    "linkedin": {"title": None, "body": 3000, "title_utf16": False},
    "tiktok": {"title": 2200, "body": None, "title_utf16": True},
}
_SENSITIVE = (
    "unpublished zero-day",
    "unpublished zero day",
    "leaked personal data",
    "leaked personal information",
)


@dataclass(frozen=True)
class ValidationSummary:
    run_status: str
    reason: str


def validate_package(session: Session, run_id) -> ValidationSummary:
    run = session.get(PipelineRun, run_id)
    if run is None:
        return ValidationSummary("blocked", "run_not_found")
    settings = load_settings(session)
    if settings.emergency_stop:
        return _fail(session, run, "emergency_stop")
    video = session.scalar(select(Video).where(Video.run_id == run.id))
    if video is None or not video.master_object_key:
        return _fail(session, run, "missing_master")
    if video.duration_ms is None or not MIN_MS <= video.duration_ms <= MAX_MS:
        return _fail(session, run, "duration")
    assets = list(session.scalars(select(MediaAsset).where(MediaAsset.run_id == run.id)).all())
    if not assets or any(not license_ok(asset.license_kind, asset.license_ref) for asset in assets):
        return _fail(session, run, "empty_license")
    captions = list(session.scalars(select(PlatformCaption).where(PlatformCaption.video_id == video.id)).all())
    if captions and _caption_overflow(captions):
        return _fail(session, run, "caption_length")
    if _sensitive(session, run):
        return _fail(session, run, "sensitive_topic")
    try:
        master = get_store().get(video.master_object_key)
    except StoreUnavailable:
        return _fail(session, run, "missing_master")
    digest = hashlib.sha256(master).hexdigest()
    video.content_hash = digest
    probed = _probe(master)
    if probed is None:
        return _fail(session, run, "duration")
    width, height, seconds = probed
    if not _duration_matches(video.duration_ms, seconds):
        return _fail(session, run, "duration")
    if not _aspect_ok(width, height):
        return _fail(session, run, "aspect_ratio")
    duplicate = session.scalar(
        select(Video.id).where(Video.content_hash == digest, Video.id != video.id).limit(1)
    )
    if duplicate is not None:
        return _fail(session, run, "duplicate_video")
    run.updated_at = datetime.now(timezone.utc)
    if settings.mode == "approval":
        run.status = "awaiting_approval"
        session.flush()
        return ValidationSummary("awaiting_approval", "awaiting_approval")
    opted_in = session.scalar(
        select(ConnectedAccount.id).where(ConnectedAccount.autonomous_opt_in_at.is_not(None)).limit(1)
    )
    run.status = "running"
    session.flush()
    if opted_in is None:
        return ValidationSummary("running", "not_opted_in")
    return ValidationSummary("running", "opted_in")


def _fail(session: Session, run: PipelineRun, reason: str) -> ValidationSummary:
    run.status = "blocked"
    run.updated_at = datetime.now(timezone.utc)
    session.flush()
    return ValidationSummary("blocked", reason)


def _caption_overflow(captions: list[PlatformCaption]) -> bool:
    for caption in captions:
        limits = CAPTION_LIMITS.get(caption.platform)
        if limits is None:
            return True
        title_limit = limits["title"]
        body_limit = limits["body"]
        title_length = _utf16_len(caption.title) if limits["title_utf16"] else len(caption.title)
        if title_limit is not None and title_length > title_limit:
            return True
        if body_limit is not None and len(caption.body) > body_limit:
            return True
    return False


def _utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _sensitive(session: Session, run: PipelineRun) -> bool:
    parts: list[str] = []
    script = session.scalar(select(Script).where(Script.run_id == run.id))
    if script is not None:
        parts.extend([script.hook, script.what_happened, script.why_it_matters, script.practical_example, script.cta])
    topic = session.get(TopicCandidate, run.selected_topic_id) if run.selected_topic_id else None
    urls: list[str] = []
    if topic is not None:
        parts.append(topic.title)
        urls = list(
            session.scalars(select(TopicCitation.url).where(TopicCitation.topic_id == topic.id)).all()
        )
    text = " ".join(parts)
    folded = text.lower().replace("’", "'")
    if forbidden_topic(folded) or any(phrase in folded for phrase in _SENSITIVE):
        return True
    if topic is not None and topic.niche_slug == "cybersecurity":
        if "advisory" not in folded and not any(_primary(url) for url in urls):
            return True
    return False


def _primary(url: str) -> bool:
    host = host_of(url)
    if host.startswith("docs."):
        return True
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in PRIMARY_HOSTS)


def _duration_matches(duration_ms: int, seconds: float) -> bool:
    if not 45 <= seconds <= 90:
        return False
    return abs(seconds - (duration_ms / 1000)) <= 0.5


def _aspect_ok(width: int, height: int) -> bool:
    if width == WIDTH and height == HEIGHT:
        return True
    return width == height and width > 0


def _probe(body: bytes) -> tuple[int, int, float] | None:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as handle:
        handle.write(body)
        handle.flush()
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=width,height:format=duration",
                "-select_streams",
                "v:0",
                "-of",
                "json",
                handle.name,
            ],
            capture_output=True,
            check=False,
            text=True,
        )
    if probe.returncode != 0:
        return None
    payload = json.loads(probe.stdout)
    streams = payload.get("streams") or []
    if not streams:
        return None
    duration = payload.get("format", {}).get("duration")
    if duration is None:
        return None
    return int(streams[0]["width"]), int(streams[0]["height"]), float(duration)
