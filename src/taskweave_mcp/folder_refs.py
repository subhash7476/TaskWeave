"""Absolute paths a prompt names, compared with the folders a job can reach.

TaskWeave never takes a job's folder from the prompt: the caller picks it by name (``folder``), or the
thread or the operator's default decides. A prompt that names an absolute path the job cannot reach is
still worth flagging at once, so the caller can correct the request instead of waiting for a report that
says the path was refused (``docs/architecture/folder-routing-plan.md``, PR 1).

Pure functions, no I/O: paths are compared as text after normalising (separators, and case on Windows),
never resolved on disk, so a prompt can never make TaskWeave touch a path.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

# A drive path (C:\ or C:/) or a UNC path (\\server\share\), not glued to a word or another path.
_WINDOWS_PATH = re.compile(r"(?<![\w\\/:.])(?:[A-Za-z]:[\\/]|\\\\[^\\/\s\"'<>|]+[\\/])[^\s\"'<>|*?`]*")
# A POSIX path with at least two parts (/home/me), not part of a URL, a fraction or "and/or".
_POSIX_PATH = re.compile(r"(?<![\w\\/:.~])/[\w.~-][^\s/\"'<>|*?`]*/[^\s\"'<>|*?`]*")
# What may follow a folder's path when the text goes on: a separator, the end of the path, or punctuation.
_ENDS = set(" \t\r\n\"'`)]}>,;")
_SOFT_ENDS = set(".:!?")  # sentence punctuation, but only when the text ends or a space follows

MAX_REFS = 5  # warnings per job; a prompt full of paths does not flood the response
MAX_SHOWN_CHARS = 160


@dataclass(frozen=True)
class PathRef:
    """An absolute path the prompt names that the job cannot reach.

    ``text`` is the path as the caller wrote it (shortened when long). ``folder`` is the working
    folder that holds it, when one does, else None.
    """

    text: str
    folder: str | None


def _is_windows(windows: bool | None) -> bool:
    return os.name == "nt" if windows is None else windows


def normalise(text: str, *, windows: bool | None = None) -> str:
    """Compare-ready text: on Windows ``/`` becomes ``\\`` and case is folded (drive letter included)."""
    if _is_windows(windows):
        return text.replace("/", "\\").casefold()
    return text


def _root(path: Path | str, windows: bool) -> str | None:
    text = str(path)
    # Decided by the text and the platform flag, not by this host's pathlib, so either form tests anywhere.
    absolute = (re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith(("\\\\", "//"))) if windows \
        else text.startswith("/")
    if not absolute:
        return None  # a relative folder (tests use ".") never matches a prompt path
    sep = "\\" if windows else "/"
    root = normalise(text, windows=windows)
    stripped = root.rstrip(sep)
    # Keep a drive or file-system root's separator ("c:\" or "/"); strip it from every other folder.
    if not stripped or (windows and re.fullmatch(r"[a-z]:", stripped)):
        return root if root.endswith(sep) else root + sep
    return stripped


def _inside(candidate: str, root: str, windows: bool) -> bool:
    """``candidate`` (normalised text from where a path starts) begins with ``root`` at a boundary."""
    if not candidate.startswith(root):
        return False
    sep = "\\" if windows else "/"
    if root.endswith(sep):
        return True
    rest = candidate[len(root):]
    if not rest or rest[0] == sep or rest[0] in _ENDS:
        return True
    return rest[0] in _SOFT_ENDS and (len(rest) == 1 or rest[1] in _ENDS)


def _starts(prompt: str, windows: bool) -> Iterable[re.Match[str]]:
    yield from _WINDOWS_PATH.finditer(prompt)
    if not windows:
        yield from _POSIX_PATH.finditer(prompt)


def _shown(text: str) -> str:
    text = text.rstrip(".,;:!?)]}")
    return text if len(text) <= MAX_SHOWN_CHARS else text[: MAX_SHOWN_CHARS - 3] + "..."


def unreachable_paths(
    prompt: str,
    *,
    reachable: Sequence[Path | str],
    folders: Sequence[tuple[str, Path | str]],
    windows: bool | None = None,
) -> list[PathRef]:
    """Each absolute path in ``prompt`` outside every folder in ``reachable``, in prompt order.

    ``reachable`` are the job's working folder and the folders it may also read (data folders).
    ``folders`` are all working folders by name, the workspace included; when an unreachable path
    lies in one of them, the ref names it (the longest match wins when folders nest). A path written
    with spaces is matched against each folder's full path, because the text after the path's start
    is compared, not just the first word. At most :data:`MAX_REFS` refs, one per path.
    """
    win = _is_windows(windows)
    reach = [r for r in (_root(p, win) for p in reachable) if r]
    named = sorted(
        ((name, r) for name, r in ((n, _root(p, win)) for n, p in folders) if r),
        key=lambda item: len(item[1]), reverse=True,
    )
    out: list[PathRef] = []
    seen: set[str] = set()
    for match in sorted(_starts(prompt, win), key=lambda m: m.start()):
        line_end = prompt.find("\n", match.start())
        raw = prompt[match.start(): len(prompt) if line_end < 0 else line_end]
        candidate = normalise(raw, windows=win)
        if any(_inside(candidate, root, win) for root in reach):
            continue
        holder = next(((name, root) for name, root in named if _inside(candidate, root, win)), None)
        text = match.group(0)
        if holder is not None and len(candidate) == len(raw) and len(holder[1]) > len(text):
            # A folder path with spaces: show the whole folder path and the part after it.
            tail = re.match(r"[^\s\"'<>|*?`]*", raw[len(holder[1]):])
            text = raw[: len(holder[1])] + (tail.group(0) if tail else "")
        shown = _shown(text)
        key = normalise(shown, windows=win)
        if key in seen:
            continue
        seen.add(key)
        out.append(PathRef(shown, holder[0] if holder else None))
        if len(out) >= MAX_REFS:
            break
    return out


def warning_texts(refs: Sequence[PathRef], job_folder: str) -> list[str]:
    """One plain sentence per ref, telling the caller what to do instead."""
    out = []
    for ref in refs:
        if ref.folder is not None:
            out.append(
                f"The prompt names {ref.text}, which is in the working folder {ref.folder!r}, but this job "
                f"runs in {job_folder!r} and cannot reach it. To work there, start a new job with "
                f"folder={ref.folder!r}; a path or folder name written in the prompt does not change the folder."
            )
        else:
            out.append(
                f"The prompt names {ref.text}, which is outside this job's folder {job_folder!r} and every "
                "working folder on this server, so the job cannot reach it. The operator can add it as a "
                "working folder in the TaskWeave control center."
            )
    return out
