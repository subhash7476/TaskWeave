"""Provider-neutral job artifact discovery, manifest, and bounded retrieval.

Only the job-local reply-artifacts directory (``artifacts`` in job folders from 0.2.1 and
earlier) and the job's report.txt are scanned. The workspace is never scanned for artifacts,
and absolute host paths are never returned to MCP clients. Files in reply-artifacts are stored
under numbers (``01.csv``); the artifact's ``filename`` is the name the provider gave, when known.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import mimetypes
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import fsutil
from .pathing import (
    LEGACY_REPLY_ARTIFACTS_DIR,
    REPLY_ARTIFACTS_DIR,
    is_link_like,
    is_safe_regular_file,
    resolves_within,
)
from .redaction import redact, secret_values

# Scanned in this order; the legacy folder only exists in job folders from 0.2.1 and earlier.
ARTIFACT_DIRS = (REPLY_ARTIFACTS_DIR, LEGACY_REPLY_ARTIFACTS_DIR)

ARTIFACT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_TEXT_MEDIA_PREFIXES = ("text/",)
_TEXTUAL_SPECIAL = {"application/json", "image/svg+xml", "application/xhtml+xml"}
_UNTRUSTED_MEDIA = {"text/html", "application/xhtml+xml", "image/svg+xml"}
_CSV_MEDIA = {"text/csv", "application/csv"}
_CSV_DELIMITERS = (",", ";", "\t")
# Reserve for the JSON envelope, artifact metadata, flags, and the message field.
_RESPONSE_METADATA_RESERVE = 4096
_FORMULA_PREFIXES = ("=", "+", "-", "@")
_CSV_LEADING_IGNORED = " \t\r\n\ufeff\u00a0"
_SIGNATURE_TYPES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"%PDF-", "application/pdf"),
)


class ArtifactError(Exception):
    """A user-facing artifact lookup/read error with a stable machine-readable code."""

    def __init__(self, message: str, code: str = "artifact_error"):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_text_media(media_type: str) -> bool:
    return media_type.startswith(_TEXT_MEDIA_PREFIXES) or media_type in _TEXTUAL_SPECIAL


def _detect_media_type(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            head = handle.read(16)
    except OSError:
        head = b""
    for signature, media_type in _SIGNATURE_TYPES:
        if head.startswith(signature):
            return media_type
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    # Suffix overrides keep media types stable across OS MIME registries (Windows
    # often maps .csv to application/vnd.ms-excel).
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv"}:
        return "text/csv"
    if suffix in {".html", ".htm"}:
        return "text/html"
    if suffix in {".xhtml", ".xht"}:
        return "application/xhtml+xml"
    if suffix == ".svg":
        return "image/svg+xml"
    # Python 3.10 on Windows and macOS does not know these; Linux gets them from /etc/mime.types.
    if suffix in {".md", ".markdown"}:
        return "text/markdown"
    if suffix == ".txt":
        return "text/plain"
    if suffix == ".json":
        return "application/json"
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed:
        return guessed
    if suffix in {".mmd", ".mermaid", ".dot"}:
        return "text/plain"
    return "application/octet-stream"


def _kind_for(path: Path, media_type: str, is_report: bool) -> str:
    if is_report:
        return "report"
    suffix = path.suffix.lower()
    if suffix in {".mmd", ".mermaid", ".dot"}:
        return "diagram"
    if media_type.startswith("image/"):
        return "image"
    if media_type in {"text/html", "application/xhtml+xml"}:
        return "html"
    if media_type in {"text/csv", "application/json"}:
        return "data"
    return "other"


def _status_for_job(job_status: str, reason: str | None) -> str:
    if job_status == "completed":
        return "complete"
    if reason in {"server_restarted", "exit_unknown_after_restart"}:
        return "unknown"
    return "partial"




def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_id(relative_path: str, content_sha256: str) -> str:
    return hashlib.sha256(f"{relative_path}\0{content_sha256}".encode()).hexdigest()


def _csv_formula_risk(text: str) -> bool:
    """Conservative risk detection for spreadsheet formula-injection prefixes.

    Common CSV dialects (comma, semicolon, tab) are checked. This is a warning,
    not sanitization: the artifact bytes are never modified. Unparsable input is
    treated as risky.
    """
    for delimiter in _CSV_DELIMITERS:
        try:
            for row in csv.reader(io.StringIO(text), delimiter=delimiter):
                for cell in row:
                    if not cell:
                        continue
                    # Ignore BOM/NBSP/whitespace before a formula prefix.
                    candidate = cell.lstrip(_CSV_LEADING_IGNORED)
                    if cell.startswith(("\t", "\r")) or candidate.startswith(
                        _FORMULA_PREFIXES
                    ):
                        return True
        except csv.Error:
            return True  # ambiguous/unparsable CSV: warn conservatively
    return False


class ArtifactStore:
    def __init__(self, config: Any):
        self.config = config

    @property
    def manifest_name(self) -> str:
        return "artifacts.json"

    def _path(self, job_dir: Path) -> Path:
        return job_dir / self.manifest_name

    def _load(self, job_dir: Path) -> dict[str, Any] | None:
        """Load the job-local manifest, failing closed on unsafe paths.

        A manifest link could point at arbitrary JSON outside the job. Invalid or
        non-contained manifests are ignored so callers fall back to the synthetic
        report entry instead of trusting external data.
        """
        job_dir = Path(job_dir)
        path = self._path(job_dir)
        if is_link_like(job_dir) or is_link_like(path):
            return None
        if not resolves_within(path, job_dir):
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _encoded_inline_size(self, size: int, media_type: str) -> int:
        if _is_text_media(media_type):
            return size
        return 4 * ((size + 2) // 3)

    def _public(self, artifact: dict[str, Any]) -> dict[str, Any]:
        public = {k: v for k, v in artifact.items() if k != "relative_path"}
        display = public.get("filename")
        if isinstance(display, str):
            unsafe = (
                os.path.isabs(display)
                or ".." in display.split("/")
                or ".." in display.split("\\")
            )
            if unsafe:
                public["filename"] = Path(display).name or "artifact"
        media_type = str(public.get("media_type") or "")
        size = artifact.get("size_bytes")
        raw_ok = isinstance(size, int) and size <= self.config.max_inline_artifact_bytes
        encoded_ok = (
            isinstance(size, int)
            and self._encoded_inline_size(size, media_type) + _RESPONSE_METADATA_RESERVE
            <= self.config.max_inline_artifact_response_bytes
        )
        public["inline_available"] = bool(raw_ok and encoded_ok)
        if media_type in _UNTRUSTED_MEDIA:
            public["trusted_renderable"] = False
            public["presentation"] = "plain_text_only"
        elif media_type in _CSV_MEDIA:
            public["trusted_renderable"] = False
            public["presentation"] = "untrusted_text"
        return public

    def _make_entry(
        self,
        job_dir: Path,
        path: Path,
        *,
        provider: str,
        status: str,
        is_report: bool = False,
        precomputed_sha: str | None = None,
        precomputed_size: int | None = None,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        relative = path.relative_to(job_dir).as_posix()
        content_sha = precomputed_sha or _hash_file(path)
        size = precomputed_size if precomputed_size is not None else path.stat().st_size
        media_type = "text/plain" if is_report else _detect_media_type(path)
        try:
            created_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        except OSError:
            created_at = _now()
        return {
            "artifact_id": _artifact_id(relative, content_sha),
            "job_id": job_dir.name,
            "provider": provider,
            "filename": display_name or relative,
            "media_type": media_type,
            "size_bytes": size,
            "sha256": content_sha,
            "kind": _kind_for(path, media_type, is_report),
            "created_at": created_at,
            "status": status,
            "stored_as": relative,  # inside the job folder, e.g. reply-artifacts/01.csv; never a host path
            "relative_path": relative,
        }

    def _scan(
        self, job_dir: Path, provider: str, status: str, names: dict[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        if is_link_like(job_dir):
            raise ArtifactError("Job directory must not be a symlink or junction.")
        artifacts: list[dict[str, Any]] = []
        omitted = 0
        limit_exceeded = False
        total = 0
        candidates: list[Path] = []
        job_root = job_dir.resolve()
        report = job_dir / "report.txt"
        reply_dir = job_dir / REPLY_ARTIFACTS_DIR
        if is_safe_regular_file(report, job_root):
            candidates.append(report)
        for folder in ARTIFACT_DIRS:
            artifacts_dir = job_dir / folder
            if not (artifacts_dir.exists() or is_link_like(artifacts_dir)):
                continue
            if is_link_like(artifacts_dir):
                raise ArtifactError(
                    "Artifact directory must not be a symlink or junction; artifacts were not scanned."
                )
            if not artifacts_dir.is_dir():
                raise ArtifactError("Artifact path exists but is not a directory.")
            artifact_root = artifacts_dir.resolve()
            if not resolves_within(artifact_root, job_root):
                raise ArtifactError("Artifact directory resolves outside the job directory.")
            for root, dirs, files in os.walk(artifacts_dir, followlinks=False):
                root_path = Path(root)
                # os.walk does not follow symlinks, but Windows junctions appear as
                # ordinary directories, so prune every link-like child explicitly.
                kept: list[str] = []
                for name in sorted(dirs):
                    child = root_path / name
                    if is_link_like(child) or not resolves_within(child, artifact_root):
                        omitted += 1
                        limit_exceeded = True
                        continue
                    kept.append(name)
                dirs[:] = kept
                for name in sorted(files):
                    path = root_path / name
                    if (
                        is_link_like(path)
                        or not resolves_within(path, artifact_root)
                        or not is_safe_regular_file(path, artifact_root)
                    ):
                        omitted += 1
                        limit_exceeded = True
                        continue
                    candidates.append(path)
        for path in candidates:
            if len(artifacts) >= self.config.max_artifacts:
                omitted += 1
                limit_exceeded = True
                continue
            try:
                size = path.stat().st_size
            except OSError:
                omitted += 1
                continue
            if size > self.config.max_artifact_bytes:
                omitted += 1
                limit_exceeded = True
                continue
            if total + size > self.config.max_total_artifact_bytes:
                omitted += 1
                limit_exceeded = True
                continue
            display = (names or {}).get(path.name) if path.parent == reply_dir else None
            try:
                entry = self._make_entry(
                    job_dir, path, provider=provider, status=status,
                    is_report=(path == report), precomputed_size=size,
                    display_name=display if isinstance(display, str) and display else None,
                )
            except OSError:
                omitted += 1
                continue
            artifacts.append(entry)
            total += size
        return artifacts, omitted, limit_exceeded

    def _configured_limits(self) -> dict[str, int]:
        return {
            "max_artifacts": self.config.max_artifacts,
            "max_artifact_bytes": self.config.max_artifact_bytes,
            "max_total_artifact_bytes": self.config.max_total_artifact_bytes,
            "max_inline_artifact_bytes": self.config.max_inline_artifact_bytes,
            "max_inline_artifact_response_bytes": self.config.max_inline_artifact_response_bytes,
        }

    def _safe_limits(self, manifest: dict[str, Any]) -> dict[str, int]:
        """Return manifest limits only where they are sane and not above config."""
        configured = self._configured_limits()
        persisted = manifest.get("limits")
        if not isinstance(persisted, dict):
            return configured
        safe: dict[str, int] = {}
        for key, maximum in configured.items():
            value = persisted.get(key)
            if type(value) is int and 0 <= value <= maximum:
                safe[key] = value
            else:
                safe[key] = maximum
        return safe

    def _safe_omitted(self, manifest: dict[str, Any]) -> int:
        value = manifest.get("omitted", 0)
        if type(value) is not int or value < 0:
            return 0
        return min(value, max(self.config.max_artifacts, 0))

    @staticmethod
    def _safe_limit_exceeded(manifest: dict[str, Any]) -> bool:
        value = manifest.get("limit_exceeded", False)
        return value if isinstance(value, bool) else False

    def finalize(
        self,
        job_dir: Path,
        *,
        provider: str,
        job_status: str,
        reason: str | None = None,
        names: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Write the manifest after the process has exited and finalization ran.

        ``names`` maps a stored file in reply-artifacts (``01.csv``) to the name the provider gave
        it (``summary.csv``), which becomes the artifact's ``filename``.
        """
        job_dir = Path(job_dir)
        if is_link_like(job_dir):
            raise ArtifactError("Job directory must not be a symlink or junction.")
        status = _status_for_job(job_status, reason)
        artifacts, omitted, limit_exceeded = self._scan(job_dir, provider, status, names)
        manifest = {
            "job_id": job_dir.name,
            "provider": provider,
            "job_status": job_status,
            "generated_at": _now(),
            "artifacts": artifacts,
            "omitted": omitted,
            "limit_exceeded": limit_exceeded,
            "limits": self._configured_limits(),
        }
        path = self._path(job_dir)
        tmp = path.with_suffix(".json.tmp")
        if (
            is_link_like(tmp)
            or is_link_like(path)
            or not resolves_within(path, job_dir)
            or not resolves_within(tmp, job_dir)
        ):
            raise ArtifactError("Artifact manifest path must be a safe job-local file.")
        try:
            tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            fsutil.replace(tmp, path)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return [self._public(a) for a in artifacts]

    def _synthetic_report(
        self, job_dir: Path, *, provider: str, job_status: str, reason: str | None
    ) -> list[dict[str, Any]]:
        if is_link_like(job_dir):
            return []
        report = job_dir / "report.txt"
        if not is_safe_regular_file(report, job_dir.resolve()):
            return []
        try:
            entry = self._make_entry(
                job_dir, report, provider=provider,
                status=_status_for_job(job_status, reason), is_report=True,
            )
        except OSError:
            return []
        return [entry]

    def _entries(
        self, job_dir: Path, *, provider: str, job_status: str, reason: str | None
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        manifest = self._load(job_dir)
        if manifest is not None and isinstance(manifest.get("artifacts"), list):
            return [a for a in manifest["artifacts"] if isinstance(a, dict)], manifest
        entries = self._synthetic_report(
            job_dir, provider=provider, job_status=job_status, reason=reason
        )
        return entries, {
            "job_id": job_dir.name,
            "provider": provider,
            "job_status": job_status,
            "artifacts": entries,
            "omitted": 0,
            "limit_exceeded": False,
        }

    def list_artifacts(
        self, job_dir: Path, *, provider: str, job_status: str, reason: str | None
    ) -> dict[str, Any]:
        entries, manifest = self._entries(
            job_dir, provider=provider, job_status=job_status, reason=reason
        )
        return {
            "job_id": job_dir.name,
            "artifacts": [self._public(a) for a in entries],
            "count": len(entries),
            "omitted": self._safe_omitted(manifest),
            "limit_exceeded": self._safe_limit_exceeded(manifest),
            "limits": self._safe_limits(manifest),
        }

    def get_artifact(
        self,
        job_dir: Path,
        artifact_id: str,
        *,
        encoding: str = "auto",
        provider: str,
        job_status: str,
        reason: str | None,
    ) -> dict[str, Any]:
        if not isinstance(artifact_id, str) or not ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise ArtifactError("Invalid artifact ID format.", code="invalid_artifact_id")
        if not isinstance(encoding, str) or encoding not in {"auto", "text", "base64"}:
            raise ArtifactError(
                "encoding must be one of: auto, text, base64.",
                code="invalid_artifact_encoding",
            )
        entries, _manifest = self._entries(
            job_dir, provider=provider, job_status=job_status, reason=reason
        )
        artifact = next((a for a in entries if a.get("artifact_id") == artifact_id), None)
        if artifact is None:
            raise ArtifactError("Unknown artifact ID.", code="artifact_not_found")
        relative = artifact.get("relative_path")
        if not isinstance(relative, str) or not relative:
            raise ArtifactError("Artifact metadata has no readable path.")
        if is_link_like(job_dir):
            raise ArtifactError("Job directory must not be a symlink or junction.")
        job_root = job_dir.resolve()
        raw_path = job_dir / relative
        if is_link_like(raw_path):
            raise ArtifactError("Artifact file is a symlink or junction and cannot be retrieved.")
        path = raw_path.resolve(strict=False)
        if not resolves_within(path, job_root):
            raise ArtifactError("Artifact path is outside the job directory.")
        allowed_report = (job_root / "report.txt").resolve(strict=False)
        if path != allowed_report and not any(
            resolves_within(path, job_root / folder) for folder in ARTIFACT_DIRS
        ):
            raise ArtifactError("Artifact path is outside the job-local artifact directory.")
        if not path.is_file():
            raise ArtifactError("Artifact file is missing or not a regular file.")
        try:
            size = path.stat().st_size
        except OSError:
            raise ArtifactError("Artifact file could not be read.") from None
        public = self._public(artifact)
        media_type = str(public.get("media_type") or "application/octet-stream")

        def too_large(message: str) -> dict[str, Any]:
            result = {
                "job_id": job_dir.name,
                "artifact": public,
                "encoding": None,
                "content": None,
                "too_large": True,
                "truncated": False,
                "redacted": False,
                "untrusted": media_type in _UNTRUSTED_MEDIA,
                "message": message,
            }
            if media_type in _CSV_MEDIA:
                result["trusted_renderable"] = False
                result["csv_formula_risk"] = None
                result["message"] = (
                    message + " CSV risk was not evaluated because content was not returned."
                )
            return result

        if size > self.config.max_inline_artifact_bytes:
            return too_large(
                "Artifact exceeds the raw inline retrieval limit; no content was returned."
            )
        try:
            data = path.read_bytes()
        except OSError:
            raise ArtifactError("Artifact file could not be read.") from None
        expected_sha = artifact.get("sha256")
        if not isinstance(expected_sha, str) or hashlib.sha256(data).hexdigest() != expected_sha:
            raise ArtifactError("Artifact content changed since the manifest was written.")
        text_media = _is_text_media(media_type)
        if encoding == "auto":
            chosen = "text" if text_media else "base64"
        else:
            chosen = encoding
        if chosen == "text":
            if not text_media:
                raise ArtifactError("Text encoding is not available for this binary artifact.")
            text = data.decode("utf-8", errors="replace")
            redacted = redact(text, secret_values())
            response: dict[str, Any] = {
                "job_id": job_dir.name,
                "artifact": public,
                "encoding": "text",
                "content": redacted,
                "too_large": False,
                "truncated": False,
                "redacted": redacted != text,
                "untrusted": media_type in _UNTRUSTED_MEDIA,
                "message": None,
            }
            if media_type in _UNTRUSTED_MEDIA:
                response["representation"] = "plain_text"
                response["trusted_renderable"] = False
                response["message"] = (
                    "Returned as inert plain text. The server does not render HTML, XHTML, or SVG, "
                    "and this representation alone does not make the content safe."
                )
            elif media_type in _CSV_MEDIA:
                response["trusted_renderable"] = False
                risk = _csv_formula_risk(redacted)
                response["csv_formula_risk"] = risk
                if risk:
                    response["message"] = (
                        "CSV content contains spreadsheet formula prefixes and is returned "
                        "unmodified as untrusted text. Neutralize exported CSV before opening "
                        "it in a spreadsheet application."
                    )
        else:
            response = {
                "job_id": job_dir.name,
                "artifact": public,
                "encoding": "base64",
                "content": base64.b64encode(data).decode("ascii"),
                "too_large": False,
                "truncated": False,
                "redacted": False,
                "untrusted": media_type in _UNTRUSTED_MEDIA,
                "message": None,
            }
            if media_type in _UNTRUSTED_MEDIA:
                response["representation"] = "base64_bytes"
                response["trusted_renderable"] = False
                response["message"] = (
                    "Returned as bytes for download only. The server does not render HTML, XHTML, or SVG, "
                    "and this representation alone does not make the content safe."
                )
            elif media_type in _CSV_MEDIA:
                text = data.decode("utf-8", errors="replace")
                risk = _csv_formula_risk(redact(text, secret_values()))
                response["trusted_renderable"] = False
                response["csv_formula_risk"] = risk
                if risk:
                    response["message"] = (
                        "CSV content contains spreadsheet formula prefixes and is returned "
                        "unmodified as untrusted bytes. Neutralize exported CSV before opening "
                        "it in a spreadsheet application."
                    )

        encoded_response = json.dumps(response, ensure_ascii=False).encode("utf-8")
        if len(encoded_response) > self.config.max_inline_artifact_response_bytes:
            return too_large(
                "Artifact response exceeds the configured inline response budget "
                f"({self.config.max_inline_artifact_response_bytes} bytes); no content was returned."
            )
        return response

    def summaries(
        self, job_dir: Path, *, provider: str, job_status: str, reason: str | None
    ) -> list[dict[str, Any]]:
        return self.list_artifacts(
            job_dir, provider=provider, job_status=job_status, reason=reason
        )["artifacts"]
