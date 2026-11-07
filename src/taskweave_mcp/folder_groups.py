"""Folder groups: a parent folder registered once whose immediate subfolders are working folders.

Each subfolder becomes a working folder named after it, with the group's highest mode, so a new repository
cloned into the parent is usable without a settings change (docs/architecture/folder-routing-plan.md, PR 5).
The group's folders are listed again before each job (job_policy._refresh_folders).

What is skipped, with a note for Health: hidden folders (a leading dot), links and junctions (they could
point anywhere, and only the parent was approved), names that are not valid folder names, the jobs folder,
a subfolder without ``.git`` when the group only takes repositories, and names already taken. A folder
listed by name always wins over a group's subfolder of the same name, and an earlier group over a later one.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from . import config as cfg
from .pathing import is_link_like

MAX_PER_GROUP = 200  # folders taken from one group; more are skipped with a note


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def expand(
    groups: Sequence[cfg.FolderGroup], named: Sequence[cfg.NamedFolder], jobs_dir: Path
) -> tuple[tuple[cfg.NamedFolder, ...], tuple[str, ...]]:
    """The working folders the groups hold, and notes about what was skipped. Never raises: a group that
    cannot be listed adds a note and no folders."""
    taken = {cfg.WORKSPACE_FOLDER, *(f.name.casefold() for f in named)}
    found: list[cfg.NamedFolder] = []
    notes: list[str] = []
    for group in groups:
        try:
            children = sorted((c for c in group.path.iterdir()), key=lambda c: c.name.casefold())
        except OSError as exc:
            notes.append(f"Cannot list the folder group {group.path} ({exc.strerror or type(exc).__name__}).")
            continue
        count = 0
        for child in children:
            name = child.name
            if name.startswith("."):
                continue  # hidden: never a working folder, and not worth a note
            try:
                if is_link_like(child) or not child.is_dir():
                    if is_link_like(child):
                        notes.append(f"{group.path}: skipped {name!r}, a link or junction.")
                    continue
                resolved = child.resolve()
            except OSError:
                continue
            if _inside(resolved, jobs_dir) or _inside(jobs_dir, resolved):
                notes.append(f"{group.path}: skipped {name!r}, which holds or is the jobs folder.")
                continue
            if group.git_only and not os.path.lexists(child / ".git"):
                continue  # not a repository; the group only takes repositories
            if not cfg.FOLDER_NAME_RE.fullmatch(name):
                notes.append(f"{group.path}: skipped {name!r}; a folder name uses letters, digits, - and _ "
                             "(up to 40).")
                continue
            if name.casefold() in taken:
                owner = "a folder listed by name" if any(f.name.casefold() == name.casefold() for f in named) \
                    else ("the workspace" if name.casefold() == cfg.WORKSPACE_FOLDER else "another group")
                notes.append(f"{group.path}: skipped {name!r}; the name is already used by {owner}.")
                continue
            if count >= MAX_PER_GROUP:
                notes.append(f"{group.path}: only the first {MAX_PER_GROUP} subfolders are working folders.")
                break
            taken.add(name.casefold())
            found.append(cfg.NamedFolder(name, resolved, group.max_mode, group.path))
            count += 1
    return tuple(found), tuple(notes)
