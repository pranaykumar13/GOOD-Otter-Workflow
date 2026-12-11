"""Host entrypoint.

The host loads this file by itself. A visit with no viewer identity is answered
here, before the rest of the project is imported.
"""

from __future__ import annotations

from html import escape

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

_SIGN_IN = "Sign in to open this page."


def _presented(scope: dict) -> bool:
    try:
        headers = scope.get("headers") or ()
    except Exception:
        return False
    for item in headers:
        try:
            key, raw = item
            if isinstance(key, (bytes, bytearray)):
                name = bytes(key).decode("latin-1").lower()
            else:
                name = str(key).lower()
            if isinstance(raw, (bytes, bytearray)):
                value = bytes(raw).decode("latin-1")
            else:
                value = str(raw)
        except Exception:
            continue
        if not value:
            continue
        if name.endswith("x-cursor-identity-v2") or name.endswith("x-cursor-identity"):
            return True
    return False


def _sign_in(method: str):
    headers = {"cache-control": "private, no-store"}
    if method in ("GET", "HEAD"):
        page = (
            "<!DOCTYPE html><html lang=\"en\"><meta charset=\"utf-8\">"
            f"<title>GOOD Otter</title><p>{escape(_SIGN_IN)}</p></html>"
        )
        return HTMLResponse(page, status_code=401, headers=headers)
    return JSONResponse({"detail": _SIGN_IN}, status_code=401, headers=headers)


class HostApp(FastAPI):
    def __init__(self) -> None:
        super().__init__(title="GOOD Otter", version="0.1.0")
        self._inner = None

    def _project_app(self):
        if self._inner is None:
            from good_otter.api.app import create_app

            self._inner = create_app()
        return self._inner

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await super().__call__(scope, receive, send)
            return
        path = scope.get("path") or "/"
        method = scope.get("method") or "GET"
        if path != "/health" and not _presented(scope):
            await _sign_in(method)(scope, receive, send)
            return
        if path == "/health":
            await super().__call__(scope, receive, send)
            return
        try:
            inner = self._project_app()
        except Exception:
            await _sign_in(method)(scope, receive, send)
            return
        await inner(scope, receive, send)


app = HostApp()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
