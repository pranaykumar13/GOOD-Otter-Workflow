from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, select, text

from good_otter.agents.niche_selection import NicheSelectionAgent
from good_otter.db.models import (
    Niche,
    PipelineRun,
    SelectionPrior,
    SourceItem,
    TopicCandidate,
    TopicScore,
    Video,
)
from good_otter.pipeline.results import StageContext, StageStatus
from good_otter.selection.select import select_for_run
from good_otter.sources.catalog import seed_source_adapters

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


def _run(db) -> PipelineRun:
    run = PipelineRun(
        id=uuid4(),
        idempotency_key=f"daily:Asia/Kolkata:select-{uuid4()}",
        local_date=NOW.date(),
        status="running",
    )
    db.add(run)
    db.flush()
    return run


def _topic(
    db,
    run: PipelineRun,
    title: str,
    url: str,
    published_at: datetime | None,
    items: list[tuple[str, int | None, str | None]],
) -> TopicCandidate:
    topic = TopicCandidate(
        run_id=run.id,
        title=title,
        canonical_url=url,
        state="discovered",
    )
    db.add(topic)
    db.flush()
    for index, (adapter_id, count, description) in enumerate(items):
        db.add(
            SourceItem(
                adapter_id=adapter_id,
                external_id=f"{topic.id}-{index}",
                canonical_url=url if index == 0 else f"{url}/source-{index}",
                title=title,
                description=description,
                audience_count=count,
                published_at=published_at,
                topic_id=topic.id,
            )
        )
    db.flush()
    return topic


def _aws(db, run, title, url, published_at, count=None, adapter="aws_whats_new", description=None):
    return _topic(db, run, title, url, published_at, [(adapter, count, description)])


def test_weights_use_only_counted_adapters_and_ignore_rss_counts(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    counted = _aws(
        db,
        run,
        "AWS launches S3 storage class",
        "https://aws.amazon.com/blogs/aws/s3-storage",
        NOW,
        count=None,
    )
    db.add(
        SourceItem(
            adapter_id="aws_whats_new",
            external_id=f"{counted.id}-rss-count",
            canonical_url="https://aws.amazon.com/blogs/aws/s3-storage-notes",
            title=counted.title,
            audience_count=999,
            published_at=NOW,
            topic_id=counted.id,
        )
    )
    github = _topic(
        db,
        run,
        "GitHub launches a CLI release",
        "https://github.com/cli/cli",
        NOW,
        [("github_search_recent", 40, "Search result: a command line client")],
    )
    summary = select_for_run(db, run.id, now=NOW)
    db.commit()
    rss_score = db.get(TopicScore, counted.id)
    github_score = db.get(TopicScore, github.id)
    assert rss_score is not None and rss_score.audience_interest == 0
    assert rss_score.freshness == 100
    assert rss_score.technology_relevance == 100
    assert rss_score.uniqueness == 100
    assert rss_score.video_potential == 100
    assert rss_score.total == Decimal("75.00")
    assert github_score is not None and github_score.audience_interest == 100
    assert summary.shortlist_count == 2
    assert summary.selected_topic_id == github.id


def test_history_multiplier_stays_one_until_five_samples(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    high = _topic(
        db,
        run,
        "AWS launches S3 storage class",
        "https://aws.amazon.com/blogs/aws/s3-high",
        NOW,
        [
            ("aws_whats_new", None, None),
            ("hacker_news", 10, None),
        ],
    )
    low = _topic(
        db,
        run,
        "AWS launches S3 backup class",
        "https://aws.amazon.com/blogs/aws/s3-low",
        NOW,
        [
            ("aws_whats_new", None, None),
            ("hacker_news", 8, None),
        ],
    )
    # The second item URL must stay on a counted adapter. _topic rewrites later URLs.
    low_items = db.scalars(select(SourceItem).where(SourceItem.topic_id == low.id)).all()
    for item in low_items:
        if item.adapter_id == "hacker_news":
            item.canonical_url = "https://news.ycombinator.com/item?id=8"
    high_items = db.scalars(select(SourceItem).where(SourceItem.topic_id == high.id)).all()
    for item in high_items:
        if item.adapter_id == "hacker_news":
            item.canonical_url = "https://news.ycombinator.com/item?id=10"
    db.add(SelectionPrior(niche_slug="aws_cloud", sample_size=4, median_engagement=Decimal("0")))
    db.commit()
    select_for_run(db, run.id, now=NOW)
    db.commit()
    assert db.get(TopicScore, low.id).audience_interest == 80
    prior = db.get(SelectionPrior, "aws_cloud")
    prior.sample_size = 5
    prior.median_engagement = Decimal("0")
    db.commit()
    select_for_run(db, run.id, now=NOW)
    db.commit()
    assert db.get(TopicScore, low.id).audience_interest == 68
    assert db.get(TopicScore, high.id).audience_interest == 85


def test_hard_gates_reject_before_ranking(db):
    seed_source_adapters(db.connection())
    robotics = db.get(Niche, "robotics_emerging")
    robotics.excluded = True
    run = _run(db)
    cases = {
        "excluded_niche": _aws(
            db,
            run,
                "A new robot arm ships from the lab",
            "https://example.com/robot",
            NOW,
            adapter="tech_rss",
        ),
        "copyright": _aws(
            db,
            run,
            "AWS launches S3 storage class",
            "https://aws.amazon.com/blogs/aws/reprint",
            NOW,
            description="Please reprint the full article",
        ),
        "clickbait": _aws(
            db,
            run,
            "7 tips for saving money",
            "https://aws.amazon.com/blogs/aws/tips",
            NOW,
        ),
        "outdated": _aws(
            db,
            run,
            "AWS launches S3 glacier class",
            "https://aws.amazon.com/blogs/aws/old",
            NOW - timedelta(days=30),
        ),
        "rumor": _topic(
            db,
            run,
            "AWS launches S3 rumor class",
            "https://reddit.com/r/programming/comments/abc",
            NOW,
            [("reddit_tech", 12, None)],
        ),
        "repeat": _aws(
            db,
            run,
            "AWS launches S3 repeat class",
            "https://aws.amazon.com/blogs/aws/repeat",
            NOW,
        ),
    }
    prior_run = _run(db)
    prior = _aws(
        db,
        prior_run,
        "AWS launches S3 repeat class",
        "https://aws.amazon.com/blogs/aws/already",
        NOW - timedelta(days=1),
    )
    prior.state = "shortlist:1"
    prior_run.selected_topic_id = prior.id
    kept = _aws(
        db,
        run,
        "5 Kubernetes tips for platform teams",
        "https://aws.amazon.com/blogs/aws/kubernetes",
        NOW,
    )
    db.commit()
    summary = select_for_run(db, run.id, now=NOW)
    db.commit()
    for gate, topic in cases.items():
        assert topic.state == f"rejected:{gate}"
        score = db.get(TopicScore, topic.id)
        assert score is not None and score.eligible is False
        assert score.total == Decimal("0.00")
    assert kept.state == "shortlist:1"
    assert summary.selected_topic_id == kept.id
    assert "shortlist:" not in cases["clickbait"].state


def test_vendor_url_and_two_publisher_feeds_are_not_rumors(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    vendor = _topic(
        db,
        run,
        "AWS launches S3 vendor class",
        "https://aws.amazon.com/blogs/aws/vendor",
        NOW,
        [("reddit_tech", 3, None)],
    )
    # Keep the story URL on the vendor host. The helper's first item uses that URL.
    two_feeds = _topic(
        db,
        run,
        "A quiet note about orchestration",
        "https://example.com/one",
        NOW,
        [("aws_whats_new", None, None), ("openai_news", None, None)],
    )
    second = db.scalars(select(SourceItem).where(SourceItem.topic_id == two_feeds.id)).all()
    second[1].canonical_url = "https://example.com/two"
    db.commit()
    select_for_run(db, run.id, now=NOW)
    db.commit()
    assert vendor.state.startswith("shortlist:")
    assert not two_feeds.state.startswith("rejected:rumor")


def test_title_similarity_rejects_at_the_documented_line(db):
    seed_source_adapters(db.connection())
    prior_run = _run(db)
    prior = _aws(
        db,
        prior_run,
        "Amazon RDS storage volumes ship",
        "https://aws.amazon.com/blogs/aws/prior-rds",
        NOW - timedelta(days=2),
    )
    prior.state = "published"
    run = _run(db)
    fresh = _aws(
        db,
        run,
        "Amazon RDS storage volumes arrive",
        "https://aws.amazon.com/blogs/aws/new-rds",
        NOW,
    )
    db.commit()
    similarity = db.scalar(
        text("SELECT similarity(:left, :right)"),
        {"left": fresh.title, "right": prior.title},
    )
    select_for_run(db, run.id, now=NOW)
    db.commit()
    if float(similarity) >= 0.60:
        assert fresh.state == "rejected:repeat"
    else:
        score = db.get(TopicScore, fresh.id)
        assert score.eligible is True
        if float(similarity) < 0.30:
            assert score.uniqueness == 100
        else:
            expected = round(100 * (0.60 - float(similarity)) / 0.30)
            assert score.uniqueness == expected


def test_shortlist_keeps_the_top_eight(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    topics = [
        _aws(
            db,
            run,
            f"AWS launches S3 storage service {index}",
            f"https://aws.amazon.com/blogs/aws/service-{index}",
            NOW - timedelta(hours=index),
        )
        for index in range(9)
    ]
    db.commit()
    summary = select_for_run(db, run.id, now=NOW)
    db.commit()
    assert summary.shortlist_count == 8
    assert summary.selected_topic_id == topics[0].id
    assert topics[0].state == "shortlist:1"
    assert topics[8].state == "eligible"
    assert db.scalar(select(func.count()).select_from(Video)) == 0


def test_equal_scores_prefer_the_newer_story_then_more_primary_sources(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    newer = _aws(
        db,
        run,
        "AWS launches backup feature one",
        "https://aws.amazon.com/blogs/aws/tie-new",
        NOW,
    )
    older = _aws(
        db,
        run,
        "AWS launches backup feature two",
        "https://aws.amazon.com/blogs/aws/tie-old",
        NOW - timedelta(minutes=30),
    )
    single = _aws(
        db,
        run,
        "Azure launches backup feature three",
        "https://azure.microsoft.com/en-us/blog/primary-one",
        NOW - timedelta(days=1),
    )
    double = _aws(
        db,
        run,
        "Azure launches backup feature four",
        "https://azure.microsoft.com/en-us/blog/primary-two",
        NOW - timedelta(days=1),
    )
    db.add(
        SourceItem(
            adapter_id="github_search_recent",
            external_id=f"{double.id}-repo",
            canonical_url="https://github.com/example/backup",
            title=double.title,
            description="Search result: backup helper",
            audience_count=None,
            published_at=NOW - timedelta(days=1),
            topic_id=double.id,
        )
    )
    db.commit()
    select_for_run(db, run.id, now=NOW)
    db.commit()
    assert newer.state == "shortlist:1"
    assert older.state == "shortlist:2"
    assert int(double.state.split(":")[1]) < int(single.state.split(":")[1])


def test_empty_shortlist_ends_the_run_without_a_video(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    _aws(
        db,
        run,
        "AWS launches S3 storage class",
        "https://aws.amazon.com/blogs/aws/undated",
        None,
    )
    summary = select_for_run(db, run.id, now=NOW)
    db.commit()
    assert summary.shortlist_count == 0
    assert summary.run_status == "no_eligible_topic"
    assert summary.selected_topic_id is None
    assert db.get(PipelineRun, run.id).status == "no_eligible_topic"
    assert db.scalar(select(func.count()).select_from(Video)) == 0


def test_agent_writes_the_shortlist(db):
    seed_source_adapters(db.connection())
    run = _run(db)
    topic = _aws(
        db,
        run,
        "AWS launches S3 storage class",
        "https://aws.amazon.com/blogs/aws/agent",
        NOW,
    )
    db.commit()
    result = NicheSelectionAgent().run(StageContext(run_id=run.id, stage="select"))
    assert result.status is StageStatus.COMPLETED
    assert result.reason == "shortlist:1"
    db.expire_all()
    assert db.get(PipelineRun, run.id).selected_topic_id == topic.id
    assert db.scalar(select(func.count()).select_from(Video)) == 0
