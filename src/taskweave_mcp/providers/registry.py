"""Provider registry. Only the Claude adapter is enabled in this release."""

from __future__ import annotations

from typing import Any, Iterable

from .base import Provider, ProviderDescriptor, ProviderError, ProviderStatus
from .claude import ClaudeProvider


class ProviderRegistry:
    def __init__(self, providers: Iterable[Provider] = ()):
        self._providers: dict[str, Provider] = {}
        for provider in providers:
            self.register(provider)

    def register(self, provider: Provider) -> None:
        if provider.id in self._providers:
            raise ValueError(f"provider {provider.id!r} is already registered")
        self._providers[provider.id] = provider

    def has(self, provider_id: object) -> bool:
        return isinstance(provider_id, str) and provider_id in self._providers

    def get(self, provider_id: str) -> Provider:
        provider = self._providers.get(provider_id)
        if provider is None:
            available = ", ".join(sorted(self._providers)) or "none"
            raise ProviderError(
                "unknown_provider",
                f"Unknown provider {provider_id!r}. Configured providers: {available}.",
            )
        return provider

    def descriptors(self) -> list[ProviderDescriptor]:
        return [self._providers[k].descriptor() for k in sorted(self._providers)]

    def statuses(self, config: Any) -> list[ProviderStatus]:
        return [self._providers[k].status(config) for k in sorted(self._providers)]

    @classmethod
    def from_config(cls, config: Any) -> "ProviderRegistry":
        return cls([ClaudeProvider()])
