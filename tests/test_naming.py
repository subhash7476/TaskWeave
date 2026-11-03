"""Packaging metadata and the public names: what a new user sees must say TaskWeave.

Old names are allowed only in deprecation messages and in the compatibility files themselves.
"""

import json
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


# ------------------------------------------------------------------ README

README = (ROOT / "README.md").read_text(encoding="utf-8")
# Review item 2.2 moved the ChatGPT walkthrough and the maintainer sections out of the README; their
# commands are still copied by people, so the README checks below cover them as well.
CHATGPT = (ROOT / "docs" / "chatgpt-tunnel.md").read_text(encoding="utf-8")
MAINTAINERS = (ROOT / "docs" / "maintainers" / "releasing.md").read_text(encoding="utf-8")
REFERENCE = "\n".join((README, CHATGPT, MAINTAINERS))
UPGRADING = "Upgrading from claude-research-bridge"


def readme_code_blocks():
    """(section heading, fenced block text) for every fenced block in the README and its two split-off pages."""
    heading, fence, lines, blocks = "", False, [], []
    for line in REFERENCE.splitlines():
        if line.startswith("```"):
            if fence:
                blocks.append((heading, "\n".join(lines)))
                lines = []
            fence = not fence
        elif fence:
            lines.append(line)
        elif line.startswith("#"):
            heading = line.lstrip("#").strip()
    assert not fence, "unterminated code fence in README.md"
    return blocks


def test_readme_has_code_blocks_to_check():
    assert len(readme_code_blocks()) >= 6


def test_readme_code_blocks_use_only_the_new_names():
    """Prose may explain the old names; commands a user would copy must not use them."""
    bad = [(h, b) for h, b in readme_code_blocks() if STALE.search(b)]
    assert not bad, f"pre-rename names in README code blocks: {bad}"


def test_readme_install_and_run_commands():
    # Proprietary and distributed privately: install a wheel from a GitHub Release, never a public index.
    install = README.split("## Install", 1)[1].split("\n## ", 1)[0]
    assert "It is not on PyPI or any other public package index" in install
    # A public releases-only repository; no invite to the private source repository (review item 3.1).
    assert "https://github.com/subhash7476/taskweave-releases/releases/latest" in install
    assert 'gh release download --repo subhash7476/taskweave-releases --pattern "install.ps1"' in install
    assert "EULA.md" in install and "--accept-eula" in install
    assert "install.cmd" in install and "SHA256SUMS.txt" in install
    for line in install.splitlines():
        if line.startswith("gh release download") and '"install.ps1"' in line:
            # Without the checksum file next to it, the installer installs the wheel unchecked.
            assert '--pattern "SHA256SUMS.txt"' in line, line
    # `gh release download` takes the tag as its first argument; it has no --tag flag.
    assert not re.search(r"--tag v[^`]*`[^`]*to `gh release download`", install)
    assert "-m pip install C:\\path\\to\\taskweave_mcp-" in install
    assert "-m pip install /path/to/taskweave_mcp-" in install
    assert "uvx --from . taskweave --help" in install
    for command in ("taskweave --transport http", "taskweave-viewer --jobs-dir", "taskweave --transport stdio"):
        assert command in REFERENCE, command


def test_readme_claude_desktop_snippet_is_valid_and_current():
    block = next(b for h, b in readme_code_blocks() if '"mcpServers"' in b)
    config = json.loads(block)
    (name, server), = config["mcpServers"].items()
    assert name == "taskweave" and server["command"].endswith("/taskweave")
    assert server["args"][:2] == ["--profile", "taskweave"]
    assert server["args"][-2:] == ["--transport", "stdio"]
    assert "env" not in server


def test_windows_launcher_template_matches_the_readme():
    path = ROOT / "examples" / "windows" / "taskweave-stdio.cmd"
    raw = path.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")  # batch files need CRLF
    text = raw.decode("ascii").replace("\r\n", "\n")
    lines = text.splitlines()
    assert lines[0] == "@echo off"
    # stdout carries the MCP protocol: the launcher must never print to it.
    assert not any(re.match(r"\s*echo\b", line, re.I) for line in lines[1:])
    assert '"%ROOT%venv\\Scripts\\taskweave.exe" --transport stdio %* 2>>' in text
    assert 'set "TASKWEAVE_MAX_PERMISSION_MODE=read_only"' in text
    block = next(b for h, b in readme_code_blocks() if b.startswith("@echo off"))
    assert block == text.rstrip("\n")


def test_readme_tunnel_profile_uses_forward_slashes_and_no_literal_secrets():
    section = CHATGPT
    profile = next(b for h, b in readme_code_blocks() if "mcp:\n  commands:" in b)
    assert 'api_key: "env:CONTROL_PLANE_API_KEY"' in profile
    assert 'tunnel_id: "tunnel_<your-tunnel-id>"' in profile
    assert 'command: "cmd.exe /d /c C:/TaskWeave/taskweave-stdio.cmd"' in profile
    assert 'listen_addr: "127.0.0.1:' in profile
    assert "\\" not in profile
    assert not re.search(
        r"tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}|sk-(proj|svcacct|admin)-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{40,}", REFERENCE
    )
    assert "does **not** create anything in ChatGPT" in section


def test_readme_tunnel_guide_covers_a_new_machine_start_to_finish():
    # A new machine needs: which download, where profiles live, how to run, and how to see it is ready.
    section = CHATGPT
    for needed in (
        "tunnel-client-v<version>-windows-amd64.zip",
        r"%APPDATA%\tunnel-client\<name>.yaml",
        "& $tc profiles list",
        "& $tc doctor --profile taskweave --explain",
        "RESULT ok",
        "& $tc run --profile taskweave",
        "curl.exe -i http://127.0.0.1:8080/readyz",
        "HTTP/1.1 200 OK",
        "curl: (7) Failed to connect",
        "Every time you start the tunnel",
    ):
        assert needed in section, needed
    assert r".\tunnel-client.exe" not in section  # one consistent way to run it: & $tc ...


def test_readme_has_an_upgrading_section_covering_every_old_name():
    section = README.split(f"## {UPGRADING}", 1)[1].split("\n## ", 1)[0]
    for old in ("claude-research-bridge-viewer", "claude_research_bridge", "CLAUDE_BRIDGE_*", "CLAUDE_BIN",
                "MODEL_CLI_*", "job folder"):
        assert old in section, old
    for new in ("taskweave-mcp", "taskweave-viewer", "taskweave_mcp", "TASKWEAVE_*"):
        assert new in section, new
    assert "](#upgrading-from-claude-research-bridge)" in README  # the link at the top resolves


def test_readme_names_the_version_file_the_release_steps_depend_on():
    assert "src/taskweave_mcp/__init__.py" in MAINTAINERS
    assert "src/claude_research_bridge/__init__.py" not in REFERENCE


def test_every_file_path_the_readme_mentions_exists():
    # Paths in `code spans` and in (markdown link targets).
    mentioned = set(re.findall(r"[`(]((?:src|tests|scripts|docs)/[\w./-]+\.(?:py|md|html))[`)]", REFERENCE))
    assert {"scripts/check_dist.py", "scripts/smoke_installed.py", "docs/permission-modes.md"} <= mentioned
    missing = sorted(p for p in mentioned if not (ROOT / p).exists())
    assert not missing, f"README mentions files that do not exist: {missing}"


def test_readme_release_steps_use_private_github_releases_not_pypi():
    section = MAINTAINERS.split("# Releasing (maintainer)", 1)[1].split("\n# ", 1)[0]
    assert "private GitHub Release" in section and "not** published to PyPI" in section
    assert "subhash7476/taskweave-releases" in section and "prepare_public_repo.py" in section
    assert "gh release create vX.Y.Z" in section and "--verify-tag" in section
    assert "git push origin vX.Y.Z" in section  # push only the release tag, never --tags
    assert "If a release turns out to be bad" in section
    for publish_step in ("twine upload", "testpypi", "pypi.org"):
        assert publish_step not in REFERENCE.lower(), publish_step


def test_viewer_page_uses_the_new_name():
    html = (Path(taskweave_mcp.__file__).parent / "viewer_page.html").read_text(encoding="utf-8")
    assert_no_stale_names(html, "viewer_page.html")
    assert "TaskWeave Session Viewer" in html
    script = (Path(taskweave_mcp.__file__).parent / "viewer_page.js").read_text(encoding="utf-8")
    assert_no_stale_names(script, "viewer_page.js")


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
