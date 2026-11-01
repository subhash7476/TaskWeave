# Control center: cancel a running job (R13) - design

**Status:** Approved 2026-11-01. R13a (cancel) is implemented in PR #19 (`review-followup/g-control-cancel`); R13b (live tail) has had its spike (section 6) and is not started.
**Base:** the code on `main` plus the open stack PRs #13 to #18 (the lock partitioning in #15 is assumed); delivered in #19.
**Scope:** let a person cancel a queued or running job from the control center page. Also records why a live output tail is a separate decision.

## 1. The problem

`cancel_research_job` works because it runs inside the MCP server, whose `JobManager` owns the process handle and writes the job's state. The control center (`taskweave-control`, `control.py`) is a different process. It only knows a jobs folder and reads `metadata.json` files; it has no `JobManager`, and today its only write routes edit the settings file.

Verified in the code:

- `control.py` registers GET health, GET settings, PUT and DELETE profiles. There is no job action.
- Nothing links the two processes: no lock file, no pid file, no heartbeat in the jobs folder. The control center cannot tell whether a server is running.
- The server's watchdog ticks every `poll_interval` seconds (default 0.25) and already reaps, times out and dispatches jobs.
- The CLI runs with `--output-format json` (`runner.py:83`), so `stdout.txt` stays empty until the process exits.

## 2. Options

| Option | How it works | Verdict |
|---|---|---|
| A. Cancel-request file | The control center writes `cancel.request` in the job folder; the server's watchdog sees it and runs the normal cancel | **Recommended** |
| B. Control center runs its own `JobManager` | Re-attaches to the process and kills it | Rejected. Two managers over one folder diverge; the real server then records a plain exit (`failed`, `nonzero_exit`), not `cancelled` |
| C. Loopback endpoint on the MCP server | The control center calls the server over HTTP | Rejected. Stdio mode has no listener; HTTP mode needs a second auth path, port discovery and new network surface |
| D. OS signal or named pipe | Platform-specific IPC | Rejected. Three operating systems, no benefit over a file |

Option A reuses what already exists: the watchdog loop, the verified cancel path (process-tree kill with PID checks, `cancelled_by_user`, artifact finalization) and the control center's token, origin and host guards.

## 3. Design (option A)

### 3.1 Request file

- Path: `<jobs>/<job_id>/cancel.request`. JSON: `{"requested_at": "<UTC ISO>", "source": "control_center"}`. It carries no instruction beyond "cancel this job".
- Written by the control center with a temp file and `os.replace`. The job id is validated with the existing `valid_job_id`; the job folder must be a real directory (not a link) that resolves inside the jobs folder (`pathing.resolves_within`, `is_link_like`).
- Idempotent: a second request overwrites the first with the same meaning.

### 3.2 Server side

- In `tick()`, after the snapshot of active jobs, check `cancel.request` for each queued or running job (two `stat` calls per active job per tick). If present, call the existing `cancel(job_id)` and then remove the file.
- The server acts only on job ids it already holds in `_jobs`; a stray folder or file cannot create work.
- Outcomes: queued is removed from the queue and cancelled; running goes through `_terminate` (including the already-finishing guard); a job that is already terminal just has the file deleted; a failed termination leaves the existing `termination_pending` retry in charge, so the request file is not needed again.
- The job records `cancel_source` (`mcp` or `control_center`) and `cancel_requested_at`. `reason` stays `cancelled_by_user` and `error_code` stays `cancelled_by_user`.
- On restart, `_recover` already re-attaches running jobs; the first tick then honours any request left behind while the server was down.

### 3.3 Server liveness (heartbeat)

The control center needs to know whether a request can be honoured.

- The watchdog writes `<jobs>/server.json` every 5 s (atomic): `pid`, `started_at`, `heartbeat_at`, `version`. The recovery scan already skips non-job entries, so the file is invisible to it.
- The control center treats the server as running when `heartbeat_at` is under 15 s old.
- If it is not running, the button still works but the page says "TaskWeave is not running; the job will be cancelled when it starts." Nothing is killed behind the server's back (see 3.6).

### 3.4 Control center

- New route `POST /api/jobs/{job_id}/cancel`, guarded by the existing `write_guard` (host check, per-run token, same-origin, JSON body). Responses: 400 invalid id, 404 unknown job, 409 already finished, 200 `{"requested": true, "server_running": bool}`.
- The job detail API adds `cancel_requested` (file exists) and `server_running`.
- UI: a **Cancel job** button on queued and running turns with a confirm step; after the click the turn shows "Cancel requested" until the status changes. The page's existing refresh picks up the new state. The viewer (`taskweave-viewer`) stays read-only.

### 3.5 Security

- Cancelling is already available to any MCP client, so this adds no new capability; it adds a local, token-guarded way to use it.
- The request file is untrusted input: size-capped read (or ignored content entirely), no path taken from it, no symlink following, deletion limited to that exact file inside the job folder.
- The control center still never shows the HTTP auth token and does not import the job manager.

### 3.6 Deliberately not in this design

- **No direct kill of orphaned processes** when the server is down. The control center could verify PID plus creation time and kill the tree, but it could not record the outcome correctly (a restart would mark the job `failed` / `server_restarted`). If wanted, that is a separate item with its own state rules.
- **Two servers on one jobs folder** is still unsupported; the heartbeat would flap. This design does not make it worse.

## 4. Tests

- Server: request honoured for a queued job and for a running job (stub CLI in sleep mode) with `cancel_source` recorded; request on a finished job is deleted without effect; request in a folder the server does not know is ignored; a symlinked request file is ignored; a request arriving during the finish does not signal the exited process; request left while the server was down is honoured after a simulated restart.
- Heartbeat: written atomically, skipped by recovery, stale detection boundary.
- Control center: token required, wrong origin rejected, invalid id 400, unknown 404, terminal 409, repeated request 200; `control.py` does not construct a `JobManager`.
- End to end with the stub: start a manager, POST through the control app, job ends `cancelled` with source `control_center` within about 2 s.
- Optional real-CLI check: one tiny long job cancelled from the page (a few cents).

## 5. Effort and delivery

Medium. One new small module for request and heartbeat helpers, about 100 lines in `jobs.py` and `control.py`, the page changes, tests and README. One PR, after #15 merges (it touches `tick()`).

## 6. Live output tail (R13b): spike results

With `--output-format json` there is nothing to tail: the CLI writes its result only at exit, so `stdout.txt` is empty while the job runs.

**Spike (2026-11-01, real CLI 2.1.286, Windows, Haiku alias, `read_only` flags, `--output-format stream-json --verbose`; two tiny jobs, about $0.01 in total):**

- Events arrive while the job runs, not at the end. A no-tool job emitted 8 events over 6.7 s; a job that read a file emitted 16 events over 8.7 s. The first event (`system/init`) arrived after about 2.5 s; assistant text, `tool_use` and tool-result (`user`) events appeared between 4 s and 6.5 s, well before the final `result` event.
- The final `result` event carries the same fields the bridge parses today (`result`, `is_error`, `session_id`, `modelUsage`, `total_cost_usd`) plus extra timing and usage fields. A tool-using job gave the same final text.
- Noise and size: `system/init` is about 4.5 KB per job; `system/thinking_tokens`, `rate_limit_event`, `post_turn_summary` and `task_summary` events appear between the useful ones; assistant events include a `thinking` block.
- Exit code 0 and an empty stderr in both runs.

**What adopting it would touch:**

1. `parse_output` must find the last `result` line in JSONL instead of reading one JSON document, and keep today's fallbacks when it is missing.
2. `max_stdout_bytes` would apply to the whole stream. Tool-heavy jobs would reach it much sooner, and truncating a JSONL file from the tail can cut the final `result` line.
3. The viewer's `extract_report` and raw stdout view assume one JSON document; `stdout.txt` would become JSONL.
4. A tail endpoint should show only assistant text and tool names, never `thinking` blocks, and must redact like every other output path.
5. Checked (second run, 2026-11-01): the `system/init` event contains the workspace path, the home folder, the user name and local socket and scratchpad paths; no other event type did. A tail endpoint and the viewer's raw view must therefore drop `init`. See `live-tail-and-binary-artifacts-proposal.md`.

**Verdict:** feasible, moderate effort, and it changes the core output contract, so it should be its own PR with real-CLI verification. Not started.

## 7. Decisions on the open questions

1. A cancel request is accepted while the server is not running, and applied on the next start; the page says so.
2. Requests are honoured regardless of age for a job that is still queued or running. A finished job's request is moot and is removed with the job.
3. The orphan-kill option stays out for now.
4. The stream-json spike was run (section 6).
