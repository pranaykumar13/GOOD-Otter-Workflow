"""Platform caption limits. Overflow is rejected and the stored text is left intact."""

from __future__ import annotations

PLATFORMS = ("youtube", "instagram", "linkedin", "tiktok")

LIMITS: dict[str, dict[str, int | bool | None]] = {
    "youtube": {"title": 100, "body": 5000, "title_utf16": False},
    "instagram": {"title": None, "body": 2200, "title_utf16": False},
    "linkedin": {"title": None, "body": 3000, "title_utf16": False},
    "tiktok": {"title": 2200, "body": None, "title_utf16": True},
}

REQUIRED = {
    "youtube": ("title", "body"),
    "instagram": ("body",),
    "linkedin": ("body",),
    "tiktok": ("title",),
}


def utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def exceeds_limit(platform: str, title: str, body: str) -> bool:
    limits = LIMITS.get(platform)
    if limits is None:
        return True
    title_limit = limits["title"]
    body_limit = limits["body"]
    title_length = utf16_len(title) if limits["title_utf16"] else len(title)
    if isinstance(title_limit, int) and title_length > title_limit:
        return True
    if isinstance(body_limit, int) and len(body) > body_limit:
        return True
    return False
