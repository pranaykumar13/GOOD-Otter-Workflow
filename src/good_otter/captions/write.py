"""Write platform caption rows from the script. Text only, with no social call."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from good_otter.captions.limits import PLATFORMS, REQUIRED
from good_otter.captions.model import get_model
from good_otter.db.models import PipelineRun, PlatformCaption, Script, Video
from good_otter.research.model import ProviderUnavailable
from good_otter.settings import llm_api_key, llm_configured, llm_provider

MISSING_PROVIDER = "blocked_missing_provider"


@dataclass(frozen=True)
class CaptionSummary:
    blocked_reason: str | None = None
    rejected_reason: str | None = None
    caption_count: int = 0


def write_captions(session: Session, run_id) -> CaptionSummary:
    if not llm_configured():
        return CaptionSummary(blocked_reason=MISSING_PROVIDER)
    run = session.get(PipelineRun, run_id)
    if run is None:
        return CaptionSummary(blocked_reason="run_not_found")
    script = session.scalar(select(Script).where(Script.run_id == run.id))
    if script is None:
        return CaptionSummary(blocked_reason="script_required")
    video = session.scalar(select(Video).where(Video.run_id == run.id))
    if video is None:
        return CaptionSummary(blocked_reason="video_required")
    sections = [script.hook, script.what_happened, script.why_it_matters, script.practical_example, script.cta]
    provider = llm_provider() or ""
    api_key = llm_api_key() or ""
    try:
        drafts = get_model().captions(provider=provider, api_key=api_key, sections=sections)
    except ProviderUnavailable:
        return CaptionSummary(blocked_reason="provider_unavailable")
    rows = _rows(drafts)
    if rows is None:
        return CaptionSummary(rejected_reason="incomplete_captions")
    session.execute(delete(PlatformCaption).where(PlatformCaption.video_id == video.id))
    session.flush()
    for platform, title, body in rows:
        session.add(PlatformCaption(video_id=video.id, platform=platform, title=title, body=body))
    session.flush()
    return CaptionSummary(caption_count=len(rows))


def _rows(drafts: list) -> list[tuple[str, str, str]] | None:
    if len(drafts) != len(PLATFORMS):
        return None
    stored: dict[str, tuple[str, str]] = {}
    for draft in drafts:
        platform = str(getattr(draft, "platform", "") or "").strip().lower()
        if platform not in REQUIRED or platform in stored:
            return None
        title = _plain(getattr(draft, "title", None)) or ""
        body = _plain(getattr(draft, "body", None)) or ""
        if "title" in REQUIRED[platform] and not title:
            return None
        if "body" in REQUIRED[platform] and not body:
            return None
        stored[platform] = (title, body)
    if set(stored) != set(PLATFORMS):
        return None
    return [(platform, stored[platform][0], stored[platform][1]) for platform in PLATFORMS]


def _plain(value: str | None) -> str | None:
    if not value:
        return None
    without_tags = re.sub(r"<[^>]+>", " ", value)
    text = unescape(without_tags)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None
