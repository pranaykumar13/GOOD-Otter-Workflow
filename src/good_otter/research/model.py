"""Model port for research and fact-check. A missing wiring does not invent citations."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Protocol


class ProviderUnavailable(RuntimeError):
    """The configured provider has no client in this process."""


@dataclass(frozen=True)
class SourceNote:
    url: str
    title: str
    excerpt: str | None


@dataclass(frozen=True)
class CitationDraft:
    url: str
    excerpt: str


@dataclass(frozen=True)
class SpokenClaim:
    text: str
    citation_url: str | None


class ResearchModel(Protocol):
    def citations(
        self,
        *,
        provider: str,
        api_key: str,
        sources: list[SourceNote],
    ) -> list[CitationDraft]: ...

    def claims(
        self,
        *,
        provider: str,
        api_key: str,
        notes: list[CitationDraft],
    ) -> list[SpokenClaim]: ...


class UnwiredModel:
    def citations(self, *, provider: str, api_key: str, sources: list[SourceNote]) -> list[CitationDraft]:
        raise ProviderUnavailable(provider)

    def claims(self, *, provider: str, api_key: str, notes: list[CitationDraft]) -> list[SpokenClaim]:
        raise ProviderUnavailable(provider)


_model: ContextVar[ResearchModel | None] = ContextVar("research_model", default=None)


def get_model() -> ResearchModel:
    current = _model.get()
    if current is None:
        return UnwiredModel()
    return current


def use_model(model: ResearchModel) -> Token[ResearchModel | None]:
    return _model.set(model)


def reset_model(token: Token[ResearchModel | None]) -> None:
    _model.reset(token)
