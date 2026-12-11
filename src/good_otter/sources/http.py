"""GET helper for publisher feeds and the Hacker News JSON API.

This module does not read HTML pages for articles and does not call a social network.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from good_otter.sources.errors import NotAFeed, SourceUnavailable

MAX_BODY_BYTES = 5_000_000
USER_AGENT = "good-otter/0.1"


@dataclass(frozen=True)
class HttpResponse:
    status: int
    url: str
    content_type: str
    body: bytes


class Transport:
    def get(self, url: str) -> HttpResponse:
        raise NotImplementedError


class UrllibTransport(Transport):
    def get(self, url: str) -> HttpResponse:
        request = Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, text/xml",
            },
        )
        try:
            with urlopen(request, timeout=20) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                status = int(getattr(response, "status", 200))
                final_url = response.geturl()
                content_type = response.headers.get("Content-Type", "")
        except HTTPError as exc:
            body = exc.read(MAX_BODY_BYTES + 1)
            content_type = exc.headers.get("Content-Type", "") if exc.headers is not None else ""
            status = exc.code
            final_url = exc.geturl() or url
        except URLError as exc:
            raise SourceUnavailable(url) from exc
        if len(body) > MAX_BODY_BYTES:
            raise NotAFeed("http", url, "response exceeds the feed size limit")
        return HttpResponse(status=status, url=final_url, content_type=content_type, body=body)


_transport: ContextVar[Transport | None] = ContextVar("good_otter_source_transport", default=None)


def get_transport() -> Transport:
    current = _transport.get()
    if current is None:
        return UrllibTransport()
    return current


def use_transport(transport: Transport) -> Token[Transport | None]:
    return _transport.set(transport)


def reset_transport(token: Token[Transport | None]) -> None:
    _transport.reset(token)
