"""Group and Split out: the operator moves finished jobs between threads (thread-linking plan, P0.3).

**Group** joins several threads. The selection is split by folder (a thread never spans folders), each
folder's jobs become one thread with turns renumbered 1 to n by ``created_at``, and the thread ID of the
folder's newest job is kept, because that is the one the client saw last. **Split out** moves one job
into a new thread of its own and renumbers the turns left behind. A job that moves records its old
thread ID in ``former_thread_ids``, so a client that passes the old ID later still lands in the right
thread (``ThreadsMixin._resolve_thread``); that alias map is rebuilt from job metadata, never stored
on its own.

The control center is a separate process with no ``JobManager`` (as for cancel, ``cancel_requests.py``).
It previews a move with :func:`plan` over the metadata it reads from disk and writes a request file into
``<jobs>/thread-requests/``. The server plans the same move again over its own state, under its lock, and
applies it all or nothing (``ThreadsMixin._check_thread_requests``):

1. ``<id>.request.json``: written by the control center; the jobs it names and their threads at preview.
2. ``<id>.applying.json``: the server's committed plan, written before any job changes. A crash after it
   is repaired by applying the plan again, which sets each job to the planned values (idempotent).
3. ``<id>.result.json``: ``applied`` or ``rejected`` with the reason, for the control center to show.

A request written while the server is stopped is checked again and applied when it starts. Request content
is never trusted: it only names jobs and the threads they had, and the server's own guards decide.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import fsutil
from .config import WORKSPACE_FOLDER
from .pathing import is_link_like, resolves_within

REQUESTS_DIR = "thread-requests"
REQUEST_SUFFIX = ".request.json"
APPLYING_SUFFIX = ".applying.json"
RESULT_SUFFIX = ".result.json"
GROUP, SPLIT = "group", "split"
ACTIONS = (GROUP, SPLIT)
SOURCE_CONTROL_CENTER = "control_center"
THREAD_SOURCE_OPERATOR = "operator"
MAX_JOBS = 500  # jobs one request may name
MAX_REQUEST_BYTES = 200_000
MAX_FORMER_IDS = 20  # old thread IDs one job remembers; the oldest go first
RESULT_KEEP_DAYS = 7
FINISHED = frozenset({"completed", "failed", "timed_out", "cancelled"})

_ID = re.compile(r"^[0-9a-f]{32}$")


def valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


# ---------------------------------------------------------------- reading job metadata


def current_thread(meta: Mapping[str, Any]) -> str | None:
    """The job's thread ID, or None for a job from before threads existed."""
    value = meta.get("thread_id")
    return value if valid_id(value) else None


def former_threads(meta: Mapping[str, Any]) -> list[str]:
    """The thread IDs a job had before the operator moved it, oldest first."""
    value = meta.get("former_thread_ids")
    return [t for t in value if valid_id(t)] if isinstance(value, list) else []


def folder_recorded(meta: Mapping[str, Any]) -> bool:
    value = meta.get("folder")
    return isinstance(value, str) and bool(value)


def job_folder(meta: Mapping[str, Any]) -> str:
    """The folder a job ran in. A job with none recorded (older versions) ran in the workspace, so it can
    join only workspace threads. Same rule as ``PolicyMixin._job_folder``."""
    return meta["folder"] if folder_recorded(meta) else WORKSPACE_FOLDER


def _created(meta: Mapping[str, Any], job_id: str) -> tuple[float, str]:
    """Sort key for turn order: ``created_at``, then the job ID so equal times stay stable."""
    raw = meta.get("created_at")
    try:
        when = datetime.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        when = None
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (when.timestamp() if when is not None else float("-inf"), job_id)


def short(value: str | None) -> str:
    return value[:8] if value else "(none)"


def read_jobs(jobs_dir: Path) -> dict[str, dict[str, Any]]:
    """Every job's ``metadata.json`` in a jobs folder, by job ID, for the control center's preview.

    Only what a server would load at start-up (``RecoveryMixin._recover``) counts: a real job folder whose
    metadata names it. Jobs of the original prototype layout (``job.json``) never belong to a server, so
    they cannot move."""
    jobs: dict[str, dict[str, Any]] = {}
    try:
        entries = list(Path(jobs_dir).iterdir())
    except OSError:
        return jobs
    for entry in entries:
        if not valid_id(entry.name) or is_link_like(entry) or not entry.is_dir():
            continue
        path = entry / "metadata.json"
        try:
            if path.stat().st_size > 2_000_000:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("job_id") == entry.name:
            jobs[entry.name] = data
    return jobs


# ---------------------------------------------------------------- planning


@dataclass
class Plan:
    """A move worked out over a set of jobs. ``problems`` empty means it may be applied.

    ``changes`` holds only the jobs whose fields change, each with the full values it must end with, so
    applying them twice is the same as once. ``threads`` describes the resulting threads for the preview.
    """

    action: str
    selection: list[tuple[str, str | None]]
    changes: list[dict[str, Any]] = field(default_factory=list)
    threads: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def thread_ids(self) -> list[str]:
        return [t["thread_id"] for t in self.threads]

    def public(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "selection": [{"job_id": j, "thread_id": t} for j, t in self.selection],
            "threads": self.threads, "problems": self.problems, "notes": self.notes,
            "changes": len(self.changes),
        }


def select_threads(jobs: Mapping[str, Mapping[str, Any]], thread_ids: Iterable[str]) -> list[tuple[str, str | None]]:
    """Every job of the named threads, as ``(job_id, thread_id)``. A job from before threads existed is
    named by its own job ID (the viewer shows it as a thread of its own). Raises KeyError for an ID that is
    neither."""
    selection: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for thread_id in thread_ids:
        if thread_id in seen:
            continue
        seen.add(thread_id)
        members = sorted(j for j, m in jobs.items() if current_thread(m) == thread_id)
        if not members and thread_id in jobs and current_thread(jobs[thread_id]) is None:
            members = [thread_id]
        if not members:
            raise KeyError(thread_id)
        selection.extend((j, current_thread(jobs[j])) for j in members)
    return selection


def select_job(jobs: Mapping[str, Mapping[str, Any]], job_id: str) -> list[tuple[str, str | None]]:
    if job_id not in jobs:
        raise KeyError(job_id)
    return [(job_id, current_thread(jobs[job_id]))]


def plan(
    action: str,
    selection: Sequence[tuple[str, str | None]],
    jobs: Mapping[str, Mapping[str, Any]],
    *,
    busy: Collection[str] = (),
    new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
) -> Plan:
    """Work out a Group or Split out over ``jobs`` (every job the caller knows, by ID).

    ``selection`` names the jobs and the thread each had when the operator saw the preview; the move is
    refused when that no longer holds, so what is applied is what was previewed. ``busy`` names jobs whose
    finish is still in progress (the server's reservations); they count as unfinished.
    """
    result = Plan(action, list(selection))
    problems = result.problems
    if action not in ACTIONS:
        problems.append("Unknown action.")
        return result
    ids = [job_id for job_id, _ in selection]
    if not ids:
        problems.append("Nothing was selected.")
        return result
    if len(ids) > MAX_JOBS:
        problems.append(f"At most {MAX_JOBS} jobs can be moved at once.")
        return result
    if len(set(ids)) != len(ids) or not all(valid_id(j) for j in ids):
        problems.append("The selection is malformed.")
        return result
    for job_id, thread_id in selection:
        if job_id not in jobs:
            problems.append(f"Job {short(job_id)} no longer exists.")
        elif current_thread(jobs[job_id]) != thread_id:
            problems.append(f"Job {short(job_id)} has moved to another thread since the preview. Preview again.")
    if problems:
        return result
    if action == GROUP:
        _plan_group(result, jobs, busy, new_id)
    else:
        _plan_split(result, jobs, busy, new_id)
    return result


def _unfinished(job_id: str, meta: Mapping[str, Any], busy: Collection[str]) -> str | None:
    status = meta.get("status")
    if status in FINISHED and job_id not in busy:
        return None
    return (f"Job {short(job_id)} is {status or 'not finished'}; only finished jobs move. "
            "Try again when it has finished.")


def _moved_former(meta: Mapping[str, Any], old: str | None, new: str) -> list[str]:
    former = [t for t in former_threads(meta) if t != new and t != old]
    if old is not None and old != new:
        former.append(old)
    return former[-MAX_FORMER_IDS:]


def _renumber(
    result: Plan, jobs: Mapping[str, Mapping[str, Any]], members: list[str], thread_id: str,
    busy: Collection[str], *, new: bool, kept_from: str | None,
) -> None:
    """Make ``members`` the turns of ``thread_id`` in ``created_at`` order and describe the thread."""
    turns = []
    for number, job_id in enumerate(sorted(members, key=lambda j: _created(jobs[j], j)), 1):
        meta = jobs[job_id]
        old = current_thread(meta)
        moved = old != thread_id
        if moved and (problem := _unfinished(job_id, meta, busy)):
            result.problems.append(problem)
        change: dict[str, Any] = {"job_id": job_id, "thread_id": thread_id, "turn": number,
                                  "former_thread_ids": _moved_former(meta, old, thread_id) if moved
                                  else former_threads(meta)}
        if moved:
            change["thread_source"] = THREAD_SOURCE_OPERATOR
        if moved or meta.get("turn") != number:
            result.changes.append(change)
        turns.append({
            "job_id": job_id, "turn": number, "from_thread": old, "from_turn": meta.get("turn"),
            "moves": moved, "status": meta.get("status"), "created_at": meta.get("created_at"),
            "folder_recorded": folder_recorded(meta),
        })
    result.threads.append({
        "thread_id": thread_id, "new": new, "kept_from": kept_from,
        "folder": job_folder(jobs[members[0]]),
        "unrecorded_folder": sum(1 for t in turns if not t["folder_recorded"]),
        "turns": turns,
    })


def _plan_group(result: Plan, jobs: Mapping[str, Mapping[str, Any]], busy: Collection[str],
                new_id: Callable[[], str]) -> None:
    selected = {job_id for job_id, _ in result.selection}
    chosen = {t for _, t in result.selection if t is not None}
    for thread_id in sorted(chosen):
        extra = [j for j, m in jobs.items() if current_thread(m) == thread_id and j not in selected]
        if extra:
            result.problems.append(
                f"Thread {short(thread_id)} has a turn the preview did not include. Preview again.")
    units = chosen | {j for j, t in result.selection if t is None}
    if len(units) < 2:
        result.problems.append("Pick at least two threads to group.")
    if result.problems:
        return
    by_folder: dict[str, list[str]] = {}
    for job_id in selected:
        by_folder.setdefault(job_folder(jobs[job_id]), []).append(job_id)
    # Newest activity first, like the thread list.
    order = sorted(by_folder, key=lambda f: max(_created(jobs[j], j) for j in by_folder[f]), reverse=True)
    taken: set[str] = set()
    for folder in order:
        members = by_folder[folder]
        newest_first = sorted(members, key=lambda j: _created(jobs[j], j), reverse=True)
        kept = next((current_thread(jobs[j]) for j in newest_first
                     if current_thread(jobs[j]) is not None and current_thread(jobs[j]) not in taken), None)
        new = kept is None
        thread_id = new_id() if new else kept
        taken.add(thread_id)
        _renumber(result, jobs, members, thread_id, busy, new=new, kept_from=None if new else kept)
    if len(order) > 1:
        result.notes.append(
            "The threads are in more than one folder. A thread never spans folders, so each folder gets "
            "its own thread.")
    if any(t["unrecorded_folder"] for t in result.threads):
        result.notes.append(
            "Jobs from older versions have no recorded folder. They ran in the workspace, so they join "
            "only workspace threads.")
    if not result.problems and not result.changes:
        result.problems.append(
            "Nothing would change: each folder already has a single thread here." if len(order) > 1
            else "Nothing would change.")


def _plan_split(result: Plan, jobs: Mapping[str, Mapping[str, Any]], busy: Collection[str],
                new_id: Callable[[], str]) -> None:
    if len(result.selection) != 1:
        result.problems.append("Split out moves one job at a time.")
        return
    job_id, thread_id = result.selection[0]
    rest = [j for j, m in jobs.items() if thread_id is not None and current_thread(m) == thread_id and j != job_id]
    if not rest:
        result.problems.append("This job is already a thread of its own.")
        return
    _renumber(result, jobs, [job_id], new_id(), busy, new=True, kept_from=None)
    _renumber(result, jobs, rest, thread_id, busy, new=False, kept_from=thread_id)


# ---------------------------------------------------------------- request files


def requests_dir(jobs_dir: Path) -> Path:
    return Path(jobs_dir) / REQUESTS_DIR


def _safe_dir(jobs_dir: Path, create: bool = False) -> Path | None:
    """The requests folder when it is a real directory inside the jobs folder, else None."""
    folder = requests_dir(jobs_dir)
    if create and not folder.exists():
        folder.mkdir(parents=False, exist_ok=True)
    try:
        if is_link_like(folder) or not folder.is_dir() or not resolves_within(folder, Path(jobs_dir)):
            return None
    except OSError:
        return None
    return folder


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_request(jobs_dir: Path, action: str, selection: Sequence[tuple[str, str | None]],
                  source: str = SOURCE_CONTROL_CENTER) -> str | None:
    """Ask the server to apply a move. Returns the request ID, or None when the requests folder is unsafe."""
    folder = _safe_dir(jobs_dir, create=True)
    if folder is None:
        return None
    request_id = uuid.uuid4().hex
    target = folder / f"{request_id}{REQUEST_SUFFIX}"
    payload = {"version": 1, "request_id": request_id, "action": action, "requested_at": _now(),
               "source": source, "jobs": [{"job_id": j, "thread_id": t} for j, t in selection]}
    fsutil.write_text_atomic(target, json.dumps(payload))
    return request_id


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        if is_link_like(path) or not path.is_file() or path.stat().st_size > MAX_REQUEST_BYTES * 4:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def request_id_of(path: Path) -> str | None:
    for suffix in (REQUEST_SUFFIX, APPLYING_SUFFIX, RESULT_SUFFIX):
        if path.name.endswith(suffix):
            stem = path.name[: -len(suffix)]
            return stem if valid_id(stem) else None
    return None


def read_request(path: Path) -> dict[str, Any] | None:
    """A request's action and selection, or None when it is unreadable, oversized or malformed."""
    request_id = request_id_of(path)
    try:
        if request_id is None or path.stat().st_size > MAX_REQUEST_BYTES:
            return None
    except OSError:
        return None
    data = _read_json(path)
    if data is None or data.get("request_id") != request_id or data.get("action") not in ACTIONS:
        return None
    raw = data.get("jobs")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_JOBS:
        return None
    selection: list[tuple[str, str | None]] = []
    for item in raw:
        if not isinstance(item, dict) or not valid_id(item.get("job_id")):
            return None
        thread_id = item.get("thread_id")
        if thread_id is not None and not valid_id(thread_id):
            return None
        selection.append((item["job_id"], thread_id))
    requested_at = data.get("requested_at")
    return {"request_id": request_id, "action": data["action"], "selection": selection,
            "requested_at": requested_at if isinstance(requested_at, str) and len(requested_at) <= 64 else None}


def read_journal(path: Path) -> dict[str, Any] | None:
    """A committed plan: its changes, each with valid IDs and a positive turn, or None."""
    request_id = request_id_of(path)
    data = _read_json(path)
    if request_id is None or data is None or data.get("request_id") != request_id:
        return None
    changes = data.get("changes")
    if not isinstance(changes, list):
        return None
    clean = []
    for change in changes:
        if not isinstance(change, dict) or not valid_id(change.get("job_id")) or not valid_id(change.get("thread_id")):
            return None
        turn = change.get("turn")
        former = change.get("former_thread_ids")
        if not isinstance(turn, int) or isinstance(turn, bool) or turn < 1:
            return None
        if not isinstance(former, list) or not all(valid_id(t) for t in former):
            return None
        source = change.get("thread_source")
        if source is not None and source != THREAD_SOURCE_OPERATOR:
            return None
        clean.append({k: change[k] for k in ("job_id", "thread_id", "turn", "former_thread_ids", "thread_source")
                      if k in change})
    threads = [t for t in data.get("threads") or [] if valid_id(t)]
    return {"request_id": request_id, "action": data.get("action"), "changes": clean, "threads": threads}


def _listing(jobs_dir: Path, suffix: str) -> list[Path]:
    folder = _safe_dir(jobs_dir)
    if folder is None:
        return []
    try:
        paths = [p for p in folder.iterdir() if p.name.endswith(suffix) and request_id_of(p) is not None]
    except OSError:
        return []

    def when(p: Path) -> tuple[float, str]:
        try:
            return (p.stat().st_mtime, p.name)
        except OSError:
            return (0.0, p.name)

    return sorted(paths, key=when)


def pending_requests(jobs_dir: Path) -> list[Path]:
    """Request files waiting for the server, oldest first."""
    return _listing(jobs_dir, REQUEST_SUFFIX)


def journals(jobs_dir: Path) -> list[Path]:
    """Committed plans not yet fully applied (left by a crash or a failed write), oldest first."""
    return _listing(jobs_dir, APPLYING_SUFFIX)


def path_for(jobs_dir: Path, request_id: str, suffix: str) -> Path:
    return requests_dir(jobs_dir) / f"{request_id}{suffix}"


def write_journal(jobs_dir: Path, request_id: str, action: str, plan_: Plan) -> None:
    payload = {"version": 1, "request_id": request_id, "action": action, "committed_at": _now(),
               "changes": plan_.changes, "threads": plan_.thread_ids}
    fsutil.write_text_atomic(path_for(jobs_dir, request_id, APPLYING_SUFFIX), json.dumps(payload))


def write_result(jobs_dir: Path, request_id: str, action: str | None, state: str,
                 *, error: str | None = None, problems: Sequence[str] = (), threads: Sequence[str] = ()) -> None:
    payload = {"request_id": request_id, "action": action, "state": state, "error": error,
               "problems": list(problems), "threads": list(threads), "finished_at": _now()}
    fsutil.write_text_atomic(path_for(jobs_dir, request_id, RESULT_SUFFIX), json.dumps(payload))


def remove(path: Path) -> None:
    """Remove one request-folder file; a link is removed as a link, never followed."""
    try:
        path.unlink()
    except OSError:
        pass


def has_outcome(jobs_dir: Path, request_id: str) -> bool:
    """True when the server already committed or finished this request."""
    return any(path_for(jobs_dir, request_id, s).exists() for s in (APPLYING_SUFFIX, RESULT_SUFFIX))


def request_state(jobs_dir: Path, request_id: str) -> dict[str, Any]:
    """What became of a request: ``pending``, ``applying``, ``applied``, ``rejected`` or ``unknown``."""
    if not valid_id(request_id) or _safe_dir(jobs_dir) is None:
        return {"state": "unknown"}
    result = _read_json(path_for(jobs_dir, request_id, RESULT_SUFFIX))
    if result is not None and result.get("state") in ("applied", "rejected"):
        error = result.get("error")
        problems = result.get("problems")
        return {
            "state": result["state"],
            "error": error if isinstance(error, str) else None,
            "problems": [p for p in problems if isinstance(p, str)] if isinstance(problems, list) else [],
            "threads": [t for t in result.get("threads") or [] if valid_id(t)],
        }
    if path_for(jobs_dir, request_id, APPLYING_SUFFIX).exists():
        return {"state": "applying"}
    if path_for(jobs_dir, request_id, REQUEST_SUFFIX).exists():
        return {"state": "pending"}
    return {"state": "unknown"}


def prune_results(jobs_dir: Path, keep_days: int = RESULT_KEEP_DAYS) -> None:
    """Remove result files older than ``keep_days`` (they only tell the control center what happened)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).timestamp()
    for path in _listing(jobs_dir, RESULT_SUFFIX):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass
