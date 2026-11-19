import argparse
import json

import pytest
from conftest import wait_for

from taskweave_mcp import __main__ as cli
from taskweave_mcp import settings
from taskweave_mcp.config import ConfigError, load_config
from taskweave_mcp.jobs import JobError, JobManager


@pytest.fixture
def setup(tmp_path, fake_bin, workspace):
    """A settings file path plus values for a valid profile."""
    path = tmp_path / "conf" / "taskweave.toml"
    values = {"root": str(tmp_path), "workspace": "workspace", "jobs_dir": "jobs-a", "claude_bin": fake_bin}
    return path, values


# ---------------------------------------------------------------- file format

def test_round_trip_keeps_windows_paths_and_types(tmp_path):
    path = tmp_path / "s.toml"
    profiles = {"nifty": {"root": "G:\\TaskWeave", "workspace": "G:\\Nifty", "allow_web": False,
                          "max_concurrent": 2, "max_cost_usd": 1.5, "models": ["claude-opus-5-5", "claude-sonnet-5-5"],
                          "efforts": ["low", "high"], "default_effort": "high"}}
    settings.write_profiles(path, profiles)
    assert settings.read_profiles(path) == profiles
    assert path.read_text(encoding="utf-8").startswith("# TaskWeave settings.")
    settings.write_profiles(path, {})
    assert (tmp_path / "s.toml.bak").exists() and settings.read_profiles(path) == {}


@pytest.mark.parametrize("text, message", [
    ("not = [valid", "not valid TOML"),
    ('[other]\nx = 1\n', "may only contain [profiles.<name>]"),
    ('[profiles."bad name"]\nworkspace = "x"\n', "invalid profile"),
    ('[profiles.a]\nunknown = 1\n', "unknown is not a known setting"),
    ('[profiles.a]\nmax_concurrent = "two"\n', "Jobs at a time must be a whole number"),
    ('[profiles.a]\nefforts = ["huge"]\n', "may only contain low"),
    ('[profiles.a]\nmax_permission_mode = "root"\n', "must be one of read_only"),
])
def test_bad_files_are_rejected_clearly(tmp_path, text, message):
    path = tmp_path / "s.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(settings.SettingsError, match=message.replace("[", r"\[").replace(".", r"\.")):
        settings.read_profiles(path)


def test_missing_file_has_no_profiles(tmp_path):
    assert settings.read_profiles(tmp_path / "none.toml") == {}


def test_profile_env_resolves_relative_paths_against_root(tmp_path):
    env = settings.profile_env({"root": str(tmp_path), "workspace": "ws", "jobs_dir": str(tmp_path / "abs"),
                                "allow_web": True, "models": ["a", "b"], "max_cost_usd": 2.0})
    assert env["TASKWEAVE_WORKSPACE"] == str(tmp_path / "ws")
    assert env["TASKWEAVE_JOBS_DIR"] == str(tmp_path / "abs")
    assert env["TASKWEAVE_ALLOW_WEB"] == "true" and env["TASKWEAVE_MODELS"] == "a,b"
    assert env["TASKWEAVE_MAX_COST_USD"] == "2.0" and "root" not in json.dumps(list(env))


def test_environment_overrides_the_profile(setup, tmp_path):
    path, values = setup
    settings.write_profiles(path, {"a": values})
    other = tmp_path / "other-ws"
    other.mkdir()
    merged = settings.environment_for(path, "a", {"TASKWEAVE_WORKSPACE": str(other)})
    assert merged["TASKWEAVE_WORKSPACE"] == str(other)
    with pytest.raises(settings.SettingsError, match="'missing' was not found .*profiles: a"):
        settings.environment_for(path, "missing", {})


def test_validation_uses_the_server_rules_and_names_the_field(setup, tmp_path):
    _, values = setup
    assert settings.validate_profile(values) == {}
    errors = settings.validate_profile({**values, "workspace": "nope"})
    assert "Workspace does not exist" in errors["workspace"]
    inside = settings.validate_profile({**values, "jobs_dir": str(tmp_path / "workspace" / "jobs")})
    assert "must not be inside" in inside["jobs_dir"]
    policy = settings.validate_profile({**values, "models": ["claude-opus-5-5"], "default_model": "claude-haiku-5-5"})
    assert "Default model must be one of" in policy["default_model"]
    assert "workspace" in settings.validate_profile({k: v for k, v in values.items() if k != "workspace"})


# ---------------------------------------------------------------- server start-up

def args(**kw):
    return argparse.Namespace(profile=kw.get("profile"), config=kw.get("config"))


def test_server_starts_from_a_profile(setup, monkeypatch, tmp_path):
    path, values = setup
    settings.write_profiles(path, {"a": {**values, "max_concurrent": 3, "default_effort": "high"}})
    for name in ("TASKWEAVE_WORKSPACE", "TASKWEAVE_JOBS_DIR", "TASKWEAVE_PROFILE", "TASKWEAVE_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    config = cli.load(args(profile="a", config=str(path)))
    assert config.workspace == (tmp_path / "workspace").resolve()
    assert config.jobs_dir == (tmp_path / "jobs-a").resolve()
    assert config.max_concurrent == 3 and config.default_effort == "high"
    assert config.settings_path == path and config.profile == "a"
    monkeypatch.setenv("TASKWEAVE_PROFILE", "a")
    monkeypatch.setenv("TASKWEAVE_CONFIG", str(path))
    assert cli.load(args()).profile == "a"
    with pytest.raises(ConfigError, match="was not found"):
        cli.load(args(profile="zzz", config=str(path)))


def test_policy_settings_are_validated(workspace, fake_bin):
    base = {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin}
    cfg = load_config({**base, "TASKWEAVE_MODELS": "claude-opus-5-5, claude-sonnet-5-5",
                       "TASKWEAVE_EFFORTS": "LOW,high", "TASKWEAVE_DEFAULT_EFFORT": "High",
                       "TASKWEAVE_MAX_COST_USD": "2.5", "TASKWEAVE_FALLBACK_MODEL": "claude-sonnet-5-5"})
    assert cfg.models == ("claude-opus-5-5", "claude-sonnet-5-5") and cfg.efforts == ("low", "high")
    assert cfg.default_effort == "high" and cfg.max_cost_usd == 2.5
    for bad, message in [({"TASKWEAVE_EFFORTS": "turbo"}, "may only contain"),
                         ({"TASKWEAVE_DEFAULT_EFFORT": "medium", "TASKWEAVE_EFFORTS": "low"},
                          "must be one of TASKWEAVE_EFFORTS"),
                         ({"TASKWEAVE_MAX_COST_USD": "-1"}, "more than 0"),
                         ({"TASKWEAVE_MAX_COST_USD": "lots"}, "number of US dollars")]:
        with pytest.raises(ConfigError, match=message):
            load_config({**base, **bad})


# ---------------------------------------------------------------- per-job model and effort

@pytest.fixture
def managers():
    made = []

    def make(cfg):
        m = JobManager(cfg, poll_interval=0.05)
        made.append(m)
        return m

    yield make
    for m in made:
        m.close()


def argv_of(m, job_id, args_file):
    assert wait_for(lambda: m.get_status(job_id)["status"] == "completed")
    return json.loads(args_file.read_text(encoding="utf-8"))["argv"]


def test_model_and_effort_choices_follow_the_policy(make_config, managers, monkeypatch, tmp_path):
    args_file = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args_file))
    m = managers(make_config(models=("claude-opus-5-5", "claude-sonnet-5-5"), efforts=("low", "high"),
                             default_effort="low", max_cost_usd=1.25, fallback_model="claude-sonnet-5-5"))
    job = m.submit("x")  # no default model: the first allowed one is used
    assert job["model"] == "claude-opus-5-5" and job["effort"] == "low" and job["max_cost_usd"] == 1.25
    argv = argv_of(m, job["job_id"], args_file)
    for flag, value in (("--model", "claude-opus-5-5"), ("--effort", "low"),
                        ("--max-budget-usd", "1.25"), ("--fallback-model", "claude-sonnet-5-5")):
        assert argv[argv.index(flag) + 1] == value
    chosen = m.submit("y", model="claude-sonnet-5-5", effort="HIGH")
    assert chosen["model"] == "claude-sonnet-5-5" and chosen["effort"] == "high"
    assert m.get_result(chosen["job_id"])["effort"] == "high"
    with pytest.raises(JobError, match="Model 'claude-haiku-5-5' is not allowed here"):
        m.submit("z", model="claude-haiku-5-5")
    with pytest.raises(JobError, match="Effort 'max' is not allowed here"):
        m.submit("z", effort="max")
    with pytest.raises(JobError, match="effort must be one of"):
        m.submit("z", effort="turbo")
    choices = m.list_providers()[0]["job_choices"]
    assert choices["models"] == ["claude-opus-5-5", "claude-sonnet-5-5"] and choices["efforts"] == ["low", "high"]


def test_no_policy_keeps_the_cli_defaults(make_config, managers, monkeypatch, tmp_path):
    args_file = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(args_file))
    m = managers(make_config())
    job = m.submit("x")
    assert job["model"] is None and job["effort"] is None
    argv = argv_of(m, job["job_id"], args_file)
    assert not {"--model", "--effort", "--max-budget-usd", "--fallback-model"} & set(argv)
    assert m.submit("y", model="anything-goes")["model"] == "anything-goes"


def test_policy_changes_apply_to_the_next_job_without_restart(setup, managers, make_config, tmp_path):
    path, values = setup
    settings.write_profiles(path, {"a": {**values, "default_effort": "low"}})
    m = managers(make_config(settings_path=path, profile="a", default_effort="medium"))
    assert m.submit("x")["effort"] == "low"  # the file wins over the startup value
    settings.write_profiles(path, {"a": {**values, "default_effort": "high", "models": ["claude-opus-5-5"]}})
    job = m.submit("y")
    assert job["effort"] == "high" and job["model"] == "claude-opus-5-5"
    path.write_text("broken = [", encoding="utf-8")  # a broken file keeps the startup values
    assert m.submit("z")["effort"] == "medium"


def test_a_setting_that_needs_no_restart_is_really_re_read_before_each_job():
    """restart=False promises the next job sees a change. Only two things re-read a profile: the live folder
    settings and the model policy. The budgets claimed it too, but jobs.py reads them from the startup config.
    """
    from taskweave_mcp import config as cfg

    live = set(cfg.LIVE_FOLDER_ENVS)
    policy = set(settings.CLAUDE_FIELD_KEYS) - {"claude_bin"}
    wrong = [f.key for f in settings.FIELDS if not f.restart and f.env not in live and f.key not in policy]
    assert wrong == []


def test_provider_labels_never_say_cli_twice():
    """A display name like "Codex CLI" already ends in CLI ("Codex CLI CLI" was shown before)."""
    from taskweave_mcp.providers import catalog

    for provider_id in catalog.ids():
        if provider_id == "claude":
            continue
        for field in settings.provider_fields(provider_id):
            assert "CLI CLI" not in f"{field.label} {field.help}", (provider_id, field.key)
