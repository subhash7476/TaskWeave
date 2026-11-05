"""Safe attachment validation, job-local staging and read-only delivery.

This release accepts attachment bytes only. It never accepts a client-supplied
filesystem path. Files are saved in the job's ``prompt-artifacts`` folder, numbered in
the order they were sent (``01.pdf``, ``02.png``, ...); the name the client gave is kept
in ``attachments.json`` only. For read_only jobs the folder is exposed to the CLI as a
read-only data folder by the job manager; no copy is made into the workspace. Job folders
from 0.2.1 and earlier keep their files in ``attachments`` under random names and are
still read.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import fsutil
from .pathing import (
    LEGACY_PROMPT_ARTIFACTS_DIR,
    PROMPT_ARTIFACTS_DIR,
    is_link_like,
    is_safe_regular_file,
    numbered_name,
    resolves_within,
)
from .providers.base import AttachmentRequest

ALLOWED_MEDIA_TYPES: dict[str, str] = {
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

_TEXT_TYPES = {"text/plain", "text/markdown", "text/csv"}
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_ALLOWED_KEYS = {"filename", "media_type", "data_base64", "sha256"}
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
# Numbered names (01.pdf); random names (32 hex digits) in job folders from 0.2.1 and earlier.
_STORED_NAME = re.compile(r"^(?:[0-9]{2,6}|[0-9a-f]{32})\.[a-z0-9]+$")
MANIFEST_NAME = "attachments.json"


class AttachmentError(Exception):
    """A user-facing attachment validation or staging error."""


@dataclass(frozen=True)
class ValidatedAttachment:
    filename: str
    media_type: str
    data: bytes
    sha256: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_filename(filename: object, max_chars: int) -> str:
    if not isinstance(filename, str) or not filename.strip():
        raise AttachmentError("Attachment filename must be a non-empty string.")
    if filename != filename.strip() or "\x00" in filename:
        raise AttachmentError("Attachment filename contains invalid whitespace or NUL bytes.")
    if "/" in filename or "\\" in filename:
        raise AttachmentError("Attachment filename must not contain a path.")
    if any(ord(ch) < 32 for ch in filename):
        raise AttachmentError("Attachment filename contains control characters.")
    if len(filename) > max_chars:
        raise AttachmentError(f"Attachment filename exceeds {max_chars} characters.")
    if filename in (".", "..") or filename.endswith((" ", ".")):
        raise AttachmentError("Attachment filename is not a safe regular filename.")
    stem = filename.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        raise AttachmentError("Attachment filename uses a reserved Windows device name.")
    return filename


def _decode_base64(value: object, max_bytes: int) -> bytes:
    if not isinstance(value, str) or not value:
        raise AttachmentError("Attachment data_base64 must be a non-empty string.")
    # Reject obviously oversized encoded input before allocating the decoded bytes.
    max_encoded = ((max_bytes + 2) // 3) * 4 + 4
    if len(value) > max_encoded:
        raise AttachmentError(f"Attachment exceeds the {max_bytes}-byte limit.")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise AttachmentError("Invalid base64 attachment data.") from None
    if len(data) > max_bytes:
        raise AttachmentError(f"Attachment exceeds the {max_bytes}-byte limit.")
    return data


def _looks_like(media_type: str, data: bytes) -> bool:
    if media_type == "application/pdf":
        return data.startswith(b"%PDF-")
    if media_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if media_type == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if media_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if media_type in _TEXT_TYPES:
        if b"\x00" in data:
            return False
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return False
        return True
    return False


def _verify_signature(media_type: str, data: bytes) -> None:
    if not _looks_like(media_type, data):
        raise AttachmentError(
            f"Attachment content does not match the declared media type {media_type!r}."
        )


def coerce_requests(raw: object) -> tuple[AttachmentRequest, ...]:
    """Convert the MCP JSON shape into typed requests without accepting paths."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise AttachmentError("attachments must be a list.")
    out: list[AttachmentRequest] = []
    for item in raw:
        if not isinstance(item, dict):
            raise AttachmentError("Each attachment must be an object.")
        extra = set(item) - _ALLOWED_KEYS
        if extra:
            raise AttachmentError(
                "Attachment contains unsupported fields: " + ", ".join(sorted(extra))
            )
        out.append(
            AttachmentRequest(
                filename=item.get("filename"),  # type: ignore[arg-type]
                media_type=item.get("media_type"),  # type: ignore[arg-type]
                data_base64=item.get("data_base64"),  # type: ignore[arg-type]
                sha256=item.get("sha256"),  # type: ignore[arg-type]
            )
        )
    return tuple(out)


class AttachmentStore:
    def __init__(self, config: Any):
        self.config = config

    def validate_inputs(self, requests: Iterable[AttachmentRequest]) -> list[ValidatedAttachment]:
        requests = list(requests)
        if len(requests) > self.config.max_attachments:
            raise AttachmentError(
                f"Too many attachments: {len(requests)} > {self.config.max_attachments}."
            )
        validated: list[ValidatedAttachment] = []
        total = 0
        for request in requests:
            filename = _clean_filename(request.filename, self.config.max_attachment_filename_chars)
            if not isinstance(request.media_type, str):
                raise AttachmentError("Attachment media_type must be a string.")
            media_type = request.media_type.split(";", 1)[0].strip().lower()
            if media_type not in ALLOWED_MEDIA_TYPES:
                raise AttachmentError(
                    f"Unsupported attachment media type {request.media_type!r}. "
                    "Allowed: " + ", ".join(sorted(ALLOWED_MEDIA_TYPES))
                )
            data = _decode_base64(request.data_base64, self.config.max_attachment_bytes)
            if not data:
                raise AttachmentError("Attachment is empty.")
            _verify_signature(media_type, data)
            total += len(data)
            if total > self.config.max_total_attachment_bytes:
                raise AttachmentError(
                    f"Total attachment bytes exceed {self.config.max_total_attachment_bytes}."
                )
            digest = hashlib.sha256(data).hexdigest()
            if request.sha256 is not None:
                if not isinstance(request.sha256, str) or not _HEX64.fullmatch(request.sha256):
                    raise AttachmentError("Attachment sha256 must be 64 hexadecimal characters.")
                if digest.lower() != request.sha256.lower():
                    raise AttachmentError("Attachment sha256 does not match the supplied content.")
            validated.append(
                ValidatedAttachment(
                    filename=filename,
                    media_type=media_type,
                    data=data,
                    sha256=digest,
                )
            )
        return validated

    def manifest(self, job_dir: Path) -> list[dict[str, Any]]:
        """The server-written attachment metadata, excluding entries with unsafe names.

        A missing, corrupt or tampered manifest yields only the entries that can be
        used safely; callers fail closed when a job has attachments but no usable names.
        """
        try:
            payload = json.loads((Path(job_dir) / MANIFEST_NAME).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        entries = payload.get("attachments") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return []
        out: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            stored = entry.get("stored_name")
            if not isinstance(stored, str) or not _STORED_NAME.fullmatch(stored):
                continue
            try:
                display = _clean_filename(
                    entry.get("filename"), self.config.max_attachment_filename_chars
                )
            except AttachmentError:
                display = stored
            out.append(
                {
                    "filename": display,
                    "stored_name": stored,
                    "media_type": entry.get("media_type")
                    if isinstance(entry.get("media_type"), str)
                    else "application/octet-stream",
                }
            )
        return out

    def labels(self, job_dir: Path) -> list[str]:
        """Prompt-safe descriptions of the staged files, in the order the client sent them.

        Only server-generated values appear: the position, the stored name and the media type.
        The client-supplied display name stays in ``attachments.json`` for the viewer, so no
        client text other than the prompt itself reaches the model through this list.
        """
        return [
            f"attachment {number}: {item['stored_name']} ({item['media_type']})"
            for number, item in enumerate(self.manifest(job_dir), 1)
        ]

    @staticmethod
    def folder(job_dir: Path) -> Path:
        """The job's prompt-artifacts folder; a job folder from 0.2.1 or earlier uses ``attachments``.

        Only the location is chosen here. Callers that hand the folder to a provider must still
        refuse a link or a missing folder.
        """
        job_dir = Path(job_dir)
        current = job_dir / PROMPT_ARTIFACTS_DIR
        legacy = job_dir / LEGACY_PROMPT_ARTIFACTS_DIR
        if not current.exists() and not is_link_like(current) and legacy.exists():
            return legacy
        return current

    def verify_staged(self, job_dir: Path) -> int:
        """Check files someone else staged (the control center) with this store's limits; the count.

        Used before a job that waited for an upload is queued. Nothing written by the control center
        is trusted: every manifest entry must name the next numbered file of an allowed type, and that
        file must be a safe regular file inside the job's prompt-artifacts folder, within the count,
        size and total limits, with the right signature and the recorded SHA-256. The folder may hold
        nothing else. Raises AttachmentError on the first problem.
        """
        job_dir = Path(job_dir)
        if is_link_like(job_dir) or not job_dir.is_dir():
            raise AttachmentError("The job folder is not a safe directory.")
        job_root = job_dir.resolve()
        folder = job_dir / PROMPT_ARTIFACTS_DIR
        if is_link_like(folder) or not folder.is_dir() or folder.resolve() != job_root / PROMPT_ARTIFACTS_DIR:
            raise AttachmentError("The uploaded files are not in a safe folder.")
        manifest = job_dir / MANIFEST_NAME
        try:
            if is_link_like(manifest):
                raise OSError("link")
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AttachmentError("The list of uploaded files could not be read.") from None
        entries = payload.get("attachments") if isinstance(payload, dict) else None
        if not isinstance(entries, list) or not entries:
            raise AttachmentError("No uploaded files were found.")
        if len(entries) > self.config.max_attachments:
            raise AttachmentError(f"Too many attachments: {len(entries)} > {self.config.max_attachments}.")
        expected: set[str] = set()
        total = 0
        for number, entry in enumerate(entries, 1):
            if not isinstance(entry, dict):
                raise AttachmentError("The list of uploaded files is malformed.")
            media_type = entry.get("media_type")
            if media_type not in ALLOWED_MEDIA_TYPES:
                raise AttachmentError(f"Unsupported attachment media type {media_type!r}.")
            name = numbered_name(number, ALLOWED_MEDIA_TYPES[media_type])
            if entry.get("stored_name") != name:
                raise AttachmentError("The uploaded files are not numbered as expected.")
            _clean_filename(entry.get("filename"), self.config.max_attachment_filename_chars)
            path = folder / name
            if not is_safe_regular_file(path, folder):
                raise AttachmentError(f"Uploaded file {name} is missing or not a regular file.")
            size = path.stat().st_size
            if size == 0:
                raise AttachmentError("Attachment is empty.")
            if size > self.config.max_attachment_bytes:
                raise AttachmentError(f"Attachment exceeds the {self.config.max_attachment_bytes}-byte limit.")
            total += size
            if total > self.config.max_total_attachment_bytes:
                raise AttachmentError(
                    f"Total attachment bytes exceed {self.config.max_total_attachment_bytes}."
                )
            data = path.read_bytes()
            _verify_signature(media_type, data)
            recorded = entry.get("sha256")
            if not isinstance(recorded, str) or hashlib.sha256(data).hexdigest() != recorded.lower():
                raise AttachmentError(f"Uploaded file {name} changed after it was checked (SHA-256 mismatch).")
            expected.add(name)
        if {p.name for p in folder.iterdir()} != expected:
            raise AttachmentError("The upload folder holds files that are not in its list.")
        return len(entries)

    @staticmethod
    def _require_inside(path: Path, job_root: Path) -> None:
        if is_link_like(path) or not resolves_within(path, job_root):
            raise AttachmentError("Attachment storage path left the job directory.")

    def stage(self, job_dir: Path, attachments: Iterable[ValidatedAttachment]) -> list[dict[str, Any]]:
        """Write canonical attachment bytes to ``<job>/prompt-artifacts/01.<ext>``, ``02.<ext>``, ...

        Files are numbered in the order given; the extension comes from the verified media type.
        A job takes files once: a job that already has a manifest or a non-empty folder is
        refused, so nothing is ever overwritten or renumbered.

        Every target must resolve inside the job directory (not merely inside the
        attachment directory), and symlinks/junctions are refused at both levels.
        The metadata file contains no content. Storage names are server-generated;
        display names are sanitized separately.
        """
        job_dir = Path(job_dir)
        attachments = list(attachments)
        if not attachments:
            return []

        if job_dir.exists() or is_link_like(job_dir):
            if is_link_like(job_dir):
                raise AttachmentError("Job directory must not be a symlink or junction.")
            if not job_dir.is_dir():
                raise AttachmentError("Job path is not a directory.")
        else:
            job_dir.mkdir(parents=True, exist_ok=True)
        # Re-check after creation: a concurrent replacement must not be trusted.
        if is_link_like(job_dir):
            raise AttachmentError("Job directory must not be a symlink or junction.")
        job_root = job_dir.resolve()
        if not job_root.is_dir():
            raise AttachmentError("Job directory is not a directory.")

        manifest = job_dir / MANIFEST_NAME
        if manifest.exists() or is_link_like(manifest):
            raise AttachmentError("Files were already added to this job.")
        attachment_dir = job_dir / PROMPT_ARTIFACTS_DIR
        if attachment_dir.exists() or is_link_like(attachment_dir):
            if is_link_like(attachment_dir):
                raise AttachmentError(
                    "Attachment directory must not be a symlink or junction."
                )
            if not attachment_dir.is_dir():
                raise AttachmentError("Attachment path exists but is not a directory.")
        else:
            attachment_dir.mkdir()
        if is_link_like(attachment_dir):
            raise AttachmentError(
                "Attachment directory must not be a symlink or junction."
            )
        expected_dir = job_root / PROMPT_ARTIFACTS_DIR
        if attachment_dir.resolve() != expected_dir or not resolves_within(
            attachment_dir.resolve(), job_root
        ):
            raise AttachmentError("Attachment directory resolves outside the job directory.")
        if any(attachment_dir.iterdir()):
            raise AttachmentError("Files were already added to this job.")

        metadata: list[dict[str, Any]] = []
        written: list[Path] = []
        try:
            for number, attachment in enumerate(attachments, 1):
                suffix = ALLOWED_MEDIA_TYPES[attachment.media_type]
                storage_name = numbered_name(number, suffix)
                target = attachment_dir / storage_name
                tmp = target.with_suffix(target.suffix + ".tmp")
                self._require_inside(target.parent, job_root)
                self._require_inside(tmp, job_root)
                if target.exists() or is_link_like(target):
                    raise AttachmentError("Files were already added to this job.")
                with open(tmp, "xb") as handle:
                    written.append(tmp)
                    handle.write(attachment.data)
                fsutil.replace(tmp, target)
                written.pop()  # the temp name no longer exists
                written.append(target)
                self._require_inside(target, job_root)
                if hashlib.sha256(target.read_bytes()).hexdigest() != attachment.sha256:
                    raise AttachmentError("Stored attachment bytes failed checksum verification.")
                metadata.append(
                    {
                        "attachment_id": uuid.uuid4().hex,
                        "filename": attachment.filename,
                        "media_type": attachment.media_type,
                        "size_bytes": len(attachment.data),
                        "sha256": attachment.sha256,
                        "stored_name": storage_name,
                        "created_at": _now(),
                        "status": "staged",
                    }
                )
            tmp = manifest.with_suffix(".json.tmp")
            self._require_inside(tmp, job_root)
            self._require_inside(manifest, job_root)
            with open(tmp, "w", encoding="utf-8") as handle:
                written.append(tmp)
                json.dump({"job_id": job_dir.name, "attachments": metadata}, handle, indent=2)
            fsutil.replace(tmp, manifest)
            written.remove(tmp)
            self._require_inside(manifest, job_root)
            return metadata
        except Exception:
            for path in written:
                # Never unlink through a link or outside the job directory.
                if is_link_like(path) or not resolves_within(path, job_root):
                    continue
                try:
                    path.unlink()
                except OSError:
                    pass
            raise
