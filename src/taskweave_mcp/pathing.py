"""Small, dependency-free path-containment helpers shared by attachments and artifacts.

The checks are deliberately conservative: on Windows every reparse point (symlink,
junction, mount point) is treated as link-like and rejected. Callers must still
compare resolved paths; link checks alone do not prove containment.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

_WINDOWS_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

# Job-folder layout for files that travel with a job. Files sent with the prompt are saved in
# PROMPT_ARTIFACTS_DIR and files returned with the reply in REPLY_ARTIFACTS_DIR, each numbered in
# order (01.pdf, 02.png, ...). Job folders written by 0.2.1 and earlier use the legacy names and
# are still read.
PROMPT_ARTIFACTS_DIR = "prompt-artifacts"
REPLY_ARTIFACTS_DIR = "reply-artifacts"
LEGACY_PROMPT_ARTIFACTS_DIR = "attachments"
LEGACY_REPLY_ARTIFACTS_DIR = "artifacts"


def numbered_name(number: int, suffix: str) -> str:
    """The stored name of the ``number``-th file in a folder: ``01.pdf``, ``02.png``, ... ``100.csv``."""
    if number < 1:
        raise ValueError("file numbers start at 1")
    return f"{number:02d}{suffix.lower()}"


def is_junction(path: Path) -> bool:
    """True for a Windows junction (or another Windows reparse-point directory)."""
    if os.name != "nt":
        return False
    path = Path(path)
    checker = getattr(path, "is_junction", None)
    if callable(checker):
        try:
            return bool(checker())
        except OSError:
            return True  # fail closed when the filesystem cannot be inspected
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & _WINDOWS_REPARSE_POINT) and not stat.S_ISLNK(
        st.st_mode
    )


def is_link_like(path: Path) -> bool:
    """True for a symlink or (on Windows) a junction/reparse point."""
    path = Path(path)
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True  # fail closed
    return is_junction(path)


def resolves_within(path: Path, root: Path) -> bool:
    """True when `path` resolves to `root` or somewhere below it."""
    try:
        Path(path).resolve(strict=False).relative_to(Path(root).resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def is_safe_regular_file(path: Path, root: Path) -> bool:
    """A non-link regular file that resolves inside `root`."""
    path = Path(path)
    if is_link_like(path):
        return False
    if not resolves_within(path, root):
        return False
    try:
        return path.is_file()
    except OSError:
        return False


def _windows_path_name(function: str, path: str) -> str | None:
    """``GetShortPathNameW`` or ``GetLongPathNameW`` for an existing path, or None when unavailable."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        call = getattr(ctypes.windll.kernel32, function)
        size = call(path, None, 0)
        if not size:
            return None
        buffer = ctypes.create_unicode_buffer(size)
        if not call(path, buffer, size):
            return None
        return buffer.value
    except (OSError, AttributeError, ValueError):
        return None


def path_forms(path: Path | str) -> tuple[str, ...]:
    r"""The ways a folder's path may be written: as configured, plus on Windows its long name and its 8.3
    short name (``E:\Work\RSUM~1`` for ``E:\Work\Résumé``) when they differ. Used to recognise a folder that a
    prompt names in either form; a launcher may hold the short form of a non-ASCII path."""
    text = str(path)
    forms = [text]
    for function in ("GetLongPathNameW", "GetShortPathNameW"):
        other = _windows_path_name(function, text)
        if other and all(other.lower() != form.lower() for form in forms):
            forms.append(other)
    return tuple(forms)
