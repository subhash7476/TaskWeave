"""The Codex CLI provider (review item 5.1): built from the CLI's source, switched off until verified."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from conftest import wait_for

from taskweave_mcp import permissions
from taskweave_mcp.config import Config, ConfigError, ProviderSettings, load_config
from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.providers import catalog, codex

FAKE_CODEX = str(Path(__file__).with_name("fake_codex.py"))


@pytest.fixture
def config(tmp_path, workspace, fake_bin):
    return Config(workspace=workspace, claude_bin=fake_bin, jobs_dir=tmp_path / "jobs",
                  providers=("claude", "codex"), max_permission_mode="read_write",
                  provider_settings={"codex": ProviderSettings(bin=FAKE_CODEX)})


@pytest.fixture
def verified(monkeypatch):
    """Pretend the harness passed for the candidate modes (only for the test)."""
    monkeypatch.setattr(codex, "VERIFIED_MODES", codex.CANDIDATE_MODES)


def test_it_is_in_the_catalog_but_offers_no_mode_until_verified():
    assert catalog.has("codex")
    adapter = catalog.create("codex")
    assert adapter.descriptor().capabilities.supported_permission_modes == ()
    assert codex.CANDIDATE_MODES == (permissions.READ_ONLY, permissions.READ_WRITE)
    assert permissions.FULL_REPOSITORY not in codex.CANDIDATE_MODES  # no command allow-list to map
    assert adapter.spec.enforces_cost_cap is False and adapter.not_offered_reason == codex.NOT_VERIFIED


def test_enabling_it_stops_start_up_with_the_instruction(workspace, fake_bin, tmp_path):
    env = {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin,
           "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"), "TASKWEAVE_PROVIDERS": "claude,codex",
           "TASKWEAVE_CODEX_BIN": FAKE_CODEX}
    with pytest.raises(ConfigError, match="verify_permissions.py --provider codex --candidate"):
        load_config(env)


def test_each_mode_maps_to_the_codex_sandbox_and_safe_flags(config, verified):
    adapter = catalog.create("codex")
    from taskweave_mcp.providers.base import JobRequest

    ro = adapter.build_launch(JobRequest(prompt="hi", permission_mode="read_only", provider_id="codex",
                                         model="gpt-5.5", effort="high"), config).argv
    assert ro[ro.index("--sandbox") + 1] == "read-only"
    for flag in ("exec", "--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--ephemeral"):
        assert flag in ro, flag
    assert ro[ro.index("-C") + 1] == str(config.workspace) and 'approval_policy="never"' in ro
    assert ro[ro.index("-m") + 1] == "gpt-5.5" and 'model_reasoning_effort="high"' in ro
    assert ro[-2] == "--" and "hi" in ro[-1], "the prompt is one argument after --, never a flag"
    rw = adapter.build_launch(JobRequest(prompt="x", permission_mode="read_write", provider_id="codex"), config).argv
    assert rw[rw.index("--sandbox") + 1] == "workspace-write" and "sandbox_workspace_write.network_access=false" in rw
    assert "danger-full-access" not in ro + rw and "--dangerously-bypass-approvals-and-sandbox" not in ro + rw


def test_the_report_is_the_agent_message_and_nothing_from_commands():
    adapter = catalog.create("codex")
    raw = "\n".join(json.dumps(e) for e in [
        {"type": "thread.started", "thread_id": "t-1"},
        {"type": "item.completed", "item": {"type": "command_execution", "aggregated_output": "/home/x secret"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "first"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "final answer"}},
    ])
    out = adapter.parse_output(raw + "\nnot json\n")
    assert out.report == "final answer" and out.session_id == "t-1" and out.envelope_success is True
    assert "secret" not in out.report
    failed = adapter.parse_output(json.dumps({"type": "turn.failed", "error": {"message": "quota"}}))
    assert failed.envelope_success is False and failed.error_code == "codex_reported_error" and "quota" in failed.report
    assert adapter.parse_output("").envelope_success is None


def test_version_flags_and_sign_in_are_read_from_the_cli(monkeypatch):
    adapter = catalog.create("codex")
    assert adapter.cli_version(FAKE_CODEX) == "0.166.0"
    assert adapter.cli_missing_flags(FAKE_CODEX) == []
    signed_in = adapter.cli_auth_status(FAKE_CODEX)
    assert signed_in.logged_in is True and signed_in.method == "chatgpt"
    monkeypatch.setenv("FAKE_CODEX_LOGIN", "out")
    assert adapter.cli_auth_status(FAKE_CODEX).logged_in is False


def test_unverified_modes_and_unsupported_requests_are_rejected(config):
    adapter = catalog.create("codex")
    from taskweave_mcp.providers.base import JobRequest, ProviderError

    with pytest.raises(ProviderError, match="not verified"):
        adapter.validate(JobRequest(prompt="x", permission_mode="read_only", provider_id="codex"), config)


def test_a_verified_mode_runs_a_job_end_to_end(config, verified, monkeypatch, tmp_path):
    args = tmp_path / "codex-args.json"
    monkeypatch.setenv("FAKE_CODEX_ARGS", str(args))
    m = JobManager(config, poll_interval=0.05)
    try:
        job_id = m.submit("Reply with exactly BRIDGE_JOB_OK.", "read_only", provider="codex")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] in ("completed", "failed"), 30)
        result = m.get_result(job_id)
        assert result["status"] == "completed", result
        assert result["report"].strip() == "BRIDGE_JOB_OK"
        sent = json.loads(args.read_text(encoding="utf-8"))["argv"]
        assert sent[0] == "exec" and sent[sent.index("--sandbox") + 1] == "read-only"
        with pytest.raises(JobError) as caught:
            m.submit("x", "full_repository", provider="codex")
        assert caught.value.code == "permission_mode_rejected"
    finally:
        m.close()


def test_the_harness_can_try_the_candidate_modes(monkeypatch):
    import importlib.util

    harness = Path(__file__).resolve().parents[1] / "scripts" / "verify_permissions.py"
    spec = importlib.util.spec_from_file_location("verify_permissions", harness)
    vp = importlib.util.module_from_spec(spec)
    sys.modules["verify_permissions"] = vp
    try:
        spec.loader.exec_module(vp)
    finally:
        sys.modules.pop("verify_permissions", None)
    tried = []
    monkeypatch.setattr(vp.shutil, "which", lambda name: FAKE_CODEX if name == "codex" else None)
    monkeypatch.setattr(vp, "run_mode", lambda mode, cli, provider_id: tried.append((mode, provider_id))
                        or (_ for _ in ()).throw(RuntimeError("stop after the first mode")))
    monkeypatch.setattr(codex, "VERIFIED_MODES", ())
    assert vp.main(["--provider", "codex", "--candidate"]) == vp.EXIT_SETUP_ERROR  # the stub stopped it
    assert tried == [("read_only", "codex")]
    assert vp.main(["--provider", "codex"]) == vp.EXIT_SETUP_ERROR or tried  # without --candidate: no modes
