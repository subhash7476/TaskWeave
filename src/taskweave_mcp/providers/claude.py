"""Claude Code adapter.

This adapter deliberately wraps the existing, tested Claude-specific code in
``permissions`` and ``runner``. It does not change the established flags,
environment policy, or output envelope; it only gives the job manager a
provider-neutral entry point.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .. import claude_policy, permissions, runner, stream_output
from .base import (
    EFFORTS,
    AuthStatus,
    JobRequest,
    LaunchSpec,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderError,
    ProviderOutput,
    ProviderSpec,
    ProviderStatus,
)


class ClaudeProvider:
    id = "claude"
    display_name = "Claude Code"
    spec = ProviderSpec(
        id="claude",
        display_name="Claude Code",
        bin_names=("claude",),
        node_entry=False,  # never node <script>; an npm claude.cmd runs the claude.exe it points to (launchers)
        env_keep_prefixes=("ANTHROPIC_", "CLAUDE_CODE_"),
        effort_levels=EFFORTS,
        enforces_cost_cap=True,  # --max-budget-usd
        fallback_model=True,
    )

    def descriptor(self) -> ProviderDescriptor:
        from ..attachments import ALLOWED_MEDIA_TYPES  # avoid a module import cycle

        return ProviderDescriptor(
            id=self.id,
            display_name=self.display_name,
            default_model=None,
            capabilities=ProviderCapabilities(
                text_input=True,
                # Files are delivered through --add-dir and read by the CLI's Read tool.
                # The job manager only does that for read_only jobs.
                attachment_media_types=tuple(sorted(ALLOWED_MEDIA_TYPES)),
                direct_image_input=False,
                document_input=False,
                video_input=False,
                # Text files returned inline in the report (see report_artifacts) are
                # saved to the job-local artifact directory after the run. Claude never
                # writes there itself, so this works in every permission mode.
                artifact_output=True,
                artifact_retrieval=True,
                supported_permission_modes=permissions.MODES,
                effort_levels=self.spec.effort_levels,
                enforces_cost_cap=self.spec.enforces_cost_cap,
                fallback_model=self.spec.fallback_model,
                # --add-dir with the read_only flags: the folders become readable, and no
                # write tool exists in that mode (verified with CLI 2.1.286, see
                # docs/permission-modes.md). Never added to read_write or full_repository jobs.
                read_only_data_dirs=True,
                tool_free=True,  # --tools "" removes every built-in tool
            ),
        )

    def status(self, config: Any) -> ProviderStatus:
        available = bool(config.claude_bin) and Path(config.claude_bin).is_file()
        version = None
        if available:
            try:
                version = runner.get_cli_version(config.claude_bin, timeout=5.0)
            except Exception:
                version = None
        return ProviderStatus(
            provider_id=self.id,
            available=available,
            version=version,
            auth="unknown",
            detail=None if available else "Configured Claude CLI path was not found.",
        )

    def validate(self, request: JobRequest, config: Any) -> JobRequest:
        mode = permissions.parse_mode(request.permission_mode)
        if mode not in self.descriptor().capabilities.supported_permission_modes:
            raise ProviderError(
                "permission_mode_rejected",
                f"Provider {self.id!r} does not support permission mode {mode!r}.",
            )
        try:
            permissions.check_allowed(mode, config.max_permission_mode)
        except permissions.ModeError as exc:
            raise ProviderError("permission_mode_rejected", str(exc)) from None

        if request.provider_options:
            raise ProviderError(
                "unsupported_provider_option",
                f"Provider {self.id!r} does not accept provider_options in this release.",
            )
        if request.model is not None:
            model = request.model
            if (
                not isinstance(model, str)
                or not model
                or model != model.strip()
                or len(model) > 200
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in model)
            ):
                raise ProviderError(
                    "invalid_model",
                    "model must be a non-empty string of at most 200 characters without "
                    "leading/trailing whitespace or control characters.",
                )
        if request.tool_free and (mode != permissions.READ_ONLY or request.data_dirs or request.attachments):
            raise ProviderError(
                "permission_mode_rejected",
                "A tool-free job is read_only and takes no data folders or attachments.",
            )
        if request.data_dirs and mode != permissions.READ_ONLY:
            raise ProviderError(
                "permission_mode_rejected",
                "Data folders can only be added to read_only jobs.",
            )
        if request.attachments:
            if mode != permissions.READ_ONLY:
                raise ProviderError(
                    "unsupported_attachment",
                    "Attachments are delivered only to read_only jobs; this request asked "
                    f"for {mode!r}. Submit it as read_only or omit the attachments.",
                )
            allowed = set(self.descriptor().capabilities.attachment_media_types)
            unsupported = sorted({
                attachment.media_type for attachment in request.attachments
                if attachment.media_type not in allowed
            })
            if unsupported:
                raise ProviderError(
                    "unsupported_attachment",
                    "Unsupported attachment media types: " + ", ".join(unsupported),
                )
        return request

    def preflight(self, config: Any) -> list[str]:
        return self.cli_missing_flags(config.claude_bin)

    def version(self, config: Any) -> str | None:
        return self.cli_version(config.claude_bin)

    def cli_version(self, cli: str, timeout: float = 20.0) -> str | None:
        return runner.get_cli_version(cli, timeout=timeout)

    def cli_missing_flags(self, cli: str, timeout: float = 30.0) -> list[str]:
        return runner.missing_cli_flags(cli, timeout=timeout)

    def cli_auth_status(self, cli: str, timeout: float = 20.0) -> AuthStatus | None:
        auth = runner.get_auth_status(cli, timeout=timeout)
        return None if auth is None else AuthStatus(auth["logged_in"], auth["method"])

    def available_tools(self, request: JobRequest, config: Any) -> tuple[str, ...]:
        return claude_policy.policy_for(
            request.permission_mode, config.allow_web, request.tool_free).tools

    def build_launch(self, request: JobRequest, config: Any) -> LaunchSpec:
        cmd = runner.build_command(
            config.claude_bin,
            runner.wrap_prompt(request.prompt, request.permission_mode, request.data_dirs),
            request.permission_mode,
            config.allow_web,
            stream=bool(getattr(config, "stream_output", False)),
            tool_free=request.tool_free,
        )
        # The --add-dir=<path> form: --add-dir takes several values and must not swallow
        # the flags that follow it.
        cmd += [f"--add-dir={folder}" for folder in request.data_dirs]
        if request.model:
            cmd += ["--model", request.model]
        if request.effort:
            cmd += ["--effort", request.effort]
        if request.max_cost_usd is not None:
            cmd += ["--max-budget-usd", f"{request.max_cost_usd:g}"]
        if request.fallback_model:
            cmd += ["--fallback-model", request.fallback_model]
        from .catalog import child_env  # the catalog imports this module

        return LaunchSpec(argv=cmd, cwd=request.workdir or config.workspace, env=child_env(self.id, config.pass_env))

    def parse_output(self, raw: str) -> ProviderOutput:
        if stream_output.is_stream(raw):
            # A streamed job, or the event array CLI 2.1.317 prints for `--output-format json` with
            # `--restricted`: the result document is the last `result` event. A killed or truncated
            # output has none; its report is only the assistant text so far, never the raw events
            # (the first one holds host paths and the user name).
            payload = stream_output.find_result(raw)
            if payload is None:
                return ProviderOutput(report=stream_output.safe_view(raw), envelope_success=None)
        else:
            try:
                payload = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                return ProviderOutput(report=raw, envelope_success=None)
        if not isinstance(payload, dict):
            return ProviderOutput(report=raw, envelope_success=None)
        if payload.get("type") != "result":
            return ProviderOutput(report=raw, envelope_success=None, raw_metadata=payload)
        result = payload.get("result")
        report = result if isinstance(result, str) else ""
        usage = payload.get("modelUsage")
        models = tuple(sorted(str(k) for k in usage)) if isinstance(usage, dict) else ()
        session_id = payload.get("session_id") if isinstance(payload.get("session_id"), str) else None
        is_error = bool(payload.get("is_error"))
        if is_error and not report.strip():
            report = _error_without_text(payload.get("subtype"))
        cost = payload.get("total_cost_usd")
        return ProviderOutput(
            report=report,
            models_used=models,
            session_id=session_id,
            envelope_success=not is_error,
            error_code="claude_reported_error" if is_error else None,
            error_message=report if is_error else None,
            raw_metadata=payload,
            cost_usd=float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0
            else None,
        )


_SUBTYPE_RE = re.compile(r"^[a-z0-9_]{1,64}$")


def _error_without_text(subtype: Any) -> str:
    """A readable report for an error result with no text of its own (the CLI's `subtype` names it)."""
    if subtype == "error_max_budget_usd":
        return ("Claude Code stopped because the job's cost cap was reached before it finished "
                "(error_max_budget_usd). Raise the cost cap, or choose a cheaper model.")
    if subtype == "error_max_turns":
        return "Claude Code stopped because the job reached its turn limit (error_max_turns)."
    if isinstance(subtype, str) and _SUBTYPE_RE.match(subtype):
        return f"Claude Code reported an error without a message ({subtype})."
    return "Claude Code reported an error without a message."
