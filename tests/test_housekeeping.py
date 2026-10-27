import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from claude_research_bridge import redaction
from claude_research_bridge.jobs import JobManager
from conftest import wait_for


# ---------------------------------------------------------------- redaction

@pytest.mark.parametrize("text,gone", [
    ("MY_API_KEY=abcd1234efgh", "abcd1234efgh"),
    ("AUTH_TOKEN: 'quoted secret value'", "quoted secret value"),
    ("Authorization: Bearer abc123def456ghi789", "abc123def456ghi789"),
    ("key sk-ant-abcdefghijklmnopqrstuvwxyz", "sk-ant-abcdefghijklmnopqrstuvwxyz"),
    ("password=hunter2hunter2", "hunter2hunter2"),
])
def test_pattern_redaction(text, gone):
    out = redaction.redact(text)
    assert gone not in out and redaction.REDACTED in out


def test_known_secret_values_redacted_anywhere():
    out = redaction.redact("oops the value zz-secret-value-99 leaked", ["zz-secret-value-99"])
    assert "zz-secret-value-99" not in out


def test_short_values_not_treated_as_secrets():
    assert redaction.redact("a b c", ["a", "b"]) == "a b c"


def test_secret_values_from_env_names():
    env = {"FOO_TOKEN": "tok-12345678", "MY_KEY": "short", "PATH": "/usr/bin:/bin:/x/y/z", "DB_PASSWORD": "pw-12345678"}
    assert sorted(redaction.secret_values(env)) == ["pw-12345678", "tok-12345678"]


def test_log_formatter_redacts_messages_and_tracebacks():
    fmt = redaction.RedactingFormatter("%(message)s", ["super-secret-token-value"])
    try:
        raise RuntimeError("failed with super-secret-token-value")
    except RuntimeError:
        rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "token=%s", ("super-secret-token-value",),
                                __import__("sys").exc_info())
    out = fmt.format(rec)
    assert "super-secret-token-value" not in out
    assert redaction.REDACTED in out


def test_stderr_returned_to_client_is_redacted(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "leak")
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "failed", 30)
        stderr = m.get_result(job_id)["stderr"]
        assert "sk-ant-" not in stderr and "abc123def456ghi789" not in stderr
        assert redaction.REDACTED in stderr
    finally:
        m.close()


def test_secrets_never_written_to_job_files(make_config, monkeypatch):
    monkeypatch.setenv("CLAUDE_BRIDGE_AUTH_TOKEN", "never-in-files-token-123456")
    cfg = make_config(auth_token="never-in-files-token-123456")
    m = JobManager(cfg, poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
    finally:
        m.close()
    for f in (cfg.jobs_dir / job_id).iterdir():
        assert "never-in-files-token-123456" not in f.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- retention / caps

def test_cleanup_keeps_active_jobs_and_zero_retention_keeps_all(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = JobManager(make_config(retention_days=1), poll_interval=0.05)
    try:
        running = m.submit("a")["job_id"]
        queued = m.submit("b")["job_id"]
        old = (datetime.now(timezone.utc) - timedelta(days=99)).isoformat()
        for j in (running, queued):
            m._jobs[j]["created_at"] = old
        assert m.cleanup() == []
        assert {running, queued} <= {j["job_id"] for j in m.list_jobs()}
    finally:
        for j in m.list_jobs():
            m.cancel(j["job_id"])
        m.close()


def test_retention_zero_never_expires(make_config):
    m = JobManager(make_config(retention_days=0), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
        m._jobs[job_id]["finished_at"] = (datetime.now(timezone.utc) - timedelta(days=999)).isoformat()
        assert m.cleanup() == []
    finally:
        m.close()


def test_old_jobs_removed_from_disk_after_restart(make_config):
    cfg = make_config(retention_days=14)
    m1 = JobManager(cfg, poll_interval=0.05)
    job_id = m1.submit("x")["job_id"]
    assert wait_for(lambda: m1.get_status(job_id)["status"] == "completed", 30)
    m1.close()
    path = cfg.jobs_dir / job_id / "metadata.json"
    meta = json.loads(path.read_text())
    meta["finished_at"] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    path.write_text(json.dumps(meta))
    m2 = JobManager(cfg, poll_interval=0.05)
    try:
        assert m2.cleanup() == [job_id]
        assert not (cfg.jobs_dir / job_id).exists()
    finally:
        m2.close()


def test_max_jobs_cap_when_all_active(make_config, monkeypatch):
    from claude_research_bridge.jobs import JobError

    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = JobManager(make_config(max_jobs=1, max_queue=5), poll_interval=0.05)
    try:
        m.submit("a")
        with pytest.raises(JobError, match="Too many retained jobs"):
            m.submit("b")
    finally:
        for j in m.list_jobs():
            m.cancel(j["job_id"])
        m.close()
