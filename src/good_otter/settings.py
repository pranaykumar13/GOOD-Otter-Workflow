"""Environment settings. Values are read when a function is called."""

from __future__ import annotations

import json
import os


def database_url() -> str:
    return os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg://good_otter:good_otter@127.0.0.1:5432/good_otter",
    )


def redis_url() -> str:
    return os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")


def token_encryption_key() -> str:
    key = os.environ.get("TOKEN_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is not set")
    return key


def _optional(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def github_token() -> str | None:
    return _optional("GITHUB_TOKEN")


def llm_provider() -> str | None:
    return _optional("LLM_PROVIDER")


def llm_api_key() -> str | None:
    return _optional("LLM_API_KEY")


def llm_configured() -> bool:
    return llm_provider() is not None and llm_api_key() is not None


def reddit_credentials() -> tuple[str, str, str] | None:
    client_id = _optional("REDDIT_CLIENT_ID")
    client_secret = _optional("REDDIT_CLIENT_SECRET")
    refresh_token = _optional("REDDIT_REFRESH_TOKEN")
    if client_id and client_secret and refresh_token:
        return client_id, client_secret, refresh_token
    return None


def product_hunt_credentials() -> tuple[str, str] | None:
    client_id = _optional("PRODUCTHUNT_CLIENT_ID")
    client_secret = _optional("PRODUCTHUNT_CLIENT_SECRET")
    if client_id and client_secret:
        return client_id, client_secret
    return None


def google_trends_credentials() -> tuple[str, str] | None:
    """Official alpha access token and Cloud project id. Any other shape stays unused."""
    raw = _optional("GOOGLE_TRENDS_CREDENTIALS")
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    access_token = payload.get("access_token")
    project_id = payload.get("project_id")
    if not isinstance(access_token, str) or not access_token.strip():
        return None
    if not isinstance(project_id, str) or not project_id.strip():
        return None
    return access_token.strip(), project_id.strip()
