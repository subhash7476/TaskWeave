"""fsutil.replace retries a replace that a reader blocks on Windows, and nothing else.

On Windows a reader holding ``metadata.json`` open (the viewer, the control center, a test polling
the file) makes ``os.replace`` onto it fail with PermissionError. These tests simulate that error,
so they run on every system.
"""

from __future__ import annotations

import os

import pytest

from taskweave_mcp import fsutil, jobs


@pytest.fixture
def windows_retry(monkeypatch):
    monkeypatch.setattr(fsutil, "RETRY_ON_PERMISSION_ERROR", True)
    slept = []
    monkeypatch.setattr(fsutil.time, "sleep", slept.append)
    return slept


def flaky_replace(monkeypatch, failures: int):
    real = os.replace
    calls = []

    def replace(src, dst):
        calls.append(dst)
        if len(calls) <= failures:
            raise PermissionError(13, "The process cannot access the file because it is being used")
        real(src, dst)

    monkeypatch.setattr(fsutil.os, "replace", replace)
    return calls


def test_a_briefly_blocked_replace_succeeds_on_windows(tmp_path, monkeypatch, windows_retry):
    target = tmp_path / "metadata.json"
    target.write_text("old", encoding="utf-8")
    calls = flaky_replace(monkeypatch, failures=3)
    fsutil.write_text_atomic(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    assert len(calls) == 4 and windows_retry == list(fsutil.RETRY_DELAYS[:3])
    assert not (tmp_path / "metadata.json.tmp").exists()


def test_a_replace_that_stays_blocked_fails_and_keeps_the_old_file(tmp_path, monkeypatch, windows_retry):
    target = tmp_path / "metadata.json"
    target.write_text("old", encoding="utf-8")
    calls = flaky_replace(monkeypatch, failures=100)
    with pytest.raises(PermissionError):
        fsutil.write_text_atomic(target, "new")
    assert len(calls) == len(fsutil.RETRY_DELAYS) + 1
    assert target.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "metadata.json.tmp").exists()


def test_other_systems_raise_a_permission_error_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(fsutil, "RETRY_ON_PERMISSION_ERROR", False)
    calls = flaky_replace(monkeypatch, failures=1)
    with pytest.raises(PermissionError):
        fsutil.replace(tmp_path / "a", tmp_path / "b")
    assert len(calls) == 1


def test_other_errors_are_never_retried(tmp_path, monkeypatch, windows_retry):
    with pytest.raises(FileNotFoundError):
        fsutil.replace(tmp_path / "missing", tmp_path / "b")
    assert windows_retry == []


def test_the_job_manager_saves_metadata_while_a_reader_blocks_it(make_config, monkeypatch, windows_retry):
    m = jobs.JobManager(make_config(), poll_interval=0.05, start_watchdog=False)
    job_id = m.submit("x")["job_id"]
    calls = flaky_replace(monkeypatch, failures=2)
    meta = m._save(job_id, note="saved")
    assert meta["note"] == "saved" and len(calls) == 3
    on_disk = (m.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8")
    assert '"note": "saved"' in on_disk
    m.close()
