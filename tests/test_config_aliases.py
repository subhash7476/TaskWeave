"""TASKWEAVE_* settings and the deprecated CLAUDE_BRIDGE_* / MODEL_CLI_* aliases.

Rules under test: ordinary settings prefer the canonical name; sensitive settings fail when two
names hold different values; every permission name supplied is a constraint and all must agree;
values of secrets and permission settings never appear in messages.
"""

import itertools
import re
import sys
from pathlib import Path

import pytest

from claude_research_bridge import config as config_module
from claude_research_bridge.config import ConfigError, jobs_dir_override, load_config

ROOT = Path(__file__).resolve().parents[1]

# canonical suffix -> (Config attribute, value A, value B); both values valid for the setting.
ORDINARY = {
    "MAX_CONCURRENT": ("max_concurrent", 7, 9),
    "JOB_TIMEOUT_SECONDS": ("job_timeout_seconds", 61, 91),
    "MAX_QUEUE": ("max_queue", 7, 9),
    "MAX_JOBS": ("max_jobs", 7, 9),
    "RETENTION_DAYS": ("retention_days", 7, 9),
    "MAX_PROMPT_CHARS": ("max_prompt_chars", 700, 900),
    "MAX_RESULT_CHARS": ("max_result_chars", 700, 900),
    "MAX_STDOUT_BYTES": ("max_stdout_bytes", 700, 900),
    "MAX_STDERR_BYTES": ("max_stderr_bytes", 700, 900),
    "MAX_ARTIFACTS": ("max_artifacts", 7, 9),
    "MAX_ARTIFACT_BYTES": ("max_artifact_bytes", 700, 900),
    "MAX_TOTAL_ARTIFACT_BYTES": ("max_total_artifact_bytes", 700, 900),
    "MAX_INLINE_ARTIFACT_BYTES": ("max_inline_artifact_bytes", 700, 900),
    "MAX_INLINE_ARTIFACT_RESPONSE_BYTES": ("max_inline_artifact_response_bytes", 700, 900),
    "MAX_ATTACHMENTS": ("max_attachments", 7, 9),
    "MAX_ATTACHMENT_BYTES": ("max_attachment_bytes", 700, 900),
    "MAX_TOTAL_ATTACHMENT_BYTES": ("max_total_attachment_bytes", 700, 900),
    "MAX_ATTACHMENT_FILENAME_CHARS": ("max_attachment_filename_chars", 70, 90),
}


@pytest.fixture
def env(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return {
        "TASKWEAVE_WORKSPACE": str(ws),
        "TASKWEAVE_CLAUDE_BIN": sys.executable,
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
    }


def deprecation_warnings(cfg_or_exc):
    return [w for w in cfg_or_exc.warnings if "deprecated" in w.lower()]


# ------------------------------------------------------------------ canonical names

def test_canonical_names_load_without_warnings(env):
    cfg = load_config(env)
    assert cfg.warnings == ()
    assert cfg.max_permission_mode == "read_only"


def test_legacy_names_still_load_with_warnings(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = load_config({
        "CLAUDE_BRIDGE_WORKSPACE": str(ws),
        "CLAUDE_BIN": sys.executable,
        "CLAUDE_BRIDGE_JOBS_DIR": str(tmp_path / "jobs"),
    })
    assert cfg.workspace == ws.resolve()
    warned = " ".join(cfg.warnings)
    assert "CLAUDE_BRIDGE_WORKSPACE is deprecated; use TASKWEAVE_WORKSPACE" in warned
    assert "CLAUDE_BRIDGE_JOBS_DIR is deprecated; use TASKWEAVE_JOBS_DIR" in warned


def test_claude_bin_alias_is_accepted_without_warning(env):
    del env["TASKWEAVE_CLAUDE_BIN"]
    env["CLAUDE_BIN"] = sys.executable
    cfg = load_config(env)
    assert cfg.claude_bin == str(Path(sys.executable).resolve())
    assert cfg.warnings == ()


def test_claude_bin_same_value_under_both_names_is_accepted_without_warning(env):
    env["CLAUDE_BIN"] = sys.executable
    assert load_config(env).warnings == ()


def test_claude_bin_conflict_is_rejected(env, tmp_path):
    other = tmp_path / "other-claude"
    other.write_text("")
    env["CLAUDE_BIN"] = str(other)
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert "TASKWEAVE_CLAUDE_BIN and CLAUDE_BIN are both set, to different values" in str(exc.value)


def test_missing_workspace_names_the_canonical_setting():
    with pytest.raises(ConfigError, match="TASKWEAVE_WORKSPACE is required"):
        load_config({"TASKWEAVE_CLAUDE_BIN": sys.executable})


def test_claude_not_found_message_names_the_canonical_setting(monkeypatch, env):
    del env["TASKWEAVE_CLAUDE_BIN"]
    monkeypatch.setattr("shutil.which", lambda *_a, **_k: None)
    with pytest.raises(ConfigError, match="set TASKWEAVE_CLAUDE_BIN"):
        load_config(env)


# ------------------------------------------------------------------ ordinary settings

@pytest.mark.parametrize("suffix", sorted(ORDINARY))
def test_ordinary_canonical_only(env, suffix):
    attr, a, _ = ORDINARY[suffix]
    env[f"TASKWEAVE_{suffix}"] = str(a)
    cfg = load_config(env)
    assert getattr(cfg, attr) == a
    assert cfg.warnings == ()


@pytest.mark.parametrize("suffix", sorted(ORDINARY))
def test_ordinary_legacy_only_works_and_warns(env, suffix):
    attr, _, b = ORDINARY[suffix]
    env[f"CLAUDE_BRIDGE_{suffix}"] = str(b)
    cfg = load_config(env)
    assert getattr(cfg, attr) == b
    assert cfg.warnings == (
        f"CLAUDE_BRIDGE_{suffix} is deprecated; use TASKWEAVE_{suffix} instead.",
    )


@pytest.mark.parametrize("suffix", sorted(ORDINARY))
def test_ordinary_canonical_wins_and_legacy_still_warns(env, suffix):
    attr, a, b = ORDINARY[suffix]
    env[f"TASKWEAVE_{suffix}"] = str(a)
    env[f"CLAUDE_BRIDGE_{suffix}"] = str(b)
    cfg = load_config(env)
    assert getattr(cfg, attr) == a
    assert len(deprecation_warnings(cfg)) == 1
    assert f"CLAUDE_BRIDGE_{suffix}" in cfg.warnings[0]


def test_invalid_value_error_names_the_variable_that_was_used(env):
    env["TASKWEAVE_MAX_CONCURRENT"] = "zero"
    with pytest.raises(ConfigError, match="TASKWEAVE_MAX_CONCURRENT must be an integer"):
        load_config(env)
    del env["TASKWEAVE_MAX_CONCURRENT"]
    env["CLAUDE_BRIDGE_MAX_CONCURRENT"] = "zero"
    with pytest.raises(ConfigError, match="CLAUDE_BRIDGE_MAX_CONCURRENT must be an integer"):
        load_config(env)


def test_empty_canonical_counts_as_unset(env):
    env["TASKWEAVE_MAX_CONCURRENT"] = "  "
    env["CLAUDE_BRIDGE_MAX_CONCURRENT"] = "4"
    assert load_config(env).max_concurrent == 4


# ------------------------------------------------------------------ sensitive settings

def test_workspace_conflict_is_rejected_and_paths_are_not_shown(env, tmp_path):
    other = tmp_path / "other-ws"
    other.mkdir()
    env["CLAUDE_BRIDGE_WORKSPACE"] = str(other)
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    text = str(exc.value)
    assert "TASKWEAVE_WORKSPACE and CLAUDE_BRIDGE_WORKSPACE are both set, to different values" in text
    assert "other-ws" not in text


def test_workspace_same_value_under_both_names_is_accepted_with_warning(env):
    env["CLAUDE_BRIDGE_WORKSPACE"] = env["TASKWEAVE_WORKSPACE"]
    cfg = load_config(env)
    assert len(deprecation_warnings(cfg)) == 1


def test_jobs_dir_conflict_is_rejected(env, tmp_path):
    env["CLAUDE_BRIDGE_JOBS_DIR"] = str(tmp_path / "elsewhere")
    with pytest.raises(ConfigError, match="TASKWEAVE_JOBS_DIR and CLAUDE_BRIDGE_JOBS_DIR are both set"):
        load_config(env)


def test_auth_token_conflict_is_rejected_and_values_are_not_shown(env):
    env["TASKWEAVE_AUTH_TOKEN"] = "canonical-token-aaaaaaaaaaaa"
    env["CLAUDE_BRIDGE_AUTH_TOKEN"] = "legacy-token-bbbbbbbbbbbbbb"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    text = str(exc.value)
    assert "TASKWEAVE_AUTH_TOKEN and CLAUDE_BRIDGE_AUTH_TOKEN are both set" in text
    assert "aaaaaaaa" not in text and "bbbbbbbb" not in text


def test_auth_token_equal_values_accepted_and_never_shown(env):
    env["TASKWEAVE_AUTH_TOKEN"] = "same-token-cccccccccccccc"
    env["CLAUDE_BRIDGE_AUTH_TOKEN"] = "same-token-cccccccccccccc"
    cfg = load_config(env)
    assert cfg.auth_token == "same-token-cccccccccccccc"
    assert "cccccccc" not in repr(cfg) and "cccccccc" not in str(cfg)
    assert all("cccccccc" not in w for w in cfg.warnings)


def test_legacy_auth_token_alone_is_used(env):
    env["CLAUDE_BRIDGE_AUTH_TOKEN"] = "legacy-token-dddddddddddddd"
    assert load_config(env).auth_token == "legacy-token-dddddddddddddd"


def test_pass_env_conflict_rejected_and_reordered_duplicates_accepted(env):
    env["TASKWEAVE_PASS_ENV"] = "AWS_PROFILE"
    env["CLAUDE_BRIDGE_PASS_ENV"] = "AWS_PROFILE,AWS_REGION"
    with pytest.raises(ConfigError, match="TASKWEAVE_PASS_ENV and CLAUDE_BRIDGE_PASS_ENV are both set"):
        load_config(env)
    env["TASKWEAVE_PASS_ENV"] = "aws_region, AWS_PROFILE"
    assert load_config(env).pass_env == ("aws_region", "AWS_PROFILE")


def test_allow_web_conflict_rejected_and_equivalent_spellings_accepted(env):
    env["TASKWEAVE_ALLOW_WEB"] = "true"
    env["CLAUDE_BRIDGE_ALLOW_WEB"] = "false"
    with pytest.raises(ConfigError, match="TASKWEAVE_ALLOW_WEB and CLAUDE_BRIDGE_ALLOW_WEB are both set"):
        load_config(env)
    env["CLAUDE_BRIDGE_ALLOW_WEB"] = "yes"
    assert load_config(env).allow_web is True


def test_provider_conflict_rejected(env):
    env["TASKWEAVE_PROVIDER"] = "claude"
    env["CLAUDE_BRIDGE_PROVIDER"] = "codex"
    with pytest.raises(ConfigError, match="TASKWEAVE_PROVIDER and CLAUDE_BRIDGE_PROVIDER are both set"):
        load_config(env)


def test_provider_still_only_claude(env):
    env["TASKWEAVE_PROVIDER"] = "codex"
    with pytest.raises(ConfigError, match="TASKWEAVE_PROVIDER must be 'claude'"):
        load_config(env)


def test_conflict_errors_keep_the_deprecation_warnings(env):
    env["CLAUDE_BRIDGE_ALLOW_WEB"] = "true"
    env["TASKWEAVE_ALLOW_WEB"] = "false"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert deprecation_warnings(exc.value)


# ------------------------------------------------------------------ permission settings

MODE_NAMES = ("TASKWEAVE_MAX_PERMISSION_MODE", "MODEL_CLI_MAX_PERMISSION_MODE", "CLAUDE_BRIDGE_MAX_PERMISSION_MODE")
BOOL_NAMES = ("MODEL_CLI_ALLOW_EDITS", "CLAUDE_BRIDGE_ALLOW_EDITS")
ALL_PERMISSION_NAMES = MODE_NAMES + BOOL_NAMES
MODES = ("read_only", "read_write", "full_repository")
BOOLS = {"true": "read_write", "false": "read_only"}


def assignments(name):
    if name in MODE_NAMES:
        return [(name, mode, mode) for mode in MODES]
    return [(name, raw, effective) for raw, effective in BOOLS.items()]


PAIR_CASES = [
    (first, second)
    for n1, n2 in itertools.combinations(ALL_PERMISSION_NAMES, 2)
    for first in assignments(n1)
    for second in assignments(n2)
]


def case_id(case):
    return "-".join(f"{n.split('_')[0].lower()}:{raw}" for n, raw, _ in case)


@pytest.mark.parametrize("pair", PAIR_CASES, ids=[case_id(c) for c in PAIR_CASES])
def test_permission_pair_matrix(env, pair):
    for name, raw, _ in pair:
        env[name] = raw
    modes = {effective for _, _, effective in pair}
    if len(modes) == 1:
        cfg = load_config(env)
        assert cfg.max_permission_mode == modes.pop()
        expected = {n for n, _, _ in pair if n != "TASKWEAVE_MAX_PERMISSION_MODE"}
        assert {w.split(" ")[0] for w in deprecation_warnings(cfg)} == expected
        assert all("use TASKWEAVE_MAX_PERMISSION_MODE" in w for w in deprecation_warnings(cfg))
    else:
        with pytest.raises(ConfigError) as exc:
            load_config(env)
        line = next(l for l in str(exc.value).splitlines() if "Permission settings conflict:" in l)
        for name, _, effective in pair:
            assert f"{name}={effective}" in line


@pytest.mark.parametrize("name", MODE_NAMES)
@pytest.mark.parametrize("mode", MODES)
def test_single_permission_mode_setting(env, name, mode):
    env[name] = mode
    cfg = load_config(env)
    assert cfg.max_permission_mode == mode
    assert bool(deprecation_warnings(cfg)) == (name != "TASKWEAVE_MAX_PERMISSION_MODE")


@pytest.mark.parametrize("name", BOOL_NAMES)
@pytest.mark.parametrize("raw,effective", sorted(BOOLS.items()))
def test_single_boolean_alias_never_exceeds_read_write(env, name, raw, effective):
    env[name] = raw
    cfg = load_config(env)
    assert cfg.max_permission_mode == effective
    assert cfg.max_permission_mode != "full_repository"
    assert len(deprecation_warnings(cfg)) == 1


def test_no_permission_setting_means_read_only(env):
    assert load_config(env).max_permission_mode == "read_only"


def test_all_five_names_agreeing_is_accepted(env):
    for name in MODE_NAMES:
        env[name] = "read_write"
    for name in BOOL_NAMES:
        env[name] = "true"
    cfg = load_config(env)
    assert cfg.max_permission_mode == "read_write"
    assert len(deprecation_warnings(cfg)) == 4


@pytest.mark.parametrize("outlier", ALL_PERMISSION_NAMES)
def test_one_disagreeing_name_among_five_fails(env, outlier):
    for name in MODE_NAMES:
        env[name] = "read_only"
    for name in BOOL_NAMES:
        env[name] = "false"
    env[outlier] = "full_repository" if outlier in MODE_NAMES else "true"
    with pytest.raises(ConfigError, match="Permission settings conflict"):
        load_config(env)


def test_invalid_canonical_value_fails_even_with_valid_legacy_value(env):
    env["TASKWEAVE_MAX_PERMISSION_MODE"] = "admin"
    env["MODEL_CLI_MAX_PERMISSION_MODE"] = "read_only"
    with pytest.raises(ConfigError, match="TASKWEAVE_MAX_PERMISSION_MODE must be one of"):
        load_config(env)


@pytest.mark.parametrize("value", ["", "   "])
@pytest.mark.parametrize("name", ALL_PERMISSION_NAMES)
def test_empty_permission_value_fails_for_every_name(env, name, value):
    env[name] = value
    with pytest.raises(ConfigError, match="must not be empty"):
        load_config(env)


@pytest.mark.parametrize("name", ALL_PERMISSION_NAMES)
def test_invalid_permission_value_is_not_echoed(env, name):
    env[name] = "permission-secret-must-not-leak"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert name in str(exc.value)
    assert "permission-secret-must-not-leak" not in str(exc.value)


@pytest.mark.parametrize("name", ALL_PERMISSION_NAMES)
def test_non_string_permission_value_fails_safely(env, name):
    env[name] = b"non-string-secret"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert f"{name} must be a string." in str(exc.value)
    assert "non-string-secret" not in str(exc.value)


def test_permission_conflict_message_has_names_and_modes_only(env):
    env["TASKWEAVE_MAX_PERMISSION_MODE"] = "read_only"
    env["CLAUDE_BRIDGE_ALLOW_EDITS"] = "true"
    env["TASKWEAVE_AUTH_TOKEN"] = "tok-secret-eeeeeeeeeeeeeeeeee"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    text = str(exc.value)
    assert "TASKWEAVE_MAX_PERMISSION_MODE=read_only" in text
    assert "CLAUDE_BRIDGE_ALLOW_EDITS=read_write" in text
    assert "eeeeeeee" not in text


# ------------------------------------------------------------------ viewer helper

def test_jobs_dir_override(tmp_path):
    assert jobs_dir_override({}) is None
    assert jobs_dir_override({"TASKWEAVE_JOBS_DIR": str(tmp_path)}) == tmp_path
    assert jobs_dir_override({"CLAUDE_BRIDGE_JOBS_DIR": str(tmp_path)}) == tmp_path
    assert jobs_dir_override({"TASKWEAVE_JOBS_DIR": str(tmp_path), "CLAUDE_BRIDGE_JOBS_DIR": str(tmp_path)}) == tmp_path
    with pytest.raises(ConfigError, match="both set, to different values"):
        jobs_dir_override({"TASKWEAVE_JOBS_DIR": str(tmp_path), "CLAUDE_BRIDGE_JOBS_DIR": str(tmp_path / "x")})


def test_viewer_refuses_conflicting_jobs_dir_settings(monkeypatch, tmp_path, capsys):
    from claude_research_bridge import viewer

    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_BRIDGE_JOBS_DIR", str(tmp_path / "other"))
    assert viewer.main(["--no-open"]) == 2
    assert "both set, to different values" in capsys.readouterr().err


def test_viewer_flag_takes_precedence_over_environment(monkeypatch, tmp_path, capsys):
    from claude_research_bridge import viewer

    monkeypatch.setenv("TASKWEAVE_JOBS_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_BRIDGE_JOBS_DIR", str(tmp_path / "other"))
    assert viewer.main(["--no-open", "--jobs-dir", str(tmp_path / "missing")]) == 2
    err = capsys.readouterr().err
    assert "Jobs directory does not exist" in err and "both set" not in err


# ------------------------------------------------------------------ empty canonical sensitive settings

# canonical name -> (deprecated alias, a populated, valid value for that alias)
SENSITIVE_ALIASES = {
    "TASKWEAVE_WORKSPACE": ("CLAUDE_BRIDGE_WORKSPACE", None),  # filled from the fixture's workspace
    "TASKWEAVE_JOBS_DIR": ("CLAUDE_BRIDGE_JOBS_DIR", None),    # filled from the fixture's jobs dir
    "TASKWEAVE_AUTH_TOKEN": ("CLAUDE_BRIDGE_AUTH_TOKEN", "legacy-token-ffffffffffffffff"),
    "TASKWEAVE_PASS_ENV": ("CLAUDE_BRIDGE_PASS_ENV", "AWS_PROFILE"),
    "TASKWEAVE_ALLOW_WEB": ("CLAUDE_BRIDGE_ALLOW_WEB", "true"),
    "TASKWEAVE_PROVIDER": ("CLAUDE_BRIDGE_PROVIDER", "claude"),
    "TASKWEAVE_CLAUDE_BIN": ("CLAUDE_BIN", None),              # filled with a real executable
}


def populated_alias_value(env, canonical, value):
    if canonical == "TASKWEAVE_CLAUDE_BIN":
        return sys.executable
    return value if value is not None else env[canonical]


@pytest.mark.parametrize("empty", ["", "   ", "\t"])
@pytest.mark.parametrize("canonical", sorted(SENSITIVE_ALIASES))
def test_empty_canonical_sensitive_setting_does_not_fall_back_to_a_populated_alias(env, canonical, empty):
    alias, value = SENSITIVE_ALIASES[canonical]
    env[alias] = populated_alias_value(env, canonical, value)
    env[canonical] = empty
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert f"{canonical} is set but empty" in str(exc.value)


@pytest.mark.parametrize("canonical", sorted(SENSITIVE_ALIASES))
def test_empty_canonical_sensitive_setting_is_an_error_even_with_no_alias(env, canonical):
    env[canonical] = ""
    with pytest.raises(ConfigError, match=f"{canonical} is set but empty"):
        load_config(env)


def test_empty_canonical_web_setting_cannot_be_overridden_by_stale_legacy_true(env):
    env["TASKWEAVE_ALLOW_WEB"] = ""
    env["CLAUDE_BRIDGE_ALLOW_WEB"] = "true"
    with pytest.raises(ConfigError, match="TASKWEAVE_ALLOW_WEB is set but empty"):
        load_config(env)


def test_empty_canonical_auth_token_error_never_shows_the_legacy_token(env):
    env["TASKWEAVE_AUTH_TOKEN"] = ""
    env["CLAUDE_BRIDGE_AUTH_TOKEN"] = "legacy-token-gggggggggggggggg"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert "gggggggg" not in str(exc.value)
    assert all("gggggggg" not in w for w in exc.value.warnings)


def test_non_string_canonical_sensitive_setting_fails_safely(env):
    env["TASKWEAVE_PASS_ENV"] = b"non-string-secret"
    env["CLAUDE_BRIDGE_PASS_ENV"] = "AWS_PROFILE"
    with pytest.raises(ConfigError) as exc:
        load_config(env)
    assert "TASKWEAVE_PASS_ENV must be a string." in str(exc.value)
    assert "non-string-secret" not in str(exc.value)


def test_empty_legacy_alias_with_a_populated_canonical_is_still_ignored(env):
    env["TASKWEAVE_ALLOW_WEB"] = "true"
    env["CLAUDE_BRIDGE_ALLOW_WEB"] = ""
    assert load_config(env).allow_web is True


@pytest.mark.parametrize("canonical", ["TASKWEAVE_ALLOW_WEB", "TASKWEAVE_AUTH_TOKEN", "TASKWEAVE_PASS_ENV",
                                       "TASKWEAVE_PROVIDER"])
def test_absent_sensitive_setting_is_still_fine(env, canonical):
    assert canonical not in env
    load_config(env)


@pytest.mark.parametrize("suffix", sorted(ORDINARY))
def test_empty_ordinary_setting_still_counts_as_unset(env, suffix):
    attr, _, b = ORDINARY[suffix]
    env[f"TASKWEAVE_{suffix}"] = ""
    default = getattr(load_config(env), attr)
    env[f"CLAUDE_BRIDGE_{suffix}"] = str(b)
    assert getattr(load_config(env), attr) == b
    assert default != b


def test_empty_canonical_sensitive_setting_stops_the_real_command(env, tmp_path):
    import subprocess

    import os

    child_env = {k: v for k, v in os.environ.items()
                 if not k.upper().startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_"))}
    child_env.update(env)
    child_env["TASKWEAVE_ALLOW_WEB"] = ""
    child_env["CLAUDE_BRIDGE_ALLOW_WEB"] = "true"
    proc = subprocess.run([sys.executable, "-m", "claude_research_bridge"], env=child_env,
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert proc.returncode == 2
    assert "TASKWEAVE_ALLOW_WEB is set but empty" in proc.stderr


def test_viewer_helper_rejects_empty_canonical_jobs_dir_with_legacy_value(tmp_path):
    with pytest.raises(ConfigError, match="TASKWEAVE_JOBS_DIR is set but empty"):
        jobs_dir_override({"TASKWEAVE_JOBS_DIR": "", "CLAUDE_BRIDGE_JOBS_DIR": str(tmp_path)})


# ------------------------------------------------------------------ documentation stays in step

CANONICAL_NAMES = sorted(
    value for key, value in vars(config_module).items()
    if key.startswith("ENV_") and isinstance(value, str)
    and value.startswith("TASKWEAVE_") and value != config_module.ENV_PREFIX
)


@pytest.mark.parametrize("path", ["README.md", ".env.example"])
def test_every_canonical_setting_is_documented(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    missing = [n for n in CANONICAL_NAMES if not re.search(rf"\b{n}\b", text)]
    assert not missing, f"{path} does not mention: {missing}"
