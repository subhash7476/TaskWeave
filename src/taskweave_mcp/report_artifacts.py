"""Extract files a provider returned inline in its report into the job-local artifacts directory.

A provider that cannot (or, in read_only mode, may not) write files returns each one in
its report between marker lines:

    <taskweave-artifact filename="summary.csv">
    ...file content...
    </taskweave-artifact>

After the run, each complete block with a safe filename and an allowed text extension is
written to ``<job>/artifacts/<filename>`` and replaced in the report by a one-line
placeholder. Anything that is not extracted (unsafe name, disallowed type, over a limit,
unclosed block) stays in the report unchanged, so no content is ever lost.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .pathing import is_link_like, resolves_within

OPEN_RE = re.compile(r'^[ \t]*<taskweave-artifact[ \t]+filename="([^"\r\n]*)"[ \t]*>[ \t]*$')
CLOSE_RE = re.compile(r"^[ \t]*</taskweave-artifact>[ \t]*$")
TEXT_SUFFIXES = (
    ".md", ".markdown", ".txt", ".csv", ".tsv", ".json",
    ".mmd", ".mermaid", ".dot", ".html", ".svg",
)


class ExtractionError(Exception):
    """The artifacts directory is not a safe place to write."""


@dataclass
class Extraction:
    report: str
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _unique_name(name: str, taken: set[str]) -> str:
    if name.lower() not in taken:
        return name
    stem, dot, suffix = name.rpartition(".")
    n = 2
    while f"{stem}-{n}{dot}{suffix}".lower() in taken:
        n += 1
    return f"{stem}-{n}{dot}{suffix}"


def _artifacts_dir(job_dir: Path) -> Path:
    job_dir = Path(job_dir)
    if is_link_like(job_dir):
        raise ExtractionError("Job directory must not be a symlink or junction.")
    target = job_dir / "artifacts"
    if is_link_like(target):
        raise ExtractionError("Artifact directory must not be a symlink or junction.")
    target.mkdir(exist_ok=True)
    if is_link_like(target) or not target.is_dir() or not resolves_within(target, job_dir):
        raise ExtractionError("Artifact directory is not a safe job-local directory.")
    return target


def extract(
    report: str,
    job_dir: Path,
    *,
    max_count: int,
    max_bytes: int,
    max_total_bytes: int,
    max_filename_chars: int = 120,
) -> Extraction:
    """Write each complete, acceptable block to ``job_dir/artifacts`` and return the new report."""
    # Imported here: attachments -> providers -> runner imports this module for TEXT_SUFFIXES.
    from .attachments import AttachmentError, _clean_filename

    lines = report.splitlines(keepends=True)
    out: list[str] = []
    result = Extraction(report=report)
    taken: set[str] = set()
    total = 0
    target_dir: Path | None = None
    i = 0
    while i < len(lines):
        opened = OPEN_RE.match(lines[i].rstrip("\r\n"))
        if not opened:
            out.append(lines[i])
            i += 1
            continue
        end = next((j for j in range(i + 1, len(lines)) if CLOSE_RE.match(lines[j].rstrip("\r\n"))), None)
        if end is None:  # unclosed: keep the rest of the report as it is
            result.skipped.append("An artifact block was not closed; it was left in the report.")
            out.extend(lines[i:])
            break
        block = lines[i:end + 1]
        content = "".join(lines[i + 1:end])
        data = content.encode("utf-8")
        name = opened.group(1)
        problem = None
        try:
            _clean_filename(name, max_filename_chars)
        except AttachmentError:
            problem = "its filename is not a plain, safe file name"
        if problem is None and not name.lower().endswith(TEXT_SUFFIXES):
            problem = "its file type is not one of " + ", ".join(TEXT_SUFFIXES)
        elif problem is None and len(result.written) >= max_count:
            problem = f"the job already has the maximum of {max_count} extracted artifacts"
        elif problem is None and len(data) > max_bytes:
            problem = f"it exceeds the {max_bytes}-byte artifact limit"
        elif problem is None and total + len(data) > max_total_bytes:
            problem = f"it would exceed the {max_total_bytes}-byte total artifact limit"
        if problem is not None:
            result.skipped.append(f"Artifact {name!r} was left in the report because {problem}.")
            out.extend(block)
            i = end + 1
            continue
        if target_dir is None:
            target_dir = _artifacts_dir(job_dir)
        stored = _unique_name(name, taken)
        path = target_dir / stored
        while path.exists() or is_link_like(path):  # never overwrite anything already there
            taken.add(stored.lower())
            stored = _unique_name(name, taken)
            path = target_dir / stored
        with open(path, "xb") as handle:
            handle.write(data)
        taken.add(stored.lower())
        total += len(data)
        result.written.append(stored)
        out.append(
            f"[Artifact saved: {stored} ({len(data)} bytes). "
            "Fetch it with list_job_artifacts and get_job_artifact.]\n"
        )
        i = end + 1
    result.report = "".join(out)
    return result
