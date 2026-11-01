# Review follow-up plan: verified findings, ranked work and implementation guide

**Status (2026-11-01):** R1 to R12 are implemented in PRs #13 to #18 and R13a in #19 (see the table below); R13b (live tail) has had its spike and R14 is not started. The sections after the table are the original plan and verification log (2026-10-31), kept as written.

| Batch | Items | PR |
|---|---|---|
| B | R1, R7, R8, plus folder names instead of host paths in `get_research_result` | #13 |
| A | R3, R4, R5, R6 | #14 |
| C | R2, plus never signalling an exited process | #15 |
| D | R9, R11 | #16 |
| E | R10, plus a warning for a broader mode | #17 |
| F | R12, plus a real-CLI check script | #18 |
| G | R13a | #19 |
**Checked against:** the checkout on `feature/provider-groundwork` (2f4557b), with `feature/data-folders` (f22bd4e) and the `ci/*` branches compared. Full suite on that checkout: 1048 passed, 3 warnings (Windows, Python 3.12, about 3m40s).
**Origin:** an independent product review of PRs #1 to #9 and the provider groundwork. Every claim in it was checked against the code; this file records what held, what did not, and what to do about it, in order.

How to use this file: section 1 is the executive summary, section 2 the evidence, section 3 the ranked backlog, section 4 the implementation guide per item, section 5 the delivery plan, section 6 what is deferred or declined, section 7 open questions. Items keep the same ID (R1 to R14, D1 to D8) everywhere.

## 1. Summary

The engine is sound. The review's praise of fail-closed behaviour, the permission ceiling and test depth is borne out. Its weak points are real but small, and the biggest product gaps are in the first-run and follow-up experience, not in the core.

- **One real engineering risk:** the job manager's single lock is held across process termination, file I/O and artifact finalization (R2). It is harmless at `max_concurrent=1` only while nothing calls cancel or times out; status polls can stall for up to roughly 16 s when one does.
- **Cheap, high-value fixes:** a machine-readable `error_code` (R1), a retention-aware "unknown thread" message (R3), an atomic `report.txt` write (R4), lint (R5), neutral field names before a second provider ships (R7).
- **Biggest adoption levers:** one-command install (R9) and thread carry-over (R10).
- **Needs more than the review says:** attachments (R12) are not "one gate". The staged files are not visible to the CLI at all today.
- **Review claims that were wrong or overstated:** see 2.2.

## 2. Verification log

### 2.1 Claims that held

| Claim | Evidence |
|---|---|
| Lock held across slow work | `tick()` takes `self._lock` and runs `_check_running`, `_dispatch` and `cleanup` inside it (`jobs.py:148-159`). `_check_running` can call `_terminate` (`jobs.py:629-650`), which runs `runner.terminate_tree_verified` (up to about 6 s: two `wait_procs(grace=3.0)` passes, `runner.py:333-337`) and then `proc.wait(timeout=10)`. `_finish` (`jobs.py:707-807`) truncates output, parses the report, writes `report.txt`, extracts artifacts and finalizes, all under the lock. `cancel()` (`jobs.py:1180-1198`) and `cleanup()` (`jobs.py:1202-1220`, `rmtree` per job) do the same. `get_status`, `get_result` and `list_jobs` take the same lock, so they block behind it. `submit()` holds it while writing the job directory and, when enabled, staging attachments (`jobs.py:869-924`). The CLI probes were already moved out of the lock (`_probe_provider`, `jobs.py:335-347`). |
| No lint or typecheck | No ruff, mypy or flake8 configuration in `pyproject.toml` or `.github/`. |
| Unknown thread after retention gives an unhelpful message | `jobs.py:885` raises "Unknown thread ID. Omit thread_id to start a new thread." with no mention of retention (default 14 days, `config.py:172`). Only the README troubleshooting (line 721) explains it. |
| Claude names in neutral fields | `claude_reported_error` is the generic `error_code` in `providers/claude.py:180`. `claude_session_id` is written as an alias of `session_id` (`jobs.py:779-780`) and asserted by `tests/test_corrective_batch.py:174`. |
| Errors are text only | `server.py:17-26`: `_respond` returns `{"error": "<message>"}` with no code. Other error paths (HTTP auth, viewer, control center) also return message-only bodies. |
| Threads are bookkeeping only | Deliberate. Stated in the `start_research_job` docstring (`server.py:51-55`), `jobs.py:878-879` and README lines 611-613. Each job starts a fresh provider session. |
| Control center has no job actions or live tail | `control.py:189-192` routes are GET health, GET settings, PUT and DELETE profiles. `viewer.py:405-408` routes are all GET. There is no cancel, no stdout tail and no status filter. |
| Test depth | 528 test functions, 1048 cases with parametrization, including `test_provider_contract.py` with a second, test-only provider. |
| Process safety | `runner.is_same_process` verifies PID plus create time before re-attaching (`jobs.py:205`); `_terminate_tree` collects descendants before killing and sweeps the process group on POSIX. |
| `dist/` holds the pre-rename wheel | a wheel and an sdist built before the rename (version 0.1.0) are present. |

### 2.2 Claims that were wrong or overstated

- **"Atomic writes for every state file."** `metadata.json` is atomic (`jobs.py:113-124`, tmp plus `os.replace`). `report.txt` is not: `jobs.py:749` uses a plain `write_text`. `report_persisted` reports a failed write honestly, but a crash mid-write could leave a partial report.
- **Stale `dist/` as a release risk.** `dist/` is gitignored (`.gitignore:33`), so it cannot ship from the repo. It does break local `scripts/check_dist.py`, which requires exactly one wheel and one sdist.
- **Attachments need "one provider gate".** The gate is `providers/claude.py:114-119`, but `attachments.py` (module docstring) states it "does not create provider-visible workspace copies". Staged bytes live in the job directory, outside the workspace the CLI runs in, so removing the gate alone would accept files the CLI cannot read. A delivery path is also needed (R12).
- **"Watch this job" deep link and viewer polish as missing.** A `#<job_id>` link already opens the job's thread scrolled to the turn (README line 626). Reports are already formatted, cost is already shown per thread, and search already covers IDs, prompts, reports and stderr. What is missing is only a URL in the `start_research_job` response.
- **CI "smoke-tests the wheel on three OSes".** True for `main`'s 17-job workflow. The approved lean policy (one manual Ubuntu job, local Windows, manual Azure macOS) is on the unmerged `ci/lean-pr-validation` (PR #11) and `ci/azure-macos` branches, so the claim will not stay true after #11 merges. Not a defect, but the plan below must not assume per-PR cloud runs.
- **Lock stall "about 6 s".** Under-counted. The tree kill is about 6 s and `proc.wait(10)` can add up to 10 s more.

### 2.3 Not verified

Cost reporting for subscription (non-API) Claude Code users, whether `claude -p` sessions can be resumed in the installed CLI version, and any behaviour of the other CLIs named in `multi-provider-plan.md`. These gate R10's design and D1.

## 3. Ranked backlog

Ranked by importance (risk removed or adoption gained) first, then workability (effort, dependencies, risk of regressions). Effort: XS under an hour, S a few hours, M a day or two, L several days.

| Rank | ID | Item | Importance | Effort | Depends on | Batch |
|---|---|---|---|---|---|---|
| 1 | R1 | Stable `error_code` on every MCP error | High | S | none | B |
| 2 | R2 | Partition the job manager lock | High | M | none (own PR, risky) | C |
| 3 | R3 | Retention-aware "unknown thread" error | Medium | S | R1 (uses a code) | A |
| 4 | R4 | Atomic `report.txt` write | Medium | XS | none | A |
| 5 | R5 | ruff and pre-commit | Medium | S | none | A |
| 6 | R6 | Clean stale `dist/` and add to release checklist | Low | XS | none | A |
| 7 | R7 | Provider-neutral result fields, `claude_*` kept as aliases | Medium | S | R1; before provider #2 ships | B |
| 8 | R8 | Viewer URL and `next` hints in `start_research_job` | Medium | S | none | B |
| 9 | R9 | One-command install and first-run check | High | M | none | D |
| 10 | R10 | Thread carry-over (opt-in) | High | M after a design note | 2.3 resume check; R1 | E |
| 11 | R11 | Desktop completion toast | Medium | S to M | none | D |
| 12 | R12 | Attachments: delivery path and gate | High | M to L | `feature/data-folders` merged; threat model | F |
| 13 | R13 | Control center: cancel and live tail | Medium | M | R2 helps | G |
| 14 | R14 | Binary and image artifacts back to the client | Medium | L | R12 shares size and type policy | H |

Why this order: R1 is the cheapest change that makes every later client-facing change safer. R2 is the only item that fixes a correctness hazard rather than a missing feature, so it ranks second even though it is the riskiest of the first group and gets its own PR. R3 to R6 are tiny and unblock a clean release. R7 has a deadline (the second provider). R9 and R10 are the largest adoption wins but need a design or a script rather than a patch. R12 to R14 are real features that depend on earlier work.

## 4. Implementation guide

Conventions for every item: tests first or alongside; run the full suite with the repo's `.venv` on Windows (3.12 each update, 3.10 and 3.13 before merge); LF line endings; no cloud CI runs without the owner's go-ahead; nothing committed, pushed or opened as a PR without the owner's explicit go-ahead for that action; do not add personal drive paths, tunnel IDs or key-shaped strings to any tracked file (the hygiene check scans `docs/` and `tests/`).

### R1 Stable `error_code`

- **Problem:** clients and their models parse English to recover from errors (`server.py:17-26`).
- **Change:** give `JobError` an optional `code` (default `invalid_request`), set codes at the raise sites in `jobs.py` (`job_not_found`, `invalid_job_id`, `invalid_thread_id`, `thread_not_found`, `thread_expired`, `queue_full`, `too_many_jobs`, `permission_mode_rejected`, `model_not_allowed`, `invalid_effort`, `unsupported_attachment`, `unknown_provider`, `filesystem_error`). `_respond` returns `{"error": message, "error_code": code}`. Keep `error` unchanged so existing clients keep working. Document the code list in the README tool table.
- **Files:** `jobs.py`, `server.py`, `providers/base.py` (`ProviderError.code` already exists and maps in), README.
- **Tests:** one test per code through `_respond`; a contract test that every `JobError` raise site sets a code.
- **Accept:** no MCP error body lacks `error_code`; message text unchanged.

### R2 Partition the lock

- **Problem and evidence:** 2.1, first row.
- **Approach:** keep one short-held state lock for reading and mutating `_jobs`, `_queue` and `_procs`. Move slow work out: (a) in `tick`, snapshot running IDs under the lock, then call `_check_running` per job with the lock released, re-taking it only for each state transition; (b) split `_finish` into a lock-free prepare phase (truncate, parse, extract, write `report.txt`) and a locked commit phase (`_save`, `_procs.pop`); (c) `_terminate` and the `proc.wait(10)` run unlocked, guarded by a per-job "terminating" flag so cancel, timeout and the watchdog cannot double-terminate; (d) `cleanup` picks victims under the lock and `rmtree`s them after releasing it; (e) `submit` writes the job directory before taking the lock for the queue and `_jobs` insertion.
- **Hazards to design out:** a job finishing twice (the `status in TERMINAL` guard at `jobs.py:709` must stay inside the locked commit); cancel racing a natural exit; a status read observing `running` after the process has exited (acceptable, it is momentary); `_dispatch` launching more than `max_concurrent` (keep the count and `_launch` reservation under the lock).
- **Tests:** a fake CLI that ignores SIGTERM (exists in `tests/fake_claude.py` options) plus a concurrent `get_status` that must return within a small bound while a cancel is in flight; a timeout and a cancel at the same instant; queue promotion after a slow finish; existing restart-recovery tests unchanged.
- **Accept:** `get_status` and `list_jobs` return in under 500 ms while a stubborn child is being terminated; the full existing suite passes with no behavioural change.
- **Risk:** highest of the small items. Land it alone, not bundled.

### R3 Retention-aware unknown thread

- **Change:** when retention removes the last job of a thread, record a tombstone (thread id, removed-at) in a small `threads.json` under the jobs folder, written atomically and pruned after a long period. `submit` with an unknown thread then raises code `thread_expired` with "this thread's jobs were removed by the retention policy (N days)"; a truly unknown id keeps `thread_not_found`. Alternative with no new file: say "unknown or expired (retention is N days)" and skip the tombstone. Decide in section 7.
- **Files:** `jobs.py` (`cleanup`, `submit`), README troubleshooting line 721.
- **Tests:** retention removes a thread, then a follow-up gets `thread_expired`; an invented id gets `thread_not_found`.

### R4 Atomic `report.txt`

- **Change:** write to `report.txt.tmp` and `os.replace`, mirroring `_save`. Keep `report_persisted` semantics.
- **Files:** `jobs.py:749` (or a shared `_write_atomic` helper also used by `_save`).
- **Tests:** simulate a failing replace and assert `report_persisted: false` and no partial `report.txt`.

### R5 ruff and pre-commit

- **Change:** add `[tool.ruff]` with a small rule set (`E`, `F`, `I`, `B`, `UP` limited to what the code already satisfies), `ruff` in the `dev` extra, a `.pre-commit-config.yaml`, and one `ruff check` step in the lean Ubuntu job (it is manual-dispatch only, so this costs nothing per PR). mypy: try it once; add only if the first run is clean or fixable in one pass, otherwise leave it out and record why.
- **Accept:** `ruff check` clean on `src`, `tests`, `scripts`; no behaviour change. Land the formatting-only churn in its own commit.

### R6 Clean `dist/`

- **Change:** delete local `dist/` before building; add "remove `dist/`, build, run `scripts/check_dist.py dist`" as the first lines of the release checklist in the README. Optionally make `check_dist.py` print a clear "stale artifacts" message instead of a count mismatch.

### R7 Neutral result fields

- **Change:** add `error_code: provider_reported_error` (provider-neutral) next to the existing `reason`, keep `claude_reported_error` as a deprecated alias for one release, and treat `session_id` as canonical with `claude_session_id` as a deprecated alias (already written; add a note and a removal target in `docs/architecture/naming-and-compatibility-contract.md`). Do the same sweep for any `claude`-named key found in `get_status`, `get_result` and `metadata.json` before the second provider ships.
- **Tests:** a contract test with the echo provider asserting no `claude*` key appears for a non-Claude job; a back-compat test that Claude jobs still carry the aliases.

### R8 Viewer URL and `next` hints

- **Change:** when the viewer or control center is enabled and bound to loopback, add `watch_url` (`http://127.0.0.1:<port>/#<job_id>`, the link form the viewer already supports) to the `start_research_job` response. Omit it when the viewer is not running; never include host paths. Extend the `next` hint to mention it. Do not add a per-call `guide` field (6.2).
- **Tests:** present only when configured; absent otherwise; contains no filesystem path.

### R9 One-command install and first-run check

- **Change:** a documented install script (PowerShell for Windows first) that creates the venv, installs the release wheel, writes a starter settings profile, runs `taskweave doctor`, and prints the next step. Reuse the existing `doctor` and Health checks rather than building a wizard. The wizard (D2) is a later UI layer on the same checks.
- **Accept:** from a clean Windows user account with the CLI signed in, one command reaches a passing `doctor`; time-to-first-job under five minutes excluding the tunnel step (which stays manual and documented).

### R10 Thread carry-over (opt-in)

- **Design note first** (a short doc in this folder) comparing:
  1. *Prepend a capped tail of the previous report.* Provider-neutral and simple. The text is model output re-entering a prompt, so it must be fenced and labelled as untrusted prior output, size-capped (for example a few thousand characters), and redacted with the existing `redact`.
  2. *Resume the CLI session.* Uses the recorded `session_id`; richer continuity, but Claude-specific, depends on the 2.3 resume check, and must keep the permission mode fixed per job (resuming under a broader mode must be refused).
- **Recommendation:** ship option 1 as `carry_context=true` on `start_research_job` with a documented default of off; revisit the default after real use. Keep option 2 as a possible Claude-only follow-up.
- **Tests:** previous report is included only when requested and only from the same thread; cap and redaction enforced; a failed or expired previous turn produces a clear `error_code`, not a silent empty context.

### R11 Desktop completion toast

- **Change:** an optional notifier hook called from the locked commit phase of `_finish` (so after R2), implemented per OS with a standard-library or already-present mechanism, off by default, payload limited to status and job ID. Failures are logged and never affect the job.
- **Webhook:** not in this item (D3).

### R12 Attachments: delivery path

- **Prerequisite:** `feature/data-folders` (f22bd4e) merged; it already adds verified `--add-dir` delivery for `read_only` jobs.
- **Threat model to write first:** sources of bytes (the MCP client, untrusted); media types already allowed in `attachments.py` (text, markdown, CSV, PDF, PNG, JPEG, WebP, GIF); size and count caps; filename sanitising (exists); staged location confined to the job directory; whether `read_write` and `full_repository` jobs may receive files (default: `read_only` first); content that is a prompt injection (documents are data, and the wrapper prompt already tells the model so, to be re-verified); retention and cleanup of staged bytes; redaction in logs.
- **Change:** deliver the staged directory to the CLI read-only through the data-folders mechanism, name the files in the wrapped prompt, drop the hard reject in `providers/claude.py:114-119` for the supported modes, and update `server.py` docstring (lines 73-75) and the README "Not available yet" line.
- **Tests:** a staged file is readable by the stub CLI in `read_only`; never written to; no host path in any MCP response; oversize and wrong-type rejections keep their codes.

### R13 Control center: cancel and live tail

- **Change:** `POST /api/jobs/{id}/cancel` in `control.py`, protected like the existing settings routes (token, origin and host checks). A tail endpoint returning the last N KB of `stdout.txt` for a running job, redacted. The page polls it only while a job is running.
- **Note:** the viewer (`viewer.py`) stays read-only; actions live in the control center. After R2 so a cancel cannot stall the UI.

### R14 Binary and image artifacts back to the client

- **Change:** extend `report_artifacts.py` and `artifacts.py` to accept base64 image and PDF output under the same count and size caps as text artifacts, with strict media-type checks and no executable types. `get_job_artifact` already supports `encoding="base64"` and `too_large`. Share the type allowlist with R12 so there is one policy.

## 5. Delivery plan

| Batch | Contents | Shape |
|---|---|---|
| A: Hygiene | R3 (message only if the tombstone is deferred), R4, R5, R6 | one small PR; R5's formatting churn in its own commit |
| B: Client contract | R1, R7, R8 | one PR; additive, no breaking change |
| C: Concurrency | R2 | its own PR, own review, stress tests |
| D: First run | R9, R11 | install script PR, then toast PR |
| E: Continuity | R10 design note, then implementation | two steps |
| F: Attachments | R12 threat model, then implementation | after `feature/data-folders` merges |
| G, H | R13, R14 | later |

Suggested sequence: B first (R1 is the base for A's R3 code), then A, then C, then D, E, F. Batches A and B touch different files and can be built in parallel worktrees; C should not start until A and B have merged because all three edit `jobs.py`.

Stacking: the open branches are stacked (`feature/provider-groundwork` then `feature/data-folders` then `ci/lean-pr-validation` then `ci/azure-macos`). New work should branch from `main` once those merge, or from the tip of the stack if the owner wants it sooner; confirm which before starting.

## 6. Deferred and declined

### 6.1 Deferred

| ID | Item | Why deferred | Revisit when |
|---|---|---|---|
| D1 | Cumulative cost view across jobs | Need to confirm what the CLI reports for subscription users; a blank or wrong total is worse than none. Per-thread cost already shows. | 2.3 is answered |
| D2 | First-run wizard in the control center | Large UI build; R9 plus the Health cards cover most of it | after R9 shows what users still trip on |
| D3 | Completion webhook | Sends job data off the machine: needs opt-in, an allow-list, payload limited to status and ID, SSRF care | after R11, if requested |
| D4 | Job templates and re-run | Useful but not urgent | after R13 |
| D5 | Status filters and pagination in the viewer | `max_jobs` defaults to 200; fine until that limit is raised | when retention or `max_jobs` grows |
| D6 | mypy in CI | Only if R5's first pass shows it is cheap | after R5 |
| D7 | "What ran recently" panel in Health | Nice recap after a weekend away | with R13 |
| D8 | Raising `max_concurrent` defaults | Only after R2 and its stress test pass | after R2 |

### 6.2 Declined

- **Scheduled or recurring unattended jobs.** They run prompts with nobody watching, which pulls against the permission-ceiling story ("safe by default"). Reconsider only with a design that keeps the ceiling and an audit trail.
- **Per-call `guide` field.** It adds tokens to every response for a benefit the existing `next` hints and docstrings already give.

## 7. Open questions for the owner

1. **Order:** hygiene and contract first (B then A, then C), or thread carry-over (R10) earlier because it is the main adoption lever?
2. **R3:** tombstone file, or message-only wording ("unknown or expired")?
3. **R10 default:** opt-in `carry_context`, or on by default for follow-ups in the same thread?
4. **Stacking:** branch from `main` after the open stack merges, or from the stack tip?
5. **R8:** is it acceptable for a remote client to see a loopback URL in a tool response, or should it appear only in the viewer?

## 8. Release checklist additions from this review

- Remove local `dist/`, build, run `scripts/check_dist.py dist`.
- `ruff check` clean (after R5).
- Stress test for R2 passes before raising any concurrency default.
- README "Not available yet" line and the `start_research_job` docstring match what is actually enabled.
- Hygiene grep passes on this folder (no personal paths or key-shaped strings).
