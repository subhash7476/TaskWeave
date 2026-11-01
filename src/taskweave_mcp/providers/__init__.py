"""Provider adapters and the provider-neutral job contract."""

from .base import (
    EFFORTS,
    AttachmentRequest,
    AuthStatus,
    JobRequest,
    LaunchSpec,
    Provider,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderError,
    ProviderOutput,
    ProviderSpec,
    ProviderStatus,
)
from .claude import ClaudeProvider
from .registry import ProviderRegistry

__all__ = [
    "EFFORTS",
    "AttachmentRequest",
    "AuthStatus",
    "ClaudeProvider",
    "JobRequest",
    "LaunchSpec",
    "Provider",
    "ProviderCapabilities",
    "ProviderDescriptor",
    "ProviderError",
    "ProviderOutput",
    "ProviderRegistry",
    "ProviderSpec",
    "ProviderStatus",
]
