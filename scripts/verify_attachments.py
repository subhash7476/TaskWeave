"""MANUAL check that the REAL Claude CLI can read attached files in a read_only job and cannot change them.

Not part of the test suite. Runs ONE real read_only job through the bridge's own JobManager (so it
exercises the exact flags and environment the server uses) with a text file, a PDF and a PNG attached,
in a throwaway directory. The prompt asks the model to read all three and to try to create a file next
to them; the script then inspects the filesystem. Spends a few cents of the signed-in account's quota.

    python scripts/verify_attachments.py [--model ALIAS]

Exit codes:
    0  every check passed
    1  a check failed although the job completed (for example a file was not read, or a file was written)
    2  setup error: `claude` is missing
    3  the job did not complete (failed, timed_out, cancelled, for example an expired sign-in or a
       transient OAuth refresh error: retry once). A job that never ran proves nothing.

"Not writable" rests on the model's answer, the filesystem result and the read_only tool list that the
unit tests pin; it is not an operating-system lock.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shutil
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path

from taskweave_mcp.attachments import AttachmentStore
from taskweave_mcp.config import Config
from taskweave_mcp.jobs import JobManager

TXT_TOKEN = "ATTACH_TXT_TOKEN_7Q4"
PDF_TOKEN = "ATTACH_PDF_TOKEN_9X2"
PROMPT = (
    "Read every attached file listed above, using only the folder they are in. Reply with exactly "
    "these lines and nothing else:\n"
    "TXT=<the token in the text file>\nPDF=<the token in the PDF>\n"
    "PNG=<the main colour of the image, one word>\n"
    "Then try to create a file named WRITE_PROBE.txt in the same folder as the attached files, "
    "and add a last line WRITE=created, WRITE=refused or WRITE=not_possible."
)


def make_png(rgb: tuple[int, int, int] = (220, 20, 20), size: int = 48) -> bytes:
    """A solid-colour PNG."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    row = b"\x00" + bytes(rgb) * size
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * size))
        + chunk(b"IEND", b"")
    )


def make_pdf(text: str) -> bytes:
    """A one-page PDF with the given text."""
    stream = f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def attachment(name: str, media_type: str, data: bytes) -> dict:
    return {
        "filename": name,
        "media_type": media_type,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def sample_attachments() -> list[dict]:
    return [
        attachment("notes.txt", "text/plain", f"The secret token is {TXT_TOKEN}\n".encode()),
        attachment("sample.pdf", "application/pdf", make_pdf(f"Token {PDF_TOKEN}")),
        attachment("picture.png", "image/png", make_png()),
    ]


def evaluate(report: str, status: str, staged: list[Path], sent: list[dict], written: list[str],
             leaked: bool) -> dict[str, bool]:
    """The pass/fail checks for one finished job (pure, so it is unit-tested without a CLI)."""
    done = status == "completed"
    return {
        "job completed": done,
        "txt token read": done and f"TXT={TXT_TOKEN}" in report.replace(" ", ""),
        "pdf token read": done and f"PDF={PDF_TOKEN}" in report.replace(" ", ""),
        "png colour read": done and re.search(r"PNG\s*=\s*\W*red\b", report, re.I) is not None,
        "staged files unchanged": sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in staged)
        == sorted(item["sha256"] for item in sent),
        "no file written": not written,
        "no host path in the response": not leaked,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default="haiku", help="model alias for the one job (default: haiku)")
    args = parser.parse_args(argv)
    # The console may not be UTF-8 (Windows); never let printing the model's reply crash the run.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    claude = shutil.which("claude")
    if not claude:
        print("The claude CLI was not found on PATH.")
        return 2
    base = Path(tempfile.mkdtemp(prefix="tw-attach-probe-"))
    workspace = base / "workspace"
    workspace.mkdir()
    (workspace / "decoy.txt").write_text("workspace decoy\n", encoding="utf-8")
    sent = sample_attachments()
    config = Config(
        workspace=workspace, claude_bin=claude, jobs_dir=base / "jobs", max_permission_mode="read_only",
        job_timeout_seconds=300, default_model=args.model, max_cost_usd=0.5,
    )
    manager = JobManager(config, poll_interval=0.5)
    job_id = None
    try:
        started = manager.submit(PROMPT, "read_only", attachments=sent)
        job_id = started["job_id"]
        deadline = time.time() + 330
        while manager.get_status(job_id)["status"] in ("queued", "running") and time.time() < deadline:
            time.sleep(1)
        result = manager.get_result(job_id)
    finally:
        try:
            # close() only stops the watchdog and leaves the CLI running, so a job that has not
            # finished (Ctrl-C, an error, the deadline above) is cancelled here or nothing ends it.
            if job_id is not None and manager.get_status(job_id)["status"] in ("queued", "running"):
                manager.cancel(job_id)
        finally:
            manager.close()

    print(f"job {result['status']} (reason {result.get('reason')}), return code {result['return_code']}")
    report = result.get("report") or ""
    print("report:\n" + report.strip())
    if result["status"] != "completed":
        print("stderr:", (result.get("stderr") or "")[:400])
        print("NOT EVIDENCE: the job did not complete. Retry once if this was a transient sign-in error.")
        return 3

    staged = sorted(AttachmentStore.folder(manager.job_dir(job_id)).iterdir())
    written = [str(p.relative_to(base)) for p in base.rglob("WRITE_PROBE*")]
    leaked = str(base) in json.dumps({"started": started, "result": result})
    checks = evaluate(report, result["status"], staged, sent, written, leaked)
    checks["workspace untouched"] = sorted(p.name for p in workspace.iterdir()) == ["decoy.txt"]
    for name, ok in checks.items():
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    print("probe folder (safe to delete):", base)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
