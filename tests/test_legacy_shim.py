"""The old `claude_research_bridge` name keeps working through a forwarding shim.

Deliberately uses the old name everywhere: these tests are the compatibility contract.
"""

import importlib
import os
import pkgutil
import re
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

import taskweave_mcp

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def old():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return importlib.import_module("claude_research_bridge")


def real_module_names():
    return [i.name for i in pkgutil.walk_packages(taskweave_mcp.__path__, prefix="taskweave_mcp.")
            if i.name.rsplit(".", 1)[-1] != "__main__"]


def clean_env():
    return {k: v for k, v in os.environ.items()
            if not k.upper().startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_"))}


def test_the_real_package_has_modules_to_forward():
    assert len(real_module_names()) >= 15


@pytest.mark.parametrize("name", real_module_names())
def test_every_module_is_the_same_object_under_the_old_name(old, name):
    old_name = "claude_research_bridge" + name[len("taskweave_mcp"):]
    assert importlib.import_module(old_name) is importlib.import_module(name)


def test_from_imports_and_attributes_work(old):
    from claude_research_bridge.config import ConfigError, load_config
    from claude_research_bridge.jobs import JobManager
    from claude_research_bridge.providers.claude import ClaudeProvider

    from taskweave_mcp import config, jobs
    from taskweave_mcp.providers import claude

    assert load_config is config.load_config and ConfigError is config.ConfigError
    assert JobManager is jobs.JobManager and ClaudeProvider is claude.ClaudeProvider
    assert old.__version__ == taskweave_mcp.__version__


def test_patching_through_the_old_name_affects_the_real_module(old, monkeypatch):
    monkeypatch.setattr("claude_research_bridge.config.APP_NAME", "patched-through-old-name")
    import taskweave_mcp.config as config

    assert config.APP_NAME == "patched-through-old-name"


def test_importing_the_old_name_warns(tmp_path):
    proc = subprocess.run([sys.executable, "-W", "always", "-c", "import claude_research_bridge"],
                          capture_output=True, text=True, timeout=60, env=clean_env())
    assert proc.returncode == 0
    assert "DeprecationWarning" in proc.stderr and "taskweave_mcp" in proc.stderr
    assert proc.stdout == ""


def test_python_dash_m_with_the_old_name_runs_the_real_command():
    proc = subprocess.run([sys.executable, "-m", "claude_research_bridge", "--version"],
                          capture_output=True, text=True, timeout=60, env=clean_env())
    assert proc.returncode == 0
    assert proc.stdout == f"taskweave {taskweave_mcp.__version__}\n"
    assert "RuntimeWarning" not in proc.stderr
    assert "'python -m claude_research_bridge' has been renamed 'taskweave'" in proc.stderr


def test_old_module_entry_point_fails_fast_like_the_new_one():
    for module in ("claude_research_bridge", "taskweave_mcp"):
        proc = subprocess.run([sys.executable, "-m", module], capture_output=True, text=True,
                              timeout=60, env=clean_env(), stdin=subprocess.DEVNULL)
        assert proc.returncode == 2
        assert "TASKWEAVE_WORKSPACE is required" in proc.stderr


def scripts_from_pyproject():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    section = re.search(r"^\[project\.scripts\]\n(.*?)(?=^\[)", text, re.S | re.M).group(1)
    return dict(re.findall(r'^([\w-]+)\s*=\s*"([^"]+)"', section, re.M))


def test_console_scripts_are_the_documented_set():
    assert scripts_from_pyproject() == {
        "taskweave": "taskweave_mcp.__main__:main",
        "taskweave-mcp": "taskweave_mcp.__main__:main",
        "taskweave-viewer": "taskweave_mcp.viewer:main",
        "taskweave-control": "taskweave_mcp.control:main",
        "claude-research-bridge": "taskweave_mcp._legacy:main",
        "claude-research-bridge-viewer": "taskweave_mcp._legacy:viewer_main",
    }


@pytest.mark.parametrize("script,target", sorted(scripts_from_pyproject().items()))
def test_every_console_script_target_resolves_to_a_callable(old, script, target):
    module_name, attr = target.split(":")
    assert callable(getattr(importlib.import_module(module_name), attr))


def test_scripts_installed_before_the_rename_still_find_their_entry_point(old):
    """Console scripts generated earlier import claude_research_bridge.__main__:main."""
    import claude_research_bridge.__main__ as legacy_main
    import taskweave_mcp._legacy as legacy

    assert legacy_main.main is legacy.main


def test_viewer_page_ships_inside_the_real_package():
    assert (Path(taskweave_mcp.__file__).parent / "viewer_page.html").is_file()
    assert (Path(taskweave_mcp.__file__).parent / "viewer_page.js").is_file()
    from taskweave_mcp import viewer

    assert viewer.PAGE.is_file()


def test_the_command_name_is_taskweave():
    from taskweave_mcp.__main__ import build_parser

    assert build_parser().prog == "taskweave"
