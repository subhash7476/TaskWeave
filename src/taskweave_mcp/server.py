"""FastMCP tool definitions. Thin: all logic lives in JobManager."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import Context, FastMCP

from . import __version__, conversations, request_probe, tool_names
from .jobs import JobError, JobManager, valid_job_id

log = logging.getLogger("taskweave_mcp.server")


def _watch_url(base: str | None, job_id: str) -> str | None:
    """The viewer deep link for a turn, or None when no viewer is configured.

    ``base`` is validated by Config to be a bare loopback http(s) URL, so this
    never exposes a host filesystem path.
    """
    if not base:
        return None
    return f"{base.rstrip('/')}/#{job_id}"


def folder_summary(manager: JobManager) -> str:
    """This server's working folders for the start_task description, by name with the highest mode
    each allows, for example ``"workspace" (up to read_only), "nifty" (up to read_only)``. Never a path.

    Built when the server starts, like the folder list itself: a folder added later reaches the
    description after a restart (and after the client reloads its tool list). Every job response
    carries the current list in ``folders_available``. Folder groups can hold hundreds of folders, so
    at most SUMMARY_FOLDERS are named here."""
    def one(f: dict) -> str:
        extra = "".join([*(f"; also #{a}" for a in f.get("aliases", ())[:1]),
                         *([f"; {f['description']}"] if f.get("description") else [])])
        return f'"{f["name"]}" (up to {f["max_permission_mode"]}{extra})'

    folders = manager.folders_available()
    text = ", ".join(one(f) for f in folders[:SUMMARY_FOLDERS])
    more = len(folders) - SUMMARY_FOLDERS
    return text if more <= 0 else f"{text}, and {more} more listed in folders_available"


SUMMARY_FOLDERS = 30


PROMPT_FOLDER_RULES = """Pass the folder's name whenever the user's task is about one of these folders, even
if the user only mentions it in passing. When the user gives a path, omit folder and
let the path choose it: folder takes only a folder's name, never a path or part of
one. A client that cannot pass folder may put #name in the prompt instead
(for example #{example}); the prompt reaches the model unchanged. The job runs in
the folder named by the first of these: the folder
argument; a #name tag in the prompt; for a follow-up turn (with thread_id), its
thread's folder; the full path of one of these folders written in the prompt; the
operator's default ({default_folder}). Only these folders can be used, and a job
cannot reach a path outside its folder. Two different tags, or paths in two
unrelated folders, are rejected with error_code folder_ambiguous; a tag that
disagrees with folder is rejected with folder_conflict; a follow-up whose folder or
tag names another folder than its thread is rejected with thread_folder_mismatch,
so start a new thread instead."""
EXPLICIT_FOLDER_RULES = """Pass the folder's name whenever the user's task is about one of these folders, even
if the user only mentions it in passing: on this server naming a folder (#name) or
a path in the prompt does NOT change where the job runs, and a job cannot reach a
path outside its folder. Omit folder for the operator's default ({default_folder});
a follow-up turn (with thread_id) stays in its thread's folder, and naming a
different folder there is rejected with error_code thread_folder_mismatch, so start
a new thread instead. You choose a folder by name; a path is never accepted."""


def folder_rules(manager: JobManager) -> dict[str, str]:
    """The start_task description's folder rules for this server's folder routing setting."""
    config = manager.config
    if config.folder_routing == "prompt":
        example = next((f.name for f in config.folders), "workspace")
        return {"folder_rules": PROMPT_FOLDER_RULES.format(example=example, default_folder=config.default_folder),
                "folder_sources": "argument, prompt_tag, thread, prompt_path or default"}
    return {"folder_rules": EXPLICIT_FOLDER_RULES.format(default_folder=config.default_folder),
            "folder_sources": "argument, thread or default"}


def _respond(fn: Callable[[], Any]) -> str:
    try:
        return json.dumps(fn(), ensure_ascii=False)
    except JobError as exc:
        # Keep "error" for clients written before error_code existed.
        return json.dumps({"error": str(exc), "error_code": exc.code})
    except OSError as exc:
        # Never put filesystem exception text (which can contain absolute
        # paths) into an MCP response. Keep it in the local log.
        log.exception("filesystem error while handling an MCP tool call")
        return json.dumps({
            "error": f"filesystem_error:{type(exc).__name__}",
            "error_code": "filesystem_error",
        })


def follow_up(job: dict[str, Any]) -> str | None:
    """The hint every start, check and result reply carries: the thread to pass on the next turn of the same
    conversation (docs/architecture/thread-linking-plan.md, P0.1). Written from the job's own thread, never
    from client input; None for a job from before threads existed."""
    thread_id = job.get("thread_id")
    if not valid_job_id(thread_id):
        return None
    turn = job.get("turn")
    where = f"thread {thread_id}, turn {turn}" if isinstance(turn, int) else f"thread {thread_id}"
    return f'This work is {where}. For a follow-up in this same conversation, pass thread_id="{thread_id}".'


def _with_follow_up(job: dict[str, Any]) -> dict[str, Any]:
    hint = follow_up(job)
    if hint:
        job["follow_up"] = hint
    return job


def request_meta(ctx: Context | None) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """The tool call's ``_meta`` and the client's name and version from the handshake, for the request
    metadata probe (request_probe.py). ``(None, None)`` outside a real MCP request."""
    if ctx is None:
        return None, None
    try:
        request = ctx.request_context
    except (LookupError, ValueError):
        return None, None
    meta = request.meta.model_dump(exclude_unset=True) if request.meta is not None else None
    info = getattr(getattr(request.session, "client_params", None), "clientInfo", None)
    client = {"name": str(info.name), "version": str(info.version)} if info is not None else None
    return meta, client


START_DESCRIPTION = """Start a long-running task in the background.

Returns a job_id immediately (it never waits for the provider). Then poll
{check}(job_id) and fetch the report with {get}(job_id).

Every job belongs to a thread: the turns of one conversation, which the
operator reviews together as one session. For every follow-up in the same
conversation, pass the thread_id of the earlier job; each reply's "follow_up"
says which. Omit thread_id only to start a new, unrelated conversation. Each
job still starts a fresh provider session that does not remember earlier
turns, so include any context the follow-up needs in the prompt. Set
carry_context=true (off by default) to prepend a capped, redacted and clearly
fenced tail of the previous completed turn's report from the same thread; a
missing, running or failed previous turn is rejected with error_code
carry_context_unavailable instead of silently sending no context. If this job's
permission_mode is broader than the one that produced the report, the response
adds carry_context_warning.

To get files back (CSV, Markdown, JSON, HTML, SVG, Mermaid or DOT diagrams), ask for
them in the prompt. Claude returns each one as a separate artifact, listed in the
result's "artifacts"; fetch the content with {get_artifact}(job_id, artifact_id).

permission_mode is fixed for the job and enforced by the server, not by the prompt:
"read_only" (the default unless the operator set another): read, list and search files only. Read-only jobs can also
read the operator's data folders, if any; the response's "data_folders" names them.
"read_write": also create and edit files. No shell, no delete/rename/move.
"full_repository": also run approved test/build/git commands and delete/rename/move
tracked files with git. The server operator sets the highest mode it will accept;
a request above it is rejected before any job starts.

folder names the working folder the job runs in: {folders}.
{folder_rules} The response's "folder"
and "folder_source" ({folder_sources}) say where the job runs and why,
"folders_available" lists every folder with the highest permission_mode it allows
(a mode above it is rejected before any job starts), and "warnings" flags an
absolute path in the prompt that the job cannot reach, naming the folder that holds
it when there is one.

provider defaults to the configured provider (Claude in this release).
model (for example "claude-sonnet-5-5" or "claude-opus-5-5") and effort ("low",
"medium", "high", "xhigh" or "max") are optional; the server operator decides which
values are allowed and the defaults, and list_providers shows them under
"job_choices". A value outside them is rejected before a job is created.
max_cost_usd (optional, US dollars, greater than 0) caps this job's model spend; it
may only lower the operator's cap ("job_choices" shows it), and a higher value, or a
cap on a provider that cannot enforce one, is rejected before a job is created. Every
reply states the cap in force as "max_cost_usd" and who set it as "max_cost_source".
provider_options are provider-specific. Attachments (text, Markdown, CSV, PDF,
PNG, JPEG, WebP or GIF) are delivered only to read_only jobs: the staged files
are added as a read-only folder and named in the prompt, and the job has no tools
that can write. Each attachment is an object with filename, media_type and
data_base64 (and optionally sha256). A read_write or full_repository request with
attachments is rejected before a job is created.

Set wait_for_files=true whenever the user has files to send with the task that
you cannot pass as attachments, for example a PDF or image they uploaded into this
chat. The job is then created with status "waiting_for_files" and does not run yet:
the user uploads the files in the TaskWeave control center on the computer running
TaskWeave (it opens there by itself), and the job starts as soon as they are
uploaded. Tell the user to do that, then poll {check} as usual. Only for read_only
jobs, and never together with attachments. A job that gets no files in time ends
as failed with reason upload_timeout.
"""
DESCRIPTIONS = {
    "start_task": START_DESCRIPTION,
    "check_task": "Report the status of a job: waiting_for_files, queued, running, completed, failed, timed_out "
                  "or cancelled. A queued job's queued_reason says why it is waiting (for example, another job "
                  "that can write is using its folder).",
    "get_task_result": "Return the report, stderr, return code and metadata of a job. Works after failure or timeout.",
    "cancel_task": "Cancel a waiting, queued or running job. A running job's whole process tree is terminated.",
    "list_tasks": "List known jobs (newest first) with their status, thread and timestamps.\n\n"
                  "Pass thread_id to list only the turns of one thread.",
    "list_task_artifacts": "List metadata for a job's report and generated artifacts. No file content is returned.",
    "get_task_artifact": "Return a small text or base64 artifact within the configured inline limit.\n\n"
                         "Larger artifacts return metadata and too_large=true instead of a binary blob.\n"
                         'encoding is "auto", "text", or "base64".',
    "list_providers": "Discover configured providers, their capabilities, and the models, effort levels and "
                      "working folders a job may choose.",
}
OLDER_NAME_DESCRIPTION = (
    "Older name of {new}, kept so existing setups keep working. Same arguments and same result; "
    "prefer {new}."
)


def create_server(manager: JobManager, **fastmcp_kwargs: Any) -> FastMCP:
    """The MCP server. Which tool names it offers follows TASKWEAVE_TOOL_NAMES (tool_names.py)."""
    mcp = FastMCP("TaskWeave", **fastmcp_kwargs)
    # FastMCP 1.x has no version argument; without this, initialize reports the MCP SDK's
    # own version (e.g. 1.30.0) as serverInfo.version, which looks like TaskWeave's.
    mcp._mcp_server.version = __version__
    choice = getattr(manager.config, "tool_names", tool_names.DEFAULT)

    def name(task_name: str) -> str:
        """The name replies and descriptions point to for this server's tool-name choice."""
        return tool_names.preferred(task_name, choice)

    def start_task(
        prompt: str,
        permission_mode: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        provider_options: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        thread_id: str | None = None,
        effort: str | None = None,
        carry_context: bool = False,
        folder: str | None = None,
        wait_for_files: bool = False,
        max_cost_usd: float | None = None,
        ctx: Context | None = None,  # injected by FastMCP, never part of the tool's input schema
    ) -> str:
        started: dict[str, str] = {}
        # The call's _meta and client: the chat key (conversations.py, used only with conversation linking
        # on) and the diagnostic probe (request_probe.py). Neither is ever part of the tool's input schema.
        meta, client = request_meta(ctx)

        def run() -> dict[str, Any]:
            try:
                job = manager.submit(
                    prompt, permission_mode,
                    provider=provider, model=model,
                    provider_options=provider_options, attachments=attachments,
                    thread_id=thread_id, effort=effort, carry_context=carry_context,
                    folder=folder, wait_for_files=wait_for_files, client_max_cost_usd=max_cost_usd,
                    conversation_key=conversations.key_from_request(meta, client),
                )
            except JobError as exc:
                started["error_code"] = exc.code
                raise
            started["job_id"] = job["job_id"]
            job["next"] = f"Poll {name('check_task')}(job_id), then call {name('get_task_result')}(job_id)."
            if job.get("status") == "waiting_for_files":
                job["next"] = (
                    "The job is waiting for the user's files. Tell the user to upload them in the TaskWeave "
                    "control center on the computer running TaskWeave (it opens there at this job; otherwise "
                    "the Jobs tab shows an Upload files button). The job starts as soon as they are uploaded. "
                    + job["next"]
                )
            watch_url = _watch_url(manager.config.viewer_url, job["job_id"])
            if watch_url:
                job["watch_url"] = watch_url
                job["next"] += f" Open {watch_url} to follow this turn in the viewer."
            return _with_follow_up(job)

        reply = _respond(run)
        if "error_code" in started:
            # Why a call was refused, so the operator can tell without the client's chat: the stable code and
            # the thread, never the prompt or the message (a message can quote the client's input).
            thread = f" for thread {thread_id}" if valid_job_id(thread_id) else ""
            log.info("start_task refused%s: %s", thread, started["error_code"])
        if manager.config.debug_request_meta:
            request_probe.record(manager.jobs_dir, tool="start_task", job_id=started.get("job_id"),
                                 meta=meta, client=client, error_code=started.get("error_code"))
        return reply

    def check_task(job_id: str) -> str:
        return _respond(lambda: _with_follow_up(manager.get_status(job_id)))

    def get_task_result(job_id: str) -> str:
        def run() -> dict[str, Any]:
            result = manager.get_result(job_id)
            files = [a for a in result.get("artifacts") or [] if a.get("kind") != "report"]
            if files:
                result["next"] = (
                    f"{len(files)} file(s) were returned as artifacts. Fetch each with "
                    f"{name('get_task_artifact')}(job_id, artifact_id)."
                )
            return _with_follow_up(result)

        return _respond(run)

    def cancel_task(job_id: str) -> str:
        return _respond(lambda: manager.cancel(job_id))

    def list_tasks(thread_id: str | None = None) -> str:
        return _respond(lambda: {"jobs": manager.list_jobs(thread_id)})

    def list_task_artifacts(job_id: str) -> str:
        return _respond(lambda: manager.list_artifacts(job_id))

    def get_task_artifact(job_id: str, artifact_id: str, encoding: str = "auto") -> str:
        return _respond(lambda: manager.get_artifact(job_id, artifact_id, encoding=encoding))

    def list_providers() -> str:
        return _respond(lambda: {"providers": manager.list_providers()})

    tools = {
        "start_task": start_task, "check_task": check_task, "get_task_result": get_task_result,
        "cancel_task": cancel_task, "list_tasks": list_tasks, "list_task_artifacts": list_task_artifacts,
        "get_task_artifact": get_task_artifact, "list_providers": list_providers,
    }
    task_name_of = {older: task for task, older in tool_names.OLDER_NAME.items()}
    refs = {"check": name("check_task"), "get": name("get_task_result"),
            "get_artifact": name("get_task_artifact"),
            "folders": folder_summary(manager), **folder_rules(manager)}
    for registered in tool_names.names_for(choice):
        task_name = task_name_of.get(registered, registered)
        if registered == name(task_name):
            description = DESCRIPTIONS[task_name].format(**refs) if task_name == "start_task" \
                else DESCRIPTIONS[task_name]
        else:  # the older name next to the task name ("both")
            description = OLDER_NAME_DESCRIPTION.format(new=task_name)
        mcp.add_tool(tools[task_name], name=registered, description=description)
    return mcp
