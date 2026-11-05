"""Read-only attachment delivery (R12)."""

import base64
import hashlib
import json

import pytest
from conftest import wait_for

from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.providers import catalog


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


def attachment(data: bytes = b"ATTACHED_CONTENT_123\n", media_type: str = "text/plain",
               filename: str = "notes.txt") -> dict:
    return {
        "filename": filename,
        "media_type": media_type,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def staged_names(job_dir):
    return sorted(p.name for p in (job_dir / "prompt-artifacts").iterdir())


def run_job(m, mode="read_only", **kwargs):
    started = m.submit("Read the attached file.", mode, **kwargs)
    assert wait_for(lambda: m.get_status(started["job_id"])["status"] not in ("queued", "running"), 20)
    return started, m.get_result(started["job_id"])


def test_read_only_job_reads_the_attached_file(make_config, managers, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "read_dirs")
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(make_config())
    started, result = run_job(m, attachments=[attachment()])

    assert result["status"] == "completed"
    assert "ATTACHED_CONTENT_123" in result["report"]
    argv = json.loads(args.read_text(encoding="utf-8"))["argv"]
    add_dirs = [a for a in argv if a.startswith("--add-dir=")]
    assert add_dirs == [f"--add-dir={m.job_dir(started['job_id']) / 'prompt-artifacts'}"]
    prompt = argv[argv.index("-p") + 1]
    stored = staged_names(m.job_dir(started["job_id"]))
    assert "untrusted" in prompt and f"attachment 1: {stored[0]} (text/plain)" in prompt
    assert "notes.txt" not in prompt, "the client-supplied display name must not reach the model"

    staged = list((m.job_dir(started["job_id"]) / "prompt-artifacts").iterdir())
    assert len(staged) == 1 and staged[0].read_bytes() == b"ATTACHED_CONTENT_123\n"
    assert started["data_folders"] == []
    assert result["metadata"]["data_folders"] == []
    assert result["metadata"]["attachment_count"] == 1
    assert str(m.jobs_dir) not in json.dumps(started)
    assert str(m.jobs_dir) not in json.dumps(result)


@pytest.mark.parametrize("mode", ["read_write", "full_repository"])
def test_writing_modes_reject_attachments(make_config, managers, mode):
    m = managers(make_config(max_permission_mode="full_repository"))
    with pytest.raises(JobError) as caught:
        m.submit("x", mode, attachments=[attachment()])
    assert caught.value.code == "unsupported_attachment"
    assert m.list_jobs() == []


@pytest.mark.parametrize("bad, kwargs", [
    (attachment(b"not a png", media_type="image/png"), {}),
    (attachment(b"0123456789"), {"max_attachment_bytes": 4}),
])
def test_attachment_rejections_keep_their_code(make_config, managers, bad, kwargs):
    m = managers(make_config(**kwargs))
    with pytest.raises(JobError) as caught:
        m.submit("x", attachments=[bad])
    assert caught.value.code == "unsupported_attachment"
    assert m.list_jobs() == []


def test_claude_advertises_the_deliverable_media_types():
    capabilities = catalog.create("claude").descriptor().as_dict()["capabilities"]
    assert {"text/plain", "text/csv", "application/pdf", "image/png"} <= set(
        capabilities["attachment_media_types"]
    )


def test_only_the_attachment_folder_is_added_for_a_read_only_job(make_config, managers, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(make_config())
    started, result = run_job(m, attachments=[attachment()])
    argv = json.loads(args.read_text(encoding="utf-8"))["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    tools = argv[argv.index("--tools") + 1].split(",")
    assert "Write" not in tools and "Edit" not in tools and "Bash" not in tools
    assert result["status"] == "completed"


def test_operator_data_folders_and_attachments_are_both_readable(make_config, managers, monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "operator.txt").write_text("OPERATOR_DATA_456\n", encoding="utf-8")
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "read_dirs")
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(make_config(data_dirs=(data,)))
    started, result = run_job(m, attachments=[attachment()])
    assert "ATTACHED_CONTENT_123" in result["report"]
    assert "OPERATOR_DATA_456" in result["report"]
    assert started["data_folders"] == ["data"]
    assert result["metadata"]["data_folders"] == ["data"]
    assert "data_dirs" not in result["metadata"] and str(data) not in json.dumps(result)
    add_dirs = [a for a in json.loads(args.read_text(encoding="utf-8"))["argv"]
                if a.startswith("--add-dir=")]
    assert f"--add-dir={data}" in add_dirs
    assert f"--add-dir={m.job_dir(started['job_id']) / 'prompt-artifacts'}" in add_dirs


def test_a_missing_usable_manifest_fails_closed(make_config, managers, monkeypatch):
    m = managers(make_config())
    monkeypatch.setattr(m.attachments, "labels", lambda _job_dir: [])
    started = m.submit("x", attachments=[attachment()])
    assert wait_for(lambda: m.get_status(started["job_id"])["status"] == "failed", 20)
    status = m.get_status(started["job_id"])
    assert status["reason"] == "unsupported_attachment"
    assert status["error_code"] == "unsupported_attachment"
