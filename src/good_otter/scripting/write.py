"""Write the five script sections and scene rows. Speech time is 150 words per minute."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from good_otter.db.models import (
    FactCheck,
    PipelineRun,
    Script,
    Storyboard,
    StoryboardScene,
    TopicCandidate,
    TopicCitation,
)
from good_otter.research.model import ProviderUnavailable
from good_otter.scripting.model import ScriptDraft, get_model
from good_otter.settings import llm_api_key, llm_configured, llm_provider
from good_otter.sources.text import plain_excerpt

MISSING_PROVIDER = "blocked_missing_provider"
SPEECH_TIME = "speech_time_out_of_range"
WORDS_PER_MINUTE = 150
MIN_SECONDS = Decimal(45)
MAX_SECONDS = Decimal(90)
SECTION_LIMIT = 20_000

SECTION_FIELDS = (
    "hook",
    "what_happened",
    "why_it_matters",
    "practical_example",
    "cta",
)


@dataclass(frozen=True)
class ScriptSummary:
    blocked_reason: str | None = None
    rejected_reason: str | None = None
    speech_seconds: Decimal | None = None


@dataclass(frozen=True)
class StoryboardSummary:
    blocked_reason: str | None = None
    rejected_reason: str | None = None
    scene_count: int = 0
    duration_ms: int = 0


def write_script(session: Session, run_id) -> ScriptSummary:
    if not llm_configured():
        return ScriptSummary(blocked_reason=MISSING_PROVIDER)
    run = session.get(PipelineRun, run_id)
    if run is None:
        return ScriptSummary(blocked_reason="run_not_found")
    if run.selected_topic_id is None:
        return ScriptSummary(blocked_reason="no_selected_topic")
    passed = session.scalar(
        select(FactCheck.id).where(
            FactCheck.topic_id == run.selected_topic_id,
            FactCheck.verdict == "passed",
        )
    )
    if passed is None:
        return ScriptSummary(blocked_reason="fact_check_required")
    notes = [
        row.quote_excerpt
        for row in session.scalars(
            select(TopicCitation).where(TopicCitation.topic_id == run.selected_topic_id)
        ).all()
        if row.quote_excerpt.strip()
    ]
    if not notes:
        return ScriptSummary(blocked_reason="missing_citation")
    topic_title = _title(session, run)
    provider = llm_provider() or ""
    api_key = llm_api_key() or ""
    try:
        draft = get_model().script(
            provider=provider,
            api_key=api_key,
            title=topic_title,
            notes=notes,
        )
    except ProviderUnavailable:
        return ScriptSummary(blocked_reason="provider_unavailable")
    sections = _sections(draft)
    if sections is None:
        return ScriptSummary(rejected_reason="incomplete_script")
    seconds = speech_seconds(sum(len(section.split()) for section in sections))
    if not _in_range(seconds):
        return ScriptSummary(rejected_reason=SPEECH_TIME, speech_seconds=seconds)
    session.execute(delete(Script).where(Script.run_id == run.id))
    session.add(
        Script(
            run_id=run.id,
            hook=sections[0],
            what_happened=sections[1],
            why_it_matters=sections[2],
            practical_example=sections[3],
            cta=sections[4],
        )
    )
    session.flush()
    return ScriptSummary(speech_seconds=seconds)


def write_storyboard(session: Session, run_id) -> StoryboardSummary:
    if not llm_configured():
        return StoryboardSummary(blocked_reason=MISSING_PROVIDER)
    run = session.get(PipelineRun, run_id)
    if run is None:
        return StoryboardSummary(blocked_reason="run_not_found")
    script = session.scalar(select(Script).where(Script.run_id == run.id))
    if script is None:
        return StoryboardSummary(blocked_reason="script_required")
    sections = [script.hook, script.what_happened, script.why_it_matters, script.practical_example, script.cta]
    provider = llm_provider() or ""
    api_key = llm_api_key() or ""
    try:
        drafts = get_model().scenes(provider=provider, api_key=api_key, sections=sections)
    except ProviderUnavailable:
        return StoryboardSummary(blocked_reason="provider_unavailable")
    prompts = [_prompt(draft.visual_prompt) for draft in drafts]
    if len(prompts) != len(sections) or any(prompt is None for prompt in prompts):
        return StoryboardSummary(rejected_reason="incomplete_storyboard")
    total_ms = estimate_ms(sum(len(section.split()) for section in sections))
    scene_ms = _durations([len(section.split()) for section in sections], total_ms)
    if sum(scene_ms) != total_ms or any(duration <= 0 for duration in scene_ms):
        return StoryboardSummary(rejected_reason="duration_mismatch")
    if abs(sum(scene_ms) - total_ms) > 500:
        return StoryboardSummary(rejected_reason="duration_mismatch")
    existing = session.scalar(select(Storyboard).where(Storyboard.script_id == script.id))
    if existing is not None:
        session.delete(existing)
        session.flush()
    board = Storyboard(script_id=script.id)
    session.add(board)
    session.flush()
    for position, (section, prompt, duration) in enumerate(zip(sections, prompts, scene_ms, strict=True), start=1):
        session.add(
            StoryboardScene(
                storyboard_id=board.id,
                position=position,
                duration_ms=duration,
                spoken_text=section,
                visual_prompt=prompt or "",
            )
        )
    session.flush()
    return StoryboardSummary(scene_count=len(sections), duration_ms=total_ms)


def speech_seconds(word_count: int) -> Decimal:
    return Decimal(word_count) * Decimal(60) / Decimal(WORDS_PER_MINUTE)


def estimate_ms(word_count: int) -> int:
    return word_count * 60_000 // WORDS_PER_MINUTE


def _in_range(seconds: Decimal) -> bool:
    return MIN_SECONDS <= seconds <= MAX_SECONDS


def _sections(draft: ScriptDraft) -> list[str] | None:
    cleaned = [_prompt(getattr(draft, field)) for field in SECTION_FIELDS]
    if any(section is None for section in cleaned):
        return None
    return [section for section in cleaned if section is not None]


def _prompt(value: str) -> str | None:
    return plain_excerpt(value, limit=SECTION_LIMIT)


def _title(session: Session, run: PipelineRun) -> str:
    topic = session.get(TopicCandidate, run.selected_topic_id)
    if topic is None:
        return ""
    return topic.title


def _durations(section_words: list[int], total_ms: int) -> list[int]:
    total_words = sum(section_words)
    allocated = 0
    durations: list[int] = []
    for index, count in enumerate(section_words):
        if index == len(section_words) - 1:
            durations.append(total_ms - allocated)
        else:
            share = total_ms * count // total_words
            durations.append(share)
            allocated += share
    return durations
