"""Provider-neutral contracts for running a TaskWeave job through a local CLI.

The job manager owns lifecycle, persistence, limits, attachments, and artifacts.
A provider adapter owns only CLI-specific discovery, validation, command/env
construction, and output parsing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

# Effort levels a job may ask for; each provider supports a subset (ProviderSpec.effort_levels).
EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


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
    # Job choices the adapter can pass to its CLI (see ProviderSpec).
    effort_levels: tuple[str, ...] = ()
    enforces_cost_cap: bool = False
    fallback_model: bool = False
    # The adapter can let read_only jobs read the operator's data folders (Config.data_dirs)
    # and nothing else outside the workspace. Advertise only when verified with the real CLI.
    read_only_data_dirs: bool = False
    # The adapter can run a job with no tools at all (used only by the first-run test task).
    tool_free: bool = False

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
            "effort_levels": list(self.effort_levels),
            "enforces_cost_cap": self.enforces_cost_cap,
            "fallback_model": self.fallback_model,
            "read_only_data_dirs": self.read_only_data_dirs,
            "tool_free": self.tool_free,
        }


@dataclass(frozen=True)
class ProviderSpec:
    """What the server must know about a provider before any job runs: how to find its CLI,
    which settings it reads, and what it can be asked to do. Pure data, so configuration can
    be validated without starting anything.
    """

    id: str  # lowercase letters and digits; used in setting names (TASKWEAVE_<ID>_BIN)
    display_name: str
    bin_names: tuple[str, ...]  # looked up on PATH when no CLI path is configured
    # An npm-installed CLI may be started as `node <script>` read from its .cmd shim (never
    # through cmd.exe). False: a .cmd/.bat path is refused.
    node_entry: bool = False
    # Non-secret variables the CLI needs (configuration homes, endpoints). Always passed to
    # this provider's jobs and never to another provider's. Credentials are passed only when
    # the operator lists them in the provider's PASS_ENV setting.
    env_keep_prefixes: tuple[str, ...] = ()
    env_keep_names: tuple[str, ...] = ()
    effort_levels: tuple[str, ...] = ()  # empty: the CLI has no effort setting
    enforces_cost_cap: bool = False  # the CLI itself stops a job at the cost cap
    fallback_model: bool = False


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
    # Folders the job may read besides the workspace. Only ever set for read_only jobs on a
    # provider with ProviderCapabilities.read_only_data_dirs.
    data_dirs: tuple[Path, ...] = ()
    # No tools at all (read_only only). Set by the first-run test task, never by an MCP client.
    tool_free: bool = False
    # The folder the job runs in. None: the configured workspace. Set from a named folder the
    # operator listed (Config.folders); a prompt can never supply a path.
    workdir: Path | None = None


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
    cost_usd: float | None = None  # what the CLI says the run cost; feeds the budgets (budget.py)


@dataclass(frozen=True)
class AuthStatus:
    """Sign-in state of a CLI. Only whether it is signed in and how; never account details."""

    logged_in: bool
    method: str | None = None


@runtime_checkable
class Provider(Protocol):
    id: str
    display_name: str
    spec: ProviderSpec

    def descriptor(self) -> ProviderDescriptor:
        ...

    def status(self, config: Any) -> ProviderStatus:
        ...

    # CLI probes, given the CLI path. Used by job preflight and by the control center's Health
    # checks, which may run before a full configuration loads.
    def cli_version(self, cli: str, timeout: float = 20.0) -> str | None:
        """First line of `--version`, or None when the CLI does not answer."""

    def cli_missing_flags(self, cli: str, timeout: float = 30.0) -> list[str]:
        """Flags the adapter relies on that the installed CLI does not advertise."""

    def cli_auth_status(self, cli: str, timeout: float = 20.0) -> AuthStatus | None:
        """Sign-in state, or None when the CLI cannot tell."""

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
