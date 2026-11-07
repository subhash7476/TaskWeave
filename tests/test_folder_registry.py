"""The live folder registry (docs/architecture/folder-routing-plan.md, PR 4).

A server started with a settings profile re-reads its folder settings before each job: working folders,
their aliases and descriptions, the default folder and mode, folder routing and show_folder_paths. A broken
edit keeps the last good values; the permission cap, workspace and jobs folder never change without a
restart; a value in the environment pins it, unless the Connect page's launcher says its copies are only a
fallback. Health shows which settings file the running server reads.
"""

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from taskweave_mcp import __main__ as main
from taskweave_mcp import cancel_requests, health, settings, tunnel_setup
from taskweave_mcp import config as cfg
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.server import folder_summary


@pytest.fixture
def setup(tmp_path, fake_bin, workspace, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_")):
            monkeypatch.delenv(name)
    dirs = {name: (tmp_path / "repos" / name) for name in ("alpha", "beta")}
    for d in dirs.values():
        d.mkdir(parents=True)
    path = tmp_path / "taskweave.toml"
    base = {"workspace": str(workspace), "jobs_dir": str(tmp_path / "jobs"), "claude_bin": fake_bin,
            "folders": [f"alpha|read_only|{dirs['alpha']}"]}
    made = []

    def write(**values):
        before = path.stat().st_mtime_ns if path.exists() else 0
        settings.write_profiles(path, {"p": {**base, **values}})
        # Make sure the change is visible even on a file system with a coarse clock.
        later = max(path.stat().st_mtime_ns, before + 2_000_000_000)
        os.utime(path, ns=(later, later))

    def manager(**values):
        write(**values)
        env = settings.environment_for(path, "p", os.environ)
        config = dataclasses.replace(cfg.load_config(env), settings_path=path, profile="p")
        m = JobManager(config, poll_interval=0.05, start_watchdog=False)
        made.append(m)
        return m

    yield argparse.Namespace(dirs=dirs, path=path, write=write, manager=manager, base=base)
    for m in made:
        m.close()


def names(m):
    return [f["name"] for f in m.folders_available()]


# ---------------------------------------------------------------- live reload

def test_a_folder_added_in_the_profile_applies_to_the_next_job(setup):
    m = setup.manager()
    assert names(m) == ["workspace", "alpha"]
    assert m.submit("#beta list")["folder"] == "workspace"
    setup.write(folders=[f"alpha|read_only|{setup.dirs['alpha']}", f"beta|read_only|{setup.dirs['beta']}"])
    started = m.submit("#beta list")
    assert (started["folder"], started["folder_source"]) == ("beta", "prompt_tag")
    assert names(m) == ["workspace", "alpha", "beta"]


def test_the_default_folder_and_routing_apply_live(setup):
    m = setup.manager()
    setup.write(default_folder="alpha", folder_routing="explicit")
    started = m.submit("#workspace summarise")
    assert (started["folder"], started["folder_source"]) == ("alpha", "default")
    assert "takes the folder only from the folder argument" in started["warnings"][0]


def test_a_broken_edit_keeps_the_last_good_folders(setup, caplog):
    m = setup.manager()
    setup.write(folders=[f"alpha|read_only|{setup.dirs['alpha']}", f"gone|read_only|{setup.dirs['alpha']}-missing"])
    assert m.submit("#alpha list")["folder"] == "alpha"
    assert names(m) == ["workspace", "alpha"]
    assert "does not exist" in m._folder_problem
    assert "keeping the last good folder settings" in caplog.text
    assert m._settings_report()["folder_problem"] == m._folder_problem
    setup.write(folders=[f"beta|read_only|{setup.dirs['beta']}"])  # fixed: applies, and the problem clears
    assert names(m) == ["workspace", "beta"] and m._folder_problem is None


def test_a_missing_settings_file_keeps_the_last_good_folders(setup):
    m = setup.manager()
    setup.path.unlink()
    assert names(m) == ["workspace", "alpha"]
    assert m._settings_report()["settings_modified"] is None


def test_the_permission_cap_never_changes_without_a_restart(setup):
    m = setup.manager()
    setup.write(max_permission_mode="full_repository", folders=[f"alpha|full_repository|{setup.dirs['alpha']}"])
    assert m.folders_available()[1] == {"name": "alpha", "max_permission_mode": "read_only"}
    assert m.config.max_permission_mode == "read_only"


def test_a_server_without_a_profile_never_reloads(setup, make_config):
    m = JobManager(make_config(), poll_interval=0.05, start_watchdog=False)
    try:
        m._refresh_folders()
        assert names(m) == ["workspace"] and m._settings_report() == {}
    finally:
        m.close()


def test_the_environment_pins_a_folder_setting(setup, monkeypatch):
    monkeypatch.setenv(cfg.ENV_FOLDERS, f"alpha|read_only|{setup.dirs['alpha']}")
    m = setup.manager()
    setup.write(folders=[f"beta|read_only|{setup.dirs['beta']}"])
    assert names(m) == ["workspace", "alpha"]


def test_a_launcher_marked_as_fallback_lets_the_profile_win(setup, monkeypatch):
    monkeypatch.setenv(cfg.ENV_FOLDERS, f"alpha|read_only|{setup.dirs['alpha']}")
    monkeypatch.setenv(cfg.ENV_DEFAULT_FOLDER, "alpha")
    monkeypatch.setenv(cfg.ENV_FOLDER_SETTINGS, "profile")
    m = setup.manager()
    setup.write(folders=[f"beta|read_only|{setup.dirs['beta']}"])
    assert names(m) == ["workspace", "beta"]
    assert m.config.default_folder == "workspace"  # the profile leaves it unset, so the stale copy is dropped


def test_an_unknown_folder_settings_source_is_a_clear_error(setup, workspace, tmp_path, fake_bin):
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.load_config({cfg.ENV_WORKSPACE: str(workspace), cfg.ENV_JOBS_DIR: str(tmp_path / "jobs"),
                         cfg.ENV_CLAUDE_BIN: fake_bin, cfg.ENV_FOLDER_SETTINGS: "both"})
    assert exc.value.problems == ["TASKWEAVE_FOLDER_SETTINGS must be one of environment, profile, got 'both'."]


def test_the_server_starts_from_the_launchers_copies_when_the_profile_is_unreadable(setup, monkeypatch, capsys,
                                                                                    workspace, tmp_path, fake_bin):
    monkeypatch.setenv(cfg.ENV_CLAUDE_BIN, fake_bin)  # a CI machine has no claude on PATH
    monkeypatch.setenv(cfg.ENV_WORKSPACE, str(workspace))
    monkeypatch.setenv(cfg.ENV_JOBS_DIR, str(tmp_path / "jobs"))
    monkeypatch.setenv(cfg.ENV_FOLDERS, f"alpha|read_only|{setup.dirs['alpha']}")
    missing = tmp_path / "elsewhere" / "taskweave.toml"
    args = argparse.Namespace(profile="p", config=str(missing))
    with pytest.raises(cfg.ConfigError):
        main.load(args)  # without the marker an unreadable profile still stops the server
    monkeypatch.setenv(cfg.ENV_FOLDER_SETTINGS, "profile")
    config = main.load(args)
    assert [f.name for f in config.folders] == ["alpha"] and config.settings_path == missing
    assert "Using the launcher's copies" in capsys.readouterr().err


# ---------------------------------------------------------------- aliases and descriptions

def test_aliases_work_as_tags_and_as_the_folder_argument(setup):
    m = setup.manager(folder_details=["alpha|a1, main|Alpha service code", "workspace||Scratch space"])
    assert (m.submit("#main list")["folder"], m.submit("#MAIN list")["folder_source"]) == ("alpha", "prompt_tag")
    started = m.submit("list", folder="A1")
    assert (started["folder"], started["folder_source"]) == ("alpha", "argument")
    assert m.folders_available() == [
        {"name": "workspace", "max_permission_mode": "read_only", "description": "Scratch space"},
        {"name": "alpha", "max_permission_mode": "read_only", "aliases": ["a1", "main"],
         "description": "Alpha service code"},
    ]
    assert '"alpha" (up to read_only; also #a1; Alpha service code)' in folder_summary(m)


def test_an_alias_and_its_folders_tag_together_are_one_folder(setup):
    m = setup.manager(folder_details=["alpha|main|"])
    assert m.submit("#alpha and #main")["folder"] == "alpha"


@pytest.mark.parametrize("details, message", [
    ("nope|x|", "'nope' is not a working folder"),
    ("alpha|workspace|", "already a folder name or another alias"),
    ("alpha|bad name|", "must use letters, digits"),
    ("alpha|x|" + "d" * 121, "at most 120 characters"),
    ("alpha|x|;workspace|x|", "already a folder name or another alias"),
    ("alpha|x", "each entry must be name|aliases|description"),
])
def test_bad_folder_details_are_clear_errors(setup, workspace, tmp_path, fake_bin, details, message):
    env = {cfg.ENV_WORKSPACE: str(workspace), cfg.ENV_JOBS_DIR: str(tmp_path / "jobs"), cfg.ENV_CLAUDE_BIN: fake_bin,
           cfg.ENV_FOLDERS: f"alpha|read_only|{setup.dirs['alpha']}", cfg.ENV_FOLDER_DETAILS: details}
    with pytest.raises(cfg.ConfigError) as exc:
        cfg.load_config(env)
    [problem] = exc.value.problems  # the folder details problem, and nothing else
    assert message in problem


def test_folder_details_round_trip_through_a_profile(setup):
    values, errors = settings.normalize_profile({"folder_details": [" alpha | a1 | Alpha ", ""]})
    assert errors == {} and values == {"folder_details": ["alpha | a1 | Alpha"]}
    assert settings.profile_env(values)[cfg.ENV_FOLDER_DETAILS] == "alpha | a1 | Alpha"
    _, errors = settings.normalize_profile({"folder_details": ["alpha|a1|semi;colon"]})
    assert "';'" in errors["folder_details"]


def test_paths_are_shown_only_when_the_operator_says_so(setup):
    m = setup.manager()
    assert all("path" not in f for f in m.folders_available())
    setup.write(show_folder_paths=True)
    assert m.folders_available()[1]["path"] == str(setup.dirs["alpha"].resolve())


# ---------------------------------------------------------------- the Connect page's launcher

def launcher(**extra):
    return tunnel_setup.launcher_text(taskweave_exe="E:/tw/taskweave.exe", workspace="E:/ws", jobs_dir="E:/jobs",
                                      folders="alpha|read_only|E:/alpha", default_folder="alpha", **extra)


def test_the_variables_launcher_points_at_its_profile_and_keeps_its_copies():
    text = launcher(profile="chatgpt", config_path="E:/tw/taskweave.toml")
    assert 'set "TASKWEAVE_CONFIG=E:/tw/taskweave.toml"' in text and 'set "TASKWEAVE_PROFILE=chatgpt"' in text
    assert 'set "TASKWEAVE_FOLDER_SETTINGS=profile"' in text
    assert 'set "TASKWEAVE_FOLDERS=alpha|read_only|E:/alpha"' in text  # the fallback copy
    assert "TASKWEAVE_PROFILE" not in launcher()


def test_a_launcher_that_points_at_its_profile_does_not_drift_on_folders():
    saved = {"TASKWEAVE_WORKSPACE": "E:/ws", "TASKWEAVE_FOLDERS": "beta|read_only|E:/beta"}
    assert tunnel_setup.launcher_drift(launcher(profile="chatgpt", config_path="E:/tw/taskweave.toml"), saved) == []
    assert "the working folders" in tunnel_setup.launcher_drift(launcher(), saved)[0]


# ---------------------------------------------------------------- Health: which settings file the server reads

def beat(jobs, **extra):
    cancel_requests.write_heartbeat(jobs, started_at="2026-11-07T00:00:00+00:00", version="x", extra=extra)


def test_health_shows_the_settings_file_the_server_reads(setup, tmp_path):
    setup.write()
    jobs = tmp_path / "jobs"
    jobs.mkdir(exist_ok=True)
    modified = datetime.fromtimestamp(setup.path.stat().st_mtime, timezone.utc).isoformat()
    beat(jobs, settings_file=str(setup.path), profile="p", settings_modified=modified, folder_problem=None)
    status, details, hint = health._server_settings(jobs, setup.path)
    assert status == health.OK and f"reads {setup.path}" in details[0] and hint is None


def test_health_warns_when_the_server_reads_another_copy(setup, tmp_path):
    setup.write()
    jobs = tmp_path / "jobs"
    jobs.mkdir(exist_ok=True)
    stale = (datetime.fromtimestamp(setup.path.stat().st_mtime, timezone.utc) - timedelta(days=1)).isoformat()
    beat(jobs, settings_file=str(setup.path), profile="p", settings_modified=stale, folder_problem=None)
    status, _, hint = health._server_settings(jobs, setup.path)
    assert status == health.WARN and "another copy" in hint and "Microsoft Store" in hint
    check = health._folders_check([], None, jobs, setup.path)
    assert check["status"] == health.WARN and check["summary"].startswith("The running server does not have")


def test_health_warns_about_a_refused_folder_edit_and_another_file(setup, tmp_path):
    jobs = tmp_path / "jobs"
    jobs.mkdir(exist_ok=True)
    beat(jobs, settings_file=str(setup.path), profile="p", settings_modified=None, folder_problem="bad path")
    assert "bad path" in health._server_settings(jobs, setup.path)[1][1]
    beat(jobs, settings_file=str(tmp_path / "other.toml"), profile="p", settings_modified=None, folder_problem=None)
    status, details, _ = health._server_settings(jobs, setup.path)
    assert status == health.WARN and f"edits {setup.path}" in details[1]


def test_health_says_nothing_without_a_running_server(tmp_path):
    assert health._server_settings(tmp_path, None) == (health.OK, [], None)


def test_the_heartbeat_carries_the_settings_report(setup):
    m = setup.manager()
    m._last_heartbeat = float("-inf")
    m._write_heartbeat()
    data = json.loads((m.jobs_dir / cancel_requests.HEARTBEAT_FILE).read_text(encoding="utf-8"))
    assert data["settings_file"] == str(setup.path) and data["profile"] == "p"
    assert data["settings_modified"] and data["folder_problem"] is None


# ---------------------------------------------------------------- the control center's ChatGPT instructions

@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_chatgpt_instructions_name_folders_never_paths():
    script = Path(health.__file__).with_name("viewer_page.js").read_text(encoding="utf-8")
    start = script.index("function chatgptInstructions")
    end = script.index("\nfunction ", start + 1)
    values = {"max_permission_mode": "read_write", "folders": ["alpha|full_repository|E:/secret/alpha",
                                                                 "beta|read_only|E:/beta"],
              "folder_details": ["alpha|a1|Alpha service code"], "default_folder": "beta"}
    code = script[start:end] + f"\nconsole.log(chatgptInstructions({json.dumps(values)}));" \
                               f"\nconsole.log(JSON.stringify(chatgptInstructions({{}})));"
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30, check=True).stdout
    text, empty = out.strip().splitlines()
    assert text.startswith("TaskWeave folders: #workspace (read and write), #alpha (read and write: Alpha service "
                           "code), #beta (read only).")
    assert "put its #name at the start of the prompt (for example #alpha)" in text
    assert "tasks run in #beta" in text and "secret" not in text
    assert empty == '""'  # no working folders: nothing to paste
