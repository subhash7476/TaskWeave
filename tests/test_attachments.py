import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import job_entries, wait_for

from taskweave_mcp.attachments import (
    AttachmentError,
    AttachmentStore,
    coerce_requests,
)
from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.providers.base import AttachmentRequest

PNG = b"\x89PNG\r\n\x1a\n" + b"fake"
PDF = b"%PDF-1.4\nfake"


def attach(filename, media_type, data, sha256=None):
    return AttachmentRequest(
        filename=filename,
        media_type=media_type,
        data_base64=base64.b64encode(data).decode("ascii"),
        sha256=sha256,
    )


def test_valid_attachments_validate_and_stage(make_config, tmp_path):
    store = AttachmentStore(make_config())
    requests = [
        attach("notes.txt", "text/plain", b"hello"),
        attach("plot.png", "image/png", PNG),
        attach("paper.pdf", "application/pdf", PDF),
    ]
    validated = store.validate_inputs(requests)
    assert [a.media_type for a in validated] == ["text/plain", "image/png", "application/pdf"]
    job = tmp_path / ("a" * 32)
    metadata = store.stage(job, validated)
    assert len(metadata) == 3
    assert (job / "attachments.json").exists()
    assert len(list((job / "prompt-artifacts").iterdir())) == 3
    manifest = json.loads((job / "attachments.json").read_text(encoding="utf-8"))
    assert manifest["job_id"] == job.name
    for entry in manifest["attachments"]:
        assert "data" not in entry
        assert entry["status"] == "staged"
        assert len(entry["sha256"]) == 64
    assert not any(
        b"hello" in p.read_bytes() for p in (job / "attachments.json").parent.glob("attachments.json")
    )


def test_files_are_numbered_in_the_order_sent(make_config, tmp_path):
    store = AttachmentStore(make_config())
    validated = store.validate_inputs([
        attach("paper.pdf", "application/pdf", PDF),
        attach("plot.png", "image/png", PNG),
        attach("notes.txt", "text/plain", b"hello"),
    ])
    job = tmp_path / ("c" * 32)
    metadata = store.stage(job, validated)
    assert [m["stored_name"] for m in metadata] == ["01.pdf", "02.png", "03.txt"]
    assert [m["filename"] for m in metadata] == ["paper.pdf", "plot.png", "notes.txt"]
    assert sorted(p.name for p in (job / "prompt-artifacts").iterdir()) == ["01.pdf", "02.png", "03.txt"]
    assert (job / "prompt-artifacts" / "01.pdf").read_bytes() == PDF
    assert store.folder(job) == job / "prompt-artifacts"
    assert store.labels(job) == [
        "attachment 1: 01.pdf (application/pdf)",
        "attachment 2: 02.png (image/png)",
        "attachment 3: 03.txt (text/plain)",
    ]


def test_a_job_takes_files_only_once(make_config, tmp_path):
    store = AttachmentStore(make_config())
    job = tmp_path / ("d" * 32)
    store.stage(job, store.validate_inputs([attach("a.txt", "text/plain", b"one")]))
    with pytest.raises(AttachmentError, match="already added"):
        store.stage(job, store.validate_inputs([attach("b.txt", "text/plain", b"two")]))
    assert (job / "prompt-artifacts" / "01.txt").read_bytes() == b"one"
    assert sorted(p.name for p in (job / "prompt-artifacts").iterdir()) == ["01.txt"]

    other = tmp_path / ("e" * 32)
    (other / "prompt-artifacts").mkdir(parents=True)
    (other / "prompt-artifacts" / "stray.txt").write_text("x", encoding="utf-8")
    with pytest.raises(AttachmentError, match="already added"):
        store.stage(other, store.validate_inputs([attach("b.txt", "text/plain", b"two")]))
    assert not (other / "attachments.json").exists()


def test_job_folders_from_older_releases_are_still_read(make_config, tmp_path):
    """0.2.1 and earlier saved files under random names in attachments/."""
    store = AttachmentStore(make_config())
    job = tmp_path / ("f" * 32)
    legacy = job / "attachments"
    legacy.mkdir(parents=True)
    stored = "0123456789abcdef0123456789abcdef.txt"
    (legacy / stored).write_bytes(b"old")
    (job / "attachments.json").write_text(json.dumps({"job_id": job.name, "attachments": [
        {"filename": "notes.txt", "media_type": "text/plain", "stored_name": stored}]}), encoding="utf-8")
    assert store.folder(job) == legacy
    assert store.labels(job) == [f"attachment 1: {stored} (text/plain)"]


def test_checksum_is_verified(make_config):
    store = AttachmentStore(make_config())
    bad = attach("notes.txt", "text/plain", b"hello", sha256="0" * 64)
    with pytest.raises(AttachmentError, match="sha256"):
        store.validate_inputs([bad])


def test_invalid_base64_rejected(make_config):
    store = AttachmentStore(make_config())
    request = AttachmentRequest(
        filename="notes.txt", media_type="text/plain", data_base64="not base64!"
    )
    with pytest.raises(AttachmentError, match="base64"):
        store.validate_inputs([request])


def test_mime_mismatch_rejected(make_config):
    store = AttachmentStore(make_config())
    with pytest.raises(AttachmentError, match="does not match"):
        store.validate_inputs([attach("plot.png", "image/png", b"not an image")])


def test_unsupported_type_rejected(make_config):
    store = AttachmentStore(make_config())
    with pytest.raises(AttachmentError, match="Unsupported attachment media type"):
        store.validate_inputs([attach("archive.zip", "application/zip", b"PK\x03\x04")])


@pytest.mark.parametrize("filename", ["../evil.txt", "dir/evil.txt", "..\\evil.txt", "..", "CON.txt"])
def test_unsafe_filenames_rejected(make_config, filename):
    store = AttachmentStore(make_config())
    with pytest.raises(AttachmentError):
        store.validate_inputs([attach(filename, "text/plain", b"hello")])


def test_size_and_count_limits(make_config):
    store = AttachmentStore(make_config(max_attachment_bytes=4))
    with pytest.raises(AttachmentError, match="4-byte limit"):
        store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
    store = AttachmentStore(make_config(max_attachments=1))
    with pytest.raises(AttachmentError, match="Too many attachments"):
        store.validate_inputs([
            attach("a.txt", "text/plain", b"a"),
            attach("b.txt", "text/plain", b"b"),
        ])


def test_total_size_limit(make_config):
    store = AttachmentStore(make_config(max_total_attachment_bytes=5))
    with pytest.raises(AttachmentError, match="Total attachment bytes"):
        store.validate_inputs([
            attach("a.txt", "text/plain", b"123"),
            attach("b.txt", "text/plain", b"456"),
        ])


def test_extra_path_field_rejected():
    with pytest.raises(AttachmentError, match="unsupported fields"):
        coerce_requests([{
            "filename": "x.txt",
            "media_type": "text/plain",
            "data_base64": base64.b64encode(b"x").decode(),
            "path": "../x",
        }])


def test_staging_rejects_symlinked_job_directory(make_config, tmp_path):
    import os

    store = AttachmentStore(make_config())
    validated = store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
    real = tmp_path / "real-job"
    real.mkdir()
    link = tmp_path / "linked-job"
    try:
        os.symlink(real, link, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation is not available: {exc}")
    with pytest.raises(AttachmentError, match="symlink"):
        store.stage(link, validated)


def test_duplicate_display_filenames_get_distinct_storage(make_config, tmp_path):
    store = AttachmentStore(make_config())
    validated = store.validate_inputs([
        attach("same.txt", "text/plain", b"one"),
        attach("same.txt", "text/plain", b"two"),
    ])
    job = tmp_path / ("b" * 32)
    metadata = store.stage(job, validated)
    assert [m["filename"] for m in metadata] == ["same.txt", "same.txt"]
    assert len({m["stored_name"] for m in metadata}) == 2


def test_writing_modes_reject_attachment_without_creating_job(make_config):
    m = JobManager(make_config(max_permission_mode="full_repository"), poll_interval=0.05)
    try:
        with pytest.raises(JobError, match="read_only jobs") as caught:
            m.submit("x", "read_write", attachments=[{
                "filename": "notes.txt",
                "media_type": "text/plain",
                "data_base64": base64.b64encode(b"hello").decode(),
            }])
        assert caught.value.code == "unsupported_attachment"
        assert m.list_jobs() == []
        assert job_entries(m.config.jobs_dir) == []
    finally:
        m.close()


def test_attachment_cleanup_follows_job_retention(make_config):
    cfg = make_config(retention_days=14)
    m = JobManager(cfg, poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
        store = AttachmentStore(cfg)
        validated = store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
        store.stage(m.job_dir(job_id), validated)
        assert (m.job_dir(job_id) / "prompt-artifacts").is_dir()
        past = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        m._jobs[job_id]["finished_at"] = past
        assert m.cleanup() == [job_id]
        assert not m.job_dir(job_id).exists()
    finally:
        m.close()


def _make_junction(link: Path, target: Path) -> bool:
    import os
    import subprocess

    if os.name != "nt":
        return False
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and link.exists()


def test_staging_rejects_junctioned_attachments_directory(make_config, tmp_path):
    import os

    store = AttachmentStore(make_config())
    validated = store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
    job = tmp_path / ("e" * 32)
    job.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    link = job / "prompt-artifacts"
    if os.name == "nt":
        if not _make_junction(link, outside):
            pytest.skip("junction creation is not available in this environment")
    else:
        try:
            os.symlink(outside, link, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink creation is not available: {exc}")
    with pytest.raises(AttachmentError, match="symlink or junction"):
        store.stage(job, validated)
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    assert not (job / "attachments.json").exists()


def test_staging_rejects_junctioned_job_directory(make_config, tmp_path):
    import os

    store = AttachmentStore(make_config())
    validated = store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
    real = tmp_path / "real-job"
    real.mkdir()
    (real / "keep.txt").write_text("keep", encoding="utf-8")
    link = tmp_path / "linked-job"
    if os.name == "nt":
        if not _make_junction(link, real):
            pytest.skip("junction creation is not available in this environment")
    else:
        try:
            os.symlink(real, link, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink creation is not available: {exc}")
    with pytest.raises(AttachmentError, match="symlink or junction"):
        store.stage(link, validated)
    assert (real / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not (real / "attachments.json").exists()


def test_attachments_dir_junction_to_inside_job_is_still_rejected(make_config, tmp_path):
    import os

    store = AttachmentStore(make_config())
    validated = store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
    job = tmp_path / ("f" * 32)
    job.mkdir()
    inside = job / "elsewhere"
    inside.mkdir()
    link = job / "prompt-artifacts"
    if os.name == "nt":
        if not _make_junction(link, inside):
            pytest.skip("junction creation is not available in this environment")
    else:
        try:
            os.symlink(inside, link, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlink creation is not available: {exc}")
    with pytest.raises(AttachmentError, match="symlink or junction"):
        store.stage(job, validated)
    assert list(inside.iterdir()) == []


def test_failed_staging_cleanup_never_unlinks_outside_job(make_config, tmp_path, monkeypatch):
    import os

    store = AttachmentStore(make_config())
    validated = store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
    job = tmp_path / ("1" * 32)
    job.mkdir()
    outside = tmp_path / "outside-file.txt"
    outside.write_text("precious", encoding="utf-8")

    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:  # first replace moves the attachment; second is the manifest
            raise OSError("simulated manifest replace failure")
        return real_replace(src, dst)

    monkeypatch.setattr("taskweave_mcp.fsutil.os.replace", flaky_replace)
    with pytest.raises(OSError, match="simulated"):
        store.stage(job, validated)
    assert outside.read_text(encoding="utf-8") == "precious"
    attachments = job / "prompt-artifacts"
    assert list(attachments.iterdir()) == []
    assert not (job / "attachments.json").exists()


def test_staging_filesystem_error_is_sanitized_at_mcp_boundary(make_config, tmp_path, monkeypatch):
    from taskweave_mcp.server import _respond

    store = AttachmentStore(make_config())
    validated = store.validate_inputs([attach("notes.txt", "text/plain", b"hello")])
    job = tmp_path / ("2" * 32)
    job.mkdir()
    secret_path = r"C:\private-host\jobs\attachments\file.txt"

    def boom(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied", secret_path)

    monkeypatch.setattr("taskweave_mcp.fsutil.os.replace", boom)
    payload = json.loads(_respond(lambda: store.stage(job, validated)))
    assert payload["error"] == "filesystem_error:PermissionError"
    assert secret_path not in json.dumps(payload)
    assert "private-host" not in json.dumps(payload)
