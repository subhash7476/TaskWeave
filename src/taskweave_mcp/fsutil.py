"""Atomic file replacement that survives a reader holding the file open on Windows.

Python opens files on Windows without ``FILE_SHARE_DELETE``. While another thread or process is
reading the destination (the viewer and control center poll ``metadata.json``, a test polls it,
an antivirus scanner opens new files), ``os.replace`` onto it fails with ``PermissionError``
(``ERROR_ACCESS_DENIED`` or ``ERROR_SHARING_VIOLATION``). The read is over in milliseconds, so a
short retry turns a spurious failure into a slightly later success. On other systems a replace
never fails that way, and a ``PermissionError`` there is a real permission problem, so it is
raised at once.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

# Pauses between attempts, about 1.3 seconds in all. A reader holds the file for milliseconds.
RETRY_DELAYS = (0.01, 0.02, 0.05, 0.1, 0.1, 0.2, 0.2, 0.3, 0.3)
RETRY_ON_PERMISSION_ERROR = os.name == "nt"


def replace(src: str | os.PathLike, dst: str | os.PathLike) -> None:
    """``os.replace(src, dst)``, retried briefly on Windows when a reader holds ``dst`` open."""
    for delay in (*RETRY_DELAYS, None):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if delay is None or not RETRY_ON_PERMISSION_ERROR:
                raise
            time.sleep(delay)


def write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` through a sibling temp file and ``replace``; never leave a partial file.

    The temp file is removed when the write or the replace fails, so the previous file stays as
    it was.
    """
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
