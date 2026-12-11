"""Model port for platform captions. A missing wiring does not invent caption text."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Protocol

from good_otter.research.model import ProviderUnavailable


@dataclass(frozen=True)
class CaptionDraft:
    platform: str
    title: str
    body: str


class CaptionModel(Protocol):
    def captions(
        self,
        *,
        provider: str,
        api_key: str,
        sections: list[str],
    ) -> list[CaptionDraft]: ...


class UnwiredModel:
    def captions(self, *, provider: str, api_key: str, sections: list[str]) -> list[CaptionDraft]:
        raise ProviderUnavailable(provider)


_model: ContextVar[CaptionModel | None] = ContextVar("caption_model", default=None)


def get_model() -> CaptionModel:
    current = _model.get()
    if current is None:
        return UnwiredModel()
    return current


def use_model(model: CaptionModel) -> Token[CaptionModel | None]:
    return _model.set(model)


def reset_model(token: Token[CaptionModel | None]) -> None:
    _model.reset(token)
