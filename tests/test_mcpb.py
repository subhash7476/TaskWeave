"""TaskWeave as a Claude Desktop extension (.mcpb), review item 4.3."""

from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from taskweave_mcp import tool_names

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "tests" / "fixtures" / "mcpb" / "mcpb-manifest-v0.4.schema.json").read_text())

spec = importlib.util.spec_from_file_location("make_mcpb", ROOT / "scripts" / "make_mcpb.py")
mm = importlib.util.module_from_spec(spec)
sys.modules["make_mcpb"] = mm
try:
    spec.loader.exec_module(mm)
finally:
    sys.modules.pop("make_mcpb", None)


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    out = tmp_path_factory.mktemp("mcpb")
    target = mm.build(out)
    folder = out / "x"
    with zipfile.ZipFile(target) as archive:
        archive.extractall(folder)
    return target, folder


def test_the_manifest_is_valid_mcpb_0_4_with_the_uv_server_type(bundle):
    target, folder = bundle
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    jsonschema.validate(manifest, SCHEMA)
    assert target.name == f"TaskWeave-{manifest['version']}.mcpb"
    assert manifest["server"]["type"] == "uv" and manifest["server"]["entry_point"] == "src/server.py"
    assert manifest["user_config"]["workspace"]["required"] is True
    assert [t["name"] for t in manifest["tools"]] == list(tool_names.TOOL_NAMES)
    env = manifest["server"]["mcp_config"]["env"]
    assert set(env) == set(mm.SETTINGS) and all(v.startswith("${user_config.") for v in env.values())


def test_the_bundle_pins_dependencies_and_carries_no_venv(bundle):
    _, folder = bundle
    text = (folder / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.10"' in text and "mcp==1." in text and "constraint-dependencies" in text
    names = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
    assert "src/taskweave_mcp/__main__.py" in names and "EULA.md" in names
    assert not any("__pycache__" in n or n.startswith(("server/lib", "server/venv", ".venv")) for n in names)


def test_empty_or_unfilled_settings_are_left_unset(bundle):
    _, folder = bundle
    spec = importlib.util.spec_from_file_location("bundle_server", folder / "src" / "server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    environ = {"TASKWEAVE_MCPB_WORKSPACE": "/work", "TASKWEAVE_MCPB_CLAUDE_BIN": "",
               "TASKWEAVE_MCPB_JOBS_DIR": "${user_config.jobs_dir}", "TASKWEAVE_MCPB_MAX_COST_USD": "2",
               "TASKWEAVE_DAILY_BUDGET_USD": "5", "TASKWEAVE_MCPB_DAILY_BUDGET_USD": "10"}
    server.apply_settings(environ)
    assert environ == {"TASKWEAVE_WORKSPACE": "/work", "TASKWEAVE_MAX_COST_USD": "2",
                       "TASKWEAVE_DAILY_BUDGET_USD": "5"}  # an explicit TaskWeave setting wins


async def test_the_extracted_bundle_serves_taskweave_over_stdio(bundle, tmp_path, fake_bin):
    _, folder = bundle
    workspace = tmp_path / "work"
    workspace.mkdir()
    params = StdioServerParameters(
        command=sys.executable, args=[str(folder / "src" / "server.py")],
        env={"TASKWEAVE_MCPB_WORKSPACE": str(workspace), "TASKWEAVE_MCPB_CLAUDE_BIN": fake_bin,
             "TASKWEAVE_MCPB_JOBS_DIR": str(tmp_path / "jobs"), "TASKWEAVE_MCPB_MAX_COST_USD": "2",
             "TASKWEAVE_MCPB_DAILY_BUDGET_USD": "${user_config.daily_budget_usd}", "PATH": "/usr/bin:/bin"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        info = await session.initialize()
        tools = await session.list_tools()
    assert info.serverInfo.name == "TaskWeave"
    assert {t.name for t in tools.tools} >= {"start_research_job", "get_research_result"}
