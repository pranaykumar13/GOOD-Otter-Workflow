"""Ask the Cursor identity helper who is calling. This module does not verify tokens itself."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from fastapi import Request

_MAX_HEADER = 16_000


def _project_file(name: str) -> Path | None:
    candidates = [Path.cwd() / name]
    candidates.extend(parent / name for parent in Path(__file__).resolve().parents)
    for entry in sys.path:
        if entry:
            candidates.append(Path(entry) / name)
    for path in candidates:
        if path.is_file():
            return path
    return None


def _script_path() -> Path | None:
    return _project_file("cursor/whoami.mjs")


def _node_invocation(script: Path, headers: dict[str, str]) -> subprocess.CompletedProcess[str] | None:
    kwargs = {
        "input": json.dumps(headers),
        "capture_output": True,
        "text": True,
        "timeout": 10,
        "cwd": str(script.parent.parent),
        "check": False,
    }
    system = shutil.which("node")
    if system:
        try:
            return subprocess.run([system, str(script)], **kwargs)
        except (OSError, subprocess.TimeoutExpired):
            return None
    try:
        from nodejs_wheel.executable import node
    except ImportError:
        return None
    try:
        completed = node([str(script)], return_completed_process=True, **kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if isinstance(completed, subprocess.CompletedProcess):
        return completed
    return None


def identity_headers(request: Request) -> dict[str, str]:
    headers: dict[str, str] = {}
    for key, raw in request.scope.get("headers", []):
        name = key.decode("latin-1").lower()
        if name.endswith("x-cursor-identity-v2"):
            canon = "x-cursor-identity-v2"
        elif name.endswith("x-cursor-identity"):
            canon = "x-cursor-identity"
        else:
            continue
        value = raw.decode("latin-1")
        if value == "":
            continue
        if len(value) > _MAX_HEADER:
            return {}
        headers[canon] = value
    return headers


def lookup_viewer(headers: dict[str, str]) -> dict[str, object]:
    denied = {"verified": False, "reason": "unavailable", "kind": None, "stage": None}
    script = _script_path()
    if script is None:
        return denied
    completed = _node_invocation(script, headers)
    if completed is None or completed.returncode != 0 or not completed.stdout:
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
