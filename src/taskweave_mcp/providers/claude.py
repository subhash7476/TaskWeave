"""Claude Code adapter.

This adapter deliberately wraps the existing, tested Claude-specific code in
``permissions`` and ``runner``. It does not change the established flags,
environment policy, or output envelope; it only gives the job manager a
provider-neutral entry point.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .. import permissions, runner
from .base import (
    JobRequest,
    LaunchSpec,
    ProviderCapabilities,
    ProviderDescriptor,
    ProviderError,
    ProviderOutput,
    ProviderStatus,
)


class ClaudeProvider:
    id = "claude"
    display_name = "Claude Code"

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            id=self.id,
            display_name=self.display_name,
            default_model=None,
            capabilities=ProviderCapabilities(
                text_input=True,
                attachment_media_types=(),
                direct_image_input=False,
                document_input=False,
                video_input=False,
                # Text files returned inline in the report (see report_artifacts) are
                # saved to the job-local artifact directory after the run. Claude never
                # writes there itself, so this works in every permission mode.
                artifact_output=True,
                artifact_retrieval=True,
                supported_permission_modes=permissions.MODES,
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
        if request.attachments:
            raise ProviderError(
                "unsupported_attachment",
                "Attachments are not enabled for the Claude provider in this release; "
                "the request was rejected before a job was created.",
            )
        return request

    def preflight(self, config: Any) -> list[str]:
        return runner.missing_cli_flags(config.claude_bin)

    def version(self, config: Any) -> str | None:
        return runner.get_cli_version(config.claude_bin)

    def available_tools(self, request: JobRequest, config: Any) -> tuple[str, ...]:
        return permissions.policy_for(request.permission_mode, config.allow_web).tools

    def build_launch(self, request: JobRequest, config: Any) -> LaunchSpec:
        cmd = runner.build_command(
            config.claude_bin,
            runner.wrap_prompt(request.prompt, request.permission_mode),
            request.permission_mode,
            config.allow_web,
        )
        if request.model:
            cmd += ["--model", request.model]
        if request.effort:
            cmd += ["--effort", request.effort]
        if request.max_cost_usd is not None:
            cmd += ["--max-budget-usd", f"{request.max_cost_usd:g}"]
        if request.fallback_model:
            cmd += ["--fallback-model", request.fallback_model]
        return LaunchSpec(
            argv=cmd,
            cwd=config.workspace,
            env=runner.child_env(os.environ, config.pass_env),
        )

    def parse_output(self, raw: str) -> ProviderOutput:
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
        return ProviderOutput(
            report=report,
            models_used=models,
            session_id=session_id,
            envelope_success=not is_error,
            error_code="claude_reported_error" if is_error else None,
            error_message=report if is_error else None,
            raw_metadata=payload,
        )
