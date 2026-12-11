# GOOD Otter

Infrastructure for a daily tech video pipeline. `TrendDiscoveryAgent` reads public RSS, Atom, the Hacker News JSON API, and GitHub repository search. `NicheSelectionAgent` scores those stories and keeps a shortlist of eight. `ResearchAgent` stores short attributed excerpts and canonical URLs. `FactCheckingAgent` rejects a topic when a spoken claim has no citation or the rumor gate fails, and the orchestrator then selects the next shortlist topic. After five rejections, or when the list ends, the run is `no_eligible_topic`. Research and fact-check block when `LLM_PROVIDER` or `LLM_API_KEY` is missing, and they do not invent citations. `ScriptGenerationAgent` writes hook, what happened, why it matters, practical example, and call to action. Speech time is estimated at 150 words per minute, and a script outside 45–90 seconds is rejected with no script row. `StoryboardAgent` writes scene rows whose durations sum to that estimate. A missing model key blocks both stages and does not invent a script. `MediaGenerationAgent` stores voice and scene images from the configured providers with `license_kind` `generated` and the provider generation id. A missing voice or image provider blocks that stage and does not write a stand-in file. Music is mixed only when a licensed music asset is already stored; otherwise `music_omitted` is set and the render continues. `VideoRenderingService` writes a 1080×1920 H.264 master, burned-in subtitles, an SRT, and a thumbnail. It refuses an asset with an empty license. A validation failure sets the run to `blocked` and does not create a publish attempt. `PlatformCaptionAgent` writes Instagram, YouTube, TikTok, and LinkedIn caption rows from the script. A missing model key blocks that stage and does not invent caption text. Validation rejects a YouTube title over 100 characters or a description over 5000, an Instagram caption over 2200, a LinkedIn commentary over 3000, and a TikTok title over 2200 UTF-16 code units, and it does not truncate the stored text. A YouTube upload is `published` only after `videos.insert` returns a video id and `videos.list` shows `uploadStatus` `uploaded` or `processed`. A missing channel or `youtube.upload` scope stays `manual_action_required`, and a lost upload response stays `submit_unknown` until a later read confirms it. An Instagram Reel is `published` only after `media_publish` returns a media id and a follow-up read of that media returns the same id and its permalink. A personal account, a missing `instagram_content_publish` or `instagram_basic` permission, and an unfinished container stay `manual_action_required`. The container is not created when `content_publishing_limit` shows the account is at its cap. A LinkedIn post is `published` only after the Videos API reports the video `AVAILABLE`, the Posts API returns a post URN, and a follow-up read of that post returns the same URN. An unapproved LinkedIn product or a missing `w_member_social` or `w_organization_social` scope stays `manual_action_required`. An approval-mode pass sets the run to `awaiting_approval`. Autonomous mode continues only when an account has `autonomous_opt_in_at` set, and neither mode marks a platform published. Reddit, Product Hunt, and Google Trends stay off until their official credentials are present, and Product Hunt also stays off until `product_hunt_commercial_use` is stored. The worker claims stages and does not fetch or score. The package does not publish, and it does not scrape HTML pages.

## Run

PostgreSQL and Redis must already be running.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
export DATABASE_URL=postgresql+psycopg://good_otter:good_otter@127.0.0.1:5432/good_otter
export REDIS_URL=redis://127.0.0.1:6379/0
export TOKEN_ENCRYPTION_KEY=replace-with-a-long-random-string
alembic upgrade head
good-otter-worker
```

The default schedule is 08:00 `Asia/Kolkata`, mode `approval`, emergency stop off. A manual run uses the same daily key, `daily:{timezone}:{YYYY-MM-DD}`.

`GET /health` and the `/controls/*` routes are a control shell. Nothing in this package sets a publish attempt to `published`.
