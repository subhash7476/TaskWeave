"""Keep the user guides true (release plan WP4, D12 to D16).

The guide set is written later, so the real-guide test skips until ``docs/guides/`` exists. Every
rule has a deliberately broken fixture below, so the checker itself is tested first.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import unicodedata
from datetime import date
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

import pytest

from taskweave_mcp import __version__ as PACKAGE_VERSION
from taskweave_mcp import verified_manifest

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ROOT / "docs" / "guides"
README = ROOT / "README.md"
RELEASE_DOCS = ROOT / "docs" / "release"
CHANGELOG = ROOT / "CHANGELOG.md"

REQUIRED_SECTIONS = (
    "goal and time", "you need", "steps", "you should see", "if it does not match", "done when", "next",
)
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
SECTION = re.compile(r"^##\s+(?:\d+[.)]\s*)?(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```+|~~~+)")
LINK = re.compile(r"\[[^\]]*\]\(\s*<?([^)>\s]+)>?(?:\s+\"[^\"]*\")?\s*\)")
PROMPT = re.compile(r"^\s*(?:PS[^>]*>|>|\$)\s*")
VERIFIED = re.compile(
    r"^\s*(?:>\s*)?(?:\*\*)?Verified with TaskWeave (?P<taskweave>[^\s,]+), "
    r"(?:tunnel-client (?P<tunnel>[^\s,]+)|tunnel-client: not used), "
    r"on (?P<date>\d{4}-\d{2}-\d{2})(?:\*\*)?\s*$",
    re.MULTILINE,
)
VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$")
NUMBERED = re.compile(r"^\s*\d+\.\s+")
# A link to a file of this repository at some tag or branch, as the release notes write them.
REPO_BLOB = re.compile(
    r"^https://github\.com/subhash7476/TaskWeave/blob/[^/]+/(?P<path>[^#?]+)(?:#(?P<anchor>.*))?$", re.IGNORECASE,
)

# The drive-letter and key parts are assembled from pieces so this file never matches the
# repository's own hygiene scan (tests/ is not excluded).
HYGIENE = (
    (re.compile(r"[A-Za-z]:" + re.escape("\\") + r"Users" + re.escape("\\")), "a personal Windows path"),
    (re.compile(re.escape("/") + "Users" + re.escape("/")), "a personal macOS path"),
    (re.compile(r"tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}"), "a tunnel ID"),
    (re.compile(r"sk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{40,}"), "a key-shaped string"),
)


# ------------------------------------------------------------------ Markdown pieces


def _lines_outside_fences(text: str):
    fenced = False
    fence = ""
    for lineno, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if match:
            if not fenced:
                fenced, fence = True, match.group(1)[0]
            elif line.strip().startswith(fence * 3):
                fenced = False
            continue
        if not fenced:
            yield lineno, line


def fenced_lines(text: str):
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = FENCE.match(lines[index])
        if not match:
            index += 1
            continue
        fence = match.group(1)[0]
        index += 1
        while index < len(lines) and not lines[index].strip().startswith(fence * 3):
            yield index + 1, lines[index]
            index += 1
        index += 1


def slugify(heading: str) -> str:
    text = re.sub(r"`([^`]*)`", r"\1", heading)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    return re.sub(r"\s+", "-", text)


def anchors(text: str) -> set[str]:
    seen: dict[str, int] = {}
    found: set[str] = set()
    for line in text.splitlines():
        match = HEADING.match(line)
        if not match:
            continue
        base = slugify(match.group(2))
        if not base:
            continue
        count = seen.get(base, 0)
        found.add(base if count == 0 else f"{base}-{count}")
        seen[base] = count + 1
    return found


def markdown_links(text: str):
    for lineno, line in _lines_outside_fences(text):
        line = re.sub(r"`[^`]*`", "", line)
        for match in LINK.finditer(line):
            yield lineno, match.group(1)


def split_command(line: str) -> list[str]:
    """Split on whitespace, honouring single and double quotes; keep backslashes literal."""
    tokens: list[str] = []
    current: list[str] = []
    quote = ""
    for char in line.strip():
        if quote:
            if char == quote:
                quote = ""
            else:
                current.append(char)
        elif char in "\"'":
            quote = char
        elif char.isspace():
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(char)
    if current:
        tokens.append("".join(current))
    return tokens


def command_name(token: str) -> str:
    base = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def command_tokens(line: str) -> list[str]:
    """The words of one command; PowerShell's call operator (`& "C:\\...\\taskweave.exe" ...`) is dropped,
    so a command typed by its full path is checked like the bare command."""
    tokens = split_command(line)
    return tokens[1:] if tokens[:1] == ["&"] else tokens


def command_lines(text: str):
    previous = None
    for lineno, line in fenced_lines(text):
        if previous is not None:
            if previous[1].rstrip().endswith("\\"):
                previous = (previous[0], previous[1][:-1] + " " + line.strip())
                continue
            tokens = command_tokens(previous[1])
            if tokens:
                yield previous[0], tokens
            previous = None
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "::")) or stripped.lower().startswith("rem "):
            continue
        previous = (lineno, PROMPT.sub("", stripped))
    if previous is not None:
        tokens = command_tokens(previous[1])
        if tokens:
            yield previous[0], tokens


# ------------------------------------------------------------------ the real parsers


def flags_of(parser) -> tuple[set[str], set[str]]:
    flags: set[str] = set()
    boolean: set[str] = set()
    for action in parser._actions:
        for option in action.option_strings:
            flags.add(option)
            if action.nargs == 0:
                boolean.add(option)
    return flags, boolean


@lru_cache(maxsize=1)
def schemas() -> dict[str, dict]:
    from taskweave_mcp.__main__ import build_parser

    parser = build_parser()
    top_flags, top_boolean = flags_of(parser)
    subcommands = {}
    for action in parser._actions:
        if action.__class__.__name__ == "_SubParsersAction":
            for name, subparser in action.choices.items():
                sub_flags, sub_boolean = flags_of(subparser)
                subcommands[name] = {"flags": sub_flags, "boolean": sub_boolean}
    result = {
        "taskweave": {"flags": top_flags, "boolean": top_boolean, "subcommands": subcommands},
    }
    for command, module in (("taskweave-control", "taskweave_mcp.control"),
                            ("taskweave-viewer", "taskweave_mcp.viewer")):
        result[command] = help_schema(module)
    return result


def help_schema(module: str) -> dict:
    """Read the flags from the command's real --help output."""
    result = subprocess.run([sys.executable, "-m", module, "--help"], capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(f"could not read {module} --help: {result.stderr.strip()}")
    flags = {"-h", "--help"}
    boolean = {"-h", "--help"}
    for line in result.stdout.splitlines():
        # A flag without help text (`  --port PORT`) ends the line instead of being followed by its help.
        match = re.match(r"^\s+(?:-\w,\s+)?(--[A-Za-z0-9-]+)(?:\s+([A-Z][A-Z0-9_-]*))?(?:\s{2,}|\s*$)", line)
        if not match:
            continue
        flag, metavar = match.groups()
        flags.add(flag)
        if metavar is None:
            boolean.add(flag)
    return {"flags": flags, "boolean": boolean, "subcommands": {}}


# ------------------------------------------------------------------ rules


def check_sections(text: str, name: str) -> list[str]:
    positions = []
    for lineno, line in enumerate(text.splitlines(), 1):
        match = SECTION.match(line)
        if match:
            positions.append((lineno, match.group(1).strip().lower()))
    names = [section for _, section in positions]
    errors = []
    found = []
    for required in REQUIRED_SECTIONS:
        index = names.index(required) if required in names else None
        if index is None:
            errors.append(f"{name}:1: sections: missing the '## {required.title()}' section.")
        else:
            found.append((index, required, positions[index][0]))
    for (first_index, first, _), (second_index, second, second_line) in zip(found, found[1:], strict=False):
        if second_index < first_index:
            errors.append(f"{name}:{second_line}: sections: '{second}' comes before '{first}'.")
    return errors


def section_body(text: str, name: str):
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        match = SECTION.match(line)
        if match and match.group(1).strip().lower() == name:
            start = index
            break
    if start is None:
        return 1, []
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if SECTION.match(lines[index]):
            end = index
            break
    return start + 1, lines[start + 1:end]


def numbered(lines) -> int:
    return sum(1 for line in lines if NUMBERED.match(line))


def split_substeps(body, first_line: int):
    chunks = []
    title, title_line, current = None, first_line, []
    for offset, line in enumerate(body):
        match = re.match(r"^#{3,4}\s+(.+?)\s*#*\s*$", line)
        if match:
            if title is not None or current:
                chunks.append((title, title_line, current))
            title, title_line, current = match.group(1).strip(), first_line + offset, []
        else:
            current.append(line)
    if title is not None or current:
        chunks.append((title, title_line, current))
    return [chunk for chunk in chunks if chunk[0] is not None or chunk[2]]


def check_step_budget(text: str, name: str) -> list[str]:
    heading_line, body = section_body(text, "steps")
    if not body:
        return []
    chunks = split_substeps(body, heading_line + 1)
    headings = [chunk for chunk in chunks if chunk[0] is not None]
    errors = []
    if name.startswith("06") and headings:
        if len(headings) > 6:
            errors.append(f"{name}:{heading_line}: step budget: guide 6 has {len(headings)} sub-steps; the cap is 6.")
        for title, line, chunk in chunks:
            count = numbered(chunk)
            if count > 12:
                errors.append(
                    f"{name}:{line}: step budget: sub-step '{title}' has {count} numbered steps; the cap is 12."
                )
    else:
        count = numbered(body)
        if count > 25:
            errors.append(f"{name}:{heading_line}: step budget: {count} numbered steps; the cap is 25.")
    return errors


def check_glossary(text: str, name: str) -> list[str]:
    if name.startswith("00") and not re.search(r"^#{1,6}\s+Glossary\b", text, re.MULTILINE | re.IGNORECASE):
        return [f"{name}:1: glossary: guide 0 needs a '## Glossary' heading."]
    return []


def version_key(value: str):
    match = VERSION.match(value)
    if not match:
        return None
    major, minor, patch, pre, number = match.groups()
    return (int(major), int(minor), int(patch), 1 if pre is None else 0, int(number or 0))


def check_version(text: str, name: str) -> list[str]:
    matches = list(VERIFIED.finditer(text))
    if not matches:
        return [f"{name}:1: version: add 'Verified with TaskWeave X, tunnel-client Y, on YYYY-MM-DD'."]
    errors = []
    package_key = version_key(PACKAGE_VERSION) or (0, 0, 0, 1, 0)
    for match in matches:
        line = text.count("\n", 0, match.start()) + 1
        taskweave = match.group("taskweave")
        key = version_key(taskweave)
        if key is None:
            errors.append(f"{name}:{line}: version: cannot read TaskWeave version {taskweave!r}.")
        elif key > package_key:
            errors.append(
                f"{name}:{line}: version: TaskWeave {taskweave} is newer than the package's {PACKAGE_VERSION}."
            )
        tunnel = match.group("tunnel")
        if tunnel is not None and tunnel not in verified_manifest.VERIFIED_VERSIONS:
            errors.append(
                f"{name}:{line}: version: tunnel-client {tunnel} is not in verified_manifest.VERIFIED_VERSIONS."
            )
        try:
            date.fromisoformat(match.group("date"))
        except ValueError:
            errors.append(f"{name}:{line}: version: {match.group('date')!r} is not a real date.")
    return errors


def check_links(text: str, path: Path) -> list[str]:
    errors = []
    for lineno, target in markdown_links(text):
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
            continue
        path_part, _, anchor = target.partition("#")
        path_part, anchor = unquote(path_part), unquote(anchor)
        target_path = path if not path_part else (path.parent / path_part).resolve()
        if not target_path.is_file():
            errors.append(f"{path.name}:{lineno}: links: {target!r} does not point to a file.")
            continue
        if not anchor:
            continue
        if target_path.suffix.lower() != ".md":
            errors.append(f"{path.name}:{lineno}: links: {target!r} uses an anchor outside a Markdown file.")
            continue
        try:
            target_text = target_path.read_text(encoding="utf-8")
        except OSError:
            errors.append(f"{path.name}:{lineno}: links: could not read {target_path.name}.")
            continue
        if anchor not in anchors(target_text):
            errors.append(f"{path.name}:{lineno}: links: no heading #{anchor} in {target_path.name}.")
    return errors


def check_commands(text: str, name: str) -> list[str]:
    errors = []
    for lineno, tokens in command_lines(text):
        if not tokens:
            continue
        command = command_name(tokens[0])
        if command not in schemas():
            continue
        schema = schemas()[command]
        current = schema
        index = 1
        while index < len(tokens):
            token = tokens[index]
            if token in ("-h", "--help"):
                index += 1
                continue
            if token.startswith("-") and token != "-":
                flag = token.split("=", 1)[0]
                if flag not in current["flags"]:
                    errors.append(
                        f"{name}:{lineno}: commands: {command} does not have the flag {flag!r}; "
                        f"run {command} --help to see the real flags."
                    )
                if "=" not in token and flag not in current["boolean"]:
                    index += 2
                else:
                    index += 1
                continue
            if current is schema and schema["subcommands"]:
                if token in schema["subcommands"]:
                    current = schema["subcommands"][token]
                    index += 1
                    continue
                errors.append(
                    f"{name}:{lineno}: commands: {command} does not have the command {token!r}; "
                    f"use one of {', '.join(sorted(schema['subcommands']))}."
                )
                index += 1
                continue
            index += 1
    return errors


def check_tunnel_client(text: str, name: str) -> list[str]:
    errors = []
    for lineno, tokens in command_lines(text):
        if command_name(tokens[0]) != "tunnel-client":
            continue
        rest = tokens[1:]
        if "--version" in rest:
            if not any(surface.name.startswith("--version") for surface in verified_manifest.SURFACES):
                errors.append(f"{name}:{lineno}: tunnel-client: --version is not in verified_manifest.SURFACES.")
            continue
        phrase = []
        for token in rest:
            if token.startswith("-"):
                break
            phrase.append(token)
        if not phrase:
            continue
        command = " ".join(phrase).lower()
        if not any(surface.name.lower() == command or surface.name.lower().startswith(command + " ")
                   for surface in verified_manifest.SURFACES):
            errors.append(
                f"{name}:{lineno}: tunnel-client: {command!r} is not a surface in verified_manifest.SURFACES; "
                "add the verified surface or use a listed command."
            )
    return errors


def strip_inline_code_and_quotes(line: str) -> str:
    line = re.sub(r"`[^`]*`", "", line)
    for left, right in (('"', '"'), ("'", "'"), ("\u201c", "\u201d"), ("\u2018", "\u2019")):
        line = re.sub(re.escape(left) + r"[^" + re.escape(right) + r"]*" + re.escape(right), "", line)
    return line


def check_plain_words(text: str, name: str) -> list[str]:
    errors = []
    for lineno, line in _lines_outside_fences(text):
        if re.search(r"\bconfigure\b", strip_inline_code_and_quotes(line), re.IGNORECASE):
            errors.append(
                f"{name}:{lineno}: plain words: do not write 'configure'; say what to do, or use 'config' "
                "or 'configuration'."
            )
    return errors


def check_hygiene(text: str, name: str) -> list[str]:
    errors = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for pattern, label in HYGIENE:
            if pattern.search(line):
                errors.append(f"{name}:{lineno}: hygiene: {label}. Remove it or build a fake value at run time.")
    return errors


def check_control_characters(text: str, name: str) -> list[str]:
    """Any control character but a newline. The usual cause is a Windows path written into a Python or
    JSON string, where a backslash sequence such as \\t became a real TAB (%APPDATA%<TAB>unnel-client)."""
    errors = []
    # split("\n"), not splitlines(): splitlines() would itself swallow \r, \v, \f and other separators.
    for lineno, line in enumerate(text.split("\n"), 1):
        for column, char in enumerate(line, 1):
            if unicodedata.category(char) == "Cc":
                errors.append(
                    f"{name}:{lineno}: control characters: U+{ord(char):04X} at column {column}. Write the "
                    "backslash and the letter (for example \\t) or a space instead."
                )
    return errors


def check_repository_links(text: str, name: str) -> list[str]:
    """Links to this repository's files at a tag (the release notes' form) must name a file and heading
    that exist in this checkout; a tag that is not cut yet cannot be checked any other way."""
    errors = []
    for lineno, target in markdown_links(text):
        match = REPO_BLOB.match(target)
        if not match:
            continue
        relative = unquote(match.group("path"))
        path = ROOT / relative
        if not path.is_file():
            errors.append(f"{name}:{lineno}: repository links: {relative!r} is not a file in this repository.")
            continue
        anchor = unquote(match.group("anchor") or "")
        if anchor and path.suffix.lower() == ".md" and anchor not in anchors(path.read_text(encoding="utf-8")):
            errors.append(f"{name}:{lineno}: repository links: no heading #{anchor} in {relative}.")
    return errors


def problems(text: str, path: Path) -> list[str]:
    name = path.name
    return (
        check_sections(text, name)
        + check_version(text, name)
        + check_links(text, path)
        + check_commands(text, name)
        + check_tunnel_client(text, name)
        + check_plain_words(text, name)
        + check_step_budget(text, name)
        + check_glossary(text, name)
        + check_hygiene(text, name)
        + check_control_characters(text, name)
    )


# ------------------------------------------------------------------ fixtures and their tests


def good_guide() -> str:
    return f"""# A guide

Verified with TaskWeave {PACKAGE_VERSION}, tunnel-client {verified_manifest.VERIFIED_VERSIONS[0]}, on 2026-11-03

## Goal and time
About a minute.

## You need
Python 3.10 or newer.

## Steps
1. Run `taskweave doctor --json`.
2. Run `tunnel-client doctor`.

## You should see
Two lines, each ending in `ok`.

## If it does not match

| What you see | What to do |
| --- | --- |
| An error | Read it. |

## Done when
Both commands pass.

## Next
Read the next guide.
"""


def with_steps(text: str, body: str) -> str:
    # A function, not a replacement string: a Windows path's backslashes must not be read as escapes.
    return re.sub(r"## Steps\n.*?\n## You should see", lambda _: "## Steps\n" + body + "\n## You should see", text,
                  flags=re.DOTALL)


def assert_named(errors: list[str], rule: str) -> None:
    assert any(rule in error and re.search(r":\d+:", error) for error in errors), errors


def test_a_valid_fixture_passes():
    assert problems(good_guide(), Path("01-install.md")) == []


def test_a_guide_with_a_broken_link_fails(tmp_path):
    guides = tmp_path / "guides"
    guides.mkdir()
    (guides / "01-next.md").write_text(good_guide(), encoding="utf-8")
    guide = guides / "01-install.md"
    guide.write_text(good_guide() + "\n[Next](01-missing.md)\n", encoding="utf-8")
    errors = problems(guide.read_text(encoding="utf-8"), guide)
    assert_named(errors, "links:")
    assert any("01-missing.md" in error for error in errors)


def test_a_guide_with_a_broken_readme_anchor_fails(tmp_path):
    (tmp_path / "README.md").write_text("# TaskWeave\n\n## Install\n", encoding="utf-8")
    guides = tmp_path / "guides"
    guides.mkdir()
    guide = guides / "01-install.md"
    guide.write_text(good_guide() + "\n[Install](../README.md#install)\n"
                     "[Missing](../README.md#does-not-exist)\n", encoding="utf-8")
    errors = problems(guide.read_text(encoding="utf-8"), guide)
    assert_named(errors, "links:")
    assert any("does-not-exist" in error for error in errors)


def test_a_guide_missing_a_section_fails():
    text = good_guide().replace("## Done when\nBoth commands pass.\n", "")
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "sections:")
    assert any("Done When" in error or "done when" in error.lower() for error in errors)


def test_sections_in_the_wrong_order_fail():
    text = good_guide().replace(
        "## Done when\nBoth commands pass.\n\n## Next\nRead the next guide.\n",
        "## Next\nRead the next guide.\n\n## Done when\nBoth commands pass.\n",
    )
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "sections:")
    assert any("comes before" in error for error in errors)


def test_anchors_follow_the_github_rules():
    text = "# Title\n## Use with Claude Desktop (stdio)\n## Releasing (maintainer)\n## A `code` heading\n"
    assert anchors(text) == {
        "title", "use-with-claude-desktop-stdio", "releasing-maintainer", "a-code-heading",
    }


def test_an_unknown_taskweave_flag_fails():
    text = good_guide().replace("## Steps\n1. Run `taskweave doctor --json`.\n2. Run `tunnel-client doctor`.\n",
                                "## Steps\n```powershell\ntaskweave doctor --bogus\n```\n")
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "commands:")
    assert any("--bogus" in error for error in errors)


def test_an_unknown_tunnel_client_subcommand_fails():
    text = good_guide().replace(
        "2. Run `tunnel-client doctor`.",
        "2. Run this:\n\n```powershell\ntunnel-client frobnicate\n```\n",
    )
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "tunnel-client:")
    assert any("frobnicate" in error for error in errors)


def test_a_newer_taskweave_version_fails():
    text = good_guide().replace(f"TaskWeave {PACKAGE_VERSION},", "TaskWeave 99.0.0,")
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "version:")
    assert any("newer" in error for error in errors)


def test_an_unverified_tunnel_client_version_fails():
    text = re.sub(r"tunnel-client [\d.]+,", "tunnel-client 99.0.0,", good_guide())
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "version:")
    assert any("VERIFIED_VERSIONS" in error for error in errors)


def test_configure_is_refused_but_allowed_forms_pass():
    bad = good_guide() + "\nConfigure the tunnel before you start.\n"
    errors = problems(bad, Path("01-install.md"))
    assert_named(errors, "plain words:")

    allowed = good_guide() + (
        "\nThe configuration file is safe. Run `taskweave --config file` if needed. "
        "Claude Desktop's *Edit Config* label is safe, and so is the quoted error \"configure failed\".\n"
    )
    assert not [error for error in problems(allowed, Path("01-install.md")) if "plain words:" in error]


def test_guide_zero_needs_a_glossary():
    errors = problems(good_guide(), Path("00-start-here.md"))
    assert_named(errors, "glossary:")
    with_glossary = good_guide() + "\n## Glossary\nA short list.\n"
    assert not [error for error in problems(with_glossary, Path("00-start-here.md")) if "glossary:" in error]


def test_guide_six_allows_six_substeps_of_twelve():
    substeps = "\n".join(
        f"### Sub-step {number}\n" + "\n".join(f"{step}. Do a thing." for step in range(1, 13))
        for number in range(1, 7)
    )
    assert not [error for error in problems(with_steps(good_guide(), substeps), Path("06-connect-chatgpt.md"))
                if "step budget:" in error]


def test_guide_six_refuses_seven_substeps():
    substeps = "\n".join(
        f"### Sub-step {number}\n1. Do a thing." for number in range(1, 8)
    )
    errors = problems(with_steps(good_guide(), substeps), Path("06-connect-chatgpt.md"))
    assert_named(errors, "step budget:")
    assert any("cap is 6" in error for error in errors)


def test_guide_six_refuses_thirteen_steps_in_one_substep():
    substeps = "### Sub-step 1\n" + "\n".join(f"{step}. Do a thing." for step in range(1, 14))
    errors = problems(with_steps(good_guide(), substeps), Path("06-connect-chatgpt.md"))
    assert_named(errors, "step budget:")
    assert any("cap is 12" in error for error in errors)


def test_a_long_guide_without_substeps_is_refused():
    steps = "\n".join(f"{number}. Do a thing." for number in range(1, 27))
    errors = problems(with_steps(good_guide(), steps), Path("01-install.md"))
    assert_named(errors, "step budget:")
    assert any("cap is 25" in error for error in errors)


def test_personal_paths_tunnel_ids_and_keys_are_named():
    path = "C:" + "\\" + "Users" + "\\" + "someone" + "\\" + "TaskWeave"
    tunnel = "tunnel_" + "a" * 32
    key = "sk-" + "proj-" + "b" * 40
    text = good_guide() + f"\n{path}\n{tunnel}\n{key}\n"
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "hygiene:")
    for label in ("personal Windows path", "tunnel ID", "key-shaped string"):
        assert any(label in error for error in errors)


def test_the_real_parsers_accept_the_commands_the_guides_will_use():
    block = "\n".join((
        "```powershell",
        "taskweave --transport stdio",
        "taskweave-control --setup",
        "taskweave-viewer --jobs-dir jobs --no-open",
        # --port has no help text in either command's --help output.
        "taskweave-viewer --jobs-dir jobs --port 8766",
        "taskweave-control --port 8765 --setup",
        "tunnel-client init --profile-dir D",
        "tunnel-client profiles list --profile-dir D --json",
        "tunnel-client dev proxy --mcp-command X",
        "tunnel-client --version",
        "```",
    ))
    errors = problems(with_steps(good_guide(), block), Path("01-install.md"))
    assert not [error for error in errors if "commands:" in error or "tunnel-client:" in error], errors


def test_a_command_typed_by_its_full_path_is_checked_like_the_bare_command():
    exe = "$env:LOCALAPPDATA\\TaskWeave\\venv\\Scripts\\taskweave.exe"
    good = f'```powershell\n& "{exe}" --version\n& "{exe}" doctor --profile taskweave --json\n```'
    assert not [e for e in problems(with_steps(good_guide(), good), Path("01-install.md")) if "commands:" in e]
    bad = f'```powershell\n& "{exe}" doctor --bogus\n```'
    errors = problems(with_steps(good_guide(), bad), Path("01-install.md"))
    assert_named(errors, "commands:")
    assert any("--bogus" in error for error in errors)


def test_a_control_character_is_named_with_its_line_and_column():
    # "\t" here is a real TAB: the exact way README.md once lost the backslash of %APPDATA%\tunnel-client.
    text = good_guide() + "\nProfiles were in `%APPDATA%\tunnel-client`.\n"
    errors = problems(text, Path("01-install.md"))
    assert_named(errors, "control characters:")
    assert any("U+0009" in error and "column 28" in error for error in errors), errors
    for char in ("\r", "\x0b", "\x0c", "\x1b", "\x7f", "\x85"):
        assert check_control_characters(f"a{char}b\n", "x.md"), repr(char)
    assert check_control_characters("plain text\nand a second line\n", "x.md") == []


def test_a_broken_repository_link_is_named():
    blob = "https://github.com/subhash7476/TaskWeave/blob/v9.9.9/"
    good = f"[Install]({blob}README.md#install) [Guide]({blob}docs/guides/02-install-taskweave.md)\n"
    assert check_repository_links(good, "notes.md") == []
    for target in ("docs/release/does-not-exist.md", "README.md#no-such-heading"):
        errors = check_repository_links(f"\n[Record]({blob}{target})\n", "notes.md")
        assert_named(errors, "repository links:")
        assert any(":2:" in error for error in errors), errors


# ------------------------------------------------------------------ the whole repository


def tracked_markdown() -> list[Path]:
    """Every Markdown file git tracks or would add (an sdist has no .git: then the ones it ships)."""
    git = shutil.which("git")
    if (ROOT / ".git").exists() and git:
        result = subprocess.run([git, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.md"],
                                cwd=ROOT, capture_output=True, timeout=60)
        if result.returncode == 0:
            names = {name for name in result.stdout.decode("utf-8").split("\0") if name}
            return sorted(path for path in (ROOT / name for name in names) if path.is_file())
    return sorted([README, *ROOT.glob("docs/**/*.md")])


def test_markdown_files_have_no_control_characters():
    files = tracked_markdown()
    assert README in files
    errors = []
    for path in files:
        # Bytes, not read_text(): text mode would turn a stray \r into a newline and hide it.
        text = path.read_bytes().decode("utf-8")
        errors += check_control_characters(text, path.relative_to(ROOT).as_posix())
    assert not errors, "\n".join(errors)


def test_release_notes_and_changelog_links_resolve():
    files = sorted(RELEASE_DOCS.glob("*.md")) + ([CHANGELOG] if CHANGELOG.is_file() else [])
    if not files:
        pytest.skip("the release notes and changelog are not shipped in the sdist")
    errors = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        errors += check_repository_links(text, path.name) + check_links(text, path)
    assert not errors, "\n".join(errors)


# ------------------------------------------------------------------ the real guides


@pytest.mark.skipif(not GUIDES.is_dir(), reason="the guides are written in WP6")
def test_the_real_guides_pass():
    files = sorted(path for path in GUIDES.glob("*.md") if path.name != "README.md")
    if not files:
        pytest.skip("the guides are written in WP6")
    errors = []
    for path in files:
        errors += problems(path.read_text(encoding="utf-8"), path)
    index = GUIDES / "README.md"
    if index.is_file():
        text = index.read_text(encoding="utf-8")
        errors += check_links(text, index) + check_hygiene(text, index.name)
    assert not errors, "\n".join(errors)
