import base64
import json
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from good_otter.api import identity


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _token(private_key: rsa.RSAPrivateKey, kid: str, claims: dict[str, object]) -> str:
    header = _b64(json.dumps({"alg": "RS256", "kid": kid}).encode("utf-8"))
    payload = _b64(json.dumps(claims).encode("utf-8"))
    signature = private_key.sign(
        f"{header}.{payload}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return f"{header}.{payload}.{_b64(signature)}"


def _viewer_claims(app_id: str) -> dict[str, object]:
    return {
        "iss": "https://api.cursor.com/apps/identity",
        "aud": app_id,
        "sub": "user:42",
        "exp": int(time.time()) + 300,
        "ver": 2,
        "kind": "person",
        "app_visibility": "private",
        "stage": "production",
    }


def test_a_signed_token_is_accepted_without_node(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    monkeypatch.setattr(identity, "_script_path", lambda: None)
    monkeypatch.setenv("CURSOR_APP_ID", "app-test")
    monkeypatch.setattr(identity, "_public_keys", lambda issuer: {"kid-1": public_key})
    token = _token(private_key, "kid-1", _viewer_claims("app-test"))
    viewer = identity.lookup_viewer({"x-cursor-identity-v2": token})
    assert viewer["verified"] is True
    assert viewer["stage"] == "production"
    assert viewer["kind"] == "person"


def test_a_bad_signature_is_refused_without_calling_the_check_unavailable(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(identity, "_script_path", lambda: None)
    monkeypatch.setenv("CURSOR_APP_ID", "app-test")
    monkeypatch.setattr(identity, "_public_keys", lambda issuer: {"kid-1": other.public_key()})
    token = _token(private_key, "kid-1", _viewer_claims("app-test"))
    viewer = identity.lookup_viewer({"x-cursor-identity-v2": token})
    assert viewer["verified"] is False
    assert viewer["reason"] == "bad_signature"
