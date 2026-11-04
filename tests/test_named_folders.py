"""Named working folders: configuration, per-folder mode limits, the job's working directory,
settings profiles, the Connect launcher and Health.

A job picks a folder by name. Its mode may not exceed the folder's own highest mode or the
server's permission cap; Claude runs with the folder as its working directory, so write access
exists only there.
"""

import json
import os

import pytest
from conftest import FAKE, wait_for

from taskweave_mcp import config as cfg
from taskweave_mcp import health, settings, tunnel_setup
from taskweave_mcp.config import ConfigError, NamedFolder, load_config
from taskweave_mcp.jobs import JobError, JobManager


@pytest.fixture
def dirs(tmp_path):
    out = {}
    for name in ("nifty", "site"):
        d = tmp_path / "work" / name
        d.mkdir(parents=True)
        (d / "a.txt").write_text("x\n", encoding="utf-8")
        out[name] = d
    return out


@pytest.fixture
def env(tmp_path, workspace):
    return {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": str(FAKE),
            "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"), "PATH": os.environ.get("PATH", "")}


def entries(*items) -> str:
    return os.pathsep.join("|".join(str(p) for p in item) for item in items)


def problems(env) -> list[str]:
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    return exc.value.problems


@pytest.fixture
def managers():
    created = []

    def make(config):
        m = JobManager(config, poll_interval=0.05)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


def run_job(m, mode="read_only", **kw):
    started = m.submit("Summarise", mode, **kw)
    assert wait_for(lambda: m.get_status(started["job_id"])["status"] not in ("queued", "running"), 20)
    return started, m.get_result(started["job_id"])


# ---------------------------------------------------------------- configuration

def test_no_folders_by_default(env):
    assert load_config(env).folders == ()


def test_folders_are_parsed_with_their_modes(env, dirs):
    env[cfg.ENV_FOLDERS] = entries(("nifty", "read_only", dirs["nifty"]), ("site", "read_write", dirs["site"]))
    assert load_config(env).folders == (
        NamedFolder("nifty", dirs["nifty"].resolve(), "read_only"),
        NamedFolder("site", dirs["site"].resolve(), "read_write"),
    )


@pytest.mark.parametrize("entry, expected", [
    ("justapath", "must be name|mode|path"),
    ("a|read_only", "must be name|mode|path"),
    ("bad name|read_only|{p}", "must use letters"),
    ("workspace|read_only|{p}", "already used"),
    ("a|admin|{p}", "has mode 'admin'"),
    ("a|read_only|relative", "absolute path"),
    ("a|read_only|{p}/gone", "does not exist"),
])
def test_bad_entries_are_refused(env, dirs, entry, expected):
    env[cfg.ENV_FOLDERS] = entry.format(p=dirs["nifty"])
    assert any(expected in p for p in problems(env))


def test_duplicate_names_are_refused(env, dirs):
    env[cfg.ENV_FOLDERS] = entries(("nifty", "read_only", dirs["nifty"]), ("NIFTY", "read_only", dirs["site"]))
    assert any("already used" in p for p in problems(env))


def test_folder_holding_the_jobs_folder_is_refused(env, tmp_path):
    env[cfg.ENV_FOLDERS] = entries(("all", "read_only", tmp_path))  # tmp_path holds the jobs folder
    assert any("overlaps TASKWEAVE_JOBS_DIR" in p for p in problems(env))


# ---------------------------------------------------------------- jobs

def folder_config(make_config, dirs, **kw):
    return make_config(folders=(
        NamedFolder("nifty", dirs["nifty"].resolve(), "read_only"),
        NamedFolder("site", dirs["site"].resolve(), "read_write"),
    ), **kw)


def test_job_runs_in_the_named_folder(make_config, managers, dirs, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(folder_config(make_config, dirs))
    started, result = run_job(m, folder="nifty")
    assert started["folder"] == "nifty"
    assert result["status"] == "completed"
    assert os.path.samefile(json.loads(args.read_text(encoding="utf-8"))["cwd"], dirs["nifty"])
    assert result["metadata"]["folder"] == "nifty"
    assert str(dirs["nifty"]) not in json.dumps(result)


def test_no_folder_means_the_workspace(make_config, managers, dirs, workspace, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(folder_config(make_config, dirs))
    started, _ = run_job(m)
    assert started["folder"] == "workspace"
    assert os.path.samefile(json.loads(args.read_text(encoding="utf-8"))["cwd"], workspace)
    started, _ = run_job(m, folder="workspace")
    assert started["folder"] == "workspace"


def test_unknown_folder_is_rejected(make_config, managers, dirs):
    m = managers(folder_config(make_config, dirs))
    with pytest.raises(JobError) as exc:
        m.submit("x", "read_only", folder="nope")
    assert exc.value.code == "unknown_folder"
    assert "nifty" in str(exc.value) and str(dirs["nifty"]) not in str(exc.value)


def test_a_path_is_never_accepted(make_config, managers, dirs):
    m = managers(folder_config(make_config, dirs))
    with pytest.raises(JobError) as exc:
        m.submit("x", "read_only", folder=str(dirs["nifty"]))
    assert exc.value.code == "unknown_folder"


def test_mode_above_the_folders_limit_is_rejected(make_config, managers, dirs):
    m = managers(folder_config(make_config, dirs, max_permission_mode="full_repository"))
    with pytest.raises(JobError) as exc:
        m.submit("x", "read_write", folder="nifty")
    assert exc.value.code == "permission_mode_rejected"
    assert "at most 'read_only'" in str(exc.value)
    with pytest.raises(JobError) as exc:
        m.submit("x", "full_repository", folder="site")
    assert exc.value.code == "permission_mode_rejected"


def test_folder_mode_is_still_limited_by_the_server_cap(make_config, managers, dirs):
    m = managers(folder_config(make_config, dirs))  # cap is read_only; "site" allows read_write
    with pytest.raises(JobError) as exc:
        m.submit("x", "read_write", folder="site")
    assert exc.value.code == "permission_mode_rejected"


def test_writable_folder_with_a_high_enough_cap_runs(make_config, managers, dirs, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(folder_config(make_config, dirs, max_permission_mode="read_write"))
    started, result = run_job(m, "read_write", folder="site")
    assert started["permission_mode"] == "read_write" and result["status"] == "completed"
    assert os.path.samefile(json.loads(args.read_text(encoding="utf-8"))["cwd"], dirs["site"])


def test_removing_the_folder_fails_a_queued_job(make_config, managers, dirs):
    m = managers(folder_config(make_config, dirs))
    started, _ = run_job(m, folder="nifty")
    job_id = started["job_id"]
    # The folder is gone from the settings by the time a job launches.
    m.config = make_config()
    with m._lock:
        m._jobs[job_id].update(status="queued")
    m._launch(job_id)
    assert wait_for(lambda: m.get_status(job_id)["status"] == "failed", 10)
    assert m.get_result(job_id)["metadata"]["reason"] == "permission_mode_rejected"


def test_list_providers_shows_names_and_modes_not_paths(make_config, managers, dirs):
    m = managers(folder_config(make_config, dirs, max_permission_mode="read_write"))
    claude = next(p for p in m.list_providers() if p["id"] == "claude")
    assert claude["job_choices"]["folders"] == [
        {"name": "workspace", "max_permission_mode": "read_write"},
        {"name": "nifty", "max_permission_mode": "read_only"},
        {"name": "site", "max_permission_mode": "read_write"},
    ]
    assert str(dirs["nifty"]) not in json.dumps(claude)


# ---------------------------------------------------------------- settings, launcher, health

def test_profile_env_resolves_each_path_against_the_root(tmp_path):
    values = {"root": str(tmp_path), "workspace": "ws", "folders": ["nifty|read_only|n", "site|read_write|s"]}
    env = settings.profile_env(values)
    assert env[cfg.ENV_FOLDERS] == os.pathsep.join(
        [f"nifty|read_only|{tmp_path / 'n'}", f"site|read_write|{tmp_path / 's'}"])


@pytest.mark.parametrize("bad", ["nifty|read_only", "nifty|admin|/x", "|read_only|/x", "nifty|read_only|"])
def test_settings_refuse_malformed_entries(bad):
    values, errors = settings.normalize_profile({"folders": [bad]})
    assert "folders" in errors and not values


def test_settings_round_trip(tmp_path):
    path = tmp_path / "taskweave.toml"
    settings.write_profiles(path, {"p": {"workspace": str(tmp_path), "folders": ["nifty|read_only|" + str(tmp_path)]}})
    assert settings.read_profiles(path)["p"]["folders"] == ["nifty|read_only|" + str(tmp_path)]


def test_launcher_carries_folders_and_data_dirs():
    text = tunnel_setup.launcher_text(
        taskweave_exe="C:/x/taskweave.exe", workspace="C:/ws", jobs_dir="C:/jobs",
        data_dirs="C:/data", folders="nifty|read_only|F:/Nifty")
    assert 'set "TASKWEAVE_DATA_DIRS=C:/data"' in text
    assert 'set "TASKWEAVE_FOLDERS=nifty|read_only|F:/Nifty"' in text
    plain = tunnel_setup.launcher_text(taskweave_exe="C:/x/taskweave.exe", workspace="C:/ws", jobs_dir="C:/jobs")
    assert "TASKWEAVE_FOLDERS" not in plain and "TASKWEAVE_DATA_DIRS" not in plain


def test_health_lists_the_folders(env, dirs):
    env[cfg.ENV_FOLDERS] = entries(("nifty", "read_only", dirs["nifty"]))
    report = health.run_checks(env, kind="environment")
    check = next(c for c in report["checks"] if c["id"] == "folders")
    assert check["status"] == "ok" and "nifty" in check["details"][0] and "read_only" in check["details"][0]


# ---------------------------------------------------------------- defaults (a client that sends only a prompt)

def default_env(env, dirs, **extra):
    env[cfg.ENV_FOLDERS] = entries(("nifty", "full_repository", dirs["nifty"]), ("site", "read_only", dirs["site"]))
    env[cfg.ENV_MAX_PERMISSION_MODE] = "full_repository"
    env.update(extra)
    return env


def test_the_defaults_are_read_only_in_the_workspace(env):
    config = load_config(env)
    assert (config.default_permission_mode, config.default_folder) == ("read_only", "workspace")


def test_a_default_folder_and_mode_are_loaded(env, dirs):
    config = load_config(default_env(env, dirs, TASKWEAVE_DEFAULT_FOLDER="nifty",
                                     TASKWEAVE_DEFAULT_PERMISSION_MODE="full_repository"))
    assert (config.default_permission_mode, config.default_folder) == ("full_repository", "nifty")


@pytest.mark.parametrize("extra, expected", [
    ({"TASKWEAVE_DEFAULT_FOLDER": "nope"}, "must name a working folder you listed"),
    ({"TASKWEAVE_DEFAULT_PERMISSION_MODE": "admin"}, "must be one of"),
    ({"TASKWEAVE_MAX_PERMISSION_MODE": "read_write", "TASKWEAVE_DEFAULT_PERMISSION_MODE": "full_repository"},
     "above the permission cap"),
    ({"TASKWEAVE_DEFAULT_FOLDER": "site", "TASKWEAVE_DEFAULT_PERMISSION_MODE": "read_write"},
     "allows at most read_only"),
])
def test_a_default_that_could_never_run_is_refused_at_start(env, dirs, extra, expected):
    assert any(expected in p for p in problems(default_env(env, dirs, **extra)))


def test_a_client_that_sends_only_a_prompt_gets_the_default_folder_and_mode(make_config, dirs, managers):
    config = make_config(
        folders=(NamedFolder("nifty", dirs["nifty"].resolve(), "full_repository"),),
        max_permission_mode="full_repository", default_folder="nifty", default_permission_mode="full_repository")
    started, result = run_job(managers(config), mode=None)
    assert started["folder"] == "nifty" and started["permission_mode"] == "full_repository"
    assert result["status"] == "completed"


def test_what_the_client_asks_for_beats_the_default(make_config, dirs, managers):
    config = make_config(
        folders=(NamedFolder("nifty", dirs["nifty"].resolve(), "full_repository"),),
        max_permission_mode="full_repository", default_folder="nifty", default_permission_mode="full_repository")
    started, _ = run_job(managers(config), mode="read_only", folder="workspace")
    assert started["folder"] == "workspace" and started["permission_mode"] == "read_only"


def test_the_launcher_carries_the_defaults(tmp_path):
    text = tunnel_setup.launcher_text(
        taskweave_exe="C:/tw/taskweave.exe", workspace="C:/w", jobs_dir="C:/j",
        folders="nifty|full_repository|F:/Nifty", max_permission_mode="full_repository",
        default_permission_mode="full_repository", default_folder="nifty")
    assert 'set "TASKWEAVE_DEFAULT_PERMISSION_MODE=full_repository"' in text
    assert 'set "TASKWEAVE_DEFAULT_FOLDER=nifty"' in text
    plain = tunnel_setup.launcher_text(taskweave_exe="C:/tw/taskweave.exe", workspace="C:/w", jobs_dir="C:/j")
    assert "TASKWEAVE_DEFAULT_" not in plain
    with pytest.raises(tunnel_setup.LauncherError):
        tunnel_setup.launcher_text(taskweave_exe="C:/tw/taskweave.exe", workspace="C:/w", jobs_dir="C:/j",
                                   default_folder="bad name")


def test_the_settings_page_offers_both_defaults_and_validates_them(env, dirs):
    keys = {f.key for f in settings.fields()}
    assert {"default_permission_mode", "default_folder"} <= keys
    values = {"workspace": env["TASKWEAVE_WORKSPACE"], "jobs_dir": env["TASKWEAVE_JOBS_DIR"],
              "claude_bin": env["TASKWEAVE_CLAUDE_BIN"], "default_folder": "nope"}
    assert "default_folder" in settings.validate_profile(values)


# ---------------------------------------------------------------- a launcher that no longer matches the saved settings

SAVED = {"TASKWEAVE_WORKSPACE": "C:/w", "TASKWEAVE_FOLDERS": "nifty|full_repository|F:/Nifty",
         "TASKWEAVE_DATA_DIRS": "F:/Logs", "TASKWEAVE_MAX_PERMISSION_MODE": "full_repository",
         "TASKWEAVE_DEFAULT_FOLDER": "nifty", "TASKWEAVE_DEFAULT_PERMISSION_MODE": "full_repository"}


def written(**kw):
    args = dict(taskweave_exe="C:/tw/taskweave.exe", workspace="C:/w", jobs_dir="C:/j",
                folders=SAVED["TASKWEAVE_FOLDERS"],
                data_dirs=SAVED["TASKWEAVE_DATA_DIRS"], max_permission_mode="full_repository",
                default_folder="nifty", default_permission_mode="full_repository")
    return tunnel_setup.launcher_text(**{**args, **kw})


def test_a_launcher_written_from_the_saved_settings_has_no_drift():
    assert tunnel_setup.launcher_drift(written(), SAVED) == []


def test_a_launcher_from_before_the_folder_was_added_is_reported():
    old = written(folders=None, max_permission_mode="read_only", default_folder=None, default_permission_mode=None)
    drift = tunnel_setup.launcher_drift(old, SAVED)
    assert any("working folders" in d for d in drift) and any("permission cap" in d for d in drift)
    assert any("default working folder" in d for d in drift)


def test_slashes_and_case_do_not_count_as_drift():
    assert tunnel_setup.launcher_drift(written(folders=r"nifty|full_repository|f:\Nifty"), SAVED) == []


def test_the_profile_launcher_never_drifts():
    text = tunnel_setup.launcher_text(taskweave_exe="C:/tw/taskweave.exe", profile="p", config_path="C:/c/s.toml",
                                      variant="profile")
    assert tunnel_setup.launcher_drift(text, SAVED) == []
