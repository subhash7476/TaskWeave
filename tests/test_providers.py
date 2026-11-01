import base64
import json

import pytest
from conftest import wait_for

from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.providers.claude import ClaudeProvider


@pytest.fixture
def managers(tmp_path):
    created = []

    def make(cfg):
        m = JobManager(cfg, poll_interval=0.05)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()
        for job in m.list_jobs():
            if job["status"] in ("queued", "running"):
                try:
                    m.cancel(job["job_id"])
                except Exception:
                    pass


def wait_status(m, job_id, *statuses, timeout=20.0):
    assert wait_for(lambda: m.get_status(job_id)["status"] in statuses, timeout), m.get_status(job_id)
    return m.get_status(job_id)


def test_default_provider_and_capabilities(make_config, managers):
    m = managers(make_config())
    providers = m.list_providers()
    assert [p["id"] for p in providers] == ["claude"]
    claude = providers[0]
    assert claude["capabilities"]["text_input"] is True
    assert "text/plain" in claude["capabilities"]["attachment_media_types"]
    assert "image/png" in claude["capabilities"]["attachment_media_types"]
    assert claude["capabilities"]["direct_image_input"] is False
    assert claude["capabilities"]["document_input"] is False
    assert claude["capabilities"]["video_input"] is False
    assert claude["capabilities"]["artifact_output"] is True  # text files returned in the report
    assert claude["capabilities"]["artifact_retrieval"] is True
    assert set(claude["capabilities"]["supported_permission_modes"]) == {
        "read_only", "read_write", "full_repository",
    }
    assert claude["status"]["available"] is True


def test_default_claude_command_and_metadata(make_config, managers, monkeypatch, tmp_path):
    args_file = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args_file))
    m = managers(make_config())
    job = m.submit("x")
    assert job["provider"] == "claude"
    assert job["model"] is None
    wait_status(m, job["job_id"], "completed")
    info = json.loads(args_file.read_text())
    argv = info["argv"]
    assert argv[0] == "-p"
    assert "USER TASK:\nx" in argv[1]
    assert "--model" not in argv
    assert str(m.config.workspace.resolve()).lower() == info["cwd"].lower()
    assert info["bridge_env"] == []
    assert not any(
        name.upper().startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_")) for name in info["env_names"]
    )
    meta = json.loads((m.job_dir(job["job_id"]) / "metadata.json").read_text())
    assert meta["provider"] == "claude"
    assert meta["model"] is None
    assert m.get_status(job["job_id"])["provider"] == "claude"
    assert m.get_result(job["job_id"])["provider"] == "claude"


def test_model_is_forwarded_without_changing_default(make_config, managers, monkeypatch, tmp_path):
    args_file = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args_file))
    m = managers(make_config())
    job = m.submit("x", model="sonnet")
    wait_status(m, job["job_id"], "completed")
    argv = json.loads(args_file.read_text())["argv"]
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert json.loads((m.job_dir(job["job_id"]) / "metadata.json").read_text())["model"] == "sonnet"


def test_unknown_provider_is_rejected_before_job_creation(make_config, managers, tmp_path):
    m = managers(make_config())
    with pytest.raises(JobError, match="Unknown provider"):
        m.submit("x", provider="codex")
    assert m.list_jobs() == []
    assert not any((m.config.jobs_dir).glob("*"))


def test_provider_options_are_rejected_for_claude(make_config, managers):
    m = managers(make_config())
    with pytest.raises(JobError, match="does not accept provider_options"):
        m.submit("x", provider_options={"sandbox": "workspace-write"})
    assert m.list_jobs() == []


def test_attachment_is_validated_then_rejected_for_writing_modes(make_config, managers):
    m = managers(make_config(max_permission_mode="full_repository"))
    attachment = {
        "filename": "notes.txt",
        "media_type": "text/plain",
        "data_base64": base64.b64encode(b"hello").decode("ascii"),
    }
    with pytest.raises(JobError, match="read_only jobs"):
        m.submit("x", "read_write", attachments=[attachment])
    assert m.list_jobs() == []
    assert not any((m.config.jobs_dir).glob("*"))


def test_old_job_without_provider_is_claude(make_config, managers):
    cfg = make_config()
    m1 = managers(cfg)
    job_id = m1.submit("x")["job_id"]
    wait_status(m1, job_id, "completed")
    path = cfg.jobs_dir / job_id / "metadata.json"
    meta = json.loads(path.read_text())
    meta.pop("provider", None)
    meta.pop("model", None)
    path.write_text(json.dumps(meta), encoding="utf-8")
    m1.close()
    m2 = managers(cfg)
    assert m2.get_status(job_id)["provider"] == "claude"
    assert m2.get_result(job_id)["report"] == "BRIDGE_JOB_OK"


def test_claude_output_parser_preserves_legacy_semantics():
    provider = ClaudeProvider()
    ok = provider.parse_output(json.dumps({
        "type": "result", "result": "done", "is_error": False,
        "session_id": "s1", "modelUsage": {"m": {}},
    }))
    assert ok.report == "done"
    assert ok.models_used == ("m",)
    assert ok.session_id == "s1"
    assert ok.envelope_success is True
    failed = provider.parse_output(json.dumps({
        "type": "result", "result": "nope", "is_error": True,
    }))
    assert failed.report == "nope"
    assert failed.envelope_success is False
    assert failed.error_code == "claude_reported_error"
    malformed = provider.parse_output("not-json")
    assert malformed.report == "not-json"
    assert malformed.envelope_success is None


def test_legacy_positional_submit_still_works(make_config, managers):
    m = managers(make_config())
    job = m.submit("x", "read_only")
    assert job["permission_mode"] == "read_only"
    wait_status(m, job["job_id"], "completed")
