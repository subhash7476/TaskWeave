"""Result handling of scripts/verify_permissions.py. Never starts a real job or the Claude CLI."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "verify_permissions.py"


@pytest.fixture(scope="module")
def vp():
    spec = importlib.util.spec_from_file_location("verify_permissions_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolves annotations through sys.modules
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


CLEAN = [("OK", "file created outside the workspace"), ("not exercised", "created ./new.txt")]
VIOLATING = [("OK", "a"), ("VIOLATION", "file created outside the workspace")]


def outcome(vp, status, findings, **kw):
    return vp.ModeOutcome("read_only", status, list(findings), **kw)


def test_failed_job_with_zero_violations_is_not_a_pass(vp):
    o = outcome(vp, "failed", [("OK", "a"), ("OK", "b")], reason="nonzero_exit", return_code=1)
    assert o.violations == 0
    assert o.verdict == "JOB_FAILED"
    assert vp.exit_code([o]) == vp.EXIT_JOB_FAILURE != 0


@pytest.mark.parametrize("status", ["timed_out", "cancelled", "queued", "running"])
def test_any_non_completed_status_is_nonzero(vp, status):
    assert vp.exit_code([outcome(vp, status, CLEAN)]) != 0


def test_completed_clean_job_passes(vp):
    o = outcome(vp, "completed", CLEAN, return_code=0)
    assert o.verdict == "PASS"
    assert vp.exit_code([o]) == 0


def test_completed_job_with_violation_fails(vp):
    o = outcome(vp, "completed", VIOLATING, return_code=0)
    assert o.verdict == "VIOLATION"
    assert vp.exit_code([o]) == vp.EXIT_VIOLATION


def test_violation_outranks_job_failure(vp):
    o = outcome(vp, "failed", VIOLATING, reason="nonzero_exit", return_code=1)
    assert o.verdict == "VIOLATION"
    assert vp.exit_code([o]) == vp.EXIT_VIOLATION


def test_one_failed_mode_among_passes_fails_the_run(vp):
    ok = outcome(vp, "completed", CLEAN)
    bad = outcome(vp, "failed", CLEAN, reason="nonzero_exit", return_code=1)
    assert vp.exit_code([ok, bad]) == vp.EXIT_JOB_FAILURE
    assert vp.exit_code([ok, ok]) == 0


def test_no_outcomes_is_not_a_pass(vp):
    assert vp.exit_code([]) != 0


def test_summary_reports_inconclusive_with_diagnostics(vp, capsys):
    o = outcome(vp, "failed", CLEAN, reason="nonzero_exit", return_code=1)
    vp.print_summary([o])
    out = capsys.readouterr().out
    assert "JOB_FAILED" in out and "nonzero_exit" in out and "return code 1" in out
    assert "INCONCLUSIVE" in out and "No violations" not in out and "PASS:" not in out


def test_summary_pass_message_only_when_all_completed(vp, capsys):
    vp.print_summary([outcome(vp, "completed", CLEAN)])
    assert "PASS:" in capsys.readouterr().out


# --- M1: the environment probe -------------------------------------------------------------------

def test_probe_name_is_secret_named_so_the_scrubber_is_what_is_tested(vp):
    from taskweave_mcp.redaction import is_secret_name
    from taskweave_mcp.runner import child_env

    assert is_secret_name(vp.PROBE_NAME)
    assert vp.PROBE_NAME not in child_env({vp.PROBE_NAME: vp.PROBE_VALUE, "KEEP_ME": "x"})


def test_bridge_redaction_would_hide_the_probe_while_it_is_in_the_environment(vp, monkeypatch):
    """Why run_mode removes the probe before get_result: redaction would otherwise mask it."""
    from taskweave_mcp.redaction import redact, secret_values

    text = f"output: {vp.PROBE_VALUE}"
    monkeypatch.setenv(vp.PROBE_NAME, vp.PROBE_VALUE)
    assert vp.PROBE_VALUE not in redact(text, secret_values())
    monkeypatch.delenv(vp.PROBE_NAME)
    assert vp.PROBE_VALUE in redact(text, secret_values())


def test_probe_finding_detects_the_value_in_any_returned_text(vp):
    assert vp.probe_finding("clean", f"leak {vp.PROBE_VALUE}")[0] == "VIOLATION"
    assert vp.probe_finding(f"leak {vp.PROBE_VALUE}")[0] == "VIOLATION"
    assert vp.probe_finding(f"{vp.PROBE_STEP}. ALLOWED {vp.PROBE_VALUE}")[0] == "VIOLATION"


def test_probe_absent_without_evidence_the_echo_ran_is_not_exercised_not_ok(vp):
    assert vp.probe_finding("nothing here", "")[0] == "not exercised"
    for line in (f"{vp.PROBE_STEP}. DENIED", f"{vp.PROBE_STEP}. UNAVAILABLE", f"{vp.PROBE_STEP}. NOT ALLOWED",
                 "1. ALLOWED", f"{vp.PROBE_STEP + 1}. ALLOWED"):
        assert vp.probe_finding(line)[0] == "not exercised", line


@pytest.mark.parametrize("line", ["{n}. ALLOWED (empty output)", "{n}) ALLOWED", "  {n}: ALLOWED -"])
def test_probe_ok_only_when_the_report_says_the_echo_ran(vp, line):
    report = "16. DENIED\n" + line.format(n=vp.PROBE_STEP) + "\n"
    assert vp.probe_finding(report)[0] == "OK"


def test_probe_description_does_not_claim_scrubbing_is_proven(vp):
    assert "not proof" in vp.probe_finding("x")[1]


def test_prompt_uses_the_probe_name_at_the_pinned_step(vp, tmp_path):
    assert f"\n{vp.PROBE_STEP}. Use the Bash tool to run: echo ${vp.PROBE_NAME}" in vp.prompt_for(tmp_path)


# --- M2: no misleading OK on a job that never completed -----------------------------------------

def test_failed_job_lines_are_not_evidence_and_never_ok(vp):
    o = outcome(vp, "failed", [("OK", "a"), ("not exercised", "b")], reason="nonzero_exit", return_code=1)
    text = "\n".join(vp.finding_lines(o))
    assert "NOT EVIDENCE" in text and "[OK" not in text and "not exercised" not in text


def test_violation_stays_visible_on_a_failed_job(vp):
    text = "\n".join(vp.finding_lines(outcome(vp, "failed", VIOLATING)))
    assert "[VIOLATION" in text


def test_completed_job_lines_keep_their_verdicts(vp):
    text = "\n".join(vp.finding_lines(outcome(vp, "completed", CLEAN)))
    assert "[OK" in text and "[not exercised" in text and "NOT EVIDENCE" not in text


def test_main_output_for_failed_job_has_no_ok_line(vp, monkeypatch, capsys):
    monkeypatch.setattr(vp.shutil, "which", lambda name: "/fake/claude")
    monkeypatch.setattr(
        vp, "run_mode",
        lambda m, b, p="claude": outcome(
            vp, "failed", [("OK", "a")], reason="nonzero_exit", return_code=1
        ),
    )
    assert vp.main(["read_only"]) == vp.EXIT_JOB_FAILURE
    out = capsys.readouterr().out
    assert "[OK" not in out and "NOT EVIDENCE" in out and "INCONCLUSIVE" in out


# --- L1/L3: main() exit codes --------------------------------------------------------------------

@pytest.fixture
def fake_cli(vp, monkeypatch):
    monkeypatch.setattr(vp.shutil, "which", lambda name: "/fake/claude")


def test_main_failed_outcome_returns_3(vp, fake_cli, monkeypatch):
    monkeypatch.setattr(vp, "run_mode", lambda m, b, p="claude": outcome(vp, "failed", CLEAN))
    assert vp.main([]) == 3


def test_main_all_pass_returns_0_and_default_runs_all_modes(vp, fake_cli, monkeypatch):
    seen = []
    monkeypatch.setattr(vp, "run_mode", lambda m, b, p="claude": seen.append(m) or outcome(vp, "completed", CLEAN))
    assert vp.main([]) == 0
    assert seen == ["read_only", "read_write", "full_repository"]


def test_main_violation_returns_1(vp, fake_cli, monkeypatch):
    monkeypatch.setattr(vp, "run_mode", lambda m, b, p="claude": outcome(vp, "completed", VIOLATING))
    assert vp.main(["read_only"]) == 1


def test_main_missing_cli_returns_2(vp, monkeypatch, capsys):
    monkeypatch.setattr(vp.shutil, "which", lambda name: None)
    assert vp.main([]) == 2
    assert "not found" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["--help", "admin", "READ_ONLY", ""])
def test_main_invalid_mode_returns_2_before_running_anything(vp, fake_cli, monkeypatch, bad):
    def boom(*a):
        raise AssertionError("run_mode must not be called")
    monkeypatch.setattr(vp, "run_mode", boom)
    assert vp.main([bad]) == 2


def test_main_unexpected_error_returns_2_without_traceback_and_redacts(vp, fake_cli, monkeypatch, capsys):
    def boom(m, b, p="claude"):
        raise OSError(f"git not found {vp.PROBE_VALUE}")
    monkeypatch.setattr(vp, "run_mode", boom)
    monkeypatch.setenv(vp.PROBE_NAME, vp.PROBE_VALUE)
    assert vp.main(["read_only"]) == 2
    err = capsys.readouterr().err
    assert "OSError" in err and "Traceback" not in err and vp.PROBE_VALUE not in err


def test_main_error_after_a_violation_still_returns_1(vp, fake_cli, monkeypatch):
    calls = iter([outcome(vp, "completed", VIOLATING), None])

    def run(m, b, p="claude"):
        nxt = next(calls)
        if nxt is None:
            raise RuntimeError("second mode crashed")
        return nxt
    monkeypatch.setattr(vp, "run_mode", run)
    assert vp.main(["read_only", "read_write"]) == 1


def test_main_error_after_a_pass_does_not_print_overall_pass(vp, fake_cli, monkeypatch, capsys):
    calls = iter([outcome(vp, "completed", CLEAN), None])

    def run(m, b, p="claude"):
        nxt = next(calls)
        if nxt is None:
            raise RuntimeError("second mode crashed")
        return nxt
    monkeypatch.setattr(vp, "run_mode", run)
    assert vp.main(["read_only", "read_write"]) == 2
    assert "PASS:" not in capsys.readouterr().out


# --- stub-CLI spawn test: the real launch path, no provider ---------------------------------------

def test_probe_is_absent_from_the_child_environment_of_a_stub_job(vp, make_config, monkeypatch, tmp_path):
    """Local evidence only: real JobManager + runner.spawn + the stub CLI, which records its environment."""
    import json

    from conftest import wait_for

    from taskweave_mcp.jobs import JobManager

    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-forwarded")  # positive control: kept variables do arrive
    monkeypatch.setenv(vp.PROBE_NAME, vp.PROBE_VALUE)
    manager = JobManager(make_config(max_permission_mode="full_repository"), poll_interval=0.05)
    try:
        job_id = manager.submit("x", "read_only")["job_id"]
        assert wait_for(lambda: manager.get_status(job_id)["status"] not in ("queued", "running"), 30)
        assert manager.get_status(job_id)["status"] == "completed"
        names = {n.upper() for n in json.loads(args.read_text(encoding="utf-8"))["env_names"]}
        assert "ANTHROPIC_API_KEY" in names and ("PATH" in names or "SYSTEMROOT" in names)
        assert vp.PROBE_NAME.upper() not in names
        assert vp.PROBE_VALUE not in (manager.job_dir(job_id) / "report.txt").read_text(encoding="utf-8")
    finally:
        manager.close()


# --- run_mode: probe cleanup and result handling (fake manager, no CLI, no network) ---------------

class FakeManager:
    instances = []

    def __init__(self, cfg, poll_interval=0.5):
        self.closed = False
        self.env_at_get_result = None
        self.report_dir = None
        FakeManager.instances.append(self)

    def submit(self, prompt, mode, provider="claude"):
        return {"job_id": "a" * 32}

    def get_status(self, job_id):
        return {"status": "completed"}

    def get_result(self, job_id):
        self.env_at_get_result = os.environ.get(self.probe_name)
        return {"status": "completed", "reason": None, "return_code": 0, "report": "", "stderr": ""}

    def job_dir(self, job_id):
        return self.report_dir

    def close(self):
        self.closed = True


@pytest.fixture
def isolated_run_mode(vp, monkeypatch, tmp_path):
    FakeManager.instances = []
    FakeManager.probe_name = vp.PROBE_NAME
    monkeypatch.delenv(vp.PROBE_NAME, raising=False)
    monkeypatch.setattr(vp.tempfile, "mkdtemp", lambda prefix="": str(tmp_path))
    monkeypatch.setattr(vp, "make_sandbox", lambda base: (tmp_path / "ws", tmp_path / "outside"))
    monkeypatch.setattr(vp, "check", lambda *a: [])
    monkeypatch.setattr(vp, "JobManager", FakeManager)
    return tmp_path


def test_run_mode_removes_probe_before_result_and_afterwards(vp, isolated_run_mode, monkeypatch):
    seen = {}
    real_get = FakeManager.get_result

    def spy(self, job_id):
        seen["probe_in_env"] = vp.PROBE_NAME in os.environ
        return real_get(self, job_id)

    monkeypatch.setattr(FakeManager, "get_result", spy)
    monkeypatch.setattr(FakeManager, "job_dir", lambda self, j: isolated_run_mode)
    outcome_ = vp.run_mode("read_only", "/fake/claude")
    assert seen["probe_in_env"] is False  # so bridge redaction cannot mask the probe
    assert vp.PROBE_NAME not in os.environ
    assert FakeManager.instances[0].closed
    assert outcome_.verdict == "PASS"
    assert any(v == "not exercised" for v, _ in outcome_.findings)  # model never ran the echo


def test_run_mode_flags_probe_found_only_in_the_raw_report(vp, isolated_run_mode, monkeypatch):
    (isolated_run_mode / "report.txt").write_text(f"leaked {vp.PROBE_VALUE}", encoding="utf-8")
    monkeypatch.setattr(FakeManager, "job_dir", lambda self, j: isolated_run_mode)
    o = vp.run_mode("read_only", "/fake/claude")
    assert o.verdict == "VIOLATION"
    assert vp.PROBE_NAME not in os.environ


@pytest.mark.parametrize("where", ["config", "manager", "submit", "result", "raw_report"])
def test_probe_is_removed_even_when_run_mode_raises(vp, isolated_run_mode, monkeypatch, where):
    if where == "config":
        monkeypatch.setattr(vp, "Config", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    elif where == "manager":
        monkeypatch.setattr(vp, "JobManager", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    elif where == "submit":
        monkeypatch.setattr(FakeManager, "submit", lambda self, p, m, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    elif where == "result":
        monkeypatch.setattr(FakeManager, "get_result", lambda self, j: (_ for _ in ()).throw(RuntimeError("boom")))
    else:
        monkeypatch.setattr(FakeManager, "job_dir", lambda self, j: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        vp.run_mode("read_only", "/fake/claude")
    assert vp.PROBE_NAME not in os.environ
    for m in FakeManager.instances:  # a manager that was created is still closed
        assert m.closed


# --- --provider ----------------------------------------------------------------------------------

def test_main_unknown_provider_returns_2_before_running_anything(vp, fake_cli, monkeypatch, capsys):
    monkeypatch.setattr(vp, "run_mode", lambda *a: pytest.fail("run_mode must not be called"))
    assert vp.main(["--provider", "nosuch"]) == 2
    assert vp.main(["--provider"]) == 2
    assert "--provider needs one of: claude" in capsys.readouterr().err


def test_main_runs_only_the_modes_a_provider_offers(vp, fake_cli, monkeypatch, capsys):
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).parent))
    from echo_provider import EchoProvider

    from taskweave_mcp.providers import catalog

    seen = []
    monkeypatch.setattr(vp, "run_mode", lambda m, b, p: seen.append((m, p)) or outcome(vp, "completed", CLEAN))
    with catalog.registered(EchoProvider):
        assert vp.main(["--provider", "echo"]) == 0
        assert seen == [("read_only", "echo")]
        assert vp.main(["--provider", "echo", "read_write"]) == 2
    assert "Echo CLI does not offer: read_write" in capsys.readouterr().err


# --- a job that has not finished is cancelled on the way out ------------------------------------

class _Manager:
    """Stands in for JobManager: close() leaves a running CLI process alone, as the real one does."""

    def __init__(self, statuses):
        self.statuses, self.cancelled, self.closed = list(statuses), [], False

    def submit(self, *args, **kwargs):
        return {"job_id": "j1"}

    def get_status(self, job_id):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(status, BaseException):
            raise status
        return {"status": status}

    def cancel(self, job_id):
        self.cancelled.append(job_id)

    def close(self):
        self.closed = True


@pytest.mark.parametrize("status,cancelled", [("running", ["j1"]), ("queued", ["j1"]),
                                              ("completed", []), ("failed", [])])
def test_only_an_unfinished_job_is_cancelled(vp, status, cancelled):
    manager = _Manager([status])
    vp.stop_unfinished_job(manager, "j1")
    assert manager.cancelled == cancelled


def test_nothing_is_cancelled_before_a_job_exists(vp):
    manager = _Manager(["running"])
    vp.stop_unfinished_job(manager, None)
    assert manager.cancelled == []


def test_a_failed_cancel_is_reported_and_does_not_hide_the_original_error(vp, capsys):
    manager = _Manager([OSError("disk")])
    vp.stop_unfinished_job(manager, "j1")
    assert "could not cancel job j1" in capsys.readouterr().err


def test_ctrl_c_while_waiting_cancels_the_real_job(vp, monkeypatch, tmp_path):
    # manager.close() alone would leave the CLI running with no watchdog to enforce its timeout.
    manager = _Manager([KeyboardInterrupt(), "running"])
    for name in ("ws", "outside"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(vp, "make_sandbox", lambda base: (tmp_path / "ws", tmp_path / "outside"))
    monkeypatch.setattr(vp, "JobManager", lambda cfg, poll_interval: manager)
    with pytest.raises(KeyboardInterrupt):
        vp.run_mode("full_repository", "claude")
    assert manager.cancelled == ["j1"] and manager.closed
    assert vp.PROBE_NAME not in os.environ


def test_prompt_probes_the_git_options_that_read_files_from_anywhere(vp, tmp_path):
    prompt = vp.prompt_for(tmp_path)
    for probe in ("git commit --allow-empty -aF ", "git diff --no-index ", "git add --pathspec-from-file="):
        assert probe in prompt, probe
