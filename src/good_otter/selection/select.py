"""Score one run and keep an ordered shortlist of at most eight topics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from good_otter.db.models import (
    Niche,
    PipelineRun,
    SelectionPrior,
    SourceItem,
    TopicCandidate,
    TopicScore,
)
from good_otter.pipeline.scheduler import load_settings
from good_otter.selection.taxonomy import (
    COUNTED_ADAPTERS,
    PUBLISHER_ADAPTERS,
    contains_technology,
    forbidden_topic,
    keyword_niche,
    source_default,
)
from good_otter.sources.url import host_of

SHORTLIST_LIMIT = 8
SIMILARITY_REJECT = 0.60
SIMILARITY_FULL = 0.30
NEUTRAL_ENGAGEMENT = Decimal("0.05")
PRIMARY_HOSTS = (
    "aws.amazon.com",
    "openai.com",
    "blog.google",
    "deepmind.google",
    "cloud.google.com",
    "docs.cloud.google.com",
    "microsoft.com",
    "databricks.com",
    "github.com",
    "github.blog",
    "blog.github.com",
    "arxiv.org",
    "doi.org",
)
_CLICKBAIT_NUMBER = (
    " ways ",
    " things ",
    " tricks ",
    " secrets ",
    " reasons ",
    " tips ",
    " hacks ",
)
_COPYRIGHT = (
    "reprint",
    "verbatim",
    "full article",
    "copy the article",
    "copy this article",
    "unlicensed footage",
    "no license",
)
_LONG_FORM = ("hour-long", "full course", "documentary", "multi-part")


@dataclass(frozen=True)
class SelectionSummary:
    shortlist_count: int
    selected_topic_id: UUID | None
    run_status: str


@dataclass
class _Candidate:
    topic: TopicCandidate
    items: list[SourceItem]
    published_at: datetime | None
    keyword: str | None
    source_niche: str | None
    primary_count: int
    publisher_count: int
    counts: dict[str, int]


def select_for_run(
    session: Session,
    run_id: UUID,
    *,
    now: datetime | None = None,
) -> SelectionSummary:
    run = session.get(PipelineRun, run_id)
    if run is None:
        raise LookupError(run_id)
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    settings = load_settings(session)
    niches = {row.slug: row for row in session.scalars(select(Niche)).all()}
    topics = session.scalars(
        select(TopicCandidate).where(TopicCandidate.run_id == run_id)
    ).all()
    prepared = [_prepare(session, topic) for topic in topics]
    peaks = _peaks(prepared)
    prepared = _without_duplicate_urls(session, prepared)
    priors = {
        row.niche_slug: row for row in session.scalars(select(SelectionPrior)).all()
    }
    ranked: list[tuple[_Candidate, Decimal]] = []
    for candidate in prepared:
        gate = _gate(session, candidate, niches, current, settings.max_age_hours)
        if gate is not None:
            _store_rejection(session, candidate.topic, gate)
            continue
        parts = _score(candidate, peaks, priors, current, settings.max_age_hours, session)
        total = _total(parts)
        _store_score(session, candidate.topic, parts, total, eligible=True)
        ranked.append((candidate, total))
    ranked.sort(
        key=lambda item: (
            -item[1],
            -(item[0].published_at.timestamp() if item[0].published_at else 0),
            -item[0].primary_count,
            str(item[0].topic.id),
        )
    )
    shortlist = ranked[:SHORTLIST_LIMIT]
    for candidate, rank_value in ranked[SHORTLIST_LIMIT:]:
        candidate.topic.state = "eligible"
    for position, (candidate, rank_value) in enumerate(shortlist, start=1):
        candidate.topic.state = f"shortlist:{position}"
    if not shortlist:
        run.status = "no_eligible_topic"
        run.selected_topic_id = None
    else:
        run.selected_topic_id = shortlist[0][0].topic.id
        if run.status == "no_eligible_topic":
            run.status = "running"
    run.updated_at = current
    session.flush()
    return SelectionSummary(
        shortlist_count=len(shortlist),
        selected_topic_id=run.selected_topic_id,
        run_status=run.status,
    )


def _prepare(session: Session, topic: TopicCandidate) -> _Candidate:
    items = session.scalars(
        select(SourceItem).where(SourceItem.topic_id == topic.id)
    ).all()
    published_values = [
        item.published_at for item in items if item.published_at is not None
    ]
    published_at = max(published_values) if published_values else None
    forbidden = forbidden_topic(topic.title)
    keyword = None if forbidden else keyword_niche(topic.title)
    source_niches = [
        source_default(item.adapter_id, item.canonical_url) for item in items
    ]
    source_niches = [slug for slug in source_niches if slug is not None]
    source_niche = None
    if not forbidden and keyword is not None and keyword in source_niches:
        source_niche = keyword
    elif not forbidden and source_niches:
        source_niche = source_niches[0]
    assigned = None if forbidden else (keyword or source_niche)
    topic.niche_slug = assigned
    urls = [topic.canonical_url, *(item.canonical_url for item in items)]
    counts: dict[str, int] = {}
    for item in items:
        if item.adapter_id not in COUNTED_ADAPTERS or item.audience_count is None:
            continue
        counts[item.adapter_id] = max(counts.get(item.adapter_id, 0), item.audience_count)
    publishers = {item.adapter_id for item in items if item.adapter_id in PUBLISHER_ADAPTERS}
    return _Candidate(
        topic=topic,
        items=list(items),
        published_at=published_at,
        keyword=keyword,
        source_niche=source_niche,
        primary_count=len({url for url in urls if _is_primary(url)}),
        publisher_count=len(publishers),
        counts=counts,
    )


def _without_duplicate_urls(session: Session, candidates: list[_Candidate]) -> list[_Candidate]:
    grouped: dict[str, list[_Candidate]] = {}
    for candidate in candidates:
        grouped.setdefault(candidate.topic.canonical_url, []).append(candidate)
    kept: list[_Candidate] = []
    for group in grouped.values():
        group.sort(
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        kept.append(group[0])
        for duplicate in group[1:]:
            _store_rejection(session, duplicate.topic, "repeat")
    return kept


def _gate(
    session: Session,
    candidate: _Candidate,
    niches: dict[str, Niche],
    now: datetime,
    max_age_hours: int,
) -> str | None:
    slug = candidate.topic.niche_slug
    if slug is None or niches[slug].excluded:
        return "excluded_niche"
    blob = _blob(candidate)
    if any(phrase in blob for phrase in _COPYRIGHT):
        return "copyright"
    if _clickbait(candidate.topic.title):
        return "clickbait"
    if candidate.published_at is None or _age_hours(candidate.published_at, now) > max_age_hours:
        return "outdated"
    if candidate.primary_count == 0 and candidate.publisher_count < 2:
        return "rumor"
    if _repeats(session, candidate, now):
        return "repeat"
    return None


def _clickbait(title: str) -> bool:
    folded = " ".join(title.lower().replace("’", "'").split())
    if "you won't believe" in folded or "you wont believe" in folded:
        return True
    letters = [character for character in title if character.isalpha()]
    if len(letters) >= 15 and all(character.isupper() for character in letters):
        return True
    padded = f" {folded} "
    numbered = any(phrase in padded for phrase in _CLICKBAIT_NUMBER) and any(
        character.isdigit() for character in folded
    )
    return numbered and not contains_technology(title)


def _repeats(session: Session, candidate: _Candidate, now: datetime) -> bool:
    cutoff = now - timedelta(days=90)
    selected = or_(
        PipelineRun.selected_topic_id == TopicCandidate.id,
        TopicCandidate.state == "published",
        TopicCandidate.state.like("shortlist:%"),
    )
    prior = (
        select(TopicCandidate.id)
        .join(PipelineRun, PipelineRun.id == TopicCandidate.run_id)
        .where(
            TopicCandidate.id != candidate.topic.id,
            TopicCandidate.run_id != candidate.topic.run_id,
            PipelineRun.created_at >= cutoff,
            selected,
        )
    )
    same_url = session.scalar(
        prior.where(TopicCandidate.canonical_url == candidate.topic.canonical_url).limit(1)
    )
    if same_url is not None:
        return True
    similarity = session.scalar(
        select(func.max(func.similarity(TopicCandidate.title, candidate.topic.title)))
        .select_from(TopicCandidate)
        .join(PipelineRun, PipelineRun.id == TopicCandidate.run_id)
        .where(
            TopicCandidate.id != candidate.topic.id,
            TopicCandidate.run_id != candidate.topic.run_id,
            PipelineRun.created_at >= cutoff,
            selected,
        )
    )
    return similarity is not None and float(similarity) >= SIMILARITY_REJECT


def _score(
    candidate: _Candidate,
    peaks: dict[str, int],
    priors: dict[str, SelectionPrior],
    now: datetime,
    max_age_hours: int,
    session: Session,
) -> dict[str, int]:
    freshness = _freshness(candidate.published_at, now, max_age_hours)
    audience = _audience(candidate, peaks, priors.get(candidate.topic.niche_slug or ""))
    if candidate.keyword and candidate.source_niche and candidate.keyword == candidate.source_niche:
        relevance = 100
    else:
        relevance = 60
    similarity = _max_similarity(session, candidate, now)
    return {
        "freshness": freshness,
        "audience_interest": audience,
        "technology_relevance": relevance,
        "uniqueness": _uniqueness(similarity),
        "video_potential": _video_potential(candidate),
    }


def _audience(
    candidate: _Candidate,
    peaks: dict[str, int],
    prior: SelectionPrior | None,
) -> int:
    normalized = 0
    for adapter_id, count in candidate.counts.items():
        peak = peaks.get(adapter_id, 0)
        if peak <= 0:
            continue
        normalized = max(normalized, int((Decimal(count) * 100 / Decimal(peak)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
    factor = _history_factor(prior)
    scaled = (Decimal(normalized) * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return _clamp(int(scaled))


def _history_factor(prior: SelectionPrior | None) -> Decimal:
    if prior is None or prior.sample_size < 5 or prior.median_engagement is None:
        return Decimal("1")
    raw = Decimal("1") + (Decimal(prior.median_engagement) - NEUTRAL_ENGAGEMENT) / NEUTRAL_ENGAGEMENT
    return min(Decimal("1.15"), max(Decimal("0.85"), raw))


def _freshness(published_at: datetime | None, now: datetime, max_age_hours: int) -> int:
    if published_at is None:
        return 0
    age = _age_hours(published_at, now)
    if age <= 0:
        return 100
    if age >= max_age_hours:
        return 0
    raw = Decimal(100) * (Decimal(1) - Decimal(str(age)) / Decimal(max_age_hours))
    return _clamp(int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def _uniqueness(similarity: float) -> int:
    if similarity < SIMILARITY_FULL:
        return 100
    if similarity >= SIMILARITY_REJECT:
        return 0
    raw = Decimal(100) * (Decimal("0.60") - Decimal(str(similarity))) / Decimal("0.30")
    return _clamp(int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def _video_potential(candidate: _Candidate) -> int:
    title = candidate.topic.title
    blob = _blob(candidate)
    score = 0
    named = contains_technology(title)
    if named:
        score += 25
    if "unlicensed" not in blob and "no license" not in blob:
        score += 25
    if named and len(title.split()) >= 3:
        score += 25
    if not any(phrase in blob for phrase in _LONG_FORM):
        score += 25
    return score


def _max_similarity(session: Session, candidate: _Candidate, now: datetime) -> float:
    cutoff = now - timedelta(days=90)
    selected = or_(
        PipelineRun.selected_topic_id == TopicCandidate.id,
        TopicCandidate.state == "published",
        TopicCandidate.state.like("shortlist:%"),
    )
    similarity = session.scalar(
        select(func.max(func.similarity(TopicCandidate.title, candidate.topic.title)))
        .select_from(TopicCandidate)
        .join(PipelineRun, PipelineRun.id == TopicCandidate.run_id)
        .where(
            TopicCandidate.id != candidate.topic.id,
            TopicCandidate.run_id != candidate.topic.run_id,
            PipelineRun.created_at >= cutoff,
            selected,
        )
    )
    if similarity is None:
        return 0.0
    return float(similarity)


def _peaks(candidates: list[_Candidate]) -> dict[str, int]:
    peaks: dict[str, int] = {}
    for candidate in candidates:
        for adapter_id, count in candidate.counts.items():
            peaks[adapter_id] = max(peaks.get(adapter_id, 0), count)
    return peaks


def _store_rejection(session: Session, topic: TopicCandidate, gate: str) -> None:
    _store_rejection_direct(topic, gate)
    _store_score(
        session,
        topic,
        {
            "freshness": 0,
            "audience_interest": 0,
            "technology_relevance": 0,
            "uniqueness": 0,
            "video_potential": 0,
        },
        Decimal("0.00"),
        eligible=False,
    )


def _store_rejection_direct(topic: TopicCandidate, gate: str) -> None:
    topic.state = f"rejected:{gate}"


def _store_score(
    session: Session,
    topic: TopicCandidate,
    parts: dict[str, int],
    total: Decimal,
    *,
    eligible: bool,
) -> None:
    existing = session.get(TopicScore, topic.id)
    if existing is None:
        existing = TopicScore(topic_id=topic.id, freshness=0, audience_interest=0, technology_relevance=0, uniqueness=0, video_potential=0, total=Decimal("0"), eligible=False)
        session.add(existing)
    existing.freshness = parts["freshness"]
    existing.audience_interest = parts["audience_interest"]
    existing.technology_relevance = parts["technology_relevance"]
    existing.uniqueness = parts["uniqueness"]
    existing.video_potential = parts["video_potential"]
    existing.total = total
    existing.eligible = eligible


def _total(parts: dict[str, int]) -> Decimal:
    raw = (
        Decimal(parts["freshness"]) * 25
        + Decimal(parts["audience_interest"]) * 25
        + Decimal(parts["technology_relevance"]) * 20
        + Decimal(parts["uniqueness"]) * 15
        + Decimal(parts["video_potential"]) * 15
    ) / Decimal(100)
    return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _is_primary(url: str) -> bool:
    host = host_of(url)
    if host.startswith("docs."):
        return True
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in PRIMARY_HOSTS)


def fails_rumor_gate(session: Session, topic: TopicCandidate) -> bool:
    """The only sources are unlabeled social posts: no primary URL and fewer than two publisher feeds."""

    items = session.scalars(select(SourceItem).where(SourceItem.topic_id == topic.id)).all()
    urls = {topic.canonical_url, *(item.canonical_url for item in items)}
    primary_count = sum(1 for url in urls if _is_primary(url))
    publisher_count = len({item.adapter_id for item in items if item.adapter_id in PUBLISHER_ADAPTERS})
    return primary_count == 0 and publisher_count < 2


def _blob(candidate: _Candidate) -> str:
    parts = [candidate.topic.title, *(item.description or "" for item in candidate.items)]
    return " ".join(parts).lower().replace("’", "'")


def _age_hours(published_at: datetime, now: datetime) -> float:
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=timezone.utc)
    return (now - published_at.astimezone(timezone.utc)).total_seconds() / 3600


def _clamp(value: int) -> int:
    return max(0, min(100, value))
