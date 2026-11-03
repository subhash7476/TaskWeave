"""Write the pages of the public releases repository (review item 3.1).

    python scripts/prepare_public_repo.py /path/to/taskweave-releases [--check]

The public repository (``release_assets.PUBLIC_REPO``) holds the release files and the user-facing
documentation, never the source. This copies a fixed set of pages into a clone of it, at a fixed
layout, and rewrites every relative link for that layout:

    README.md                  <- docs/public/README.md (the landing page)
    EULA.md                    <- EULA.md
    CHANGELOG.md               <- CHANGELOG.md
    docs/reference.md          <- README.md (the user and operator reference)
    docs/guides/*.md           <- docs/guides/*.md
    docs/permission-modes.md, docs/providers.md, docs/chatgpt-tunnel.md

A link to a page that is not published (an architecture note, a maintainer page, source code) is
turned into plain text, so nothing points at the private repository. The result is checked: any link
or anchor that would not resolve stops the script with exit code 1 before anything is written. With
--check, nothing is written at all. The script never commits or pushes.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
FIXED = {
    "docs/public/README.md": "README.md",
    "EULA.md": "EULA.md",
    "CHANGELOG.md": "CHANGELOG.md",
    "README.md": "docs/reference.md",
    "docs/permission-modes.md": "docs/permission-modes.md",
    "docs/providers.md": "docs/providers.md",
    "docs/chatgpt-tunnel.md": "docs/chatgpt-tunnel.md",
    "docs/docker.md": "docs/docker.md",
    "docs/providers/codex.md": "docs/providers/codex.md",
    "docs/task-templates.md": "docs/task-templates.md",
}
# README sections for maintainers only; the public reference page leaves them out.
MAINTAINER_SECTIONS = ("Manual end-to-end checklist (run before each release)", "Development", "Releasing (maintainer)")
LINK = re.compile(r"(!?\[[^\]]*\])\(([^)\s]+)\)")
FENCE = re.compile(r"^\s*(```|~~~)")


def page_map(root: Path = ROOT) -> dict[str, str]:
    """private path -> public path, for every published page."""
    pages = dict(FIXED)
    for guide in sorted((root / "docs" / "guides").glob("*.md")):
        rel = guide.relative_to(root).as_posix()
        pages[rel] = rel
    return pages


def _resolve(base: str, target: str) -> str:
    parts: list[str] = []
    for part in (PurePosixPath(base).parent / target).parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


def _relative(from_page: str, to_page: str) -> str:
    start = PurePosixPath(from_page).parent.parts
    target = PurePosixPath(to_page).parts
    common = 0
    while common < min(len(start), len(target)) and start[common] == target[common]:
        common += 1
    return "/".join([".."] * (len(start) - common) + list(target[common:])) or PurePosixPath(to_page).name


def rewrite(text: str, private_page: str, pages: dict[str, str]) -> str:
    """Rewrite the relative links of one page for the public layout."""
    public_page = pages[private_page]

    def fix(match: re.Match) -> str:
        label, target = match.group(1), match.group(2)
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
            return match.group(0)  # an absolute URL (https:, mailto:) stays
        path, hashmark, anchor = target.partition("#")
        if not path:
            return match.group(0)  # an anchor on the same page
        resolved = _resolve(private_page, path)
        if resolved not in pages:
            return label[1:-1] if not label.startswith("!") else ""  # not published: keep the words, drop the link
        new = _relative(public_page, pages[resolved])
        return f"{label}({new}{hashmark}{anchor})"

    out, fenced = [], False
    for line in text.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        out.append(line if fenced else LINK.sub(fix, line))
    return "".join(out)


def drop_sections(text: str, titles: tuple[str, ...]) -> str:
    """Remove each ``## title`` section (up to the next ``## `` heading) outside code fences."""
    out, skipping, fenced = [], False, False
    for line in text.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            skipping = line[3:].strip() in titles
        if not skipping:
            out.append(line)
    return "".join(out)


def build(dest: Path, root: Path = ROOT) -> list[str]:
    pages = page_map(root)
    for private, public in pages.items():
        text = (root / private).read_text(encoding="utf-8")
        if private == "README.md":
            text = drop_sections(text, MAINTAINER_SECTIONS)
        target = dest / public
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rewrite(text, private, pages), encoding="utf-8")
    return sorted(pages.values())


HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def slugify(heading: str) -> str:
    """GitHub's anchor for a heading (the same rules as tests/test_guides.py, which checks they agree)."""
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
        if not match or not (base := slugify(match.group(2))):
            continue
        count = seen.get(base, 0)
        found.add(base if count == 0 else f"{base}-{count}")
        seen[base] = count + 1
    return found


def check(dest: Path, published: list[str]) -> list[str]:
    """Every relative link and anchor in the written pages resolves inside ``dest``."""
    errors = []
    for page in published:
        path = dest / page
        fenced = False
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if FENCE.match(line):
                fenced = not fenced
                continue
            if fenced:
                continue
            for match in LINK.finditer(re.sub(r"`[^`]*`", "", line)):
                target = match.group(2)
                if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
                    continue
                file_part, _, anchor = target.partition("#")
                target_path = path if not file_part else (path.parent / file_part).resolve()
                if not target_path.is_file() or dest.resolve() not in target_path.resolve().parents:
                    errors.append(f"{page}:{lineno}: {target!r} does not point to a published page")
                elif anchor and anchor not in anchors(target_path.read_text(encoding="utf-8")):
                    errors.append(f"{page}:{lineno}: no heading #{anchor} in {target_path.name}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the public releases repository's pages.")
    parser.add_argument("dest", type=Path, help="a clone of the public releases repository")
    parser.add_argument("--check", action="store_true", help="build and check in a temporary folder only")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        published = build(staging)
        errors = check(staging, published)
        if errors:
            print("Not written; these links would break:\n  " + "\n  ".join(errors), file=sys.stderr)
            return 1
        if args.check:
            print(f"OK: {len(published)} pages would be written.")
            return 0
        if not (args.dest / ".git").exists():
            print(f"{args.dest} is not a clone of the public releases repository.", file=sys.stderr)
            return 2
        for page in published:
            target = args.dest / page
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(staging / page, target)
    print(f"Wrote {len(published)} pages to {args.dest}. Review the diff there, then commit and push.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
