"""Folder visibility (docs/architecture/folder-routing-plan.md, PR 1).

Every job records and reports its folder and why it was chosen (``folder_source``); every start,
status and result response lists the folders a job may use (``folders_available``); a follow-up turn
stays in its thread's folder; and a prompt that names an absolute path the job cannot reach gets a
warning straight away. How a prompt may pick the folder (PR 2) is tested in test_folder_routing.py.
"""

import asyncio
import json
import os

import pytest
from conftest import wait_for

from taskweave_mcp.config import NamedFolder
from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.server import create_server


@pytest.fixture
def dirs(tmp_path):
    out = {}
    for name in ("nifty", "site"):
        d = tmp_path / "work" / name
        d.mkdir(parents=True)
        out[name] = d.resolve()
    return out


@pytest.fixture
def manager(make_config, dirs):
    made = []

    def build(**overrides):
        values = dict(folders=(NamedFolder("nifty", dirs["nifty"], "full_repository"),
                               NamedFolder("site", dirs["site"], "read_write")))
        values.update(overrides)
        m = JobManager(make_config(**values), poll_interval=0.05)
        made.append(m)
        return m

    yield build
    for m in made:
        m.close()


def finish(m, started):
    job_id = started["job_id"]
    assert wait_for(lambda: m.get_status(job_id)["status"] not in ("queued", "running"), 20)
    return m.get_result(job_id)


def metadata(m, job_id):
    return json.loads((m.job_dir(job_id) / "metadata.json").read_text(encoding="utf-8"))


AVAILABLE = [
    {"name": "workspace", "max_permission_mode": "read_only"},
    {"name": "nifty", "max_permission_mode": "read_only"},  # the server cap (read_only) wins
    {"name": "site", "max_permission_mode": "read_only"},
]


# ---------------------------------------------------------------- folder and folder_source

def test_every_response_says_where_the_job_runs_and_why(manager, dirs):
    m = manager()
    started = m.submit("Summarise")
    assert (started["folder"], started["folder_source"]) == ("workspace", "default")
    assert started["folders_available"] == AVAILABLE
    status = m.get_status(started["job_id"])
    assert (status["folder"], status["folder_source"]) == ("workspace", "default")
    assert status["folders_available"] == AVAILABLE
    result = finish(m, started)
    assert (result["folder"], result["folder_source"]) == ("workspace", "default")
    assert result["folders_available"] == AVAILABLE
    assert m.list_jobs()[0]["folder"] == "workspace"
    # The workspace is recorded too now, so a thread's follow-ups can stay in it.
    assert (metadata(m, started["job_id"])["folder"], metadata(m, started["job_id"])["folder_source"]) == \
        ("workspace", "default")
    for body in (started, status, result):
        assert str(dirs["nifty"]) not in json.dumps(body)


def test_the_argument_is_reported_as_the_source(manager):
    m = manager()
    started = m.submit("Summarise", folder="nifty")
    assert (started["folder"], started["folder_source"]) == ("nifty", "argument")
    assert m.list_jobs()[0]["folder"] == "nifty"


def test_the_operators_default_is_reported_as_the_source(manager):
    m = manager(default_folder="nifty")
    started = m.submit("Summarise")
    assert (started["folder"], started["folder_source"]) == ("nifty", "default")


def test_an_unfinished_result_still_names_the_folder(manager, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    m = manager(job_timeout_seconds=30)
    started = m.submit("Summarise", folder="site")
    result = m.get_result(started["job_id"])
    assert result["status"] in ("queued", "running") and result["folder"] == "site"
    m.cancel(started["job_id"])


def test_jobs_from_before_the_folder_was_always_recorded_read_as_the_workspace(manager):
    m = manager()
    started = m.submit("Summarise")
    finish(m, started)
    with m._lock:
        m._jobs[started["job_id"]].pop("folder")
        m._jobs[started["job_id"]].pop("folder_source")
    status = m.get_status(started["job_id"])
    assert (status["folder"], status["folder_source"]) == ("workspace", None)


# ---------------------------------------------------------------- threads keep their folder

def test_a_follow_up_without_a_folder_stays_in_the_threads_folder(manager, dirs, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = manager()
    first = m.submit("Summarise", folder="nifty")
    finish(m, first)
    follow = m.submit("And the next file", thread_id=first["thread_id"])
    assert (follow["folder"], follow["folder_source"], follow["turn"]) == ("nifty", "thread", 2)
    finish(m, follow)
    assert os.path.samefile(json.loads(args.read_text(encoding="utf-8"))["cwd"], dirs["nifty"])


def test_a_thread_keeps_its_folder_when_the_default_changes(manager, make_config, dirs):
    m = manager()
    first = m.submit("Summarise")  # the default: workspace
    finish(m, first)
    m.config = make_config(folders=m.config.folders, default_folder="nifty")
    follow = m.submit("Next", thread_id=first["thread_id"])
    assert (follow["folder"], follow["folder_source"]) == ("workspace", "thread")
    assert m.submit("New conversation")["folder"] == "nifty"


def test_naming_the_threads_own_folder_is_fine(manager):
    m = manager()
    first = m.submit("Summarise", folder="site")
    finish(m, first)
    follow = m.submit("Next", folder="site", thread_id=first["thread_id"])
    assert (follow["folder"], follow["folder_source"]) == ("site", "argument")


def test_a_follow_up_in_another_folder_is_refused_and_creates_nothing(manager):
    m = manager()
    first = m.submit("Summarise", folder="nifty")
    finish(m, first)
    before = sorted(p.name for p in m.jobs_dir.iterdir())
    with pytest.raises(JobError) as exc:
        m.submit("Next", folder="site", thread_id=first["thread_id"])
    assert exc.value.code == "thread_folder_mismatch"
    assert "'nifty'" in str(exc.value) and "start a new thread" in str(exc.value)
    assert sorted(p.name for p in m.jobs_dir.iterdir()) == before
    with pytest.raises(JobError) as exc:  # the workspace counts as a folder too
        m.submit("Next", folder="workspace", thread_id=first["thread_id"])
    assert exc.value.code == "thread_folder_mismatch"


def test_a_threads_folder_the_server_no_longer_offers_is_explained(manager, make_config):
    m = manager()
    first = m.submit("Summarise", folder="nifty")
    finish(m, first)
    m.config = make_config()  # the operator removed every working folder
    with pytest.raises(JobError) as exc:
        m.submit("Next", thread_id=first["thread_id"])
    assert exc.value.code == "unknown_folder"
    assert "no longer offers" in str(exc.value) and "Omit thread_id" in str(exc.value)


def test_an_unknown_thread_is_still_reported_as_such(manager):
    with pytest.raises(JobError) as exc:
        manager().submit("Next", thread_id="e" * 32)
    assert exc.value.code == "thread_not_found"


def test_a_follow_up_of_a_job_from_before_folders_were_recorded_runs_in_the_workspace(manager):
    m = manager()
    first = m.submit("Summarise")
    finish(m, first)
    with m._lock:
        m._jobs[first["job_id"]].pop("folder")
    follow = m.submit("Next", thread_id=first["thread_id"])
    assert (follow["folder"], follow["folder_source"]) == ("workspace", "thread")


# ---------------------------------------------------------------- warnings about paths in the prompt

def test_a_path_in_another_folder_is_flagged_in_every_response(manager, dirs):
    m = manager()
    started = m.submit(f"List the files in {dirs['nifty']} and count them.", folder="site")
    assert started["folder"] == "site"  # the argument wins over a path in the prompt
    [warning] = started["warnings"]
    assert "working folder 'nifty'" in warning and "folder='nifty'" in warning and "#nifty" in warning
    assert m.get_status(started["job_id"])["warnings"] == [warning]
    result = finish(m, started)
    assert result["warnings"] == [warning] and result["metadata"]["warnings"] == [warning]
    assert metadata(m, started["job_id"])["warnings"] == [warning]


def test_a_path_inside_the_jobs_own_folder_is_not_flagged(manager, dirs, workspace):
    m = manager()
    assert "warnings" not in m.submit(f"Read {dirs['nifty']}{os.sep}a.txt", folder="nifty")
    assert "warnings" not in m.submit(f"Read {workspace}{os.sep}a.txt")


def test_a_path_outside_every_folder_is_flagged_without_a_folder(manager, tmp_path):
    outside = tmp_path / "elsewhere"
    [warning] = manager().submit(f"Read {outside}{os.sep}x.txt")["warnings"]
    assert "outside this job's folder 'workspace' and every working folder" in warning


def test_a_data_folder_counts_as_reachable_for_read_only_jobs(manager, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    m = manager(data_dirs=(data.resolve(),))
    assert "warnings" not in m.submit(f"Read {data}{os.sep}x.csv")


def test_carried_context_is_not_checked_for_paths(manager, dirs, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_RESULT", f"I looked at {dirs['site']} for you.")
    m = manager()
    first = m.submit("Summarise")
    finish(m, first)
    follow = m.submit("Go on", thread_id=first["thread_id"], carry_context=True)
    assert follow["carry_context_from"] == first["job_id"] and "warnings" not in follow


# ---------------------------------------------------------------- the tool description

def test_the_start_description_names_the_folders_and_the_default(manager, dirs):
    m = manager(default_folder="nifty")
    tools = asyncio.run(create_server(m).list_tools())
    start = next(t for t in tools if t.name == "start_task")
    assert '"workspace" (up to read_only), "nifty" (up to read_only), "site" (up to read_only)' in start.description
    assert "operator's default (nifty)" in start.description
    assert "#name" in start.description and "(for example #nifty)" in start.description
    assert "argument, prompt_tag, thread, prompt_path or default" in start.description
    assert all(code in start.description for code in ("thread_folder_mismatch", "folder_ambiguous", "folder_conflict"))
    assert all(str(d) not in start.description for d in dirs.values())
    providers = next(t for t in tools if t.name == "list_providers")
    assert "working folders" in providers.description


def test_list_providers_and_the_responses_share_one_folder_list(manager):
    m = manager()
    claude = next(p for p in m.list_providers() if p["id"] == "claude")
    assert claude["job_choices"]["folders"] == AVAILABLE == m.folders_available()
