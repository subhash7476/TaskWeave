"""How to start a provider CLI from its configured path, without ever going through a shell.

On Windows, npm installs a Node CLI as a ``.cmd`` shim. Running a shim means running cmd.exe,
which truncates multi-line prompts and allows command injection, so TaskWeave never does. For a
provider that allows it (``ProviderSpec.node_entry``), the shim is read instead, and the script
it would start is run directly as ``node <script>``.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs")
SHIM_SUFFIXES = (".cmd", ".bat")
_MAX_SHIM_BYTES = 64 * 1024
# npm's cmd-shim names the target relative to the shim's own folder: "%dp0%\node_modules\...\cli.js"
_SHIM_TARGET = re.compile(r'"%~?dp0%?\\([^"%]+?\.(?:js|mjs|cjs))"', re.IGNORECASE)


class LauncherError(OSError):
    """The configured CLI cannot be started safely (handled like any "cannot execute" error)."""


def is_shim(path: str) -> bool:
    return path.lower().endswith(SHIM_SUFFIXES)


def _node_for(folder: Path) -> str | None:
    bundled = folder / "node.exe"  # npm prefers a node.exe next to the shim, as cmd-shim does
    if bundled.is_file():
        return str(bundled)
    return shutil.which("node")


def resolve_npm_shim(shim: str | Path) -> list[str] | None:
    """``[node, script]`` for an npm .cmd shim, or None when it is not one we can read safely.

    Only the script path is taken from the shim, and only when it is a file inside the shim's
    own folder tree. Nothing in the shim is executed.
    """
    path = Path(shim)
    try:
        if not path.is_file() or path.stat().st_size > _MAX_SHIM_BYTES:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    targets = {m.group(1) for m in _SHIM_TARGET.finditer(text)}
    if len(targets) != 1:
        return None
    folder = path.resolve().parent
    script = (folder / targets.pop().replace("\\", "/")).resolve()
    try:
        script.relative_to(folder)
    except ValueError:
        return None
    if not script.is_file():
        return None
    node = _node_for(folder)
    return [node, str(script)] if node else None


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
        resolved = resolve_npm_shim(cli) if node_entry else None
        if resolved is None:
            raise LauncherError(
                f"{cli} is a .cmd/.bat shim. TaskWeave never runs CLIs through cmd.exe; point the "
                "setting at the CLI's executable (or, for an npm-installed CLI, its .js entry point)."
            )
        return resolved
    return [cli]
