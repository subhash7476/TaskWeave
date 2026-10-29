"""Packaging metadata and the public names: what a new user sees must say TaskWeave.

Old names are allowed only in deprecation messages and in the compatibility files themselves.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import taskweave_mcp

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

# Names that only belong in deprecation messages and compatibility code.
STALE = re.compile(r"claude[-_ ]research[-_ ]bridge|CLAUDE_BRIDGE|MODEL_CLI|Bridge Job Viewer", re.I)


def section(name):
    match = re.search(rf"^\[{re.escape(name)}\]\n(.*?)(?=^\[|\Z)", PYPROJECT, re.S | re.M)
    assert match, f"[{name}] missing from pyproject.toml"
    return match.group(1)


def field(name):
    match = re.search(rf'^{name}\s*=\s*(.+)$', section("project"), re.M)
    assert match, name
    return match.group(1).strip()


# ------------------------------------------------------------------ pyproject.toml

def test_distribution_name_version_and_description():
    assert field("name") == '"taskweave-mcp"'
    assert field("version") == f'"{taskweave_mcp.__version__}"'
    assert "TaskWeave" in field("description")
    assert field("requires-python") == '">=3.10"'


def test_no_stale_name_in_public_metadata():
    for key in ("name", "description", "keywords"):
        assert not STALE.search(field(key)), key


def test_project_urls_point_at_the_taskweave_repository():
    urls = dict(re.findall(r'^(\w+)\s*=\s*"([^"]+)"', section("project.urls"), re.M))
    assert set(urls) == {"Homepage", "Repository", "Issues"}
    assert all(u.startswith("https://github.com/subhash7476/TaskWeave") for u in urls.values())


def test_mcp_sdk_stays_on_the_1x_line():
    assert '"mcp>=1.28,<2"' in PYPROJECT


def test_every_package_under_src_ships_in_the_wheel():
    packages = re.search(r"packages\s*=\s*\[(.*?)\]", section("tool.hatch.build.targets.wheel"), re.S).group(1)
    listed = set(re.findall(r'"src/([\w]+)"', packages))
    on_disk = {p.name for p in (ROOT / "src").iterdir() if p.is_dir() and not p.name.startswith("__")}
    assert listed == on_disk == {"taskweave_mcp", "claude_research_bridge"}


def test_internal_notes_stay_out_of_the_source_distribution():
    sdist = section("tool.hatch.build.targets.sdist")
    assert "/docs/prototype-notes.md" in sdist and "/docs/architecture/**" in sdist
    assert "/reference" not in re.search(r"include\s*=\s*\[(.*?)\]", sdist, re.S).group(1)


def test_legacy_shim_stays_tiny():
    shim = ROOT / "src" / "claude_research_bridge"
    assert sorted(p.name for p in shim.iterdir() if p.suffix == ".py") == ["__init__.py", "__main__.py"]


# ------------------------------------------------------------------ what users see

def clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_", "MODEL_CLI_", "CLAUDE_BIN"))}
    env.update(extra)
    return env


def run(*args, env=None):
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, timeout=60,
                          env=env or clean_env(), stdin=subprocess.DEVNULL)


def assert_no_stale_names(text, where):
    found = STALE.findall(text)
    assert not found, f"{where} mentions {sorted(set(found))}:\n{text}"


@pytest.mark.parametrize("args", [
    ["-m", "taskweave_mcp", "--help"],
    ["-m", "taskweave_mcp", "--version"],
    ["-m", "taskweave_mcp.viewer", "--help"],
])
def test_help_and_version_text_uses_the_new_names(args):
    proc = run(*args)
    assert proc.returncode == 0
    assert_no_stale_names(proc.stdout + proc.stderr, " ".join(args))
    assert "taskweave" in (proc.stdout + proc.stderr).lower()


def test_startup_errors_use_the_new_names(tmp_path, workspace, fake_bin):
    base = {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin,
            "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs")}
    cases = {
        "missing workspace": (["-m", "taskweave_mcp"], {}),
        "empty sensitive setting": (["-m", "taskweave_mcp"], {**base, "TASKWEAVE_ALLOW_WEB": ""}),
        "permission mode": (["-m", "taskweave_mcp"], {**base, "TASKWEAVE_MAX_PERMISSION_MODE": "root"}),
        "bad number": (["-m", "taskweave_mcp"], {**base, "TASKWEAVE_MAX_CONCURRENT": "zero"}),
        "http without token": (["-m", "taskweave_mcp", "--transport", "http"], base),
    }
    for label, (args, env) in cases.items():
        proc = run(*args, env=clean_env(**env))
        assert proc.returncode == 2, label
        assert proc.stdout == "", label
        assert_no_stale_names(proc.stderr, label)
        assert "TASKWEAVE_" in proc.stderr, label


def test_viewer_page_uses_the_new_name():
    html = (Path(taskweave_mcp.__file__).parent / "viewer_page.html").read_text(encoding="utf-8")
    assert_no_stale_names(html, "viewer_page.html")
    assert "TaskWeave Job Viewer" in html


async def test_mcp_clients_see_the_new_name_in_server_info_and_tool_text(tmp_path, workspace, fake_bin):
    env = clean_env(TASKWEAVE_WORKSPACE=str(workspace), TASKWEAVE_CLAUDE_BIN=fake_bin,
                    TASKWEAVE_JOBS_DIR=str(tmp_path / "jobs"))
    params = StdioServerParameters(command=sys.executable, args=["-m", "taskweave_mcp"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "TaskWeave"
            tools = await session.list_tools()
            for tool in tools.tools:
                assert_no_stale_names(f"{tool.name}\n{tool.description}\n{tool.inputSchema}", f"tool {tool.name}")
