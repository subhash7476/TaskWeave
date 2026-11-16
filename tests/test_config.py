import sys

import pytest

from taskweave_mcp.config import ConfigError, load_config


@pytest.fixture
def env(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return {
        "TASKWEAVE_WORKSPACE": str(ws),
        "TASKWEAVE_CLAUDE_BIN": sys.executable,
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
    }


def test_defaults(env):
    cfg = load_config(env)
    assert cfg.max_concurrent == 1
    assert cfg.job_timeout_seconds == 1800
    assert cfg.max_permission_mode == "read_only"
    assert cfg.warnings == ()
    assert cfg.allow_web is False
    assert cfg.pass_env == ()
    assert cfg.auth_token is None
    assert cfg.retention_days == 14
    assert cfg.provider == "claude"
    assert cfg.max_stdout_bytes == 10_000_000
    assert cfg.max_stderr_bytes == 1_000_000
    assert cfg.max_artifacts == 50
    assert cfg.max_inline_artifact_bytes == 1_000_000
    assert cfg.max_inline_artifact_response_bytes == 2_000_000
    assert cfg.max_attachments == 10
    assert cfg.workspace.is_dir()


def test_workspace_required():
    with pytest.raises(ConfigError) as e:
        load_config({"TASKWEAVE_CLAUDE_BIN": sys.executable})
    assert "TASKWEAVE_WORKSPACE is required" in str(e.value)


def test_workspace_missing(env, tmp_path):
    env["TASKWEAVE_WORKSPACE"] = str(tmp_path / "nope")
    with pytest.raises(ConfigError, match="does not exist"):
        load_config(env)


def test_workspace_is_file(env, tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    env["TASKWEAVE_WORKSPACE"] = str(f)
    with pytest.raises(ConfigError, match="not a directory"):
        load_config(env)


def test_claude_bin_missing(env):
    env["TASKWEAVE_CLAUDE_BIN"] = "definitely-not-a-real-binary-xyz"
    with pytest.raises(ConfigError, match="TASKWEAVE_CLAUDE_BIN"):
        load_config(env)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only shim handling")
def test_cmd_shim_rejected_on_windows(env, tmp_path):
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\r\n")
    env["TASKWEAVE_CLAUDE_BIN"] = str(shim)
    with pytest.raises(ConfigError, match="cmd.exe"):
        load_config(env)


def test_claude_not_on_path(env, monkeypatch):
    del env["TASKWEAVE_CLAUDE_BIN"]
    monkeypatch.setattr("shutil.which", lambda *_a, **_k: None)
    with pytest.raises(ConfigError, match="not found on PATH"):
        load_config(env)


def test_all_problems_reported_together(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_config({"TASKWEAVE_CLAUDE_BIN": "nope-xyz", "TASKWEAVE_MAX_CONCURRENT": "zero"})
    assert len(e.value.problems) == 3


@pytest.mark.parametrize("name", [
    "TASKWEAVE_MAX_CONCURRENT", "TASKWEAVE_JOB_TIMEOUT_SECONDS",
])
@pytest.mark.parametrize("bad", ["abc", "0", "-3", "1.5"])
def test_bad_ints(env, name, bad):
    env[name] = bad
    with pytest.raises(ConfigError, match=name):
        load_config(env)


def test_int_overrides(env):
    env.update({"TASKWEAVE_MAX_CONCURRENT": "3", "TASKWEAVE_JOB_TIMEOUT_SECONDS": "60"})
    cfg = load_config(env)
    assert (cfg.max_concurrent, cfg.job_timeout_seconds) == (3, 60)


def test_inline_response_budget_env(env):
    env["TASKWEAVE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES"] = "4096"
    assert load_config(env).max_inline_artifact_response_bytes == 4096
    env["TASKWEAVE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES"] = "0"
    with pytest.raises(ConfigError, match="MAX_INLINE_ARTIFACT_RESPONSE_BYTES"):
        load_config(env)


@pytest.mark.parametrize("mode", ["read_only", "read_write", "full_repository"])
def test_max_permission_mode_accepted(env, mode):
    env["CLAUDE_BRIDGE_MAX_PERMISSION_MODE"] = mode
    assert load_config(env).max_permission_mode == mode


@pytest.mark.parametrize("bad", ["full", "READ_ONLY", "admin", "true"])
def test_max_permission_mode_rejected(env, bad):
    env["CLAUDE_BRIDGE_MAX_PERMISSION_MODE"] = bad
    with pytest.raises(ConfigError, match="MAX_PERMISSION_MODE"):
        load_config(env)


@pytest.mark.parametrize("raw,expected", [("true", "read_write"), ("YES", "read_write"), ("1", "read_write"),
                                          ("false", "read_only"), ("0", "read_only"), ("off", "read_only")])
def test_legacy_allow_edits_maps_to_ceiling(env, raw, expected):
    env["CLAUDE_BRIDGE_ALLOW_EDITS"] = raw
    cfg = load_config(env)
    assert cfg.max_permission_mode == expected
    assert any("CLAUDE_BRIDGE_ALLOW_EDITS" in w and "deprecated" in w.lower() for w in cfg.warnings)


def test_legacy_allow_edits_true_says_jobs_still_default_to_read_only(env):
    # The old flag made every job able to edit; now it only raises the cap. The change must be said.
    env["CLAUDE_BRIDGE_ALLOW_EDITS"] = "true"
    cfg = load_config(env)
    assert cfg.default_permission_mode == "read_only"
    assert any("TASKWEAVE_DEFAULT_PERMISSION_MODE=read_write" in w for w in cfg.warnings)
    env["TASKWEAVE_DEFAULT_PERMISSION_MODE"] = "read_write"  # the operator has chosen: nothing to explain
    cfg = load_config(env)
    assert cfg.default_permission_mode == "read_write"
    assert not any("only raises" in w for w in cfg.warnings)


def test_legacy_allow_edits_false_needs_no_default_mode_warning(env):
    env["CLAUDE_BRIDGE_ALLOW_EDITS"] = "false"
    assert not any("only raises" in w for w in load_config(env).warnings)


def test_legacy_allow_edits_never_grants_full_repository(env):
    env["CLAUDE_BRIDGE_ALLOW_EDITS"] = "true"
    assert load_config(env).max_permission_mode != "full_repository"


@pytest.mark.parametrize(
    "settings",
    [
        {"MODEL_CLI_MAX_PERMISSION_MODE": "read_only", "CLAUDE_BRIDGE_MAX_PERMISSION_MODE": "read_write"},
        {"MODEL_CLI_MAX_PERMISSION_MODE": "read_only", "CLAUDE_BRIDGE_ALLOW_EDITS": "true"},
        {"CLAUDE_BRIDGE_MAX_PERMISSION_MODE": "read_only", "MODEL_CLI_ALLOW_EDITS": "true"},
        {"CLAUDE_BRIDGE_MAX_PERMISSION_MODE": "read_only", "CLAUDE_BRIDGE_ALLOW_EDITS": "true"},
        {"MODEL_CLI_ALLOW_EDITS": "false", "CLAUDE_BRIDGE_ALLOW_EDITS": "true"},
        {"MODEL_CLI_ALLOW_EDITS": "true", "CLAUDE_BRIDGE_ALLOW_EDITS": "false"},
        {"MODEL_CLI_MAX_PERMISSION_MODE": "read_write", "MODEL_CLI_ALLOW_EDITS": "false"},
    ],
)
def test_conflicting_permission_constraints_are_rejected(env, settings):
    env.update(settings)
    with pytest.raises(ConfigError) as exc:
        load_config(env)

    message = str(exc.value)
    conflict_line = next(
        line for line in message.splitlines()
        if "Permission settings conflict:" in line
    )
    assert "read_only" in conflict_line
    assert "read_write" in conflict_line
    for name in settings:
        assert name in conflict_line


@pytest.mark.parametrize(
    "settings,expected",
    [
        ({"MODEL_CLI_MAX_PERMISSION_MODE": "read_only"}, "read_only"),
        ({"MODEL_CLI_MAX_PERMISSION_MODE": "read_write"}, "read_write"),
        ({"MODEL_CLI_ALLOW_EDITS": "true"}, "read_write"),
        ({"MODEL_CLI_ALLOW_EDITS": "false"}, "read_only"),
        (
            {
                "MODEL_CLI_MAX_PERMISSION_MODE": "read_only",
                "CLAUDE_BRIDGE_MAX_PERMISSION_MODE": "read_only",
            },
            "read_only",
        ),
        (
            {
                "MODEL_CLI_MAX_PERMISSION_MODE": "read_write",
                "CLAUDE_BRIDGE_ALLOW_EDITS": "true",
            },
            "read_write",
        ),
    ],
)
def test_consistent_permission_constraints_are_accepted(env, settings, expected):
    env.update(settings)
    cfg = load_config(env)
    assert cfg.max_permission_mode == expected
    deprecated = {
        "MODEL_CLI_MAX_PERMISSION_MODE", "CLAUDE_BRIDGE_MAX_PERMISSION_MODE",
        "MODEL_CLI_ALLOW_EDITS", "CLAUDE_BRIDGE_ALLOW_EDITS",
    }
    for name in settings.keys() & deprecated:
        assert any(name in warning and "deprecated" in warning.lower() for warning in cfg.warnings)


@pytest.mark.parametrize(
    "name,value",
    [
        ("MODEL_CLI_MAX_PERMISSION_MODE", "read_only"),
        ("CLAUDE_BRIDGE_MAX_PERMISSION_MODE", "read_only"),
        ("CLAUDE_BRIDGE_ALLOW_EDITS", "false"),
        ("MODEL_CLI_ALLOW_EDITS", "false"),
    ],
)
def test_explicit_deprecated_permission_settings_warn(env, name, value):
    env[name] = value
    cfg = load_config(env)
    assert any(name in warning and "deprecated" in warning.lower() for warning in cfg.warnings)


@pytest.mark.parametrize(
    "name",
    [
        "MODEL_CLI_MAX_PERMISSION_MODE",
        "CLAUDE_BRIDGE_MAX_PERMISSION_MODE",
        "MODEL_CLI_ALLOW_EDITS",
        "CLAUDE_BRIDGE_ALLOW_EDITS",
    ],
)
@pytest.mark.parametrize("value", ["", "   "])
def test_explicit_empty_permission_settings_are_rejected(env, name, value):
    env[name] = value
    with pytest.raises(ConfigError):
        load_config(env)


@pytest.mark.parametrize(
    "name",
    [
        "MODEL_CLI_MAX_PERMISSION_MODE",
        "CLAUDE_BRIDGE_MAX_PERMISSION_MODE",
        "MODEL_CLI_ALLOW_EDITS",
        "CLAUDE_BRIDGE_ALLOW_EDITS",
    ],
)
def test_invalid_permission_value_is_not_echoed_in_error(env, name):
    secret_value = "permission-secret-must-not-leak"
    env[name] = secret_value

    with pytest.raises(ConfigError) as exc:
        load_config(env)

    assert name in str(exc.value)
    assert secret_value not in str(exc.value)


@pytest.mark.parametrize(
    "name",
    [
        "MODEL_CLI_MAX_PERMISSION_MODE",
        "CLAUDE_BRIDGE_MAX_PERMISSION_MODE",
        "MODEL_CLI_ALLOW_EDITS",
        "CLAUDE_BRIDGE_ALLOW_EDITS",
    ],
)
@pytest.mark.parametrize("raw_value", [None, 7, True, b"non-string-secret"])
def test_non_string_permission_values_are_rejected_safely(env, name, raw_value):
    env[name] = raw_value

    with pytest.raises(ConfigError) as exc:
        load_config(env)

    message = str(exc.value)
    assert f"{name} must be a string." in message
    assert "non-string-secret" not in message


@pytest.mark.parametrize(
    "name,value",
    [
        ("CLAUDE_BRIDGE_MAX_PERMISSION_MODE", "invalid-mode"),
        ("MODEL_CLI_ALLOW_EDITS", "invalid-boolean"),
        ("CLAUDE_BRIDGE_ALLOW_EDITS", "invalid-boolean"),
    ],
)
def test_deprecation_warnings_are_preserved_on_config_error(env, name, value):
    env[name] = value

    with pytest.raises(ConfigError) as exc:
        load_config(env)

    assert any(name in warning and "deprecated" in warning.lower()
               for warning in exc.value.warnings)
    assert "deprecated" in str(exc.value).lower()
    assert value not in str(exc.value)


def test_allow_edits_garbage_rejected(env):
    env["CLAUDE_BRIDGE_ALLOW_EDITS"] = "maybe"
    with pytest.raises(ConfigError, match="ALLOW_EDITS"):
        load_config(env)


def test_web_and_pass_env_options(env):
    env.update({"TASKWEAVE_ALLOW_WEB": "true", "TASKWEAVE_PASS_ENV": "AWS_PROFILE, AWS_REGION ,"})
    cfg = load_config(env)
    assert cfg.allow_web is True and cfg.pass_env == ("AWS_PROFILE", "AWS_REGION")


def test_token_never_in_repr_or_errors(env):
    env["TASKWEAVE_AUTH_TOKEN"] = "s3cret-token-value"
    cfg = load_config(env)
    assert "s3cret" not in repr(cfg)
    assert "s3cret" not in str(cfg)
    env["TASKWEAVE_MAX_CONCURRENT"] = "bad"
    with pytest.raises(ConfigError) as e:
        load_config(env)
    assert "s3cret" not in str(e.value)


def test_jobs_dir_inside_workspace_rejected(env):
    env["TASKWEAVE_JOBS_DIR"] = str(__import__("pathlib").Path(env["TASKWEAVE_WORKSPACE"]) / "jobs")
    with pytest.raises(ConfigError, match="must not be inside"):
        load_config(env)


def test_jobs_dir_nested_inside_workspace_rejected(env):
    env["TASKWEAVE_JOBS_DIR"] = str(
        __import__("pathlib").Path(env["TASKWEAVE_WORKSPACE"]) / "a" / "b" / "jobs"
    )
    with pytest.raises(ConfigError, match="must not be inside"):
        load_config(env)


def test_jobs_dir_equal_to_workspace_rejected(env):
    env["TASKWEAVE_JOBS_DIR"] = env["TASKWEAVE_WORKSPACE"]
    with pytest.raises(ConfigError, match="must not be inside"):
        load_config(env)


def test_jobs_dir_outside_workspace_accepted(env, tmp_path):
    env["TASKWEAVE_JOBS_DIR"] = str(tmp_path / "separate" / "jobs")
    cfg = load_config(env)
    assert cfg.jobs_dir == (tmp_path / "separate" / "jobs").resolve()


def test_jobs_dir_dotdot_resolving_outside_is_accepted(env, tmp_path):
    ws = __import__("pathlib").Path(env["TASKWEAVE_WORKSPACE"])
    env["TASKWEAVE_JOBS_DIR"] = str(ws / ".." / "jobs")
    assert load_config(env).jobs_dir == (tmp_path / "jobs").resolve()


def test_jobs_dir_symlink_inside_workspace_is_rejected(env, tmp_path):
    import os

    ws = __import__("pathlib").Path(env["TASKWEAVE_WORKSPACE"])
    target = ws / "nested"
    target.mkdir()
    link = tmp_path / "job-link"
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation is not available: {exc}")
    env["TASKWEAVE_JOBS_DIR"] = str(link)
    with pytest.raises(ConfigError, match="must not be inside"):
        load_config(env)


def test_provider_defaults_to_claude(env):
    assert load_config(env).provider == "claude"
    env["TASKWEAVE_PROVIDER"] = "claude"
    assert load_config(env).provider == "claude"


def test_unknown_provider_rejected(env):
    env["TASKWEAVE_PROVIDER"] = "nosuchcli"
    with pytest.raises(ConfigError, match="must name a known provider"):
        load_config(env)


def test_default_jobs_dir_used(env, tmp_path, monkeypatch):
    # Hermetic: do not depend on which data folders exist on the machine running the tests.
    monkeypatch.setattr(
        "taskweave_mcp.config.user_data_dir",
        lambda name, appauthor=False: str(tmp_path / "data" / name),
    )
    del env["TASKWEAVE_JOBS_DIR"]
    assert load_config(env).jobs_dir == (tmp_path / "data" / "taskweave" / "jobs").resolve()
