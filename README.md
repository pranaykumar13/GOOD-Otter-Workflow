# GOOD Otter

Infrastructure for a daily tech video pipeline. `TrendDiscoveryAgent` reads public RSS, Atom, and the Hacker News JSON API. The worker claims stages and does not fetch. The package does not publish, and it does not scrape HTML pages.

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
