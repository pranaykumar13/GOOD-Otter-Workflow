"""HTTP helper for publisher feeds and official source APIs.

This module does not read HTML pages for articles and does not call a publishing API.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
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
    headers: dict[str, str] = field(default_factory=dict)


class Transport:
    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        raise NotImplementedError

    def post(
        self,
        url: str,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        raise NotImplementedError

    def put(
        self,
        url: str,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        raise NotImplementedError


class UrllibTransport(Transport):
    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        return self._open(url, data=None, headers=headers)

    def post(
        self,
        url: str,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        return self._open(url, data=body, headers=headers)

    def put(
        self,
        url: str,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        return self._open(url, data=body, headers=headers, method="PUT")

    def _open(
        self,
        url: str,
        *,
        data: bytes | None,
        headers: dict[str, str] | None,
        method: str | None = None,
    ) -> HttpResponse:
        merged = {
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, text/xml",
        }
        if headers:
            merged.update(headers)
        request = Request(url, data=data, headers=merged, method=method)
        response_headers: dict[str, str] = {}
        try:
            with urlopen(request, timeout=20) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                status = int(getattr(response, "status", 200))
                final_url = response.geturl()
                content_type = response.headers.get("Content-Type", "")
                response_headers = _headers(response.headers)
        except HTTPError as exc:
            body = exc.read(MAX_BODY_BYTES + 1)
            content_type = exc.headers.get("Content-Type", "") if exc.headers is not None else ""
            status = exc.code
            final_url = exc.geturl() or url
            response_headers = _headers(exc.headers)
        except URLError as exc:
            raise SourceUnavailable(url) from exc
        if len(body) > MAX_BODY_BYTES:
            raise NotAFeed("http", url, "response exceeds the feed size limit")
        return HttpResponse(
            status=status,
            url=final_url,
            content_type=content_type,
            body=body,
            headers=response_headers,
        )


def _headers(message) -> dict[str, str]:
    if message is None:
        return {}
    return {key.lower(): value for key, value in message.items()}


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
