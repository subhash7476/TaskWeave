"""A test-only provider adapter, "echo", for the provider-neutral contract tests.

It deliberately differs from Claude where providers can differ: it offers only read_only, has two
effort levels, cannot enforce a cost cap, has no fallback model, and may be installed as an npm
shim. Register it with ``catalog.registered(EchoProvider)``; it is never in the shipped catalog.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from taskweave_mcp import permissions, runner
from taskweave_mcp.providers import catalog
from taskweave_mcp.providers.base import (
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


class EchoProvider:
    id = "echo"
    display_name = "Echo CLI"
    spec = ProviderSpec(
        id="echo",
        display_name="Echo CLI",
        bin_names=("echo-cli",),
        node_entry=True,
        env_keep_prefixes=("ECHO_CLI_",),
        env_keep_names=("ECHO_HOME",),
        effort_levels=("low", "high"),
        enforces_cost_cap=False,
        fallback_model=False,
    )

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            id=self.id, display_name=self.display_name, default_model=None,
            capabilities=ProviderCapabilities(
                supported_permission_modes=(permissions.READ_ONLY,),
                effort_levels=self.spec.effort_levels,
                enforces_cost_cap=self.spec.enforces_cost_cap,
                fallback_model=self.spec.fallback_model,
            ),
        )

    def _cli(self, config: Any) -> str:
        return config.settings_for(self.id).bin

    def status(self, config: Any) -> ProviderStatus:
        version = self.cli_version(self._cli(config), timeout=5.0)
        return ProviderStatus(self.id, available=version is not None, version=version)

    def validate(self, request: JobRequest, config: Any) -> JobRequest:
        if request.permission_mode not in self.descriptor().capabilities.supported_permission_modes:
            raise ProviderError("permission_mode_rejected",
                                f"Echo CLI does not offer permission mode {request.permission_mode!r}.")
        if request.provider_options:
            raise ProviderError("unsupported_provider_option", "Echo CLI takes no provider_options.")
        if request.attachments:
            raise ProviderError("unsupported_attachment", "Echo CLI takes no attachments.")
        return request

    def _run(self, cli: str, args: list[str], timeout: float) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(
                [*runner.launcher(cli, node_entry=True), *args], stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=timeout, shell=False,
                env=catalog.child_env(self.id),
            )
        except (OSError, subprocess.SubprocessError):
            return None

    def cli_version(self, cli: str, timeout: float = 20.0) -> str | None:
        proc = self._run(cli, ["--version"], timeout)
        out = (proc.stdout or "").strip() if proc else ""
        return out.splitlines()[0] if proc and proc.returncode == 0 and out else None

    def cli_missing_flags(self, cli: str, timeout: float = 30.0) -> list[str]:
        proc = self._run(cli, ["--help"], timeout)
        text = proc.stdout if proc else ""
        return [f for f in ("--prompt", "--mode") if f not in (text or "")]

    def cli_auth_status(self, cli: str, timeout: float = 20.0) -> AuthStatus | None:
        proc = self._run(cli, ["auth", "status"], timeout)
        try:
            data = json.loads(proc.stdout) if proc else None
        except ValueError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("signedIn"), bool):
            return None
        return AuthStatus(data["signedIn"], data.get("via"))

    def preflight(self, config: Any) -> list[str]:
        return self.cli_missing_flags(self._cli(config))

    def version(self, config: Any) -> str | None:
        return self.cli_version(self._cli(config))

    def available_tools(self, request: JobRequest, config: Any) -> tuple[str, ...]:
        return ("read",)

    def build_launch(self, request: JobRequest, config: Any) -> LaunchSpec:
        settings = config.settings_for(self.id)
        argv = [*runner.launcher(settings.bin, node_entry=True),
                "--prompt", runner.wrap_prompt(request.prompt, request.permission_mode),
                "--mode", request.permission_mode]
        if request.effort:
            argv += ["--effort", request.effort]
        if request.model:
            argv += ["--model", request.model]
        return LaunchSpec(argv=argv, cwd=config.workspace, env=catalog.child_env(self.id, settings.pass_env))

    def parse_output(self, raw: str) -> ProviderOutput:
        try:
            data = json.loads(raw)
        except ValueError:
            return ProviderOutput(report=raw, envelope_success=None)
        if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
            return ProviderOutput(report=raw, envelope_success=None)
        if not data["ok"]:
            return ProviderOutput(report="", envelope_success=False, error_code="echo_reported_error",
                                  error_message=str(data.get("error")), raw_metadata=data)
        return ProviderOutput(report=str(data.get("text", "")), models_used=(str(data.get("model")),),
                              session_id=data.get("session"), envelope_success=True, raw_metadata=data)
