"""Object storage. A missing bucket does not leave a local stand-in file."""

from __future__ import annotations

import hashlib
from contextvars import ContextVar, Token
from typing import Protocol

from good_otter.settings import s3_config


class StoreUnavailable(RuntimeError):
    """The object store is not configured or cannot accept the bytes."""


class ObjectStore(Protocol):
    def put(self, key: str, body: bytes) -> str: ...

    def get(self, key: str) -> bytes: ...


class MemoryStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, body: bytes) -> str:
        self.objects[key] = body
        return hashlib.sha256(body).hexdigest()

    def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError as exc:
            raise StoreUnavailable(key) from exc


class S3Store:
    def put(self, key: str, body: bytes) -> str:
        client, bucket = _client()
        client.put_object(Bucket=bucket, Key=key, Body=body)
        return hashlib.sha256(body).hexdigest()

    def get(self, key: str) -> bytes:
        client, bucket = _client()
        response = client.get_object(Bucket=bucket, Key=key)
        return response["Body"].read()


def _client():
    config = s3_config()
    if config is None:
        raise StoreUnavailable("s3")
    try:
        import boto3
    except ImportError as exc:
        raise StoreUnavailable("boto3") from exc
    client = boto3.client(
        "s3",
        endpoint_url=config["endpoint"],
        region_name=config["region"],
        aws_access_key_id=config["access_key"],
        aws_secret_access_key=config["secret_key"],
    )
    return client, config["bucket"]


_store: ContextVar[ObjectStore | None] = ContextVar("object_store", default=None)


def get_store() -> ObjectStore:
    current = _store.get()
    if current is not None:
        return current
    if s3_config() is None:
        raise StoreUnavailable("s3")
    return S3Store()


def use_store(store: ObjectStore) -> Token[ObjectStore | None]:
    return _store.set(store)


def reset_store(token: Token[ObjectStore | None]) -> None:
    _store.reset(token)
