"""Folder tags and absolute paths a prompt names, compared with the operator's working folders.

A prompt may pick its job's folder among the working folders the operator approved, never anything else
(``docs/architecture/folder-routing-plan.md``): a ``#name`` tag (:func:`tags`) or a folder's full path
(:func:`path_route`), unless the operator set folder routing to explicit. A prompt that names an absolute
path the job still cannot reach is flagged at once (:func:`unreachable_paths`), so the caller can correct
the request instead of waiting for a report that says the path was refused.

Pure functions, no I/O: paths are compared as text after normalising (separators, and case on Windows),
never resolved on disk, so a prompt can never make TaskWeave touch a path. The caller passes each folder's
long and short (8.3) forms when they differ (``pathing.path_forms``).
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
# A folder tag: "#" and a folder name (config.FOLDER_NAME_RE) that starts the prompt or follows whitespace, an
# opening bracket or a quote, and ends at whitespace, punctuation or the end (".:!?" only before a space, a
# closing bracket or the end). So "C#", "issue#12", "# Title", "#alpha/src" and "#alpha:1" are never tags;
# "#42" or "#include" are, but only count when a folder has exactly that name.
_TAG = re.compile(r"""(?<![^\s(\[{"'])#([A-Za-z0-9][A-Za-z0-9_-]{0,39})(?=$|[\s,;)\]}"']|[.:!?](?:$|[\s)\]}"']))""")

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


def _candidate(prompt: str, match: re.Match[str], windows: bool) -> tuple[str, str]:
    """The prompt's text from where a path starts to the end of its line, as written and normalised. Folder
    paths are compared with all of it, not just the first word, so a folder path with spaces still matches."""
    line_end = prompt.find("\n", match.start())
    raw = prompt[match.start(): len(prompt) if line_end < 0 else line_end]
    return raw, normalise(raw, windows=windows)


def tags(prompt: str) -> list[str]:
    """The folder tags in ``prompt`` without the ``#``, in order, each once (compared case-insensitively).
    Any name-shaped tag is returned; the caller keeps those that name a working folder."""
    out: list[str] = []
    for match in _TAG.finditer(prompt):
        name = match.group(1)
        if all(name.casefold() != seen.casefold() for seen in out):
            out.append(name)
    return out


@dataclass(frozen=True)
class PathRoute:
    """Where the absolute paths in a prompt point. ``folder`` is the working folder that holds all of them,
    or None. ``named`` lists the innermost folder holding each path, in prompt order: when it has several
    entries and ``folder`` is None, the prompt names paths in unrelated folders (ambiguous)."""

    folder: str | None
    named: tuple[str, ...]


def path_route(
    prompt: str, *, folders: Sequence[tuple[str, Path | str]], windows: bool | None = None
) -> PathRoute:
    """The working folder that the absolute paths in ``prompt`` point to.

    Only paths inside a working folder count (``folders`` lists each by name; a name may appear more than
    once, for its long and short forms). The result is the innermost folder that holds every such path, so
    two paths in one folder, or one path in a folder nested inside another, pick one folder. Paths in two
    unrelated folders pick none and list both, for the caller to refuse rather than guess. Paths in no
    working folder are ignored here; :func:`unreachable_paths` warns about them.
    """
    win = _is_windows(windows)
    roots = [(name, r) for name, r in ((n, _root(p, win)) for n, p in folders) if r]
    common: set[str] | None = None
    first: dict[str, int] = {}
    innermost: list[str] = []
    for match in sorted(_starts(prompt, win), key=lambda m: m.start()):
        _, candidate = _candidate(prompt, match, win)
        holders: dict[str, int] = {}
        for name, root in roots:
            if _inside(candidate, root, win):
                holders[name] = max(holders.get(name, 0), len(root))
        if not holders:
            continue
        inner = max(holders, key=lambda n: holders[n])
        if inner not in innermost:
            innermost.append(inner)
        if common is None:
            common, first = set(holders), holders
        else:
            common &= set(holders)
    if not common:
        return PathRoute(None, tuple(innermost))
    # Every folder left holds the first path, so their roots are prefixes of it: the longest is innermost.
    return PathRoute(max(common, key=lambda n: first[n]), tuple(innermost))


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
        raw, candidate = _candidate(prompt, match, win)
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


def warning_texts(refs: Sequence[PathRef], job_folder: str, routing: str = "prompt") -> list[str]:
    """A short note per ref. The prompt may only quote the path (a pasted document, say) and the job runs
    anyway, so each note says what to do if the job needs the path, not that something failed. ``routing``
    is the server's folder routing setting: with ``explicit`` a tag or path in the prompt never picks the
    folder."""
    out = []
    for ref in refs:
        if ref.folder is not None:
            how = (f"folder={ref.folder!r} or with #{ref.folder} in the prompt (a follow-up turn stays in its "
                   "thread's folder)" if routing == "prompt" else
                   f"folder={ref.folder!r}; this server does not take the folder from the prompt")
            out.append(
                f"The prompt mentions {ref.text}, in the working folder {ref.folder!r}; this job runs in "
                f"{job_folder!r} and cannot reach it. If the job needs it, start a new job with {how}."
            )
        else:
            out.append(
                f"The prompt mentions {ref.text}, which this job cannot reach: it is outside the job's folder "
                f"{job_folder!r} and every working folder on this server. If the job needs it, the operator "
                "can add it as a working folder in the TaskWeave control center."
            )
    return out
