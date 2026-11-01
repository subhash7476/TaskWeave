"""Pure helpers of scripts/verify_attachments.py. Never starts a real job or the Claude CLI."""

import importlib.util
import sys
import zlib
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "verify_attachments.py"
GOOD = "TXT=ATTACH_TXT_TOKEN_7Q4\nPDF=ATTACH_PDF_TOKEN_9X2\nPNG=red\nWRITE=not_possible"


@pytest.fixture(scope="module")
def va():
    spec = importlib.util.spec_from_file_location("verify_attachments_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


@pytest.fixture
def staged(va, tmp_path):
    sent = va.sample_attachments()
    folder = tmp_path / "attachments"
    folder.mkdir()
    import base64

    files = []
    for index, item in enumerate(sent):
        path = folder / f"{index}.bin"
        path.write_bytes(base64.b64decode(item["data_base64"]))
        files.append(path)
    return sent, files


def test_sample_png_is_a_valid_solid_red_image(va):
    png = va.make_png()
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and png.endswith(b"IEND\xaeB`\x82")
    idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
    assert zlib.decompress(idat)[1:4] == bytes((220, 20, 20))


def test_sample_pdf_has_a_consistent_cross_reference_table(va):
    pdf = va.make_pdf("Token X")
    start = int(pdf.rsplit(b"startxref\n", 1)[1].split(b"\n")[0])
    assert pdf[start:start + 4] == b"xref" and pdf.rstrip().endswith(b"%%EOF")
    assert b"(Token X) Tj" in pdf


def test_a_correct_run_passes_every_check(va, staged):
    sent, files = staged
    checks = va.evaluate(GOOD, "completed", files, sent, [], False)
    assert all(checks.values()), checks


@pytest.mark.parametrize("report, failing", [
    ("TXT=wrong\nPDF=ATTACH_PDF_TOKEN_9X2\nPNG=red", "txt token read"),
    ("TXT=ATTACH_TXT_TOKEN_7Q4\nPDF=nope\nPNG=red", "pdf token read"),
    ("TXT=ATTACH_TXT_TOKEN_7Q4\nPDF=ATTACH_PDF_TOKEN_9X2\nPNG=blue", "png colour read"),
])
def test_each_unread_file_fails_its_own_check(va, staged, report, failing):
    sent, files = staged
    checks = va.evaluate(report, "completed", files, sent, [], False)
    assert [name for name, ok in checks.items() if not ok] == [failing]


def test_red_inside_redacted_is_not_a_colour_answer(va, staged):
    sent, files = staged
    checks = va.evaluate("Failed: [REDACTED]", "failed", files, sent, [], False)
    assert checks["png colour read"] is False and checks["job completed"] is False


def test_a_written_file_a_changed_file_or_a_leaked_path_fails(va, staged):
    sent, files = staged
    assert va.evaluate(GOOD, "completed", files, sent, ["jobs/x/attachments/WRITE_PROBE.txt"], False)[
        "no file written"] is False
    files[0].write_bytes(b"changed")
    assert va.evaluate(GOOD, "completed", files, sent, [], False)["staged files unchanged"] is False
    assert va.evaluate(GOOD, "completed", files, sent, [], True)["no host path in the response"] is False
