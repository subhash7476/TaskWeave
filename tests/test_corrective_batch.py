import json
from datetime import datetime, timezone

import pytest
from conftest import job_entries, wait_for

from taskweave_mcp.jobs import JobError, JobManager


def _now():
    return datetime.now(timezone.utc).isoformat()


def _write_legacy_job(cfg, job_id, *, status="completed", provider="claude", **extra):
    job = cfg.jobs_dir / job_id
    job.mkdir(parents=True)
    meta = {
        "job_id": job_id,
        "status": status,
        "created_at": _now(),
        "permission_mode": "read_only",
        "provider": provider,
    }
    meta.update(extra)
    (job / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (job / "stdout.txt").touch()
    (job / "stderr.txt").touch()
    return job


def _wait_status(m, job_id, *statuses, timeout=30.0):
    assert wait_for(lambda: m.get_status(job_id)["status"] in statuses, timeout), m.get_status(job_id)
    return m.get_status(job_id)


def test_legacy_result_reads_are_bounded(make_config):
    cfg = make_config(max_result_chars=500)
    job_id = "a" * 32
    job = _write_legacy_job(cfg, job_id)
    (job / "report.txt").write_text("R" * 2_000_000, encoding="utf-8")
    (job / "stderr.txt").write_text("E" * 2_000_000, encoding="utf-8")
    m = JobManager(cfg, poll_interval=0.05)
    try:
        result = m.get_result(job_id)
        assert result["status"] == "completed"
        assert result["truncated"] is True
        assert "showing 500 of 2000000 characters" in result["report"]
        assert result["stderr_truncated"] is True
        assert "TRUNCATED: showing the last" in result["stderr"]
        assert len(result["stderr"]) <= 8000 + 100
    finally:
        m.close()


def test_legacy_restart_with_oversized_stdout_is_bounded(make_config):
    cfg = make_config(max_stdout_bytes=1000)
    job_id = "b" * 32
    job = _write_legacy_job(
        cfg, job_id, status="running", pid=2**22 + 12345, pid_create_time=1.0
    )
    (job / "stdout.txt").write_text("A" * 5_000_000, encoding="utf-8")
    m = JobManager(cfg, poll_interval=0.05)
    try:
        assert m.get_status(job_id)["status"] == "failed"
        assert m.get_status(job_id)["reason"] == "server_restarted"
        result = m.get_result(job_id)
        assert len(result["report"]) < 2000
        assert "TRUNCATED: stdout exceeded" in result["report"]
    finally:
        m.close()


def test_unknown_recovered_provider_fails_closed(make_config):
    cfg = make_config()
    job_id = "c" * 32
    job = _write_legacy_job(cfg, job_id, status="completed", provider="codex")
    (job / "stdout.txt").write_text(
        json.dumps({"type": "result", "result": "SHOULD_NOT_BE_CLAUDE", "is_error": False}),
        encoding="utf-8",
    )
    m = JobManager(cfg, poll_interval=0.05)
    try:
        status = m.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "unknown_provider_after_restart"
        assert "codex" in status["error"]
        result = m.get_result(job_id)
        assert "SHOULD_NOT_BE_CLAUDE" not in result["report"]
    finally:
        m.close()


def test_non_string_recovered_provider_fails_closed(make_config):
    cfg = make_config()
    job_id = "d" * 32
    _write_legacy_job(cfg, job_id, status="completed")
    path = cfg.jobs_dir / job_id / "metadata.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["provider"] = 123
    path.write_text(json.dumps(meta), encoding="utf-8")
    m = JobManager(cfg, poll_interval=0.05)
    try:
        status = m.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "unknown_provider_after_restart"
    finally:
        m.close()


def test_empty_recovered_provider_still_means_claude(make_config):
    cfg = make_config()
    job_id = "e" * 32
    _write_legacy_job(cfg, job_id, status="completed", provider="")
    (cfg.jobs_dir / job_id / "report.txt").write_text("legacy claude", encoding="utf-8")
    m = JobManager(cfg, poll_interval=0.05)
    try:
        assert m.get_status(job_id)["status"] == "completed"
        assert m.get_result(job_id)["report"] == "legacy claude"
    finally:
        m.close()


def test_artifact_finalization_failure_is_observable(make_config, monkeypatch):
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        def boom(*_a, **_k):
            raise OSError("simulated locked manifest")

        monkeypatch.setattr(m.artifacts, "finalize", boom)
        job_id = m.submit("x")["job_id"]
        _wait_status(m, job_id, "completed")
        result = m.get_result(job_id)
        assert result["status"] == "completed"  # the job outcome is preserved
        assert result["artifacts_finalized"] is False
        assert result["artifact_finalization_error"] == "filesystem_error:OSError"
        assert result["artifacts"]  # synthetic report fallback still listed
        listing = m.list_artifacts(job_id)
        assert listing["artifacts_finalized"] is False
        assert listing["artifact_finalization_error"] == "filesystem_error:OSError"
    finally:
        m.close()


@pytest.mark.parametrize("model", ["", "   ", " sonnet", "sonnet ", "bad\x00", "a" * 201, 123])
def test_invalid_models_are_rejected_before_job_creation(make_config, model):
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        with pytest.raises(JobError, match="model"):
            m.submit("x", model=model)
        assert m.list_jobs() == []
        assert job_entries(m.config.jobs_dir) == []
    finally:
        m.close()


def test_provider_options_are_shape_checked(make_config):
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        with pytest.raises(JobError, match="provider_options"):
            m.submit("x", provider_options=[("a", 1)])
        job_id = m.submit("x", provider_options={})["job_id"]
        _wait_status(m, job_id, "completed")
    finally:
        m.close()


def test_session_metadata_is_provider_neutral(make_config):
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        _wait_status(m, job_id, "completed")
        meta = m.get_result(job_id)["metadata"]
        assert meta["session_id"] == "fake-session-id"
        assert meta["claude_session_id"] == "fake-session-id"
    finally:
        m.close()


def test_cli_probes_run_outside_manager_lock_and_are_cached(make_config, monkeypatch):
    from taskweave_mcp.providers.claude import ClaudeProvider

    seen = {"preflight": 0, "version": 0}
    holder = {}

    def fake_preflight(self, config):
        seen["preflight"] += 1
        assert not holder["m"]._lock._is_owned()
        return []

    def fake_version(self, config):
        seen["version"] += 1
        assert not holder["m"]._lock._is_owned()
        return "9.9.9-test"

    monkeypatch.setattr(ClaudeProvider, "preflight", fake_preflight)
    monkeypatch.setattr(ClaudeProvider, "version", fake_version)
    m = JobManager(make_config(), poll_interval=0.05)
    holder["m"] = m
    try:
        first = m.submit("one")["job_id"]
        _wait_status(m, first, "completed")
        second = m.submit("two")["job_id"]
        _wait_status(m, second, "completed")
        assert seen == {"preflight": 1, "version": 1}
    finally:
        m.close()


def test_termination_failure_does_not_fake_a_terminal_state(make_config, monkeypatch):
    from taskweave_mcp import runner

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "60")
    # The failing stop is installed before the job exists: on a slow runner the 1 s timeout can expire
    # before a later patch lands, and the watchdog would then stop the job for real.
    monkeypatch.setattr(runner, "terminate_tree_verified", lambda pid, grace=3.0: False)
    m = JobManager(make_config(job_timeout_seconds=1), poll_interval=0.05)
    # The pending state only lasts until the next watchdog pass: after the failed tree stop the manager
    # waits 10 s and kills the job's own process, so the job then ends timed_out (about 80 ms later on
    # Windows). Polling the status every 50 ms can miss that window on a slow runner (macOS, Python
    # 3.13, Azure), so the status is recorded the moment the pending state is saved.
    seen: list[dict] = []
    real_mark = m._mark_termination_pending

    def mark(job_id, status, reason, error):
        real_mark(job_id, status, reason, error)
        seen.append(m.get_status(job_id))

    monkeypatch.setattr(m, "_mark_termination_pending", mark)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: seen, 30)
        status = seen[0]
        assert status["status"] == "running" and status["termination_pending"] is True
        assert status["pending_terminal_status"] == "timed_out"
        assert status["pending_terminal_reason"] == "timeout"
        assert "could not be confirmed stopped" in (status["termination_error"] or "")
        final = _wait_status(m, job_id, "timed_out", timeout=30)
        assert final["reason"] == "timeout"
        assert final["termination_pending"] is False
    finally:
        m.close()


def test_truncation_error_prevents_success_and_is_reported(make_config, monkeypatch):
    from taskweave_mcp import runner

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "large")
    monkeypatch.setenv("FAKE_CLAUDE_LARGE_BYTES", "5000")

    def broken_truncate(*_a, **_k):
        raise runner.TruncationError("simulated output file lock")

    monkeypatch.setattr(runner, "output_exceeded", lambda *_a, **_k: False)
    monkeypatch.setattr(runner, "truncate_output", broken_truncate)
    m = JobManager(make_config(max_stdout_bytes=1000), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        status = _wait_status(m, job_id, "failed")
        assert status["reason"] == "output_truncation_failed"
        assert "simulated output file lock" in (status["error"] or "")
        result = m.get_result(job_id)
        assert result["status"] == "failed"
        assert "Output truncation failed" in (result["error"] or "")
    finally:
        m.close()


def test_output_limit_truncation_error_keeps_failure_reason(make_config, monkeypatch):
    from taskweave_mcp import runner

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "large")
    monkeypatch.setenv("FAKE_CLAUDE_LARGE_BYTES", "5000")

    def broken_truncate(*_a, **_k):
        raise runner.TruncationError("simulated locked stdout")

    monkeypatch.setattr(runner, "truncate_output", broken_truncate)
    m = JobManager(make_config(max_stdout_bytes=1000), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        status = _wait_status(m, job_id, "failed")
        assert status["reason"] == "output_limit_exceeded"
        assert "simulated locked stdout" in (status["error"] or "")
        assert status["stdout_truncated"] is False
    finally:
        m.close()


def test_finalization_error_does_not_disclose_absolute_paths(make_config, monkeypatch):
    secret_path = r"C:\very-secret-host\jobs\abc\artifacts.json"
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        def boom(*_a, **_k):
            raise PermissionError(13, "Permission denied", secret_path)

        monkeypatch.setattr(m.artifacts, "finalize", boom)
        job_id = m.submit("x")["job_id"]
        _wait_status(m, job_id, "completed")
        responses = [
            m.get_result(job_id),
            m.get_status(job_id),
            m.list_artifacts(job_id),
        ]
        for response in responses:
            encoded = json.dumps(response)
            assert secret_path not in encoded
            assert "very-secret-host" not in encoded
            assert response["artifact_finalization_error"] == "filesystem_error:PermissionError"
    finally:
        m.close()


def test_report_write_failure_is_terminal_and_not_success(make_config, monkeypatch):
    from pathlib import Path

    real_write_text = Path.write_text

    def flaky_write_text(self, data, *args, **kwargs):
        if self.name.startswith("report.txt"):  # the atomic temp file included
            raise OSError(13, "Permission denied")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", flaky_write_text)
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        status = _wait_status(m, job_id, "failed")
        assert status["status"] != "running"
        assert status["reason"] == "report_write_failed"
        assert status["report_persisted"] is False
        assert status["report_persistence_error"].startswith("filesystem_error:")
        assert "Permission denied" not in status["report_persistence_error"]
        result = m.get_result(job_id)
        assert result["status"] == "failed"
        assert result["report_persisted"] is False
        assert "could not be persisted" in (result["error"] or "")
        meta = json.loads(
            (m.job_dir(job_id) / "metadata.json").read_text(encoding="utf-8")
        )
        assert meta["status"] == "failed"
        assert meta["reason"] == "report_write_failed"
    finally:
        m.close()


def test_report_replace_failure_leaves_no_partial_report(make_config, monkeypatch):
    from pathlib import Path

    from taskweave_mcp import fsutil

    real_replace = fsutil.os.replace

    def flaky_replace(src, dst, *args, **kwargs):
        if Path(dst).name == "report.txt":
            raise OSError(13, "Permission denied")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(fsutil.os, "replace", flaky_replace)  # report.txt goes through fsutil.replace
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        status = _wait_status(m, job_id, "failed")
        assert status["reason"] == "report_write_failed"
        assert status["report_persisted"] is False
        job = m.job_dir(job_id)
        assert not (job / "report.txt").exists()  # no partial or stale report
        assert not (job / "report.txt.tmp").exists()
    finally:
        m.close()


def test_output_inspection_failure_is_not_success(make_config, monkeypatch):
    from taskweave_mcp import runner

    def broken_exceeded(*_a, **_k):
        raise runner.TruncationError("simulated stat failure")

    monkeypatch.setattr(runner, "output_exceeded", broken_exceeded)
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        status = _wait_status(m, job_id, "failed")
        assert status["reason"] == "output_inspection_failed"
        assert status["status"] != "completed"
        result = m.get_result(job_id)
        assert result["status"] == "failed"
        assert "not reported as successful" in (result["error"] or "")
    finally:
        m.close()


def test_recovered_queued_launch_preparation_failure_is_safe(make_config, monkeypatch):
    from pathlib import Path

    cfg = make_config()
    job_id = "f" * 32
    job = cfg.jobs_dir / job_id
    job.mkdir(parents=True)
    secret_path = r"C:\private-host\jobs\prompt.txt"
    meta = {
        "job_id": job_id,
        "status": "queued",
        "created_at": _now(),
        "permission_mode": "read_only",
        "provider": "claude",
    }
    (job / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (job / "prompt.txt").write_text("recovered prompt", encoding="utf-8")
    (job / "stdout.txt").touch()
    (job / "stderr.txt").touch()

    real_read_text = Path.read_text

    def flaky_read_text(self, *args, **kwargs):
        if self.name == "prompt.txt":
            raise PermissionError(13, "Permission denied", secret_path)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read_text)
    m = JobManager(cfg, poll_interval=0.05)
    try:
        status = m.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "failed_to_start"
        assert secret_path not in json.dumps(status)
        assert "private-host" not in json.dumps(status)
        assert m.list_jobs()[0]["status"] == "failed"
    finally:
        m.close()


def test_mcp_filesystem_error_is_sanitized():
    from taskweave_mcp.server import _respond

    secret_path = r"C:\very-secret-host\jobs\abc\prompt.txt"

    def boom():
        raise PermissionError(13, "Permission denied", secret_path)

    payload = json.loads(_respond(boom))
    assert payload["error"] == "filesystem_error:PermissionError"
    assert secret_path not in json.dumps(payload)
    assert "very-secret-host" not in json.dumps(payload)


def test_job_creation_filesystem_error_is_sanitized(make_config, monkeypatch):
    from pathlib import Path

    secret_path = r"C:\very-secret-host\jobs\abc\prompt.txt"
    real_write_text = Path.write_text

    def flaky_write_text(self, data, *args, **kwargs):
        if self.name == "prompt.txt":
            raise PermissionError(13, "Permission denied", secret_path)
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", flaky_write_text)
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        with pytest.raises(JobError) as excinfo:
            m.submit("x")
        message = str(excinfo.value)
        assert message.startswith("filesystem_error:")
        assert secret_path not in message
        assert m.list_jobs() == []
    finally:
        m.close()


def test_dispatch_filesystem_failure_keeps_recovered_job_queued(make_config, monkeypatch):
    cfg = make_config()
    job_id = "9" * 32
    job = _write_legacy_job(cfg, job_id, status="queued")
    (job / "prompt.txt").write_text("recovered prompt", encoding="utf-8")

    secret_path = r"C:\private-host\jobs\dispatch.txt"

    def fail_launch(self, _job_id):
        raise PermissionError(13, "Permission denied", secret_path)

    monkeypatch.setattr(JobManager, "_launch", fail_launch)
    m = JobManager(cfg, poll_interval=0.05)
    try:
        status = m.get_status(job_id)
        assert status["status"] == "queued"
        assert job_id in list(m._queue)
        assert secret_path not in json.dumps(status)
    finally:
        m.close()


def test_startup_launch_persistence_failure_does_not_leave_running(make_config, monkeypatch):
    cfg = make_config()
    job_id = "8" * 32
    job = _write_legacy_job(cfg, job_id, status="queued")
    (job / "prompt.txt").write_text("recovered prompt", encoding="utf-8")

    secret_path = r"C:\private-host\jobs\metadata.json"
    real_save = JobManager._save

    def flaky_save(self, target_job_id, **updates):
        if target_job_id == job_id and updates.get("status") == "running":
            raise PermissionError(13, "Permission denied", secret_path)
        return real_save(self, target_job_id, **updates)

    monkeypatch.setattr(JobManager, "_save", flaky_save)
    m = JobManager(cfg, poll_interval=0.05)
    try:
        status = m.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "failed_to_start"
        assert secret_path not in json.dumps(status)
        disk = json.loads((cfg.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))
        assert disk["status"] == "failed"
        assert disk["reason"] == "failed_to_start"
    finally:
        m.close()


def test_recovered_running_persistence_failure_is_degraded_and_retryable(make_config, monkeypatch):
    cfg = make_config()
    job_id = "7" * 32
    _write_legacy_job(
        cfg,
        job_id,
        status="running",
        pid=2**22 + 54321,
        pid_create_time=1.0,
    )
    secret_path = r"C:\private-host\jobs\metadata.json"
    real_save = JobManager._save
    fail = {"on": True}

    def flaky_save(self, target_job_id, **updates):
        if (
            fail["on"]
            and target_job_id == job_id
            and updates.get("reason") == "server_restarted"
        ):
            raise PermissionError(13, "Permission denied", secret_path)
        return real_save(self, target_job_id, **updates)

    monkeypatch.setattr(JobManager, "_save", flaky_save)
    m = JobManager(cfg, poll_interval=0.05)
    try:
        status = m.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "server_restarted"
        assert status["recovery_pending"] is True
        assert status["recovery_desired_status"] == "failed"
        assert status["recovery_desired_reason"] == "server_restarted"
        assert status["recovery_persistence_error"].startswith("filesystem_error:")
        assert secret_path not in json.dumps(status)
        disk = json.loads((cfg.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))
        assert disk["status"] == "running"  # durable old state is untouched
    finally:
        m.close()

    fail["on"] = False
    m2 = JobManager(cfg, poll_interval=0.05)
    try:
        status = m2.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "server_restarted"
        assert status["recovery_pending"] is False
        disk = json.loads((cfg.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))
        assert disk["status"] == "failed"
    finally:
        m2.close()


def test_unknown_provider_recovery_persistence_failure_is_degraded_and_retryable(
    make_config, monkeypatch
):
    cfg = make_config()
    job_id = "6" * 32
    _write_legacy_job(cfg, job_id, status="completed", provider="codex")
    secret_path = r"C:\private-host\jobs\metadata.json"
    real_save = JobManager._save
    fail = {"on": True}

    def flaky_save(self, target_job_id, **updates):
        if (
            fail["on"]
            and target_job_id == job_id
            and updates.get("reason") == "unknown_provider_after_restart"
        ):
            raise PermissionError(13, "Permission denied", secret_path)
        return real_save(self, target_job_id, **updates)

    monkeypatch.setattr(JobManager, "_save", flaky_save)
    m = JobManager(cfg, poll_interval=0.05)
    try:
        status = m.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "unknown_provider_after_restart"
        assert status["recovery_pending"] is True
        assert status["recovery_persistence_error"].startswith("filesystem_error:")
        assert secret_path not in json.dumps(status)
        disk = json.loads((cfg.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))
        assert disk["status"] == "completed"  # old state remains retryable
    finally:
        m.close()

    fail["on"] = False
    m2 = JobManager(cfg, poll_interval=0.05)
    try:
        status = m2.get_status(job_id)
        assert status["status"] == "failed"
        assert status["reason"] == "unknown_provider_after_restart"
        assert status["recovery_pending"] is False
        disk = json.loads((cfg.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))
        assert disk["status"] == "failed"
    finally:
        m2.close()
