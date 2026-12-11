"""Environment settings. Values are read when a function is called."""

from __future__ import annotations

import json
import os


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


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


def voice_provider() -> str | None:
    return _optional("VOICE_PROVIDER")


def voice_api_key() -> str | None:
    return _optional("VOICE_API_KEY")


def voice_id() -> str | None:
    return _optional("VOICE_ID")


def voice_configured() -> bool:
    return voice_provider() is not None and voice_api_key() is not None and voice_id() is not None


def image_provider() -> str | None:
    return _optional("IMAGE_PROVIDER")


def image_api_key() -> str | None:
    return _optional("IMAGE_API_KEY")


def image_configured() -> bool:
    return image_provider() is not None and image_api_key() is not None


def s3_config() -> dict[str, str] | None:
    values = {
        "endpoint": _optional("S3_ENDPOINT"),
        "bucket": _optional("S3_BUCKET"),
        "region": _optional("S3_REGION"),
        "access_key": _optional("S3_ACCESS_KEY_ID"),
        "secret_key": _optional("S3_SECRET_ACCESS_KEY"),
    }
    if any(value is None for value in values.values()):
        return None
    return {key: value for key, value in values.items() if value is not None}


def youtube_client_id() -> str | None:
    return _optional("YOUTUBE_CLIENT_ID")


def youtube_client_secret() -> str | None:
    return _optional("YOUTUBE_CLIENT_SECRET")


def youtube_configured() -> bool:
    return youtube_client_id() is not None and youtube_client_secret() is not None


def meta_app_id() -> str | None:
    return _optional("META_APP_ID")


def meta_app_secret() -> str | None:
    return _optional("META_APP_SECRET")


def meta_configured() -> bool:
    return meta_app_id() is not None and meta_app_secret() is not None


def media_public_base_url() -> str | None:
    return _optional("MEDIA_PUBLIC_BASE_URL")


def linkedin_client_id() -> str | None:
    return _optional("LINKEDIN_CLIENT_ID")


def linkedin_client_secret() -> str | None:
    return _optional("LINKEDIN_CLIENT_SECRET")


def linkedin_configured() -> bool:
    return linkedin_client_id() is not None and linkedin_client_secret() is not None


def tiktok_client_key() -> str | None:
    return _optional("TIKTOK_CLIENT_KEY")


def tiktok_client_secret() -> str | None:
    return _optional("TIKTOK_CLIENT_SECRET")


def tiktok_configured() -> bool:
    return tiktok_client_key() is not None and tiktok_client_secret() is not None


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
