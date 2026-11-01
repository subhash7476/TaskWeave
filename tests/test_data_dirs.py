"""Read-only data folders: configuration, the Claude flags, jobs, settings profiles and Health.

A data folder is passed to the CLI only for read_only jobs on a provider that advertises
read_only_data_dirs. Live CLI evidence for the flags is in docs/permission-modes.md.
"""

import json
import os
from pathlib import Path

import pytest

from taskweave_mcp import config as cfg
from taskweave_mcp import health, runner, settings
from taskweave_mcp.config import ConfigError, ProviderSettings, load_config
from taskweave_mcp.jobs import JobManager
from taskweave_mcp.providers import catalog
from taskweave_mcp.providers.base import JobRequest, ProviderError
from taskweave_mcp.viewer import summarize
from conftest import FAKE, wait_for
from echo_provider import EchoProvider

ECHO_STUB = Path(__file__).parent / "fake_echo_cli.py"


@pytest.fixture
def folders(tmp_path):
    out = []
    for name in ("prices", "filings"):
        d = tmp_path / "data" / name
        d.mkdir(parents=True)
        (d / "a.csv").write_text("x\n", encoding="utf-8")
        out.append(d)
    return out


@pytest.fixture
def env(tmp_path, workspace):
    return {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": str(FAKE),
            "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"), "PATH": os.environ.get("PATH", "")}


def joined(*paths) -> str:
    return os.pathsep.join(str(p) for p in paths)


def problems(env) -> list[str]:
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    return exc.value.problems


# ---------------------------------------------------------------- configuration

def test_no_data_folders_by_default(env):
    assert load_config(env).data_dirs == ()


def test_folders_are_resolved_and_deduplicated(env, folders):
    env[cfg.ENV_DATA_DIRS] = joined(folders[0], folders[1], folders[0]) + os.pathsep
    assert load_config(env).data_dirs == (folders[0].resolve(), folders[1].resolve())


def test_relative_folder_is_refused(env):
    assert any("must be absolute" in p for p in problems({**env, cfg.ENV_DATA_DIRS: "data"}))


def test_missing_folder_is_refused(env, tmp_path):
    found = problems({**env, cfg.ENV_DATA_DIRS: str(tmp_path / "gone")})
    assert found == [f"{cfg.ENV_DATA_DIRS}: folder does not exist: {tmp_path / 'gone'}"]


def test_a_file_is_not_a_folder(env, tmp_path):
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    assert any("not a directory" in p for p in problems({**env, cfg.ENV_DATA_DIRS: str(f)}))


def test_folder_holding_the_jobs_folder_is_refused(env, tmp_path):
    # tmp_path holds the jobs folder: a job could read other jobs' prompts and reports.
    assert any("overlaps TASKWEAVE_JOBS_DIR" in p for p in problems({**env, cfg.ENV_DATA_DIRS: str(tmp_path)}))


def test_folder_inside_the_jobs_folder_is_refused(env, tmp_path):
    inner = tmp_path / "jobs" / "x"
    inner.mkdir(parents=True)
    assert any("overlaps" in p for p in problems({**env, cfg.ENV_DATA_DIRS: str(inner)}))


def test_folder_inside_the_workspace_is_ignored_with_a_warning(env, workspace):
    (workspace / "sub").mkdir()
    config = load_config({**env, cfg.ENV_DATA_DIRS: str(workspace / "sub")})
    assert config.data_dirs == ()
    assert any("can already read it" in w for w in config.warnings)


def test_empty_setting_is_an_error(env):
    assert any("is set but empty" in p for p in problems({**env, cfg.ENV_DATA_DIRS: " "}))


def test_too_many_folders(env, folders, monkeypatch):
    monkeypatch.setattr(cfg, "MAX_DATA_DIRS", 1)
    assert any("at most 1" in p for p in problems({**env, cfg.ENV_DATA_DIRS: joined(*folders)}))


def test_there_is_no_legacy_name(env, folders):
    assert load_config({**env, "CLAUDE_BRIDGE_DATA_DIRS": str(folders[0])}).data_dirs == ()


# ---------------------------------------------------------------- Claude flags and prompt

def request(mode="read_only", data_dirs=()):
    return JobRequest(prompt="Summarise", permission_mode=mode, provider_id="claude", data_dirs=tuple(data_dirs))


def test_claude_adds_each_folder_with_the_equals_form(make_config, folders):
    config = make_config(data_dirs=tuple(folders))
    launch = catalog.create("claude").build_launch(request(data_dirs=folders), config)
    assert [a for a in launch.argv if a.startswith("--add-dir")] == [f"--add-dir={f}" for f in folders]
    assert "--add-dir" not in launch.argv  # never the bare, multi-value form
    prompt = launch.argv[launch.argv.index("-p") + 1]
    assert "these read-only data folders" in prompt
    assert all(f"  - {f}\n" in prompt for f in folders)


def test_claude_without_folders_is_unchanged(make_config):
    launch = catalog.create("claude").build_launch(request(), make_config())
    assert not any(a.startswith("--add-dir") for a in launch.argv)
    assert "Work only inside the current working directory; do not inspect" in launch.argv[launch.argv.index("-p") + 1]


@pytest.mark.parametrize("mode", ["read_write", "full_repository"])
def test_claude_refuses_folders_outside_read_only(make_config, folders, mode):
    with pytest.raises(ProviderError) as exc:
        catalog.create("claude").validate(request(mode, folders), make_config(max_permission_mode="full_repository"))
    assert exc.value.code == "permission_mode_rejected"


def test_claude_advertises_the_capability():
    assert catalog.create("claude").descriptor().as_dict()["capabilities"]["read_only_data_dirs"] is True


# ---------------------------------------------------------------- jobs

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


def test_read_only_job_gets_the_folders(make_config, managers, folders, monkeypatch, tmp_path):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(make_config(data_dirs=tuple(folders)))
    started, result = run_job(m)
    assert started["data_folders"] == ["prices", "filings"]
    assert result["status"] == "completed"
    argv = json.loads(args.read_text(encoding="utf-8"))["argv"]
    assert [a for a in argv if a.startswith("--add-dir")] == [f"--add-dir={f}" for f in folders]
    # A client sees folder names only; the full paths stay in metadata.json for the local viewer.
    assert "data_dirs" not in result["metadata"]
    assert result["metadata"]["data_folders"] == ["prices", "filings"]
    assert not any(str(f) in json.dumps(result) for f in folders)
    assert summarize(m.job_dir(started["job_id"]))["data_dirs"] == [str(f) for f in folders]


@pytest.mark.parametrize("mode", ["read_write", "full_repository"])
def test_writing_jobs_never_get_the_folders(make_config, managers, folders, monkeypatch, tmp_path, mode):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args))
    m = managers(make_config(data_dirs=tuple(folders), max_permission_mode="full_repository"))
    started, result = run_job(m, mode)
    assert started["data_folders"] == []
    assert result["status"] == "completed"
    assert not any(a.startswith("--add-dir") for a in json.loads(args.read_text(encoding="utf-8"))["argv"])
    assert result["metadata"]["data_folders"] == []


def test_provider_without_the_capability_gets_no_folders(make_config, managers, folders):
    with catalog.registered(EchoProvider):
        m = managers(make_config(data_dirs=tuple(folders), providers=("claude", "echo"),
                                 provider_settings={"echo": ProviderSettings(bin=str(ECHO_STUB))}))
        started, result = run_job(m, provider="echo")
    assert started["data_folders"] == []
    assert result["metadata"]["data_folders"] == []


# ---------------------------------------------------------------- settings profiles

def test_profile_folders_resolve_against_root(tmp_path, workspace, folders):
    values = {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs", "claude_bin": str(FAKE),
              "data_dirs": ["data/prices", str(folders[1])]}
    env = settings.profile_env(values)
    assert env[cfg.ENV_DATA_DIRS] == joined(tmp_path / "data" / "prices", folders[1])
    assert load_config(env).data_dirs == tuple(f.resolve() for f in folders)


def test_profile_round_trips_through_the_file(tmp_path, folders):
    path = tmp_path / "conf" / "taskweave.toml"
    settings.write_profiles(path, {"a": {"workspace": "w", "data_dirs": [str(f) for f in folders]}})
    assert settings.read_profiles(path)["a"]["data_dirs"] == [str(f) for f in folders]


@pytest.mark.parametrize("value, problem", [
    ("C:/data", "must be a list of folders"),
    ([f"a{os.pathsep}b"], "must not contain"),
    (["a\tb"], "control characters"),
])
def test_profile_value_checks(value, problem):
    _, errors = settings.normalize_profile({"data_dirs": value})
    assert problem in errors["data_dirs"]


def test_profile_problem_is_shown_on_the_field_with_its_label(tmp_path, workspace):
    errors = settings.validate_profile({"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs",
                                        "claude_bin": str(FAKE), "data_dirs": ["gone"]})
    assert errors["data_dirs"].startswith("Read-only data folders: folder does not exist")


# ---------------------------------------------------------------- Health

def card(env, kind="environment"):
    return {c["id"]: c for c in health.run_checks(env, kind=kind)["checks"]}["data_dirs"]


def test_health_without_folders(env):
    c = card(env)
    assert c["status"] == "ok" and c["summary"] == "None. Jobs can read only the workspace."


def test_health_lists_each_folder(env, folders):
    c = card({**env, cfg.ENV_DATA_DIRS: joined(*folders)})
    assert c["status"] == "ok"
    assert c["summary"] == "2 folders, readable by read_only jobs only."
    assert c["details"] == [f"{folders[0]} (1 item)", f"{folders[1]} (1 item)"]


def test_health_reports_a_missing_folder_on_its_own_card(env, tmp_path):
    report = health.run_checks({**env, cfg.ENV_DATA_DIRS: str(tmp_path / "gone")}, kind="environment")
    checks = {c["id"]: c for c in report["checks"]}
    assert checks["data_dirs"]["status"] == "fail"
    assert checks["data_dirs"]["summary"].startswith(f"{cfg.ENV_DATA_DIRS}: folder does not exist")
    assert checks["settings"]["details"] == []  # not repeated there
