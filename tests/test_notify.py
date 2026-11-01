"""Optional desktop completion notifications (R11)."""

import pytest
from conftest import FAKE, wait_for

from taskweave_mcp import jobs, notify
from taskweave_mcp.config import load_config
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.settings import fields

JOB = "a" * 32


@pytest.fixture
def managers():
    created = []

    def make(cfg):
        m = JobManager(cfg, poll_interval=0.05)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


def test_disabled_notifications_never_spawn(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("a disabled notification must not start a process")

    monkeypatch.setattr(notify.subprocess, "Popen", boom)
    notify.completed(JOB, "completed", enabled=False)


def test_invalid_payload_is_not_sent(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("an invalid payload must not start a process")

    monkeypatch.setattr(notify.subprocess, "Popen", boom)
    notify.completed("not-a-job-id", "completed", enabled=True, platform="linux")
    notify.completed(JOB, "unknown-status", enabled=True, platform="linux")


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_payload_is_only_the_job_id_and_status(monkeypatch, platform):
    seen = {}

    class FakeProcess:
        pass

    def fake_popen(argv, **kwargs):
        seen["argv"] = argv
        seen["env"] = kwargs.get("env")
        return FakeProcess()

    monkeypatch.setattr(notify.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(notify.subprocess, "Popen", fake_popen)
    notify.completed(JOB, "timed_out", enabled=True, platform=platform)

    text = f"Job {JOB} timed_out."
    if platform.startswith("win"):
        assert seen["env"]["TASKWEAVE_NOTIFY_TEXT"] == text
        assert JOB not in " ".join(seen["argv"])  # the script only reads env variables
    else:
        assert text in " ".join(seen["argv"])
    assert "prompt" not in text.lower() and "report" not in text.lower()


def test_a_missing_tool_is_a_noop(monkeypatch):
    monkeypatch.setattr(notify.shutil, "which", lambda _name: None)

    def boom(*_args, **_kwargs):
        raise AssertionError("nothing should be spawned without a tool")

    monkeypatch.setattr(notify.subprocess, "Popen", boom)
    notify.completed(JOB, "completed", enabled=True, platform="linux")


def test_a_notification_failure_never_raises(monkeypatch):
    monkeypatch.setattr(notify.shutil, "which", lambda name: f"/fake/{name}")

    def broken(*_args, **_kwargs):
        raise OSError("simulated notifier failure")

    monkeypatch.setattr(notify.subprocess, "Popen", broken)
    notify.completed(JOB, "failed", enabled=True, platform="linux")


def test_job_finish_uses_the_configured_setting(make_config, managers, monkeypatch):
    calls = []
    monkeypatch.setattr(jobs.notify, "completed",
                        lambda job_id, status, **kwargs: calls.append((job_id, status, kwargs)))
    m = managers(make_config(desktop_notify=True))
    job_id = m.submit("x")["job_id"]
    assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 20)
    assert calls == [(job_id, "completed", {"enabled": True})]


def test_notification_errors_do_not_change_the_job(make_config, managers, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("simulated notifier bug")

    monkeypatch.setattr(jobs.notify, "completed", broken)
    m = managers(make_config(desktop_notify=True))
    job_id = m.submit("x")["job_id"]
    assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 20)
    assert m.get_result(job_id)["status"] == "completed"


def test_desktop_notify_setting_is_a_settings_field_and_loads(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    env = {
        "TASKWEAVE_WORKSPACE": str(ws),
        "TASKWEAVE_CLAUDE_BIN": str(FAKE),
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
        "TASKWEAVE_DESKTOP_NOTIFY": "true",
    }
    assert load_config(env).desktop_notify is True
    assert "desktop_notify" in {field.key for field in fields()}
