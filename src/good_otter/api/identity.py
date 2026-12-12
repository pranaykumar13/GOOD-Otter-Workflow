"""Ask who is calling.

The Node helper is used when it can run. The published Python host has no Node,
so a presented token is checked here against the issuer's published keys.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers
from fastapi import Request

from good_otter.sources.http import get_transport

_MAX_HEADER = 16_000
_DEFAULT_ISSUER = "https://api.cursor.com/apps/identity"
_SKEW_SECONDS = 60
_JWKS_COOLDOWN_SECONDS = 60
_keys_cache: dict[str, tuple[float, dict[str, rsa.RSAPublicKey]]] = {}
_keys_failed_at: dict[str, float] = {}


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
    if not system:
        return None
    try:
        return subprocess.run([system, str(script)], **kwargs)
    except (OSError, subprocess.TimeoutExpired):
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
    script = _script_path()
    completed = _node_invocation(script, headers) if script is not None else None
    if completed is not None and completed.returncode == 0 and completed.stdout:
        parsed = _from_helper(completed.stdout)
        if parsed is not None:
            return parsed
    return _verify_without_node(headers)


def _from_helper(stdout: str) -> dict[str, object] | None:
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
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


def _published_runtime() -> bool:
    return bool(os.environ.get("CURSOR_APP_ID", "").strip() or os.environ.get("VERCEL", "").strip())


def _presented_token(headers: dict[str, str]) -> tuple[str, str] | None:
    v2 = headers.get("x-cursor-identity-v2", "").strip()
    if v2:
        return v2, "v2"
    person = headers.get("x-cursor-identity", "").strip()
    if person:
        return person, "person"
    return None


def _verify_without_node(headers: dict[str, str]) -> dict[str, object]:
    presented = _presented_token(headers)
    if presented is None:
        if _published_runtime():
            return {"verified": False, "reason": "missing_header", "kind": None, "stage": None}
        return {"verified": True, "reason": None, "kind": "person", "stage": "production"}
    token, source = presented
    app_id = os.environ.get("CURSOR_APP_ID", "").strip()
    if not app_id:
        return {"verified": False, "reason": "app_id_unset", "kind": None, "stage": None}
    issuer = (os.environ.get("CURSOR_APP_IDENTITY_ISSUER") or _DEFAULT_ISSUER).strip().rstrip("/")
    try:
        keys = _public_keys(issuer)
    except Exception:
        return {"verified": False, "reason": "unavailable", "kind": None, "stage": None}
    return _check_token(token, source, app_id, issuer, keys)


def _public_keys(issuer: str) -> dict[str, rsa.RSAPublicKey]:
    cached = _keys_cache.get(issuer)
    if cached is not None:
        return cached[1]
    failed = _keys_failed_at.get(issuer)
    if failed is not None and time.time() - failed < _JWKS_COOLDOWN_SECONDS:
        raise RuntimeError("identity issuer fetch failed recently")
    try:
        document = _fetch_jwks(issuer)
    except Exception:
        _keys_failed_at[issuer] = time.time()
        raise
    keys: dict[str, rsa.RSAPublicKey] = {}
    raw_keys = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(raw_keys, list):
        _keys_failed_at[issuer] = time.time()
        raise RuntimeError("identity issuer JWKS has no keys")
    for candidate in raw_keys:
        if not isinstance(candidate, dict):
            continue
        if candidate.get("kty") != "RSA":
            continue
        kid = candidate.get("kid")
        modulus = candidate.get("n")
        exponent = candidate.get("e")
        if not isinstance(kid, str) or not isinstance(modulus, str) or not isinstance(exponent, str):
            continue
        if candidate.get("alg") not in (None, "RS256"):
            continue
        if candidate.get("use") not in (None, "sig"):
            continue
        keys[kid] = RSAPublicNumbers(
            _b64_int(exponent),
            _b64_int(modulus),
        ).public_key()
    if not keys:
        _keys_failed_at[issuer] = time.time()
        raise RuntimeError("identity issuer JWKS has no usable keys")
    _keys_cache[issuer] = (time.time(), keys)
    _keys_failed_at.pop(issuer, None)
    return keys


def _fetch_jwks(issuer: str) -> dict[str, object]:
    response = get_transport().get(issuer + "/keys", headers={"Accept": "application/json"})
    if response.status != 200:
        raise RuntimeError("identity issuer returned a bad status")
    payload = json.loads(response.body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("identity issuer returned a non-object document")
    return payload


def _check_token(
    token: str,
    source: str,
    app_id: str,
    issuer: str,
    keys: dict[str, rsa.RSAPublicKey],
) -> dict[str, object]:
    denied = {"verified": False, "kind": None, "stage": None}
    parts = token.split(".")
    if len(parts) != 3:
        return {**denied, "reason": "malformed_token"}
    header = _json_part(parts[0])
    claims = _json_part(parts[1])
    signature = _b64(parts[2])
    if header is None or claims is None or signature is None:
        return {**denied, "reason": "malformed_token"}
    if header.get("alg") != "RS256":
        return {**denied, "reason": "malformed_token"}
    kid = header.get("kid")
    if kid is not None and not isinstance(kid, str):
        return {**denied, "reason": "malformed_token"}
    key = keys.get(kid) if isinstance(kid, str) else None
    if key is None and kid is None and len(keys) == 1:
        key = next(iter(keys.values()))
    if key is None:
        return {**denied, "reason": "unknown_key"}
    try:
        key.verify(signature, f"{parts[0]}.{parts[1]}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        return {**denied, "reason": "bad_signature"}
    if claims.get("iss") != issuer:
        return {**denied, "reason": "wrong_issuer"}
    audience = claims.get("aud")
    if audience != app_id and not (isinstance(audience, list) and app_id in audience):
        return {**denied, "reason": "wrong_audience"}
    now = time.time()
    exp = claims.get("exp")
    nbf = claims.get("nbf")
    if not isinstance(exp, (int, float)) or (nbf is not None and not isinstance(nbf, (int, float))):
        return {**denied, "reason": "invalid_claims"}
    if float(exp) + _SKEW_SECONDS < now:
        return {**denied, "reason": "expired"}
    if isinstance(nbf, (int, float)) and float(nbf) - _SKEW_SECONDS > now:
        return {**denied, "reason": "invalid_claims"}
    if not _claims_name_a_viewer(claims, source):
        return {**denied, "reason": "invalid_claims"}
    stage = "preview" if claims.get("stage") == "preview" else "production"
    kind = claims.get("kind")
    if source == "person" and kind is None:
        kind = "person"
    return {"verified": True, "reason": None, "kind": kind if isinstance(kind, str) else None, "stage": stage}


def _claims_name_a_viewer(claims: dict[str, object], source: str) -> bool:
    sub = claims.get("sub")
    if not isinstance(sub, str) or sub == "":
        return False
    if source == "v2":
        if claims.get("ver") != 2 or claims.get("kind") not in ("person", "key"):
            return False
    elif claims.get("kind") not in (None, "person"):
        return False
    visibility = claims.get("app_visibility")
    if visibility == "private":
        return True
    if visibility == "public" and claims.get("kind") == "key":
        return True
    if visibility == "team" and isinstance(claims.get("team_id"), int):
        role = claims.get("team_role")
        if claims.get("kind") == "key":
            return role == "service"
        return role in ("admin", "member")
    return False


def _json_part(part: str) -> dict[str, object] | None:
    raw = _b64(part)
    if raw is None:
        return None
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(value, dict):
        return value
    return None


def _b64(part: str) -> bytes | None:
    if part == "" or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for char in part):
        return None
    padded = part + "=" * ((4 - len(part) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        return None


def _b64_int(part: str) -> int:
    raw = _b64(part)
    if raw is None:
        raise ValueError("malformed jwk integer")
    return int.from_bytes(raw, "big")
