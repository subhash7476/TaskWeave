import json
import os
import subprocess
from pathlib import Path

import pytest
from conftest import wait_for

from taskweave_mcp import report_artifacts
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.runner import wrap_prompt

LIMITS = dict(max_count=10, max_bytes=10_000, max_total_bytes=20_000)
CSV = "name,count\nalpha,1\nbeta,2\n"


def block(filename, body):
    return f'<taskweave-artifact filename="{filename}">\n{body}</taskweave-artifact>\n'


def extract(report, job_dir, **overrides):
    return report_artifacts.extract(report, job_dir, **{**LIMITS, **overrides})


def test_blocks_are_saved_and_replaced_by_notes(tmp_path):
    report = (
        "# Summary\n\nHere is the table:\n" + block("counts.csv", CSV)
        + "And a note:\n" + block("notes.md", "# Notes\n- one\n") + "Done."
    )
    result = extract(report, tmp_path)
    assert result.written == ["counts.csv", "notes.md"] and result.skipped == []
    assert result.stored == ["01.csv", "02.md"]
    assert result.names == {"01.csv": "counts.csv", "02.md": "notes.md"}
    assert (tmp_path / "reply-artifacts" / "01.csv").read_bytes() == CSV.encode()
    assert (tmp_path / "reply-artifacts" / "02.md").read_text(encoding="utf-8") == "# Notes\n- one\n"
    assert "<taskweave-artifact" not in result.report and "alpha,1" not in result.report
    assert result.report.startswith(
        "# Summary\n\nHere is the table:\n[Artifact saved: counts.csv as 01.csv ("
    )
    assert "[Artifact saved: notes.md as 02.md (" in result.report and result.report.endswith("Done.")


def test_report_without_blocks_is_untouched_and_creates_nothing(tmp_path):
    report = 'Mentions <taskweave-artifact filename="x.csv"> inline, not on its own line.'
    result = extract(report, tmp_path)
    assert result.report == report and result.written == []
    assert not (tmp_path / "reply-artifacts").exists()


def test_crlf_content_is_kept_byte_for_byte(tmp_path):
    report = '<taskweave-artifact filename="w.csv">\r\na,b\r\n1,2\r\n</taskweave-artifact>\r\nend'
    result = extract(report, tmp_path)
    assert (tmp_path / "reply-artifacts" / "01.csv").read_bytes() == b"a,b\r\n1,2\r\n"
    assert result.report.endswith("end")


def test_numbers_skip_existing_files_and_never_overwrite(tmp_path):
    (tmp_path / "reply-artifacts").mkdir()
    (tmp_path / "reply-artifacts" / "01.csv").write_text("existing", encoding="utf-8")
    result = extract(block("t.csv", "1\n") + block("T.CSV", "2\n"), tmp_path)
    assert result.written == ["t.csv", "T.CSV"] and result.stored == ["02.csv", "03.csv"]
    assert (tmp_path / "reply-artifacts" / "01.csv").read_text(encoding="utf-8") == "existing"
    assert (tmp_path / "reply-artifacts" / "03.csv").read_text(encoding="utf-8") == "2\n"


@pytest.mark.parametrize("name", [
    "../escape.csv", "sub/dir.csv", "sub\\dir.csv", "CON.txt", "", " lead.csv", "trail.csv.",
])
def test_unsafe_filenames_stay_in_the_report(tmp_path, name):
    report = block(name, CSV)
    result = extract(report, tmp_path)
    assert result.written == [] and result.report == report
    assert "not a plain, safe file name" in result.skipped[0]
    assert not (tmp_path / "reply-artifacts").exists()
    assert not (tmp_path.parent / "escape.csv").exists()


@pytest.mark.parametrize("name", ["tool.exe", "script.py", "run.ps1", "noext", "image.png"])
def test_disallowed_types_stay_in_the_report(tmp_path, name):
    result = extract(block(name, "x\n"), tmp_path)
    assert result.written == [] and "file type" in result.skipped[0]


def test_unclosed_block_is_left_alone(tmp_path):
    report = "intro\n" + block("ok.csv", CSV) + '<taskweave-artifact filename="cut.csv">\npartial,row\n'
    result = extract(report, tmp_path)
    assert result.written == ["ok.csv"]
    assert result.report.endswith('<taskweave-artifact filename="cut.csv">\npartial,row\n')
    assert "not closed" in result.skipped[0]


def test_limits_keep_extra_blocks_in_the_report(tmp_path):
    for name in ("count", "size", "total"):
        (tmp_path / name).mkdir()
    by_count = extract(block("a.txt", "1\n") + block("b.txt", "2\n"), tmp_path / "count", max_count=1)
    assert by_count.written == ["a.txt"] and "maximum of 1" in by_count.skipped[0]
    assert '<taskweave-artifact filename="b.txt">' in by_count.report
    by_size = extract(block("big.txt", "x" * 50 + "\n"), tmp_path / "size", max_bytes=10)
    assert by_size.written == [] and "10-byte artifact limit" in by_size.skipped[0]
    by_total = extract(
        block("a.txt", "x" * 8 + "\n") + block("b.txt", "y" * 8 + "\n"),
        tmp_path / "total", max_total_bytes=12,
    )
    assert by_total.written == ["a.txt"] and "total artifact limit" in by_total.skipped[0]


def _link_dir(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        return done.returncode == 0 and link.exists()
    return False


def test_linked_artifacts_directory_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    job = tmp_path / "job"
    job.mkdir()
    if not _link_dir(job / "reply-artifacts", outside):
        pytest.skip("directory links cannot be created in this environment")
    with pytest.raises(report_artifacts.ExtractionError, match="symlink or junction"):
        extract(block("a.csv", CSV), job)
    assert list(outside.iterdir()) == []


def test_prompt_explains_the_format():
    text = wrap_prompt("task", "read_only")
    assert '<taskweave-artifact filename="name.ext">' in text and "</taskweave-artifact>" in text
    assert ".csv" in text and ".mmd" in text


# ---------------------------------------------------------------- through the job manager

@pytest.fixture
def manager(make_config):
    created = []

    def make(**overrides):
        m = JobManager(make_config(**overrides), poll_interval=0.05)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


def run_job(m, prompt="x"):
    job_id = m.submit(prompt)["job_id"]
    assert wait_for(lambda: m.get_status(job_id)["status"] not in ("queued", "running"))
    return job_id


def test_job_saves_returned_files_as_artifacts(manager, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "Table attached.\n" + block("counts.csv", CSV) + "End.")
    m = manager()
    job_id = run_job(m)
    result = m.get_result(job_id)
    assert result["status"] == "completed"
    assert "[Artifact saved: counts.csv as 01.csv (" in result["report"] and "alpha,1" not in result["report"]
    assert result["metadata"]["extracted_artifacts"] == ["counts.csv"]
    assert result["metadata"]["extracted_artifact_files"] == ["01.csv"]
    assert (m.job_dir(job_id) / "reply-artifacts" / "01.csv").read_text(encoding="utf-8") == CSV
    files = {a["filename"]: a for a in result["artifacts"]}
    assert set(files) == {"report.txt", "counts.csv"}
    csv = files["counts.csv"]
    assert csv["kind"] == "data" and csv["media_type"] == "text/csv"
    assert csv["stored_as"] == "reply-artifacts/01.csv"
    fetched = m.get_artifact(job_id, csv["artifact_id"])
    assert fetched["encoding"] == "text" and fetched["content"] == CSV
    # stdout.txt keeps the provider's original output untouched
    stdout = json.loads((m.job_dir(job_id) / "stdout.txt").read_text(encoding="utf-8"))
    assert "alpha,1" in stdout["result"]


def test_mcp_result_points_the_client_at_the_files(manager, monkeypatch):
    import asyncio

    from taskweave_mcp.server import create_server

    def call(mcp, name, **args):
        out = asyncio.run(mcp.call_tool(name, args))
        blocks = out[0] if isinstance(out, tuple) else out
        return json.loads(blocks[0].text)

    monkeypatch.setenv("FAKE_CLAUDE_RESULT", block("counts.csv", CSV))
    m = manager()
    mcp = create_server(m)
    with_file = run_job(m)
    result = call(mcp, "get_research_result", job_id=with_file)
    assert "1 file(s) were returned as artifacts" in result["next"]
    csv = next(a for a in result["artifacts"] if a["filename"] == "counts.csv")
    assert call(mcp, "get_job_artifact", job_id=with_file, artifact_id=csv["artifact_id"])["content"] == CSV
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "plain report")
    assert "next" not in call(mcp, "get_research_result", job_id=run_job(m))


def test_skipped_blocks_are_reported_and_kept(manager, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", block("tool.exe", "MZ\n"))
    m = manager()
    job_id = run_job(m)
    result = m.get_result(job_id)
    assert result["status"] == "completed"
    assert '<taskweave-artifact filename="tool.exe">' in result["report"]
    assert "file type" in result["metadata"]["artifact_extraction_notes"][0]
    assert [a["filename"] for a in result["artifacts"]] == ["report.txt"]


def test_extraction_failure_keeps_the_job_and_its_report(manager, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", block("a.csv", CSV))

    def boom(*args, **kwargs):
        raise PermissionError("denied: C:\\secret\\path")

    monkeypatch.setattr(report_artifacts, "extract", boom)
    m = manager()
    job_id = run_job(m)
    result = m.get_result(job_id)
    assert result["status"] == "completed" and "alpha,1" in result["report"]
    assert result["metadata"]["artifact_extraction_error"] == "filesystem_error:PermissionError"
    assert "secret" not in json.dumps(result)
