"""Canonical provider interface re-exports and registry wrapper."""
from __future__ import annotations

from typing import Callable

from ..core.config import Config
from ..pipeline.synthesizer import (
    PROVIDERS,
    BaseProvider,
    GeminiProvider,
    GroqProvider,
    OllamaProvider,
    register_provider,
)


class ProviderRegistry:
    """Registry wrapper over ``PROVIDERS`` for built-in and plugin synthesis providers."""

    def __init__(self, mapping: dict[str, BaseProvider | Callable[[str, str, Config], str]] | None = None):
        self._mapping = mapping if mapping is not None else PROVIDERS

    def register(self, provider: BaseProvider) -> None:
        self._mapping[provider.name] = provider

    def get(self, name: str) -> BaseProvider | Callable[[str, str, Config], str] | None:
        return self._mapping.get(name)

    def list_names(self) -> list[str]:
        return sorted(self._mapping.keys())


DEFAULT_PROVIDERS = ProviderRegistry(PROVIDERS)

__all__ = [
    "BaseProvider",
    "DEFAULT_PROVIDERS",
    "GeminiProvider",
    "GroqProvider",
    "OllamaProvider",
    "PROVIDERS",
    "ProviderRegistry",
    "register_provider",
]
