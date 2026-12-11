"""Official voice and image providers. A missing client does not invent bytes."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Protocol


class MediaUnavailable(RuntimeError):
    """The configured provider has no client in this process."""


@dataclass(frozen=True)
class GeneratedMedia:
    body: bytes
    generation_id: str
    license_kind: str = "generated"
    license_id: str | None = None


class MediaProvider(Protocol):
    def synthesize(
        self,
        *,
        provider: str,
        api_key: str,
        voice_id: str,
        text: str,
        duration_ms: int,
    ) -> GeneratedMedia: ...

    def still(self, *, provider: str, api_key: str, prompt: str) -> GeneratedMedia: ...


class UnwiredProvider:
    def synthesize(
        self,
        *,
        provider: str,
        api_key: str,
        voice_id: str,
        text: str,
        duration_ms: int,
    ) -> GeneratedMedia:
        raise MediaUnavailable(provider)

    def still(self, *, provider: str, api_key: str, prompt: str) -> GeneratedMedia:
        raise MediaUnavailable(provider)


_provider: ContextVar[MediaProvider | None] = ContextVar("media_provider", default=None)


def get_provider() -> MediaProvider:
    current = _provider.get()
    if current is None:
        return UnwiredProvider()
    return current


def use_provider(provider: MediaProvider) -> Token[MediaProvider | None]:
    return _provider.set(provider)


def reset_provider(token: Token[MediaProvider | None]) -> None:
    _provider.reset(token)


def license_ref(asset: GeneratedMedia, provider: str) -> str | None:
    if asset.license_kind == "generated" and asset.generation_id.strip():
        return f"{provider}:{asset.generation_id.strip()}"
    if asset.license_kind == "licensed_stock" and asset.license_id and asset.license_id.strip():
        return asset.license_id.strip()
    return None


def license_ok(kind: str | None, ref: str | None) -> bool:
    if not kind or not ref or not ref.strip():
        return False
    if kind == "generated":
        name, separator, generation = ref.partition(":")
        return bool(separator) and bool(name.strip()) and bool(generation.strip())
    if kind == "licensed_stock":
        return bool(ref.strip())
    return False
