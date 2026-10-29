"""Provider adapters and the provider-neutral job contract."""

from .base import (
    AttachmentRequest,
    JobRequest,
    LaunchSpec,
    Provider,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderError,
    ProviderOutput,
    ProviderStatus,
)
from .claude import ClaudeProvider
from .registry import ProviderRegistry

__all__ = [
    "AttachmentRequest",
    "ClaudeProvider",
    "JobRequest",
    "LaunchSpec",
    "Provider",
    "ProviderCapabilities",
    "ProviderDescriptor",
    "ProviderError",
    "ProviderOutput",
    "ProviderRegistry",
    "ProviderStatus",
]
