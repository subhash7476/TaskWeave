"""The user guides shown on the control center's Help page.

The catalog below is the only list of files the Help page can open: a guide is looked up by its slug, never
by a path from the request, so nothing outside these files can be read. Paths are relative to the repository
root, and the wheel carries the same files under ``taskweave_mcp/help/`` (see ``force-include`` in
pyproject.toml), so relative links between guides resolve the same way in both.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# (group heading, [(slug, title, one-line summary, path relative to the repository root)])
CATALOG: list[tuple[str, list[tuple[str, str, str, str]]]] = [
    ("Getting started", [
        ("start-here", "Start here", "Choose Claude Desktop, ChatGPT or another client",
         "docs/guides/00-start-here.md"),
        ("before-you-install", "Before you install", "Python, Claude Code, repository access, download warning",
         "docs/guides/01-before-you-install.md"),
        ("install", "Install TaskWeave", "The browser installer, the optional gh path, the checksum",
         "docs/guides/02-install-taskweave.md"),
        ("first-run", "First-run setup", "Folders, health checks and the test task",
         "docs/guides/03-first-run-setup.md"),
    ]),
    ("Connect a client", [
        ("claude-desktop", "Use TaskWeave in Claude Desktop", "The Add to Claude Desktop button and the tools",
         "docs/guides/04-use-taskweave-in-claude-desktop.md"),
        ("prepare-chatgpt", "Prepare ChatGPT on OpenAI", "The tunnel, runtime key, roles and the wait",
         "docs/guides/05-prepare-chatgpt-on-openai.md"),
        ("connect-chatgpt", "Connect ChatGPT", "Launcher, tunnel client, start script, connector, first job",
         "docs/guides/06-connect-chatgpt.md"),
        ("chatgpt-tunnel", "ChatGPT tunnel: full walkthrough", "Every step of the Windows tunnel setup in detail",
         "docs/chatgpt-tunnel.md"),
    ]),
    ("Getting work done", [
        ("first-task", "Your first real task", "One read-only job from start to report",
         "docs/guides/07-your-first-real-task.md"),
        ("real-work", "Get real work done", "Permission modes, prompts, threads, sending and returning files",
         "docs/guides/08-get-real-work-done.md"),
        ("task-templates", "Task templates", "Ready-to-use prompts for common jobs",
         "docs/task-templates.md"),
    ]),
    ("Upkeep and troubleshooting", [
        ("update-move-remove", "Update, move or remove", "Upgrades, rollback, another computer and removal",
         "docs/guides/09-update-move-or-remove.md"),
        ("something-wrong", "When something is wrong", "Layer-by-layer checks and a support issue",
         "docs/guides/10-when-something-is-wrong.md"),
    ]),
    ("Reference", [
        ("readme", "TaskWeave reference (README)", "Command line, settings, HTTP transport and every option",
         "README.md"),
        ("permission-modes", "Permission modes in depth", "What each mode allows and how it is enforced",
         "docs/permission-modes.md"),
        ("docker", "TaskWeave in Docker", "Run TaskWeave and Claude Code in a container",
         "docs/docker.md"),
    ]),
]

_BY_SLUG = {slug: (title, path) for _, items in CATALOG for slug, title, _, path in items}


def guides_root() -> Path:
    """Where the guide files are: inside the installed package, or the repository for a source checkout."""
    packaged = Path(__file__).with_name("help")
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2]


def catalog() -> dict[str, Any]:
    root = guides_root()
    return {"groups": [
        {"heading": heading, "guides": [
            {"slug": slug, "title": title, "summary": summary, "path": path, "available": (root / path).is_file()}
            for slug, title, summary, path in items
        ]}
        for heading, items in CATALOG
    ]}


def read_guide(slug: str) -> dict[str, Any] | None:
    """The guide's text, or None for an unknown slug or a file this install does not have."""
    entry = _BY_SLUG.get(slug)
    if entry is None:
        return None
    title, path = entry
    try:
        text = (guides_root() / path).read_text(encoding="utf-8")
    except OSError:
        return None
    return {"slug": slug, "title": title, "path": path, "text": text}
