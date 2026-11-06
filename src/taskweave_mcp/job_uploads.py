"""Jobs that wait for files the person uploads in the control center (``wait_for_files``).

A mixin of ``JobManager`` (``jobs.py``), like the other ``job_*.py`` parts. A waiting job is in the
manager's table but not in the queue. The watchdog calls ``_check_waiting`` for each one: when the
control center has written the ready file (``uploads.py``), the saved files are checked again with this
server's own limits and the job is queued; when the wait is over first, the job ends as ``failed`` with
reason ``upload_timeout``. ``_open_upload_page_soon`` brings the control center up for a new waiting job.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from . import permissions, uploads
from .attachments import AttachmentError
from .job_common import FAILED, QUEUED, WAITING_FOR_FILES, JobError, _now, log

# A burst of waiting jobs opens the page once; the open page then lists all of them.
UPLOAD_PAGE_EVERY_SECONDS = 30.0


class UploadsMixin:
    def _check_can_wait_for_files(self, mode: str, adapter: Any) -> None:
        """Refuse ``wait_for_files`` before anything is created, for the same reasons as attachments."""
        if mode != permissions.READ_ONLY:
            raise JobError(
                "Files are delivered only to read_only jobs; this request asked for "
                f"{mode!r}. Submit it as read_only to wait for files.",
                code="unsupported_attachment",
            )
        capabilities = adapter.descriptor().capabilities
        if not capabilities.attachment_media_types or not capabilities.read_only_data_dirs:
            raise JobError(
                f"{adapter.spec.display_name} jobs take no files in this release.",
                code="unsupported_attachment",
            )
        if self.config.max_attachments < 1:
            raise JobError(
                "This TaskWeave server accepts no files (TASKWEAVE_MAX_ATTACHMENTS is 0).",
                code="unsupported_attachment",
            )

    def _waiting_fields(self) -> dict[str, Any]:
        """Metadata of a new waiting job: the deadline and the limits the control center checks with."""
        deadline = datetime.now(timezone.utc) + timedelta(seconds=self.config.upload_wait_seconds)
        return {
            "wait_for_files": True,
            "upload_deadline": deadline.isoformat(),
            "upload_limits": uploads.limits_record(self.config),
        }

    @staticmethod
    def _waiting_status(meta: dict[str, Any]) -> dict[str, Any]:
        """Extra status fields for a waiting job, with a line a client can pass on to the person."""
        if meta.get("status") != WAITING_FOR_FILES:
            return {}
        return {
            "upload_deadline": meta.get("upload_deadline"),
            "message": (
                "Waiting for the files. Ask the user to upload them in the TaskWeave control center on "
                "the computer running TaskWeave (Jobs tab, Upload files); the job starts as soon as they "
                "are uploaded."
            ),
        }

    def _check_waiting(self, job_id: str) -> None:
        """Queue a waiting job whose files were uploaded, or end it when its wait is over."""
        job_dir = self.job_dir(job_id)
        if uploads.ready(job_dir):
            self._accept_upload(job_id)
            return
        with self._lock:
            meta = self._jobs.get(job_id)
            if meta is None or meta["status"] != WAITING_FOR_FILES or job_id in self._waits_closing:
                return
            meta = dict(meta)
        if uploads.expired(meta):
            minutes = max(1, round(self.config.upload_wait_seconds / 60))
            self._finish(
                job_id, FAILED, reason="upload_timeout",
                error=f"No files were uploaded within about {minutes} minute(s); the job did not run.",
            )

    def _accept_upload(self, job_id: str) -> None:
        job_dir = self.job_dir(job_id)
        try:
            count = self.attachments.verify_staged(job_dir)
        except AttachmentError as exc:
            uploads.clear_ready(job_dir)
            self._finish(job_id, FAILED, reason="unsupported_attachment", error=str(exc))
            return
        with self._lock:
            meta = self._jobs.get(job_id)
            if meta is None or meta["status"] != WAITING_FOR_FILES or job_id in self._waits_closing:
                return
            try:
                self._save(job_id, status=QUEUED, attachment_count=count, files_uploaded_at=_now())
            except OSError:
                # Keep waiting; the ready file stays, so the next pass tries again.
                meta.update(status=WAITING_FOR_FILES, attachment_count=0)
                meta.pop("files_uploaded_at", None)
                log.exception("could not queue job %s after its upload", job_id)
                return
            self._queue.append(job_id)
        uploads.clear_ready(job_dir)
        log.info("job %s received %d uploaded file(s) and was queued", job_id, count)

    def _open_upload_page_soon(self, job_id: str) -> None:
        """Bring the control center up for a new waiting job, in the background and at most every 30 s."""
        if not self.config.open_upload_page or not uploads.environment_allows_opening():
            return
        now = time.monotonic()
        with self._lock:
            if now - self._last_upload_page < UPLOAD_PAGE_EVERY_SECONDS:
                return
            self._last_upload_page = now
        opener = self._upload_page_opener
        config = self.config

        def run() -> None:
            try:
                outcome = opener(config, job_id)
            except Exception:  # never let a browser problem reach the job
                log.exception("opening the upload page for job %s failed", job_id)
                return
            log.info("upload page for job %s: %s", job_id, outcome)

        threading.Thread(target=run, name="upload-page", daemon=True).start()
