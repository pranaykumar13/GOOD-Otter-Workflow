"""Store short attributed excerpts. Do not fetch or keep article HTML."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from good_otter.db.models import FactCheck, PipelineRun, SourceItem, TopicCandidate, TopicCitation
from good_otter.research.model import (
    CitationDraft,
    ProviderUnavailable,
    SourceNote,
    SpokenClaim,
    get_model,
)
from good_otter.selection.select import fails_rumor_gate
from good_otter.settings import llm_api_key, llm_configured, llm_provider
from good_otter.sources.text import plain_excerpt
from good_otter.sources.url import canonicalize

MISSING_PROVIDER = "blocked_missing_provider"


@dataclass(frozen=True)
class ResearchSummary:
    citation_count: int
    blocked_reason: str | None = None


@dataclass(frozen=True)
class FactSummary:
    verdict: str
    failure_reason: str | None = None
    blocked_reason: str | None = None


def research_topic(session: Session, run_id) -> ResearchSummary:
    if not llm_configured():
        return ResearchSummary(0, MISSING_PROVIDER)
    run = session.get(PipelineRun, run_id)
    if run is None:
        return ResearchSummary(0, "run_not_found")
    topic = _selected(session, run)
    if topic is None:
        return ResearchSummary(0, "no_selected_topic")
    items = session.scalars(select(SourceItem).where(SourceItem.topic_id == topic.id)).all()
    sources = [
        _note(item.canonical_url, item.title, item.description)
        for item in items
    ]
    if not sources:
        sources = [_note(topic.canonical_url, topic.title, None)]
    provider = llm_provider() or ""
    api_key = llm_api_key() or ""
    try:
        drafts = get_model().citations(provider=provider, api_key=api_key, sources=sources)
    except ProviderUnavailable:
        return ResearchSummary(0, "provider_unavailable")
    allowed = {canonicalize(source.url) for source in sources}
    session.execute(delete(TopicCitation).where(TopicCitation.topic_id == topic.id))
    stored = 0
    for draft in drafts:
        excerpt = _grounded_excerpt(draft, allowed)
        if excerpt is None:
            continue
        session.add(
            TopicCitation(
                topic_id=topic.id,
                url=canonicalize(draft.url),
                quote_excerpt=excerpt,
            )
        )
        stored += 1
    session.flush()
    return ResearchSummary(stored)


def fact_check_topic(session: Session, run_id) -> FactSummary:
    if not llm_configured():
        return FactSummary(verdict="blocked", blocked_reason=MISSING_PROVIDER)
    run = session.get(PipelineRun, run_id)
    if run is None:
        return FactSummary(verdict="blocked", blocked_reason="run_not_found")
    topic = _selected(session, run)
    if topic is None:
        return FactSummary(verdict="failed", failure_reason="no_selected_topic")
    if fails_rumor_gate(session, topic):
        _fail(session, topic, "rumor")
        return FactSummary(verdict="failed", failure_reason="rumor")
    notes = [
        CitationDraft(url=row.url, excerpt=row.quote_excerpt)
        for row in session.scalars(select(TopicCitation).where(TopicCitation.topic_id == topic.id)).all()
    ]
    provider = llm_provider() or ""
    api_key = llm_api_key() or ""
    try:
        spoken = get_model().claims(provider=provider, api_key=api_key, notes=notes)
    except ProviderUnavailable:
        return FactSummary(verdict="blocked", blocked_reason="provider_unavailable")
    if _unsupported(notes, spoken):
        _fail(session, topic, "missing_citation")
        return FactSummary(verdict="failed", failure_reason="missing_citation")
    session.add(FactCheck(topic_id=topic.id, verdict="passed", failure_reason=None))
    session.flush()
    return FactSummary(verdict="passed")


def _selected(session: Session, run: PipelineRun) -> TopicCandidate | None:
    if run.selected_topic_id is None:
        return None
    return session.get(TopicCandidate, run.selected_topic_id)


def _note(url: str, title: str, excerpt: str | None) -> SourceNote:
    return SourceNote(url=canonicalize(url), title=title, excerpt=plain_excerpt(excerpt))


def _grounded_excerpt(draft: CitationDraft, allowed: set[str]) -> str | None:
    if canonicalize(draft.url) not in allowed:
        return None
    return plain_excerpt(draft.excerpt)


def _unsupported(notes: list[CitationDraft], spoken: list[SpokenClaim]) -> bool:
    cited = {canonicalize(note.url) for note in notes if note.excerpt.strip()}
    if not spoken or not cited:
        return True
    for claim in spoken:
        if not claim.text.strip() or not claim.citation_url:
            return True
        if canonicalize(claim.citation_url) not in cited:
            return True
    return False


def _fail(session: Session, topic: TopicCandidate, reason: str) -> None:
    topic.state = f"rejected:{reason if reason == 'rumor' else 'fact_check'}"
    session.add(FactCheck(topic_id=topic.id, verdict="failed", failure_reason=reason))
    session.flush()
