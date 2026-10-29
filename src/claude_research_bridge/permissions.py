"""Per-job permission modes and the Claude CLI policy each one maps to.

The policy is built by the server from the validated mode alone. Nothing in a prompt can
change it. Every mode also gets the common hardening flags (see COMMON_FLAGS).

Evidence for each mechanism (real CLI 2.1.286) is summarised in docs/permission-modes.md.
"""

from __future__ import annotations

from dataclasses import dataclass

READ_ONLY = "read_only"
READ_WRITE = "read_write"
FULL_REPOSITORY = "full_repository"

MODES: tuple[str, ...] = (READ_ONLY, READ_WRITE, FULL_REPOSITORY)
DEFAULT_MODE = READ_ONLY
_RANK = {mode: i for i, mode in enumerate(MODES)}

WEB_TOOLS: tuple[str, ...] = ("WebSearch", "WebFetch")

# Flags every job gets, whatever its mode.
#   --restricted           confines file tools to the working directory (symlinks/junctions that
#                          leave it are refused), ignores user/project/local settings files (so a
#                          repository cannot plant hooks or permission rules), refuses
#                          bypassPermissions, and denies writes to .git / .claude style files.
#   --strict-mcp-config    no MCP servers at all (otherwise every connector on the account, such as
#                          mail, is loaded even when --tools lists only built-ins).
#   --permission-prompts none / --permission-mode dontAsk
#                          anything not explicitly allowed is denied; nothing can prompt.
COMMON_FLAGS: tuple[str, ...] = (
    "--restricted",
    "--strict-mcp-config",
    "--permission-prompts", "none",
    "--permission-mode", "dontAsk",
)

# Flags the installed CLI must advertise in `--help`; a job fails closed if any is missing.
REQUIRED_CLI_FLAGS: tuple[str, ...] = (
    "--restricted", "--strict-mcp-config", "--permission-prompts", "--permission-mode",
    "--tools", "--allowedTools", "--disallowedTools", "--output-format",
)

_READ_TOOLS = ("Read", "Glob", "Grep")
_EDIT_TOOLS = ("Edit", "Write")

# full_repository: shell access is a prefix allow-list, NOT containment (see docs).
# git rm / git mv / git clean are the only delete/rename/move paths: git itself refuses
# paths outside the repository, which plain rm/mv would not.
_FULL_BASH_ALLOW: tuple[str, ...] = tuple(f"Bash({p})" for p in (
    "git status*", "git diff*", "git log*", "git show*", "git branch*", "git add*", "git commit*",
    "git rm*", "git mv*", "git checkout*", "git switch*", "git restore*", "git stash*", "git clean*",
    "python -m pytest*", "python -m unittest*", "pytest*",
    "npm test*", "npm run test*", "npm run build*", "npm run lint*",
    "cargo test*", "cargo build*", "cargo check*",
    "go test*", "go build*", "go vet*",
    "dotnet test*", "dotnet build*",
))
_FULL_BASH_DENY: tuple[str, ...] = tuple(f"Bash({p})" for p in (
    # git: network, configuration, global options that redirect git elsewhere, and options that
    # write or read files outside the repository (git log/diff --output, commit -F were verified
    # to escape the workspace when only a prefix allow rule was present).
    "git push*", "git remote*", "git fetch*", "git pull*", "git clone*", "git submodule*",
    "git worktree*", "git config*", "git -*", "git*--out*", "git*--exec*", "git*--upload-pack*",
    "git commit*-F*", "git commit*--file*", "git commit*--template*",
    # dependency installation is not permitted in any mode (pre-install dependencies instead)
    "pip install*", "pip3 install*", "python -m pip*", "npm install*", "npm i *", "npm ci*", "npm add*",
    "yarn*", "pnpm*", "cargo install*", "cargo add*", "go get*", "go install*", "dotnet add*",
    "dotnet tool*", "apt*", "brew*", "choco*", "winget*",
    # network, privilege, raw file ops and shells
    "curl*", "wget*", "ssh*", "scp*", "sudo*", "rm *", "mv *", "cp *", "bash*", "sh *", "powershell*",
    "pwsh*", "cmd*", "env*", "printenv*",
))


class ModeError(ValueError):
    """Invalid or not-permitted permission mode."""


@dataclass(frozen=True)
class Policy:
    mode: str
    tools: tuple[str, ...]          # --tools: the only built-in tools that exist for the job
    allowed: tuple[str, ...]        # --allowedTools: pre-approved (everything else is denied)
    disallowed: tuple[str, ...]     # --disallowedTools: explicit denials (win over allows)

    @property
    def cli_flags(self) -> list[str]:
        flags = [*COMMON_FLAGS, "--tools", ",".join(self.tools), "--allowedTools", *self.allowed]
        if self.disallowed:
            flags += ["--disallowedTools", *self.disallowed]
        return flags


def parse_mode(value: object | None) -> str:
    """Validate a requested mode. None means the default; anything else must match exactly."""
    if value is None:
        return DEFAULT_MODE
    if not isinstance(value, str) or value not in MODES:
        shown = value if isinstance(value, str) and len(value) <= 40 else type(value).__name__
        raise ModeError(
            f"Invalid permission_mode {shown!r}. Allowed values: {', '.join(MODES)}."
        )
    return value


def mode_rank(mode: str) -> int:
    return _RANK[mode]


def check_allowed(mode: str, maximum: str) -> None:
    """Raise unless `mode` does not exceed the operator's configured ceiling."""
    if mode_rank(mode) > mode_rank(maximum):
        raise ModeError(
            f"permission_mode {mode!r} is not permitted on this server (maximum: {maximum!r}). "
            "The server operator can raise TASKWEAVE_MAX_PERMISSION_MODE (the older MODEL_CLI_ and CLAUDE_BRIDGE_ names are deprecated)."
        )


def policy_for(mode: str, allow_web: bool = False) -> Policy:
    mode = parse_mode(mode)
    web = WEB_TOOLS if allow_web else ()
    if mode == READ_ONLY:
        tools = (*_READ_TOOLS, *web)
        return Policy(mode, tools, tools, ())
    if mode == READ_WRITE:
        tools = (*_READ_TOOLS, *_EDIT_TOOLS, *web)
        return Policy(mode, tools, tools, ())
    tools = (*_READ_TOOLS, *_EDIT_TOOLS, "Bash", *web)
    allowed = (*_READ_TOOLS, *_EDIT_TOOLS, *web, *_FULL_BASH_ALLOW)
    return Policy(mode, tools, allowed, _FULL_BASH_DENY)


def advisory_text(mode: str) -> str:
    """Prompt text describing the mode. ADVISORY ONLY: the CLI flags are what enforce it."""
    if mode == READ_ONLY:
        return ("- This is a READ-ONLY task. You cannot create, modify or delete files or run commands; "
                "do not try.\n")
    if mode == READ_WRITE:
        return ("- You may read, create and edit files in the current working directory. You cannot delete, "
                "rename or move files or run commands; do not try.\n")
    return ("- You may read, create, edit, delete, rename and move files in the repository, run the "
            "approved test/build commands and local git commands. Do not push, change git config, install "
            "dependencies or access the network.\n")
