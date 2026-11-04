"""How to start a provider CLI from its configured path, without ever going through a shell.

On Windows, npm installs a CLI as a ``.cmd`` shim. Running a shim means running cmd.exe, which
truncates multi-line prompts and allows command injection, so TaskWeave never does. The shim is read
instead, and what it would start is run directly:

* a native program (``.exe``) inside the shim's own folder tree is run as itself. Claude Code 2.x from
  npm is such a shim: ``claude.cmd`` only starts ``node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe``,
  the same native program the native installer provides. This is as safe as configuring that path;
* a Node script is run as ``node <script>``, only for a provider that allows it
  (``ProviderSpec.node_entry``).
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs")
NATIVE_SUFFIXES = (".exe",)
SHIM_SUFFIXES = (".cmd", ".bat")
_MAX_SHIM_BYTES = 64 * 1024
# npm's cmd-shim names the target relative to the shim's own folder: "%dp0%\node_modules\...\cli.js"
_SHIM_TARGET = re.compile(r'"%~?dp0%?\\([^"%]+?\.(?:js|mjs|cjs|exe))"', re.IGNORECASE)


class LauncherError(OSError):
    """The configured CLI cannot be started safely (handled like any "cannot execute" error)."""


def is_shim(path: str) -> bool:
    return path.lower().endswith(SHIM_SUFFIXES)


def _node_for(folder: Path) -> str | None:
    bundled = folder / "node.exe"  # npm prefers a node.exe next to the shim, as cmd-shim does
    if bundled.is_file():
        return str(bundled)
    return shutil.which("node")


def _shim_target(shim: str | Path) -> Path | None:
    """The one file the shim starts, inside the shim's own folder tree, or None. Nothing is executed."""
    path = Path(shim)
    try:
        if not path.is_file() or path.stat().st_size > _MAX_SHIM_BYTES:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # Only the line that runs the program (it passes the arguments on with %*): a Node shim also names
    # node.exe earlier, as the interpreter it prefers.
    run_lines = [line for line in text.splitlines() if "%*" in line]
    targets = {m.group(1) for line in run_lines for m in _SHIM_TARGET.finditer(line)}
    if len(targets) != 1:
        return None
    folder = path.resolve().parent
    target = (folder / targets.pop().replace("\\", "/")).resolve()
    try:
        target.relative_to(folder)
    except ValueError:
        return None
    return target if target.is_file() else None


def _is_windows_program(path: Path) -> bool:
    """A real Windows program starts with "MZ". npm's placeholder for a skipped download is a text file."""
    try:
        with path.open("rb") as handle:
            return handle.read(2) == b"MZ"
    except OSError:
        return False


def resolve_npm_shim(shim: str | Path, allow_node: bool = True) -> list[str] | None:
    """What an npm .cmd shim starts, as an argv prefix that needs no cmd.exe, or None.

    ``[program.exe]`` for a native program in the shim's folder tree; ``[node, script]`` for a Node
    script when ``allow_node``. Only the target's path is taken from the shim; nothing in it runs.
    """
    target = _shim_target(shim)
    if target is None:
        return None
    if target.suffix.lower() in NATIVE_SUFFIXES:
        return [str(target)] if _is_windows_program(target) else None
    if not allow_node:
        return None
    node = _node_for(Path(shim).resolve().parent)
    return [node, str(target)] if node else None


def shim_problem(shim: str | Path) -> str:
    """Why ``resolve_npm_shim`` gave nothing, in words for the user."""
    target = _shim_target(shim)
    if target is None:
        return "it does not start a program TaskWeave can find inside its own folder"
    if target.suffix.lower() in NATIVE_SUFFIXES:
        return (f"the program it starts ({target.name}) is not installed: npm's install script did not run "
                "(for example --ignore-scripts) or the download for this system was skipped")
    return "it starts a Node script, which this provider does not allow"


def launcher(cli: str, *, node_entry: bool = False) -> list[str]:
    """The argv prefix that starts ``cli``. Raises LauncherError instead of using a shell.

    A .py path (the test stubs) runs under this interpreter; a .js/.mjs/.cjs path runs under node.
    """
    lower = cli.lower()
    if lower.endswith(".py"):
        return [sys.executable, cli]
    if lower.endswith(SCRIPT_SUFFIXES):
        node = shutil.which("node")
        if node is None:
            raise LauncherError(f"{cli} is a Node script, but node was not found on PATH.")
        return [node, cli]
    if is_shim(cli):
        resolved = resolve_npm_shim(cli, allow_node=node_entry)
        if resolved is None:
            raise LauncherError(
                f"{cli} is a .cmd/.bat shim, and {shim_problem(cli)}. TaskWeave never runs CLIs through "
                "cmd.exe; point the setting at the CLI's executable."
            )
        return resolved
    return [cli]
