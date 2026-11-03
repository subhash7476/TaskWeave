"""Streamed output (R13b): the result parser, the live tail, the viewer view, and the host-detail filter.

The stub CLI's stream carries marker strings where the real stream carries host details (the start-up
event), tool results, tool inputs and reasoning. None of them may reach a viewer or a job result.
"""

import json
import sys
from pathlib import Path

import pytest
from conftest import wait_for
from starlette.testclient import TestClient

from taskweave_mcp import control, runner, settings, stream_output, viewer
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.providers.claude import ClaudeProvider

sys.path.insert(0, str(Path(__file__).parent))
from fake_claude import HOST_MARK, stream_events  # noqa: E402

TOKEN = "t" * 43
FORBIDDEN = (HOST_MARK, "THINKMARK", "FILEMARK", "secret.txt")


def lines(events):
    return "".join(json.dumps(e) + "\n" for e in events)


def result_event(text="the report", **extra):
    return {"type": "result", "subtype": "success", "is_error": False, "result": text,
            "session_id": "s-1", "modelUsage": {"m-1": {}}, **extra}


STREAM = lines(stream_events("the report")) + lines([result_event()])


def assert_clean(text):
    for mark in FORBIDDEN:
        assert mark not in text, mark


# ---------------------------------------------------------------- command and config


def test_the_command_streams_only_when_asked():
    plain = runner.build_command("claude", "p")
    assert plain[plain.index("--output-format") + 1] == "json" and "--verbose" not in plain
    streamed = runner.build_command("claude", "p", stream=True)
    assert streamed[streamed.index("--output-format") + 1] == "stream-json" and "--verbose" in streamed


def test_stream_output_is_off_by_default_and_loads_from_the_environment(tmp_path):
    from taskweave_mcp.config import load_config

    ws = tmp_path / "ws"
    ws.mkdir()
    env = {
        "TASKWEAVE_WORKSPACE": str(ws),
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
        "TASKWEAVE_CLAUDE_BIN": sys.executable,
    }
    assert load_config(env).stream_output is False
    assert load_config({**env, "TASKWEAVE_STREAM_OUTPUT": "true"}).stream_output is True
    assert "stream_output" in {field.key for field in settings.fields()}


# ---------------------------------------------------------------- parsing


def test_a_complete_stream_gives_the_same_result_as_the_plain_document():
    provider = ClaudeProvider()
    plain = provider.parse_output(json.dumps(result_event("the report")))
    streamed = provider.parse_output(STREAM)
    assert streamed.report == plain.report == "the report"
    assert streamed.envelope_success is True and streamed.models_used == plain.models_used
    assert streamed.session_id == plain.session_id == "s-1"


def test_a_stream_with_a_reported_error_is_an_error():
    out = ClaudeProvider().parse_output(lines(stream_events("x")) + lines([result_event("it broke", is_error=True)]))
    assert out.envelope_success is False and out.error_code == "claude_reported_error"


@pytest.mark.parametrize("raw", [
    lines(stream_events("x")),                                   # killed before the result
    lines(stream_events("x")) + '{"type":"assistant","mess',      # killed in the middle of a line
    lines(stream_events("x")[:1]),                                # killed right after the start-up event
    '{"type":"system","subtype":"ini',                            # half-written first line
])
def test_a_stream_without_a_result_reports_only_safe_text(raw):
    out = ClaudeProvider().parse_output(raw)
    assert out.envelope_success is None
    assert_clean(out.report)
    assert_clean(json.dumps(out.raw_metadata or {}))


def test_the_plain_document_and_plain_text_parse_as_before():
    provider = ClaudeProvider()
    assert provider.parse_output(json.dumps(result_event("hello"))).report == "hello"
    assert provider.parse_output("just some text").report == "just some text"
    assert provider.parse_output("partial output before timeout").envelope_success is None


def test_the_end_of_a_long_stream_is_still_found():
    filler = lines([{"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 100}]}}] * 2000)
    found = stream_output.find_result(lines(stream_events("x")) + filler + lines([result_event("late")]))
    assert found and found["result"] == "late"


# ---------------------------------------------------------------- the live tail


def write(path, text):
    path.write_bytes(text.encode("utf-8"))  # no newline translation: offsets are bytes
    return path


def test_the_tail_returns_assistant_text_and_tool_names_only(tmp_path):
    path = write(tmp_path / "stdout.txt", STREAM)
    body = stream_output.tail(path, 0)
    assert body["items"] == [
        {"kind": "text", "text": "I will read the file."},
        {"kind": "tool", "name": "Read"},
        {"kind": "text", "text": "Draft: the report"},
    ]
    assert_clean(json.dumps(body))
    assert body["next"] == path.stat().st_size


def test_the_tail_continues_from_an_offset_and_waits_for_a_complete_line(tmp_path):
    path = tmp_path / "stdout.txt"
    first = lines(stream_events("x")[:3])
    write(path, first)
    one = stream_output.tail(path, 0)
    assert [i["kind"] for i in one["items"]] == ["text", "tool"]
    half = '{"type":"assistant","message":{"content":[{"type":"text","text":"second"'
    write(path, first + half)
    waiting = stream_output.tail(path, one["next"])
    assert waiting["items"] == [] and waiting["next"] == len(first.encode())
    write(path, first + half + "}]}}\n")
    done = stream_output.tail(path, waiting["next"])
    assert done["items"] == [{"kind": "text", "text": "second"}]


def test_the_tail_is_capped_and_resumes_where_it_stopped(tmp_path):
    event = {"type": "assistant", "message": {"content": [{"type": "text", "text": "y" * 1000}]}}
    path = write(tmp_path / "stdout.txt", lines([event] * 10))
    seen, offset = 0, 0
    for _ in range(20):
        body = stream_output.tail(path, offset)
        assert sum(len(i["text"]) for i in body["items"]) <= stream_output.MAX_TEXT_CHARS + 1000
        seen += len(body["items"])
        if body["next"] == offset:
            break
        offset = body["next"]
    assert seen == 10 and offset == path.stat().st_size


def test_a_single_huge_line_is_skipped_not_returned(tmp_path):
    huge = '{"type":"assistant","message":{"content":[{"type":"text","text":"' + "z" * 200_000 + '"}]}}\n'
    after = lines([{"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}])
    path = write(tmp_path / "stdout.txt", huge + after)
    offset, got = 0, []
    for _ in range(10):
        body = stream_output.tail(path, offset)
        got += [i["text"] for i in body["items"]]
        if body["next"] == offset:
            break
        offset = body["next"]
    assert got[-1] == "ok" and all(len(t) <= stream_output.MAX_ITEM_CHARS + 1 for t in got)


def test_the_tail_redacts_secrets_and_drops_odd_tool_names(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_API_KEY", "supersecretvalue12345")
    event = {"type": "assistant", "message": {"content": [
        {"type": "text", "text": "the key is supersecretvalue12345"},
        {"type": "tool_use", "name": "bad name\nwith newline", "input": {}},
        {"type": "tool_use", "name": "mcp__x__y", "input": {}}]}}
    body = stream_output.tail(write(tmp_path / "stdout.txt", lines([event])), 0)
    assert "supersecretvalue12345" not in json.dumps(body)
    assert [i for i in body["items"] if i["kind"] == "tool"] == [{"kind": "tool", "name": "mcp__x__y"}]


def test_the_tail_survives_a_missing_file_a_stale_offset_and_non_json(tmp_path):
    assert stream_output.tail(tmp_path / "missing.txt", 5)["items"] == []
    path = write(tmp_path / "stdout.txt", "plain text\nmore text\n")
    assert stream_output.tail(path, 0)["items"] == []
    assert stream_output.tail(path, 10**9)["next"] <= path.stat().st_size


# ---------------------------------------------------------------- the viewer


def make_job(jobs_dir, job_id, stdout, **meta):
    folder = jobs_dir / job_id
    folder.mkdir(parents=True)
    meta = {"job_id": job_id, "status": "completed", **meta}
    (folder / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    (folder / "prompt.txt").write_text("do it", encoding="utf-8")
    (folder / "stdout.txt").write_bytes(stdout.encode("utf-8"))
    return folder


def test_the_viewer_shows_the_report_and_never_the_raw_events(tmp_path):
    folder = make_job(tmp_path, "a" * 32, STREAM, stream_output=True)
    detail = viewer.job_detail_data(folder)
    assert detail["report"] == "the report" and detail["envelope_ok"] is True
    assert_clean(detail["files"]["stdout.txt"]["text"])
    assert_clean(json.dumps(viewer.summarize(folder)))


def test_the_viewer_shows_only_safe_text_for_an_unfinished_stream(tmp_path):
    folder = make_job(tmp_path, "b" * 32, lines(stream_events("x")), stream_output=True, status="running")
    detail = viewer.job_detail_data(folder)
    assert detail["envelope_ok"] is False
    assert_clean(json.dumps({"report": detail["report"], "stdout": detail["files"]["stdout.txt"]["text"]}))
    only_init = make_job(tmp_path, "c" * 32, lines(stream_events("x")[:1]), status="running")
    assert_clean(json.dumps(viewer.job_detail_data(only_init)["files"]["stdout.txt"]))


def test_a_stream_larger_than_the_view_limit_still_finds_its_result(tmp_path, monkeypatch):
    monkeypatch.setattr(viewer, "MAX_FILE_BYTES", 3000)
    filler = lines([{"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 200}]}}] * 100)
    folder = make_job(tmp_path, "d" * 32, lines(stream_events("x")) + filler + lines([result_event("end result")]))
    detail = viewer.job_detail_data(folder)
    assert detail["report"] == "end result" and detail["envelope_ok"] is True
    assert detail["files"]["stdout.txt"]["truncated"] is True
    assert_clean(detail["files"]["stdout.txt"]["text"])


def test_a_plain_job_is_unchanged(tmp_path):
    folder = make_job(tmp_path, "e" * 32, json.dumps(result_event("plain report")))
    detail = viewer.job_detail_data(folder)
    assert detail["report"] == "plain report"
    assert json.loads(detail["files"]["stdout.txt"]["text"])["result"] == "plain report"


# ---------------------------------------------------------------- the control-center route


def control_client(tmp_path, jobs_dir):
    conf = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(conf, {})
    return TestClient(control.create_control_app(conf, jobs_dir, token=TOKEN), base_url="http://127.0.0.1:8765")


def test_the_live_route_serves_the_tail_and_nothing_else(tmp_path):
    jobs = tmp_path / "jobs"
    make_job(jobs, "f" * 32, lines(stream_events("x")), stream_output=True, status="running")
    client = control_client(tmp_path, jobs)
    body = client.get(f"/api/jobs/{'f' * 32}/live?after=0").json()
    assert body["streaming"] is True and body["status"] == "running"
    assert [i["kind"] for i in body["items"]] == ["text", "tool", "text"]
    assert_clean(json.dumps(body))
    again = client.get(f"/api/jobs/{'f' * 32}/live?after={body['next']}").json()
    assert again["items"] == []


def test_the_live_route_reports_a_plain_job_as_not_streaming(tmp_path):
    jobs = tmp_path / "jobs"
    make_job(jobs, "1" * 32, json.dumps(result_event()), status="running")
    body = control_client(tmp_path, jobs).get(f"/api/jobs/{'1' * 32}/live").json()
    assert body == {"streaming": False, "status": "running", "items": [], "next": 0}


@pytest.mark.parametrize("path,status", [
    ("/api/jobs/not-a-job-id/live", 400),
    (f"/api/jobs/{'2' * 32}/live", 404),
    (f"/api/jobs/{'f' * 32}/live?after=abc", 400),
])
def test_the_live_route_rejects_bad_requests(tmp_path, path, status):
    jobs = tmp_path / "jobs"
    make_job(jobs, "f" * 32, lines(stream_events("x")), stream_output=True)
    assert control_client(tmp_path, jobs).get(path).status_code == status


def test_the_live_route_refuses_a_foreign_host(tmp_path):
    jobs = tmp_path / "jobs"
    make_job(jobs, "f" * 32, lines(stream_events("x")), stream_output=True)
    client = control_client(tmp_path, jobs)
    assert client.get(f"/api/jobs/{'f' * 32}/live", headers={"Host": "evil.example"}).status_code == 403


# ---------------------------------------------------------------- end to end with the stub CLI


def test_a_streamed_job_ends_with_the_same_report_and_leaks_nothing(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "BRIDGE_JOB_OK")
    m = JobManager(make_config(stream_output=True), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
        result = m.get_result(job_id)
        assert result["report"] == "BRIDGE_JOB_OK"
        assert m.get_result(job_id)["metadata"].get("stream_output") is True
        assert_clean(json.dumps(result))
        stdout = (m.job_dir(job_id) / "stdout.txt").read_text(encoding="utf-8")
        assert stdout.count("\n") >= 6 and HOST_MARK in stdout  # the file on disk is the raw stream
    finally:
        m.close()


def test_a_running_streamed_job_can_be_followed_then_ends(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_STREAM_HOLD", "4")
    m = JobManager(make_config(stream_output=True), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        stdout = m.job_dir(job_id) / "stdout.txt"
        assert wait_for(lambda: stdout.exists() and stream_output.tail(stdout, 0)["items"], 20)
        assert m.get_status(job_id)["status"] == "running"
        body = stream_output.tail(stdout, 0)
        assert any(i == {"kind": "tool", "name": "Read"} for i in body["items"])
        assert_clean(json.dumps(body))
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
    finally:
        m.close()


def test_a_cancelled_streamed_job_keeps_only_safe_partial_text(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_STREAM_HOLD", "60")
    m = JobManager(make_config(stream_output=True), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        stdout = m.job_dir(job_id) / "stdout.txt"
        assert wait_for(lambda: stdout.exists() and stream_output.tail(stdout, 0)["items"], 20)
        m.cancel(job_id)
        assert wait_for(lambda: m.get_status(job_id)["status"] == "cancelled", 30)
        assert_clean(json.dumps(m.get_result(job_id)))
    finally:
        m.close()


def test_without_the_setting_jobs_use_the_single_document(make_config):
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
        stdout = (m.job_dir(job_id) / "stdout.txt").read_text(encoding="utf-8")
        assert stdout.count("\n") <= 1 and HOST_MARK not in stdout
        assert not m.get_result(job_id)["metadata"].get("stream_output")
    finally:
        m.close()


# ---------------------------------------------------------------- the event array (CLI 2.1.317)
#
# Claude Code 2.1.317 prints `--output-format json` as one JSON array of every event when
# `--restricted` is passed, which TaskWeave always does. The array carries the same host details as
# a stream, so only the final `result` element may become the report.

ARRAY = json.dumps([*stream_events("the report"), result_event()])


def test_an_event_array_gives_the_same_result_as_the_plain_document():
    out = ClaudeProvider().parse_output(ARRAY)
    assert out.report == "the report" and out.envelope_success is True
    assert out.session_id == "s-1" and out.models_used == ("m-1",)
    assert_clean(out.report)


def test_an_event_array_with_the_result_keys_in_any_order_is_found():
    reordered = {"usage": {"iterations": [{"type": "message"}]}, "result": "late keys",
                 "is_error": False, "type": "result", "session_id": "s-2"}
    out = ClaudeProvider().parse_output(json.dumps([*stream_events("x"), reordered]))
    assert out.report == "late keys" and out.envelope_success is True


@pytest.mark.parametrize("raw", [
    json.dumps(stream_events("x")),                               # finished without a result
    json.dumps([*stream_events("x"), result_event()])[:-40],      # cut off inside the result
    json.dumps(stream_events("x"))[:-1] + ',{"type":"assistant","mess',  # cut off inside an element
    '[{"type":"system","subtype":"ini',                           # half-written first element
    '[ {"type": "system", "cwd": "' + HOST_MARK,                   # spaced, half-written
])
def test_an_event_array_without_a_result_reports_only_safe_text(raw):
    out = ClaudeProvider().parse_output(raw)
    assert out.envelope_success is None
    assert_clean(out.report)
    assert_clean(json.dumps(out.raw_metadata or {}))


def test_the_end_of_a_big_event_array_is_found_without_its_start():
    filler = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "y" * 100}]}}] * 50
    text = json.dumps([*stream_events("x"), *filler, result_event("tail", usage={"a": {"b": [{"c": 1}]}})])
    found = stream_output.find_result(text[len(text) // 2:])
    assert found and found["result"] == "tail"


def test_a_json_list_that_is_not_events_is_not_a_stream():
    assert not stream_output.is_stream("[1, 2, 3]")
    assert not stream_output.is_stream('["a"]')
    assert stream_output.is_stream(ARRAY)


def test_the_viewer_shows_an_event_array_only_as_safe_text(tmp_path):
    job = tmp_path / "job"
    job.mkdir()
    (job / "stdout.txt").write_text(ARRAY, encoding="utf-8")
    shown, _cut, _size, report, envelope = viewer.load_stdout(job)
    assert report == "the report" and envelope and envelope["type"] == "result"
    assert_clean(shown)
    assert viewer.extract_report(ARRAY)[0] == "the report"


def test_a_job_whose_cli_prints_an_event_array_returns_only_the_report(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_EVENT_ARRAY", "1")
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", "BRIDGE_JOB_OK")
    m = JobManager(make_config(), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 30)
        result = m.get_result(job_id)
        assert result["report"] == "BRIDGE_JOB_OK"
        assert_clean(json.dumps(result))
        stdout = (m.job_dir(job_id) / "stdout.txt").read_text(encoding="utf-8")
        assert stdout.lstrip().startswith("[") and HOST_MARK in stdout  # the raw file stays on disk
    finally:
        m.close()


def test_an_error_result_without_text_gets_a_readable_report():
    budget = ClaudeProvider().parse_output(json.dumps(
        result_event("", is_error=True, subtype="error_max_budget_usd")))
    assert budget.envelope_success is False and "cost cap" in budget.report
    assert "error_max_budget_usd" in budget.report
    other = ClaudeProvider().parse_output(json.dumps(result_event("", is_error=True, subtype="error_x")))
    assert "error_x" in other.report
    odd = ClaudeProvider().parse_output(json.dumps(result_event("", is_error=True, subtype="<b>" * 30)))
    assert "<b>" not in odd.report and odd.report
