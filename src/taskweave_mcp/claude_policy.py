"""Claude Code's flag policy for each permission mode.

The mode itself (names, parsing, the operator ceiling) is provider-neutral and lives in
``permissions``. This module maps a validated mode to the Claude CLI flags that enforce it. Every
mode also gets the common hardening flags (see COMMON_FLAGS).

Evidence for each mechanism (real CLI 2.1.286) is summarised in docs/permission-modes.md.
"""

from __future__ import annotations

from dataclasses import dataclass

from .permissions import READ_ONLY, READ_WRITE, parse_mode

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
#
# git commit is allowed only in shapes that start with a message option. git refuses -F/--file
# together with -m and ignores -t/--template when -m is given, in every spelling: short-option
# clusters such as -aF and abbreviations such as --fil both read a file from anywhere on disk and
# cannot be listed one by one in a deny pattern. The one shape without a message is the exact
# command `git commit --amend --no-edit`, which takes nothing after it.
_COMMIT_SHAPES: tuple[str, ...] = (
    "git commit -m *", "git commit -am *", "git commit -a -m *", "git commit --all -m *",
    "git commit -q -m *", "git commit --allow-empty -m *", "git commit --amend -m *",
    "git commit --message*", "git commit --amend --no-edit",
)
_FULL_BASH_ALLOW: tuple[str, ...] = tuple(f"Bash({p})" for p in (
    "git status*", "git diff*", "git log*", "git show*", "git branch*", "git add*", *_COMMIT_SHAPES,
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
    # options that take their input from a file anywhere on disk: --no-index compares any two files,
    # --pathspec-from-file (and its abbreviations) puts a file's lines into git's error messages
    "git*--no-index*", "git*--pathspec-f*",
    # git diff also compares any two files without --no-index as soon as one path leaves the working
    # tree. Deny arguments that look like such a path: absolute (bare or quoted), parent-relative,
    # drive-letter, home-relative, or built by the shell. A quoted Windows path written with
    # backslashes ('..\x', 'C:\x') is NOT covered; see Limits in docs/permission-modes.md.
    # No rule may end in ":*": the CLI reads that as its older trailing-wildcard spelling, not as a
    # colon followed by anything (a real-CLI probe showed "git diff*:*" matching nothing).
    "git diff* /*", 'git diff*"/*', "git diff*'/*", "git diff*../*", "git diff*:/*", "git diff* ~*",
    "git diff*$*", "git diff*`*",
    # dependency installation is not permitted in any mode (pre-install dependencies instead)
    "pip install*", "pip3 install*", "python -m pip*", "npm install*", "npm i *", "npm ci*", "npm add*",
    "yarn*", "pnpm*", "cargo install*", "cargo add*", "go get*", "go install*", "dotnet add*",
    "dotnet tool*", "apt*", "brew*", "choco*", "winget*",
    # network, privilege, raw file ops and shells
    "curl*", "wget*", "ssh*", "scp*", "sudo*", "rm *", "mv *", "cp *", "bash*", "sh *", "powershell*",
    "pwsh*", "cmd*", "env*", "printenv*",
))


@dataclass(frozen=True)
class Policy:
    mode: str
    tools: tuple[str, ...]          # --tools: the only built-in tools that exist for the job
    allowed: tuple[str, ...]        # --allowedTools: pre-approved (everything else is denied)
    disallowed: tuple[str, ...]     # --disallowedTools: explicit denials (win over allows)

    @property
    def cli_flags(self) -> list[str]:
        if not self.tools:
            # No tool exists at all (tool_free). An empty --allowedTools would swallow the flags
            # after it, so it is left out; --tools "" is what removes every built-in tool.
            return [*COMMON_FLAGS, "--tools", ""]
        flags = [*COMMON_FLAGS, "--tools", ",".join(self.tools), "--allowedTools", *self.allowed]
        if self.disallowed:
            flags += ["--disallowedTools", *self.disallowed]
        return flags


def policy_for(mode: str, allow_web: bool = False, tool_free: bool = False) -> Policy:
    mode = parse_mode(mode)
    if tool_free:
        if mode != READ_ONLY:
            raise ValueError("A tool-free job is read_only.")  # never combined with a broader mode
        return Policy(mode, (), (), ())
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
