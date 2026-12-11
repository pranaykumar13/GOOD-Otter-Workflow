"""Model port for the script and the storyboard. A missing wiring does not invent a script."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Protocol

from good_otter.research.model import ProviderUnavailable


@dataclass(frozen=True)
class ScriptDraft:
    hook: str
    what_happened: str
    why_it_matters: str
    practical_example: str
    cta: str


@dataclass(frozen=True)
class SceneDraft:
    visual_prompt: str


class ScriptModel(Protocol):
    def script(
        self,
        *,
        provider: str,
        api_key: str,
        title: str,
        notes: list[str],
    ) -> ScriptDraft: ...

    def scenes(
        self,
        *,
        provider: str,
        api_key: str,
        sections: list[str],
    ) -> list[SceneDraft]: ...


class UnwiredModel:
    def script(self, *, provider: str, api_key: str, title: str, notes: list[str]) -> ScriptDraft:
        raise ProviderUnavailable(provider)

    def scenes(self, *, provider: str, api_key: str, sections: list[str]) -> list[SceneDraft]:
        raise ProviderUnavailable(provider)


_model: ContextVar[ScriptModel | None] = ContextVar("script_model", default=None)


def get_model() -> ScriptModel:
    current = _model.get()
    if current is None:
        return UnwiredModel()
    return current


def use_model(model: ScriptModel) -> Token[ScriptModel | None]:
    return _model.set(model)


def reset_model(token: Token[ScriptModel | None]) -> None:
    _model.reset(token)
