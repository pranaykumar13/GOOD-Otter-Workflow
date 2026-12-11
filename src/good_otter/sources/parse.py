"""RSS and Atom parsing. An HTML document is rejected and is not scraped."""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

from good_otter.sources.errors import NotAFeed
from good_otter.sources.http import HttpResponse
from good_otter.sources.text import plain_excerpt
from good_otter.sources.url import canonicalize, host_of


@dataclass(frozen=True)
class SourceDocument:
    external_id: str
    title: str
    canonical_url: str
    description: str | None
    published_at: datetime | None
    audience_count: int | None


def looks_like_html(response: HttpResponse) -> bool:
    if "html" in response.content_type.lower():
        return True
    sample = response.body.lstrip()[:256].lower()
    return sample.startswith(b"<!doctype html") or sample.startswith(b"<html")


def require_feed_response(adapter_id: str, response: HttpResponse) -> None:
    if response.status != 200:
        raise NotAFeed(adapter_id, response.url, f"status {response.status}")
    if looks_like_html(response):
        raise NotAFeed(adapter_id, response.url, "html response")
    if not response.body.strip():
        raise NotAFeed(adapter_id, response.url, "empty response")


def parse_feed(adapter_id: str, response: HttpResponse, allowed_hosts: set[str]) -> list[SourceDocument]:
    require_feed_response(adapter_id, response)
    body = response.body.lstrip(b"\xef\xbb\xbf")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as exc:
        raise NotAFeed(adapter_id, response.url, "not xml") from exc
    root_name = _local(root.tag)
    if root_name not in ("rss", "feed", "RDF"):
        raise NotAFeed(adapter_id, response.url, f"root {root_name}")
    hosts = {host.lower() for host in allowed_hosts}
    hosts.add(host_of(response.url))
    documents: list[SourceDocument] = []
    for element in root.iter():
        if _local(element.tag) not in ("item", "entry"):
            continue
        title = _child_text(element, "title")
        link = _link(element, response.url)
        if not title or not link:
            continue
        canonical = canonicalize(link)
        if host_of(canonical) not in hosts:
            continue
        guid = _child_text(element, "guid") or _child_text(element, "id") or canonical
        documents.append(
            SourceDocument(
                external_id=f"{host_of(response.url)}:{guid}",
                title=title,
                canonical_url=canonical,
                description=_description(element),
                published_at=_published(element),
                audience_count=None,
            )
        )
    return documents


def _description(element: ElementTree.Element) -> str | None:
    for name in ("description", "summary", "subtitle"):
        text = _child_text(element, name)
        excerpt = plain_excerpt(text)
        if excerpt:
            return excerpt
    return None


def _published(element: ElementTree.Element) -> datetime | None:
    for name in ("pubDate", "published", "updated", "date"):
        raw = _child_text(element, name)
        if not raw:
            continue
        parsed = _parse_time(raw)
        if parsed is not None:
            return parsed
    return None


def _parse_time(raw: str) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _link(element: ElementTree.Element, base_url: str) -> str | None:
    for child in list(element):
        if _local(child.tag) != "link":
            continue
        raw = (child.attrib.get("href") or child.text or "").strip()
        if raw:
            return urljoin(base_url, raw)
    return None


def _child_text(element: ElementTree.Element, name: str) -> str | None:
    for child in list(element):
        if _local(child.tag) != name:
            continue
        text = "".join(child.itertext()).strip()
        if text:
            return text
    return None


def _local(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag
