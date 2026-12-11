"""One JSON object per line on stdout. Tokens and article bodies are dropped."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

REDACTED_FIELDS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "password",
        "secret",
        "ciphertext",
        "token_ciphertext",
        "article_body",
        "html",
        "token_encryption_key",
        "client_secret",
        "client_id",
        "project_id",
        "api_key",
        "llm_api_key",
        "voice_api_key",
        "image_api_key",
        "secret_access_key",
        "s3_secret_access_key",
    }
)


def log_event(
    *,
    level: str,
    service: str,
    event: str,
    run_id: UUID | None = None,
    stage: str | None = None,
    **fields: Any,
) -> None:
    payload: dict[str, Any] = {
        "time": datetime.now(timezone.utc).isoformat(),
        "run_id": str(run_id) if run_id else None,
        "stage": stage,
        "service": service,
        "level": level,
        "event": event,
    }
    for key, value in fields.items():
        if key.lower() in REDACTED_FIELDS:
            continue
        payload[key] = value
    sys.stdout.write(json.dumps(payload, default=str) + "\n")
    sys.stdout.flush()
