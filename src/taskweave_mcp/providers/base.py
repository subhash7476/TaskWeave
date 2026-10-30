"""Provider-neutral contracts for running a TaskWeave job through a local CLI.

The job manager owns lifecycle, persistence, limits, attachments, and artifacts.
A provider adapter owns only CLI-specific discovery, validation, command/env
construction, and output parsing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol, runtime_checkable


class ProviderError(Exception):
    """A provider-specific failure that should become a user-facing job error."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class ProviderCapabilities:
    """Capabilities that are implemented and tested for this release.

    Do not advertise a provider feature merely because the upstream CLI
    documents it. Capabilities are deliberately conservative.
    """

    text_input: bool = True
    attachment_media_types: tuple[str, ...] = ()
    direct_image_input: bool = False
    document_input: bool = False
    video_input: bool = False
    # Only advertise artifact output when the adapter actually delivers files
    # into the job-local artifact directory and that path is tested.
    artifact_output: bool = False
    artifact_retrieval: bool = True
    supported_permission_modes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "text_input": self.text_input,
            "attachment_media_types": list(self.attachment_media_types),
            "direct_image_input": self.direct_image_input,
            "document_input": self.document_input,
            "video_input": self.video_input,
            "artifact_output": self.artifact_output,
            "artifact_retrieval": self.artifact_retrieval,
            "supported_permission_modes": list(self.supported_permission_modes),
        }


@dataclass(frozen=True)
class ProviderDescriptor:
    id: str
    display_name: str
    default_model: str | None
    capabilities: ProviderCapabilities

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "default_model": self.default_model,
            "capabilities": self.capabilities.as_dict(),
        }


@dataclass(frozen=True)
class ProviderStatus:
    provider_id: str
    available: bool
    version: str | None = None
    auth: str = "unknown"
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "available": self.available,
            "version": self.version,
            "auth": self.auth,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class AttachmentRequest:
    filename: str
    media_type: str
    data_base64: str
    sha256: str | None = None


@dataclass(frozen=True)
class JobRequest:
    prompt: str
    permission_mode: str
    provider_id: str
    model: str | None = None
    provider_options: Mapping[str, Any] = field(default_factory=dict)
    attachments: tuple[AttachmentRequest, ...] = ()
    effort: str | None = None  # one of config.EFFORTS; None: the CLI's default
    max_cost_usd: float | None = None
    fallback_model: str | None = None


@dataclass(frozen=True)
class LaunchSpec:
    argv: list[str]
    cwd: Path
    env: Mapping[str, str]


@dataclass(frozen=True)
class ProviderOutput:
    """Normalized output from one provider process.

    ``envelope_success`` is None when the provider's output cannot establish
    success or failure unambiguously. The job manager must not treat None as a
    successful run.
    """

    report: str
    models_used: tuple[str, ...] = ()
    session_id: str | None = None
    envelope_success: bool | None = None
    error_code: str | None = None
    error_message: str | None = None
    raw_metadata: Mapping[str, Any] | None = None


@runtime_checkable
class Provider(Protocol):
    id: str
    display_name: str

    def descriptor(self) -> ProviderDescriptor:
        ...

    def status(self, config: Any) -> ProviderStatus:
        ...

    def validate(self, request: JobRequest, config: Any) -> JobRequest:
        ...

    def preflight(self, config: Any) -> list[str]:
        """Return missing capability names, or an empty list when ready."""

    def version(self, config: Any) -> str | None:
        ...

    def available_tools(self, request: JobRequest, config: Any) -> tuple[str, ...]:
        ...

    def build_launch(self, request: JobRequest, config: Any) -> LaunchSpec:
        ...

    def parse_output(self, raw: str) -> ProviderOutput:
        ...
