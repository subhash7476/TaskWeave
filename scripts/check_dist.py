#!/usr/bin/env python3
"""Inspect a built wheel and source distribution before they are trusted or published.

    python scripts/check_dist.py DIST_DIR

DIST_DIR must hold exactly one wheel and one sdist. Nothing is installed or executed; the
archives are only read. Exit status 0 means every check passed, 1 means a problem was found,
2 means the command was used wrongly.

Standard library only, so it runs on every supported Python (3.10+).
"""

from __future__ import annotations

import email
import re
import sys
import tarfile
import zipfile
from pathlib import Path

DISTRIBUTION = "taskweave-mcp"
PACKAGE = "taskweave_mcp"
SHIM = "claude_research_bridge"

EXPECTED_SCRIPTS = {
    "taskweave": "taskweave_mcp.__main__:main",
    "taskweave-mcp": "taskweave_mcp.__main__:main",
    "taskweave-viewer": "taskweave_mcp.viewer:main",
    "taskweave-control": "taskweave_mcp.control:main",
    "claude-research-bridge": "taskweave_mcp._legacy:main",
    "claude-research-bridge-viewer": "taskweave_mcp._legacy:viewer_main",
}
WHEEL_REQUIRED = [
    f"{PACKAGE}/__init__.py", f"{PACKAGE}/__main__.py", f"{PACKAGE}/_legacy.py", f"{PACKAGE}/config.py",
    f"{PACKAGE}/jobs.py", f"{PACKAGE}/job_common.py", f"{PACKAGE}/job_process.py", f"{PACKAGE}/runner.py",
    f"{PACKAGE}/server.py", f"{PACKAGE}/viewer.py",
    f"{PACKAGE}/viewer_page.html", f"{PACKAGE}/viewer_page.js", f"{PACKAGE}/providers/__init__.py",
    f"{PACKAGE}/providers/claude.py",
    f"{PACKAGE}/static/mermaid.min.js", f"{PACKAGE}/static/mermaid-LICENSE.txt", f"{PACKAGE}/static/diagram_frame.js",
    f"{PACKAGE}/static/mermaid-THIRD-PARTY-NOTICES.txt",
    f"{PACKAGE}/EULA.md", f"{SHIM}/__init__.py", f"{SHIM}/__main__.py",
    # The control center's Help page (guides.py) reads these.
    f"{PACKAGE}/guides.py", f"{PACKAGE}/help/README.md", f"{PACKAGE}/help/docs/guides/00-start-here.md",
    f"{PACKAGE}/help/docs/chatgpt-tunnel.md", f"{PACKAGE}/help/docs/task-templates.md",
]
SDIST_REQUIRED = [
    "pyproject.toml", "README.md", "LICENSE", ".env.example", "docs/permission-modes.md",
    "docs/providers.md", "scripts/check_dist.py", "scripts/compare_dists.py", "scripts/install.cmd",
    "scripts/install.ps1", "scripts/install.sh", "scripts/make_checksums.py", "scripts/release_assets.py",
    "scripts/taskweave_install.py", "scripts/make_constraints.py", "scripts/prepare_public_repo.py",
    "scripts/make_wheelhouse.py", "scripts/make_bundle.py", "scripts/make_mcpb.py",
    "constraints.txt", "EULA.md", "docs/public/README.md", "tests/conftest.py",
    "tests/fake_claude.py",
    f"src/{PACKAGE}/__init__.py", f"src/{PACKAGE}/viewer_page.html", f"src/{PACKAGE}/viewer_page.js",
    f"src/{PACKAGE}/static/mermaid.min.js", f"src/{PACKAGE}/static/mermaid-LICENSE.txt",
    f"src/{PACKAGE}/static/diagram_frame.js", "scripts/vendor_mermaid.py",
    f"src/{SHIM}/__init__.py",
    f"src/{SHIM}/__main__.py",
]
# Anything containing one of these path parts must never ship.
FORBIDDEN_PARTS = {
    "__pycache__", ".venv", ".git", ".github", ".pytest_cache", "dist", "build", "reference", "architecture",
}
FORBIDDEN_FILES = {"CLAUDE.md", "prototype-notes.md", ".env"}
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".pem", ".key")
# Names from before the rename. They may appear in deprecation text and in the README, but never in
# the metadata fields that name and describe the project.
STALE = re.compile(r"claude[-_ ]research[-_ ]bridge|CLAUDE_BRIDGE|MODEL_CLI|Bridge Job Viewer", re.I)


def _forbidden(path: str) -> str | None:
    parts = [p for p in path.split("/") if p]
    if FORBIDDEN_PARTS.intersection(parts):
        return f"contains a forbidden folder ({sorted(FORBIDDEN_PARTS.intersection(parts))[0]})"
    if parts and parts[-1] in FORBIDDEN_FILES:
        return f"is a forbidden file ({parts[-1]})"
    if path.endswith(FORBIDDEN_SUFFIXES):
        return "has a forbidden extension"
    return None


def _metadata_problems(text: str, label: str) -> tuple[list[str], str | None]:
    msg = email.message_from_string(text)
    problems: list[str] = []
    if msg.get("Name") != DISTRIBUTION:
        problems.append(f"{label}: Name is {msg.get('Name')!r}, expected {DISTRIBUTION!r}")
    version = msg.get("Version")
    if not version:
        problems.append(f"{label}: Version is missing")
    if not msg.get("Summary"):
        problems.append(f"{label}: Summary is missing")
    elif "TaskWeave" not in msg["Summary"]:
        problems.append(f"{label}: Summary does not mention TaskWeave")
    if not msg.get("Requires-Python"):
        problems.append(f"{label}: Requires-Python is missing")
    urls = msg.get_all("Project-URL") or []
    if len(urls) < 3:
        problems.append(f"{label}: expected Homepage, Repository and Issues project URLs, found {len(urls)}")
    for field in ("Name", "Summary", "Keywords"):
        if msg.get(field) and STALE.search(msg[field]):
            problems.append(f"{label}: {field} contains a pre-rename name")
    for url in urls:
        if STALE.search(url):
            problems.append(f"{label}: Project-URL contains a pre-rename name: {url}")
    return problems, version


def _entry_points(text: str) -> dict[str, str]:
    scripts: dict[str, str] = {}
    in_section = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_section = line == "[console_scripts]"
        elif in_section and "=" in line:
            name, target = line.split("=", 1)
            scripts[name.strip()] = target.strip()
    return scripts


def check_wheel(path: Path) -> list[str]:
    problems: list[str] = []
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        dist_info = sorted({n.split("/")[0] for n in names if n.split("/")[0].endswith(".dist-info")})
        if len(dist_info) != 1:
            return [f"wheel: expected one .dist-info folder, found {dist_info}"]
        allowed_roots = {PACKAGE, SHIM, dist_info[0]}
        for n in names:
            root = n.split("/")[0]
            if root not in allowed_roots:
                problems.append(f"wheel: unexpected top-level entry {n}")
            reason = _forbidden(n)
            if reason:
                problems.append(f"wheel: {n} {reason}")
        for needed in WHEEL_REQUIRED:
            if needed not in names:
                problems.append(f"wheel: missing {needed}")
        shim = sorted(n for n in names if n.startswith(f"{SHIM}/"))
        if shim != [f"{SHIM}/__init__.py", f"{SHIM}/__main__.py"]:
            problems.append(f"wheel: the compatibility shim must be exactly __init__.py and __main__.py, found {shim}")
        meta_name = f"{dist_info[0]}/METADATA"
        if meta_name in names:
            meta_problems, version = _metadata_problems(z.read(meta_name).decode("utf-8"), "wheel")
            problems += meta_problems
            init = f"{PACKAGE}/__init__.py"
            if version and init in names and f'__version__ = "{version}"' not in z.read(init).decode("utf-8"):
                problems.append(f"wheel: METADATA version {version} does not match {init}")
        else:
            problems.append("wheel: METADATA is missing")
        ep_name = f"{dist_info[0]}/entry_points.txt"
        if ep_name not in names:
            problems.append("wheel: entry_points.txt is missing")
        else:
            scripts = _entry_points(z.read(ep_name).decode("utf-8"))
            if scripts != EXPECTED_SCRIPTS:
                problems.append(f"wheel: console scripts are {scripts}, expected {EXPECTED_SCRIPTS}")
    return problems


def check_sdist(path: Path) -> list[str]:
    problems: list[str] = []
    with tarfile.open(path, "r:gz") as t:
        members = [m for m in t.getmembers() if m.isfile()]
        roots = {m.name.split("/")[0] for m in members}
        if len(roots) != 1:
            return [f"sdist: expected one top-level folder, found {sorted(roots)}"]
        root = roots.pop()
        names = [m.name[len(root) + 1:] for m in members]
        for n in names:
            reason = _forbidden(n) if n != "PKG-INFO" else None
            if reason:
                problems.append(f"sdist: {n} {reason}")
        for needed in SDIST_REQUIRED:
            if needed not in names:
                problems.append(f"sdist: missing {needed}")
        shim = sorted(n for n in names if n.startswith(f"src/{SHIM}/"))
        if shim != [f"src/{SHIM}/__init__.py", f"src/{SHIM}/__main__.py"]:
            problems.append(f"sdist: the compatibility shim must be exactly __init__.py and __main__.py, found {shim}")
        if "PKG-INFO" in names:
            info = t.extractfile(f"{root}/PKG-INFO").read().decode("utf-8")
            meta_problems, _ = _metadata_problems(info, "sdist")
            problems += meta_problems
        else:
            problems.append("sdist: PKG-INFO is missing")
    return problems


def find_archives(dist_dir: Path) -> tuple[Path, Path]:
    wheels, sdists = sorted(dist_dir.glob("*.whl")), sorted(dist_dir.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit(
            f"{dist_dir} must hold exactly one .whl and one .tar.gz "
            f"(found {len(wheels)} and {len(sdists)}). It probably contains stale artifacts: "
            "remove the folder (rm -rf dist, or Remove-Item -Recurse -Force dist in PowerShell), "
            "build again, then rerun this check."
        )
    return wheels[0], sdists[0]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print(__doc__, file=sys.stderr)
        return 2
    dist_dir = Path(args[0])
    if not dist_dir.is_dir():
        print(f"Not a directory: {dist_dir}", file=sys.stderr)
        return 2
    try:
        wheel, sdist = find_archives(dist_dir)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 2
    failed = False
    for label, path, check in (("wheel", wheel, check_wheel), ("sdist", sdist, check_sdist)):
        problems = check(path)
        if problems:
            failed = True
            print(f"FAIL {label}: {path.name}")
            for p in problems:
                print(f"  - {p}")
        else:
            print(f"PASS {label}: {path.name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
