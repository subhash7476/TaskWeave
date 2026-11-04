"""Provider-neutral behavior, tested with a second provider (the test-only "echo" adapter).

Every rule here applies to any provider added later: settings per provider, a CLI required only
when its provider is enabled, environment isolation between providers, effort and cost-cap rules
from the provider's spec, mode support from its descriptor, and per-provider Health and Settings.
"""

import json
import os
import sys
from pathlib import Path

import pytest
from conftest import FAKE, wait_for
from echo_provider import EchoProvider

from taskweave_mcp import health, launchers, permissions, settings
from taskweave_mcp.config import Config, ConfigError, ProviderSettings, load_config
from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.providers import catalog
from taskweave_mcp.providers.base import Provider
from taskweave_mcp.providers.registry import ProviderRegistry
from taskweave_mcp.viewer import summarize

ECHO_STUB = Path(__file__).parent / "fake_echo_cli.py"


@pytest.fixture
def echo():
    with catalog.registered(EchoProvider):
        yield


@pytest.fixture
def managers():
    created = []

    def make(cfg):
        m = JobManager(cfg, poll_interval=0.05)
        created.append(m)
        return m

    yield make
    for m in created:
        m.close()


@pytest.fixture
def env(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return {
        "TASKWEAVE_WORKSPACE": str(ws),
        "TASKWEAVE_CLAUDE_BIN": str(FAKE),
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
        "TASKWEAVE_ECHO_BIN": str(ECHO_STUB),
        "PATH": os.environ.get("PATH", ""),
    }


def two_providers(make_config, **echo_settings):
    return make_config(providers=("claude", "echo"),
                       provider_settings={"echo": ProviderSettings(bin=str(ECHO_STUB), **echo_settings)})


def wait_done(m, job_id):
    assert wait_for(lambda: m.get_status(job_id)["status"] not in ("queued", "running"), 20)
    return m.get_result(job_id)


# ------------------------------------------------------------------ configuration

def test_default_is_claude_only(env):
    cfg = load_config(env)
    assert cfg.providers == ("claude",) and cfg.provider == "claude" and cfg.provider_settings == {}


def test_two_providers_each_with_their_own_settings(env, echo):
    env.update(TASKWEAVE_PROVIDERS="claude,echo", TASKWEAVE_ECHO_MODELS="echo-1,echo-2",
               TASKWEAVE_ECHO_DEFAULT_EFFORT="high", TASKWEAVE_ECHO_PASS_ENV="ECHO_API_KEY",
               TASKWEAVE_MODELS="claude-opus-5-5")
    cfg = load_config(env)
    assert cfg.providers == ("claude", "echo") and cfg.provider == "claude"
    echo_settings = cfg.settings_for("echo")
    assert echo_settings.bin.endswith("fake_echo_cli.py")
    assert echo_settings.models == ("echo-1", "echo-2") and echo_settings.default_effort == "high"
    assert echo_settings.pass_env == ("ECHO_API_KEY",)
    assert cfg.settings_for("claude").models == ("claude-opus-5-5",)  # Claude keeps its own names


def test_cli_is_required_only_for_enabled_providers(env, echo):
    del env["TASKWEAVE_CLAUDE_BIN"]
    env.update(TASKWEAVE_PROVIDERS="echo", PATH="")
    cfg = load_config(env)  # no Claude CLI anywhere, and none needed
    assert cfg.providers == ("echo",) and cfg.provider == "echo" and cfg.claude_bin == ""
    del env["TASKWEAVE_ECHO_BIN"]
    with pytest.raises(ConfigError, match="Echo CLI CLI not found on PATH.*TASKWEAVE_ECHO_BIN"):
        load_config(env)


@pytest.mark.parametrize("settings_env, message", [
    ({"TASKWEAVE_PROVIDERS": "claude,nosuch"}, "TASKWEAVE_PROVIDERS names unknown providers: nosuch"),
    ({"TASKWEAVE_PROVIDERS": "claude", "TASKWEAVE_PROVIDER": "echo"},
     "TASKWEAVE_PROVIDER must be one of the providers in TASKWEAVE_PROVIDERS"),
    ({"TASKWEAVE_PROVIDERS": "echo", "TASKWEAVE_ECHO_EFFORTS": "max"},
     "TASKWEAVE_ECHO_EFFORTS may only contain levels Echo CLI supports: low, high"),
    ({"TASKWEAVE_PROVIDERS": "echo", "TASKWEAVE_ECHO_DEFAULT_EFFORT": "medium"},
     "TASKWEAVE_ECHO_DEFAULT_EFFORT may only contain levels Echo CLI supports"),
    ({"TASKWEAVE_PROVIDERS": "echo", "TASKWEAVE_ECHO_FALLBACK_MODEL": "echo-0"},
     "Echo CLI has no fallback model setting"),
    ({"TASKWEAVE_PROVIDERS": "echo", "TASKWEAVE_ECHO_MAX_COST_USD": "2"},
     "Echo CLI cannot stop a job at a cost cap.*TASKWEAVE_ECHO_ALLOW_UNCAPPED=true"),
])
def test_provider_settings_are_checked_against_the_provider(env, echo, settings_env, message):
    env.update(settings_env)
    with pytest.raises(ConfigError, match=message):
        load_config(env)


def test_uncapped_jobs_must_be_accepted_explicitly(env, echo):
    env.update(TASKWEAVE_PROVIDERS="echo", TASKWEAVE_ECHO_MAX_COST_USD="2", TASKWEAVE_ECHO_ALLOW_UNCAPPED="true")
    cfg = load_config(env)
    assert cfg.settings_for("echo").max_cost_usd == 2.0 and cfg.settings_for("echo").allow_uncapped


def test_new_provider_settings_have_no_old_name(env, echo):
    env.update(TASKWEAVE_PROVIDERS="echo", CLAUDE_BRIDGE_ECHO_MODELS="old-name", CLAUDE_BRIDGE_PROVIDERS="claude")
    cfg = load_config(env)
    assert cfg.settings_for("echo").models == () and cfg.providers == ("echo",)
    assert not any("ECHO" in w or "PROVIDERS" in w for w in cfg.warnings)


@pytest.mark.skipif(os.name != "nt", reason="npm .cmd shims exist on Windows only")
def test_npm_shim_is_run_through_node_not_cmd(env, echo, tmp_path):
    shim = make_npm_shim(tmp_path)
    env.update(TASKWEAVE_PROVIDERS="echo", TASKWEAVE_ECHO_BIN=str(shim))
    assert load_config(env).settings_for("echo").bin.lower().endswith(".cmd")
    env.update(TASKWEAVE_PROVIDERS="claude", TASKWEAVE_CLAUDE_BIN=str(shim))
    with pytest.raises(ConfigError, match="native claude.exe"):  # Claude never accepts a shim
        load_config(env)


# ------------------------------------------------------------------ launchers

def make_npm_shim(folder: Path, target: str = r"node_modules\@echo\cli\bin\cli.js") -> Path:
    script = folder / "node_modules" / "@echo" / "cli" / "bin" / "cli.js"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("console.log('hi')\n", encoding="utf-8")
    (folder / "node.exe").write_bytes(b"")  # npm's shim prefers a node.exe next to it
    shim = folder / "echo-cli.cmd"
    shim.write_text(
        '@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\n'
        'CALL :find_dp0\r\n\r\nIF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n'
        '  SET "_prog=node"\r\n)\r\n\r\nendLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & '
        f'"%_prog%"  "%dp0%\\{target}" %*\r\n',
        encoding="utf-8",
    )
    return shim


def test_npm_shim_resolves_to_node_and_its_script(tmp_path):
    shim = make_npm_shim(tmp_path)
    node, script = launchers.resolve_npm_shim(shim)
    assert Path(node) == tmp_path / "node.exe"
    assert Path(script) == (tmp_path / "node_modules/@echo/cli/bin/cli.js").resolve()
    assert launchers.launcher(str(shim), node_entry=True) == [node, script]


@pytest.mark.parametrize("target", [r"..\outside\cli.js", r"node_modules\missing\cli.js"])
def test_shim_pointing_outside_its_folder_or_nowhere_is_refused(tmp_path, target):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "cli.js").write_text("", encoding="utf-8")
    sub = tmp_path / "bin"
    sub.mkdir()
    shim = make_npm_shim(sub, target)
    assert launchers.resolve_npm_shim(shim) is None
    with pytest.raises(launchers.LauncherError, match="never runs CLIs through cmd.exe"):
        launchers.launcher(str(shim), node_entry=True)


def test_a_shim_is_never_run_when_node_entry_is_not_allowed(tmp_path):
    shim = make_npm_shim(tmp_path)
    with pytest.raises(launchers.LauncherError):
        launchers.launcher(str(shim))
    assert isinstance(launchers.LauncherError("x"), OSError)  # handled like "cannot execute"


def test_python_and_native_paths(tmp_path):
    assert launchers.launcher("stub.py") == [sys.executable, "stub.py"]
    assert launchers.launcher("C:/tools/agent.exe") == ["C:/tools/agent.exe"]


# ------------------------------------------------------------------ catalog and registry

def test_catalog_rejects_bad_ids():
    class Bad(EchoProvider):
        spec = EchoProvider.spec.__class__(**{**EchoProvider.spec.__dict__, "id": "Bad-Id"})
    with pytest.raises(ValueError, match="lowercase"):
        catalog.register(Bad)


def test_registry_holds_only_enabled_providers(make_config, echo):
    assert [d.id for d in ProviderRegistry.from_config(make_config()).descriptors()] == ["claude"]
    both = ProviderRegistry.from_config(two_providers(make_config))
    assert [d.id for d in both.descriptors()] == ["claude", "echo"]


@pytest.mark.parametrize("provider", ["claude", "echo"])
def test_every_adapter_meets_the_contract(provider, echo):
    adapter = catalog.create(provider)
    assert isinstance(adapter, Provider)
    caps = adapter.descriptor().capabilities
    assert caps.supported_permission_modes and set(caps.supported_permission_modes) <= set(permissions.MODES)
    assert set(caps.effort_levels) <= set(adapter.spec.effort_levels)
    assert caps.enforces_cost_cap == adapter.spec.enforces_cost_cap
    assert adapter.spec.bin_names and adapter.spec.id == adapter.id
    unparseable = adapter.parse_output("not json at all")
    assert unparseable.envelope_success is None  # never mistaken for success


# ------------------------------------------------------------------ jobs

def test_job_runs_on_the_requested_provider(make_config, managers, echo, tmp_path, monkeypatch):
    args = tmp_path / "echo-args.json"
    monkeypatch.setenv("ECHO_CLI_ARGS_FILE", str(args))
    m = managers(two_providers(make_config))
    started = m.submit("Say hi", provider="echo", effort="low")
    assert started["provider"] == "echo"
    res = wait_done(m, started["job_id"])
    assert res["status"] == "completed" and res["report"] == "ECHO_JOB_OK"
    meta = res["metadata"]
    assert meta["provider"] == "echo" and meta["provider_version"] == "1.2.3 (Echo CLI)"
    assert meta["session_id"] == "echo-session" and "claude_session_id" not in meta
    argv = json.loads(args.read_text(encoding="utf-8"))["argv"]
    assert argv[argv.index("--effort") + 1] == "low" and argv[argv.index("--mode") + 1] == "read_only"
    row = summarize(m.job_dir(started["job_id"]))
    assert row["provider"] == "echo" and row["provider_name"] == "Echo CLI"


def test_failed_envelope_is_a_failed_job(make_config, managers, echo, monkeypatch):
    monkeypatch.setenv("ECHO_CLI_FAIL", "1")
    m = managers(two_providers(make_config))
    res = wait_done(m, m.submit("x", provider="echo")["job_id"])
    assert res["status"] == "failed"


def test_claude_stays_the_default(make_config, managers, echo):
    m = managers(two_providers(make_config))
    res = wait_done(m, m.submit("x")["job_id"])
    assert res["provider"] == "claude" and res["status"] == "completed"


def test_mode_the_provider_does_not_offer_is_rejected_before_a_job_exists(make_config, managers, echo):
    m = managers(Config(**{**two_providers(make_config).__dict__, "max_permission_mode": "read_write"}))
    with pytest.raises(JobError, match="does not offer permission mode 'read_write'"):
        m.submit("x", permission_mode="read_write", provider="echo")
    assert m.list_jobs() == []


def test_provider_not_enabled_here_is_rejected(make_config, managers, echo):
    m = managers(make_config())
    with pytest.raises(JobError, match="Unknown provider 'echo'"):
        m.submit("x", provider="echo")


@pytest.mark.parametrize("effort, message", [("max", "Echo CLI supports effort levels low, high only")])
def test_effort_the_cli_does_not_have_is_rejected(make_config, managers, echo, effort, message):
    m = managers(two_providers(make_config))
    with pytest.raises(JobError, match=message):
        m.submit("x", provider="echo", effort=effort)
    m.submit("x", effort="max")  # Claude has it


def test_cost_cap_the_cli_cannot_enforce_fails_closed(make_config, managers, echo):
    m = managers(two_providers(make_config, max_cost_usd=1.0))
    with pytest.raises(JobError, match="cannot enforce one"):
        m.submit("x", provider="echo")
    assert m.list_jobs() == []
    m = managers(two_providers(make_config, max_cost_usd=1.0, allow_uncapped=True))
    started = m.submit("x", provider="echo")
    assert started["max_cost_usd"] is None  # never recorded as capped when it is not


def test_list_providers_reports_each_providers_own_choices(make_config, managers, echo):
    cfg = two_providers(make_config, models=("echo-1",), default_effort="high")
    m = managers(Config(**{**cfg.__dict__, "models": ("claude-opus-5-5",), "max_cost_usd": 3.0}))
    listing = {p["id"]: p for p in m.list_providers()}
    assert listing["claude"]["default"] and not listing["echo"]["default"]
    assert listing["claude"]["job_choices"]["models"] == ["claude-opus-5-5"]
    assert listing["claude"]["job_choices"]["max_cost_usd"] == 3.0
    echo_choices = listing["echo"]["job_choices"]
    assert echo_choices == {"models": ["echo-1"], "default_model": None, "efforts": ["low", "high"],
                            "default_effort": "high", "max_cost_usd": None,
                            "default_permission_mode": "read_only", "default_folder": "workspace",
                            "folders": [{"name": "workspace", "max_permission_mode": "read_only"}]}
    assert listing["echo"]["capabilities"]["supported_permission_modes"] == ["read_only"]


# ------------------------------------------------------------------ environment isolation

def test_each_provider_sees_only_its_own_variables(make_config, managers, echo, tmp_path, monkeypatch):
    echo_args, claude_args = tmp_path / "echo.json", tmp_path / "claude.json"
    monkeypatch.setenv("ECHO_CLI_ARGS_FILE", str(echo_args))
    monkeypatch.setenv("FAKE_CLAUDE_ARGS_FILE", str(claude_args))
    monkeypatch.setenv("ECHO_HOME", "/echo-home")
    monkeypatch.setenv("ECHO_API_KEY", "echo-secret-key")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")
    m = managers(two_providers(make_config, pass_env=("ECHO_API_KEY",)))
    wait_done(m, m.submit("x", provider="echo")["job_id"])
    wait_done(m, m.submit("x", provider="claude")["job_id"])
    echo_env = set(json.loads(echo_args.read_text(encoding="utf-8"))["env_names"])
    claude_env = set(json.loads(claude_args.read_text(encoding="utf-8"))["env_names"])
    assert {"ECHO_HOME", "ECHO_CLI_ARGS_FILE", "ECHO_API_KEY"} <= echo_env  # own, plus its PASS_ENV
    assert not {"CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_BASE_URL"} & echo_env  # Claude's are not its
    assert {"CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_BASE_URL"} <= claude_env
    assert not {"ECHO_CLI_ARGS_FILE", "ECHO_API_KEY"} & claude_env  # and the reverse
    assert not any(n.startswith("TASKWEAVE_") for n in echo_env | claude_env)


# ------------------------------------------------------------------ health and settings

def test_health_checks_every_enabled_providers_cli(env, echo):
    env.update(TASKWEAVE_PROVIDERS="claude,echo")
    report = health.run_checks(env, kind="environment")
    checks = {c["id"]: c for c in report["checks"]}
    assert list(checks) == ["settings", "cli", "cli_echo", "workspace", "data_dirs", "folders", "jobs_dir", "jobs"]
    assert checks["cli_echo"]["title"] == "Echo CLI CLI"
    assert checks["cli_echo"]["summary"] == "Echo CLI 1.2.3, signed in (api-key)."
    assert "Providers: Claude Code (default), Echo CLI." in checks["settings"]["details"]


def test_health_puts_a_providers_problem_on_its_own_card(env, echo, monkeypatch):
    env.update(TASKWEAVE_PROVIDERS="claude,echo", TASKWEAVE_ECHO_BIN=str(ECHO_STUB.with_name("missing.py")))
    checks = {c["id"]: c for c in health.run_checks(env, kind="environment")["checks"]}
    assert checks["cli_echo"]["status"] == "fail" and "TASKWEAVE_ECHO_BIN" in checks["cli_echo"]["summary"]
    assert checks["cli"]["status"] == "ok"
    monkeypatch.setenv("ECHO_CLI_AUTH", "out")
    env["TASKWEAVE_ECHO_BIN"] = str(ECHO_STUB)
    checks = {c["id"]: c for c in health.run_checks(env, kind="environment")["checks"]}
    assert checks["cli_echo"]["summary"] == "Echo CLI 1.2.3 is not signed in."
    assert checks["cli_echo"]["hint"] == "Run echo-cli in a terminal and sign in, then check again."


def test_settings_profile_holds_each_providers_settings(tmp_path, echo):
    keys = {f.key for f in settings.fields()}
    assert {"providers", "provider", "echo_bin", "echo_models", "echo_efforts", "echo_default_effort"} <= keys
    assert not {"echo_max_cost_usd", "echo_fallback_model"} & keys  # it has neither
    values, errors = settings.normalize_profile({
        "workspace": str(tmp_path), "providers": ["claude", "echo"], "provider": "echo",
        "echo_bin": str(ECHO_STUB), "echo_efforts": ["low"],
    })
    assert errors == {}
    env = settings.profile_env(values)
    assert env["TASKWEAVE_PROVIDERS"] == "claude,echo" and env["TASKWEAVE_PROVIDER"] == "echo"
    assert env["TASKWEAVE_ECHO_BIN"] == str(ECHO_STUB) and env["TASKWEAVE_ECHO_EFFORTS"] == "low"
    path = tmp_path / "taskweave.toml"
    settings.write_profiles(path, {"p": values})
    assert settings.read_profiles(path) == {"p": values}  # round-trips through the file


def test_settings_problem_names_the_providers_field(tmp_path, echo):
    errors = settings.validate_profile({
        "workspace": str(tmp_path), "jobs_dir": str(tmp_path.parent / "jobs-x"), "claude_bin": str(FAKE),
        "providers": ["claude", "echo"], "echo_bin": str(tmp_path / "missing-cli.py"),
    })
    assert "Echo CLI CLI does not point to an executable file" in errors["echo_bin"]


# ------------------------------------------------------------------ an npm shim of a native program (item 3.11)

# Byte for byte what npm 10 writes for `npm install -g @anthropic-ai/claude-code` (2.1.317) on Windows.
CLAUDE_SHIM = (
    "@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n"
    '"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe"   %*\r\n'
)
PLACEHOLDER = b'echo "Error: claude native binary not installed." >&2\nexit 1\n'


def npm_claude(folder: Path, program: bytes = b"MZ\x90\x00 a real Windows program") -> Path:
    exe = folder / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(program)
    shim = folder / "claude.cmd"
    shim.write_text(CLAUDE_SHIM, encoding="utf-8")
    return shim


def test_an_npm_claude_shim_runs_its_native_program_directly(tmp_path):
    shim = npm_claude(tmp_path)
    exe = (tmp_path / "node_modules/@anthropic-ai/claude-code/bin/claude.exe").resolve()
    assert launchers.resolve_npm_shim(shim, allow_node=False) == [str(exe)]
    assert launchers.launcher(str(shim)) == [str(exe)], "no node, no cmd.exe, and no node_entry needed"


def test_a_placeholder_left_by_a_skipped_install_script_is_refused_with_the_reason(tmp_path):
    shim = npm_claude(tmp_path, PLACEHOLDER)
    assert launchers.resolve_npm_shim(shim) is None
    assert "npm's install script did not run" in launchers.shim_problem(shim)
    with pytest.raises(launchers.LauncherError, match="install script did not run"):
        launchers.launcher(str(shim))


def test_a_native_program_outside_the_shims_folder_is_refused(tmp_path):
    (tmp_path / "outside.exe").write_bytes(b"MZ")
    sub = tmp_path / "npm"
    sub.mkdir()
    (sub / "claude.cmd").write_text('@ECHO off\r\n"%dp0%\\..\\outside.exe" %*\r\n', encoding="utf-8")
    assert launchers.resolve_npm_shim(sub / "claude.cmd") is None


def test_the_claude_setting_accepts_an_npm_shim_on_windows(env, tmp_path, monkeypatch):
    shim = npm_claude(tmp_path)
    monkeypatch.setattr("taskweave_mcp.config._is_windows", lambda: True)
    env.update(TASKWEAVE_PROVIDERS="claude", TASKWEAVE_CLAUDE_BIN=str(shim))
    assert load_config(env).settings_for("claude").bin == str(shim)
    broken = tmp_path / "broken"
    broken.mkdir()
    env["TASKWEAVE_CLAUDE_BIN"] = str(npm_claude(broken, PLACEHOLDER))
    with pytest.raises(ConfigError, match="native claude.exe") as caught:
        load_config(env)
    assert ".cmd/.bat shim" in str(caught.value) and "--ignore-scripts" in str(caught.value)
