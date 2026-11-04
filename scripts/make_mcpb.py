"""Build TaskWeave as a Claude Desktop extension: one .mcpb file installed by double-click (item 4.3).

    python scripts/make_mcpb.py --out dist

writes ``dist/TaskWeave-X.Y.Z.mcpb`` (a zip). It uses the MCPB ``uv`` server type (manifest_version 0.4,
https://github.com/anthropics/mcpb): Claude Desktop installs the dependencies listed in the bundle's
pyproject.toml with uv (pinned to constraints.txt), so the user needs no Python and no installer.
Claude Desktop shows a settings form from ``user_config`` (workspace folder, Claude CLI, spending limits);
``src/server.py`` turns those values into TaskWeave settings and serves MCP over stdio.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "taskweave_mcp"
PUBLIC_REPO = "https://github.com/subhash7476/taskweave-releases"
MANIFEST_VERSION = "0.4"
# Extension setting -> TaskWeave setting. server.py copies only non-empty values.
SETTINGS = {
    "TASKWEAVE_MCPB_WORKSPACE": "TASKWEAVE_WORKSPACE",
    "TASKWEAVE_MCPB_CLAUDE_BIN": "TASKWEAVE_CLAUDE_BIN",
    "TASKWEAVE_MCPB_JOBS_DIR": "TASKWEAVE_JOBS_DIR",
    "TASKWEAVE_MCPB_MAX_COST_USD": "TASKWEAVE_MAX_COST_USD",
    "TASKWEAVE_MCPB_DAILY_BUDGET_USD": "TASKWEAVE_DAILY_BUDGET_USD",
}
USER_CONFIG = {
    "workspace": {
        "type": "directory", "title": "Workspace folder", "required": True,
        "description": "The one folder TaskWeave jobs may read (read-only by default). Pick a folder with "
                       "nothing sensitive in it.",
    },
    "claude_bin": {
        "type": "file", "title": "Claude Code program (optional)", "required": False,
        "description": "claude or claude.exe, when Claude Desktop cannot find Claude Code on its own. npm's "
                       "claude.cmd works too.",
    },
    "jobs_dir": {
        "type": "directory", "title": "Jobs folder (optional)", "required": False,
        "description": "Where job reports are kept. Empty: TaskWeave's usual per-user folder. Must not be "
                       "inside the workspace.",
    },
    "max_cost_usd": {
        "type": "number", "title": "Cost cap per job (USD)", "required": False, "default": 2, "min": 0.01,
        "description": "Claude Code stops a job that would spend more than this.",
    },
    "daily_budget_usd": {
        "type": "number", "title": "Daily budget, all jobs (USD)", "required": False, "default": 10, "min": 0.01,
        "description": "New jobs are refused once today's jobs have cost this much.",
    },
}
ENV_FROM_CONFIG = {
    "TASKWEAVE_MCPB_WORKSPACE": "workspace", "TASKWEAVE_MCPB_CLAUDE_BIN": "claude_bin",
    "TASKWEAVE_MCPB_JOBS_DIR": "jobs_dir", "TASKWEAVE_MCPB_MAX_COST_USD": "max_cost_usd",
    "TASKWEAVE_MCPB_DAILY_BUDGET_USD": "daily_budget_usd",
}
SERVER_PY = '''"""TaskWeave as a Claude Desktop extension: the extension's settings become TaskWeave's; stdio."""

import os
import sys
from pathlib import Path

SETTINGS = {settings}


def apply_settings(environ) -> None:
    """Copy each filled-in extension setting to its TaskWeave name; an empty one is left unset.

    A field the user left empty may arrive as an empty string or as the unreplaced placeholder.
    """
    for source, target in SETTINGS.items():
        value = (environ.pop(source, "") or "").strip()
        if value and not value.startswith("${{"):
            environ.setdefault(target, value)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    apply_settings(os.environ)
    from taskweave_mcp.__main__ import main

    sys.exit(main(["--transport", "stdio"]))
'''


def version() -> str:
    text = (PACKAGE / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def pinned_dependencies() -> list[str]:
    """The runtime dependencies at the tested versions (constraints.txt lines, markers included)."""
    if sys.version_info >= (3, 11):
        import tomllib
    else:  # pragma: no cover
        import tomli as tomllib
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    direct = {re.split(r"[<>=!~;\[ ]", d, maxsplit=1)[0].lower().replace("_", "-") for d in deps}
    pins = []
    for line in (ROOT / "constraints.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name = re.split(r"[<>=!~; ]", line, maxsplit=1)[0].lower().replace("_", "-")
            if name in direct:
                pins.append(line)
    return pins


def manifest(ver: str) -> dict:
    from importlib import util

    spec = util.spec_from_file_location("_tool_names", PACKAGE / "tool_names.py")
    names = util.module_from_spec(spec)
    spec.loader.exec_module(names)
    return {
        "manifest_version": MANIFEST_VERSION,
        "name": "taskweave",
        "display_name": "TaskWeave",
        "version": ver,
        "description": "Run long tasks in the background with your own signed-in Claude Code, and collect "
                       "the report later. Read-only by default.",
        "author": {"name": "TaskWeave", "url": PUBLIC_REPO},
        "homepage": PUBLIC_REPO,
        "documentation": f"{PUBLIC_REPO}/tree/main/docs/guides",
        "support": f"{PUBLIC_REPO}/issues",
        "server": {
            "type": "uv",
            "entry_point": "src/server.py",
            "mcp_config": {
                "command": "uv",
                "args": ["run", "--directory", "${__dirname}", "src/server.py"],
                "env": {env: "${user_config." + key + "}" for env, key in ENV_FROM_CONFIG.items()},
            },
        },
        "tools": [{"name": name, "description": f"TaskWeave tool {name}"} for name in names.TOOL_NAMES],
        "user_config": USER_CONFIG,
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"python": ">=3.10"}},
        "keywords": ["background jobs", "claude code", "research", "reports"],
        "license": "Proprietary; free to use under EULA.md",
        "privacy_policies": ["https://www.anthropic.com/legal/privacy"],
    }


def all_pins() -> list[str]:
    return [line.strip() for line in (ROOT / "constraints.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def pyproject(ver: str) -> str:
    deps = "".join(f'    "{d}",\n' for d in pinned_dependencies())
    pins = "".join(f'    "{d}",\n' for d in all_pins())
    return (f'[project]\nname = "taskweave-mcpb"\nversion = "{ver}"\n'
            'description = "TaskWeave as a Claude Desktop extension"\nrequires-python = ">=3.10"\n'
            f"dependencies = [\n{deps}]\n\n"
            "# Every dependency of a dependency at the version TaskWeave was tested with (constraints.txt).\n"
            f"[tool.uv]\nconstraint-dependencies = [\n{pins}]\n")


def build(out: Path) -> Path:
    ver = version()
    files: dict[str, bytes] = {
        "manifest.json": (json.dumps(manifest(ver), indent=2) + "\n").encode(),
        "pyproject.toml": pyproject(ver).encode(),
        "src/server.py": SERVER_PY.format(settings=json.dumps(SETTINGS, indent=4)).encode(),
        "EULA.md": (ROOT / "EULA.md").read_bytes(),
    }
    for path in sorted(PACKAGE.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix not in (".pyc", ".pyo"):
            files["src/taskweave_mcp/" + path.relative_to(PACKAGE).as_posix()] = path.read_bytes()
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"TaskWeave-{ver}.mcpb"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build TaskWeave as a Claude Desktop extension (.mcpb).")
    parser.add_argument("--out", type=Path, required=True)
    target = build(parser.parse_args(argv).out)
    print(f"Wrote {target} ({target.stat().st_size / 1e3:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
