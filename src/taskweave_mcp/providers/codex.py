"""OpenAI's Codex CLI as a TaskWeave provider (review item 5.1). Switched off until verified.

Built from the Codex CLI source at release rust-v0.166.0 (``codex-rs/exec/src/cli.rs``,
``utils/cli/src/shared_options.rs``, ``exec/src/exec_events.rs``), not from a run: no Codex account
was available when it was written. Every job is ``codex exec`` with:

    --json                      one JSON event per line; the report is the last agent_message
    --skip-git-repo-check       the workspace need not be a git repository
    --ignore-user-config        ignore ~/.codex/config.toml, like Claude's --restricted ignores settings
    --ignore-rules              ignore user rule files
    --ephemeral                 keep no session state between jobs
    -C <dir>                    the working folder TaskWeave chose
    -c approval_policy="never"  never wait for an approval (exec is headless anyway)
    --sandbox <mode>            Codex's OS sandbox, chosen from the TaskWeave mode below

TaskWeave mode -> Codex sandbox (candidates, not offered until verified):

* read_only  -> ``read-only``: no writes and no network, enforced by the OS sandbox. **Gaps against
  the guarantee table:** Codex can still *run commands* in this sandbox, and its read-only policy may
  let them read outside the workspace. If the harness confirms either, read_only stays unoffered.
* read_write -> ``workspace-write`` with network access off: writes only inside the working folder.
  Same command gap; deleting files is not prevented.
* full_repository -> not offered: Codex has no allow-list of commands that this adapter could map.

A mode is offered only when it is in ``VERIFIED_MODES``, which is empty in this release. The project's
admission rule (docs/permission-modes.md) needs ``scripts/verify_permissions.py --provider codex
--candidate`` to pass for a mode with the real CLI on Windows before it is added there. Until then,
enabling ``codex`` in TASKWEAVE_PROVIDERS stops start-up with that instruction. Codex cannot enforce a
cost cap (``TASKWEAVE_CODEX_ALLOW_UNCAPPED``) and reports tokens, not dollars, so its jobs do not count
towards the budgets.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from .. import permissions, runner
from . import catalog
from .base import (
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

VERIFIED_MODES: tuple[str, ...] = ()  # add a mode only after the real-CLI harness passes for it
CANDIDATE_MODES: tuple[str, ...] = (permissions.READ_ONLY, permissions.READ_WRITE)
SANDBOX = {permissions.READ_ONLY: "read-only", permissions.READ_WRITE: "workspace-write"}
REQUIRED_FLAGS = ("--json", "--sandbox", "--skip-git-repo-check", "--ignore-user-config", "--ephemeral")
NOT_VERIFIED = (
    "Codex is not verified yet: no permission mode has passed `python scripts/verify_permissions.py "
    "--provider codex --candidate` with the real Codex CLI, so TaskWeave offers it none. Remove codex from "
    "TASKWEAVE_PROVIDERS, or run that check and record the modes that passed (docs/providers/codex.md)."
)


class CodexProvider:
    id = "codex"
    display_name = "Codex CLI"
    spec = ProviderSpec(
        id="codex",
        display_name="Codex CLI",
        bin_names=("codex",),
        node_entry=True,  # npm's codex.cmd starts codex.js, which runs as `node codex.js` (never cmd.exe)
        env_keep_prefixes=(),
        env_keep_names=("CODEX_HOME",),  # where Codex keeps its sign-in; credentials only via PASS_ENV
        effort_levels=("low", "medium", "high", "xhigh", "max"),
        enforces_cost_cap=False,
        fallback_model=False,
    )

    @property
    def not_offered_reason(self) -> str | None:
        """Why start-up refuses this provider while it offers no mode (config.load_config)."""
        return None if VERIFIED_MODES else NOT_VERIFIED

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            id=self.id, display_name=self.display_name, default_model=None,
            capabilities=ProviderCapabilities(
                supported_permission_modes=tuple(VERIFIED_MODES),
                effort_levels=self.spec.effort_levels,
                enforces_cost_cap=False,
                fallback_model=False,
            ),
        )

    # ------------------------------------------------------------------ the CLI

    def _cli(self, config: Any) -> str:
        return config.settings_for(self.id).bin

    def _run(self, cli: str, args: list[str], timeout: float) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(
                [*runner.launcher(cli, node_entry=True), *args], stdin=subprocess.DEVNULL, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=timeout, shell=False,
                env=catalog.child_env(self.id),
            )
        except (OSError, subprocess.SubprocessError):
            return None

    def cli_version(self, cli: str, timeout: float = 20.0) -> str | None:
        proc = self._run(cli, ["--version"], timeout)
        text = (proc.stdout or "").strip() if proc and proc.returncode == 0 else ""
        match = re.search(r"\d+\.\d+\.\d+\S*", text)
        return match.group(0) if match else None

    def cli_missing_flags(self, cli: str, timeout: float = 30.0) -> list[str]:
        proc = self._run(cli, ["exec", "--help"], timeout)
        text = proc.stdout if proc and proc.returncode == 0 else ""
        return [flag for flag in REQUIRED_FLAGS if flag not in (text or "")]

    def cli_auth_status(self, cli: str, timeout: float = 20.0) -> AuthStatus | None:
        """`codex login status`: exit 0 when signed in. Only the method is kept, never the account."""
        proc = self._run(cli, ["login", "status"], timeout)
        if proc is None:
            return None
        text = f"{proc.stdout}\n{proc.stderr}".lower()
        if proc.returncode != 0:
            return AuthStatus(False, None)
        method = "chatgpt" if "chatgpt" in text else "api_key" if "api key" in text else None
        return AuthStatus(True, method)

    def status(self, config: Any) -> ProviderStatus:
        version = self.cli_version(self._cli(config), timeout=5.0)
        return ProviderStatus(self.id, available=version is not None, version=version,
                              detail=None if VERIFIED_MODES else NOT_VERIFIED)

    def preflight(self, config: Any) -> list[str]:
        return self.cli_missing_flags(self._cli(config))

    def version(self, config: Any) -> str | None:
        return self.cli_version(self._cli(config))

    # ------------------------------------------------------------------ a job

    def validate(self, request: JobRequest, config: Any) -> JobRequest:
        if request.permission_mode not in self.descriptor().capabilities.supported_permission_modes:
            raise ProviderError(
                "permission_mode_rejected",
                f"Codex CLI does not offer permission mode {request.permission_mode!r} here. "
                + ("" if VERIFIED_MODES else NOT_VERIFIED),
            )
        if request.provider_options:
            raise ProviderError("unsupported_provider_option", "Codex CLI takes no provider_options.")
        if request.attachments:
            raise ProviderError("unsupported_attachment", "Codex CLI jobs take no attachments in this release.")
        if request.tool_free:
            raise ProviderError("permission_mode_rejected", "Codex CLI cannot run a job with no tools.")
        return request

    def available_tools(self, request: JobRequest, config: Any) -> tuple[str, ...]:
        return ("shell (sandboxed)", "apply_patch") if request.permission_mode == permissions.READ_WRITE \
            else ("shell (sandboxed, read-only)",)

    def build_launch(self, request: JobRequest, config: Any) -> LaunchSpec:
        settings = config.settings_for(self.id)
        workdir = request.workdir or config.workspace
        argv = [*runner.launcher(settings.bin, node_entry=True), "exec", "--json", "--skip-git-repo-check",
                "--ignore-user-config", "--ignore-rules", "--ephemeral", "-C", str(workdir),
                "-c", 'approval_policy="never"', "--sandbox", SANDBOX[request.permission_mode]]
        if request.permission_mode == permissions.READ_WRITE:
            argv += ["-c", "sandbox_workspace_write.network_access=false"]
        if request.model:
            argv += ["-m", request.model]
        if request.effort:
            argv += ["-c", f'model_reasoning_effort="{request.effort}"']
        argv += ["--", runner.wrap_prompt(request.prompt, request.permission_mode)]
        return LaunchSpec(argv=argv, cwd=workdir, env=catalog.child_env(self.id, settings.pass_env))

    def parse_output(self, raw: str) -> ProviderOutput:
        """The report is the last agent message; a failed turn or an error event is a provider error.

        Only the agent's own text leaves the job folder: command output, file changes and reasoning in
        the other events are never part of the report.
        """
        report, thread_id, failure = None, None, None
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "thread.started" and isinstance(event.get("thread_id"), str):
                thread_id = event["thread_id"]
            elif kind == "item.completed" and isinstance(event.get("item"), dict):
                item = event["item"]
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    report = item["text"]
            elif kind == "turn.failed" and isinstance(event.get("error"), dict):
                failure = str(event["error"].get("message") or "the turn failed")
            elif kind == "error" and isinstance(event.get("message"), str):
                failure = event["message"]
        if failure is not None:
            return ProviderOutput(report=report or f"Codex reported an error: {failure}", session_id=thread_id,
                                  envelope_success=False, error_code="codex_reported_error",
                                  error_message=failure)
        if report is None:
            return ProviderOutput(report="", session_id=thread_id, envelope_success=None)
        return ProviderOutput(report=report, session_id=thread_id, envelope_success=True)
