"""Ask the Cursor identity helper who is calling. This module does not verify tokens itself."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi import Request

_HEADER_NAMES = ("x-cursor-identity-v2", "x-cursor-identity")
_MAX_HEADER = 16_000


def _script_path() -> Path | None:
    name = Path("cursor") / "whoami.mjs"
    candidates = [Path.cwd() / name]
    candidates.extend(parent / name for parent in Path(__file__).resolve().parents)
    for path in candidates:
        if path.is_file():
            return path
    return None


def identity_headers(request: Request) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name in _HEADER_NAMES:
        value = request.headers.get(name)
        if value is None or value == "":
            continue
        if len(value) > _MAX_HEADER:
            return {}
        headers[name] = value
    return headers


def lookup_viewer(headers: dict[str, str]) -> dict[str, object]:
    denied = {"verified": False, "reason": "unavailable", "kind": None, "stage": None}
    script = _script_path()
    if script is None:
        return denied
    try:
        completed = subprocess.run(
            ["node", str(script)],
            input=json.dumps(headers),
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(script.parent.parent),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return denied
    if completed.returncode != 0 or not completed.stdout:
        return denied
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return denied
    if not isinstance(payload, dict):
        return denied
    stage = payload.get("stage")
    if stage not in ("preview", "production"):
        stage = None
    reason = payload.get("reason")
    kind = payload.get("kind")
    return {
        "verified": payload.get("verified") is True,
        "reason": reason if isinstance(reason, str) else None,
        "kind": kind if isinstance(kind, str) else None,
        "stage": stage,
    }
