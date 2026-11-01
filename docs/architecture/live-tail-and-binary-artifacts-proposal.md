# Live output tail (R13b) and binary artifacts (R14): proposals

**Status:** decided 2026-11-01: R13b is implemented (default off, `TASKWEAVE_STREAM_OUTPUT`); R14 is declined. Differences from the proposal below: there is no separate `max_stream_bytes`, because the existing `TASKWEAVE_MAX_STDOUT_BYTES` (10 MB) already exceeds the few MiB proposed, so the stream uses it and a job that exceeds it fails as before; and the file is never rewritten from the front. The rest of section 2.3 was built as written.
**Base:** the review follow-up stack, PRs #13 to #19.

## 1. Summary

| Item | Verdict | Why |
|---|---|---|
| R13b live tail | **Do later, as one PR, with a real-CLI check.** Feasible; moderate effort; changes the core output contract | The spike showed events arrive while a job runs. A new check (section 2.2) found the stream's `init` event carries host paths, so the tail must filter it |
| R14 binary artifacts | **Decline for now.** Revisit only with a code-running mode or an image-producing provider | There is no safe way for a model to produce a binary file in any mode TaskWeave offers (section 3) |

## 2. R13b: live tail

### 2.1 What the spike established

With `--output-format stream-json --verbose` (real CLI 2.1.286, Windows) events arrive while the job runs (first event after about 2.5 s, assistant text and tool calls in between) and the final `result` event has the fields TaskWeave parses today. Details are in `control-center-cancel-design.md`, section 6.

### 2.2 New finding: the stream carries host details

A second tiny run (one no-tool job, about $0.004) checked every event for the workspace path, the home folder and the user name:

- `system/init` contains all three: the workspace as `cwd`, the home folder and user name inside tool, plugin and socket paths (`messaging_socket_path`, `scratchpad_path`, `powershell_path`), plus the plugin and skill lists.
- Every other event type (`thinking_tokens`, `assistant`, `rate_limit_event`, `post_turn_summary`, `result`) had none of them.

So `stdout.txt` would hold host details from the first line. The files stay on this machine and the MCP result still returns only the report and stderr, but anything that shows or serves raw `stdout.txt` (the viewer's raw view, a tail endpoint) must not pass `init` through.

### 2.3 Proposed design

1. **Opt-in per server, default off.** A setting such as `TASKWEAVE_STREAM_OUTPUT=true` switches Claude jobs to `stream-json --verbose`. Off keeps today's single JSON document, so nothing changes for anyone who does not turn it on.
2. **Parsing.** `parse_output` reads the last `result` line of the JSONL; if there is none (killed job, truncated file) it falls back to today's behaviour (`report` from raw text, `envelope_success: None`).
3. **Size.** The stream is several times larger than the result: 4.5 KB of `init` alone, plus one event per step. Use a separate `max_stream_bytes` (default a few MiB) so tool-heavy jobs are not killed by the existing stdout cap, and truncate only from the front of the file, never the last line.
4. **Tail endpoint.** `GET /api/jobs/{id}/live?after=<offset>` in the control center (host-guarded like the other reads), returning at most a few KB of new assistant text and tool names since the offset, redacted like every other output path. Never `init`, never `thinking` blocks, never raw lines.
5. **Viewer.** `extract_report` and the raw stdout fold must accept JSONL, and the raw fold must drop `system` events.
6. **Page.** A "Live" fold on running turns that polls the endpoint while the job runs.

### 2.4 Tests and verification

Unit tests for the parser (complete stream, killed stream, truncated last line, extra unknown events), the filter (a fixture containing a realistic `init` must not appear in any response), and the endpoint (cursor, size cap, redaction). A real-CLI run: one tool-using job, tail read twice while it runs, final report identical to the non-stream path. A browser click-through of the Live fold (the page-script test added in #19 guards against a repeat of the syntax-error bug).

### 2.5 Effort and risk

Medium to large (parser, setting, endpoint, viewer, page, tests). Main risk is the core output contract, so it ships off by default and as its own PR after the stack merges.

## 3. R14: binary and image artifacts

The request was "a PNG of a generated chart". How artifacts work today:

- Artifacts come only from `<taskweave-artifact>` blocks the model writes inside its report, limited to text suffixes. The workspace is never scanned for artifacts, deliberately, so a job cannot hand back arbitrary workspace files.
- `get_job_artifact` can already return base64 for a binary file in the job folder, but nothing creates one except attachments (client input).
- No mode can run code to draw a chart. `read_only` and `read_write` have no shell; `full_repository` only runs approved test, build and git commands.
- A model emitting a PNG as base64 text inside its report is unreliable and expensive in tokens, and would need a new extraction path with its own signature checks.

Diagrams are already covered: SVG, Mermaid and DOT come back as text artifacts and render in the viewer's source view.

**Proposal:** decline R14 for now. The only way to deliver real binary output is a workspace scan (or an output folder the job writes to), which reverses a deliberate security decision, plus a mode that can run code. Revisit if one of these appears:

1. a provider that returns images natively, or
2. a code-running mode with its own threat model (an isolated output folder, a type allowlist shared with attachments, size caps, signature checks, no executables).

If revisited, reuse the attachment limits in `attachments.py` (type allowlist, signature checks, count and size caps) rather than writing a second policy.

## 4. Suggested order

1. Merge the stack (#13 to #19) and run the macOS check on the release commit.
2. R13b as one PR, off by default, with the real-CLI check.
3. R14 stays declined until one of the two triggers above exists.

## 5. Open questions

1. Is a default-off `stream_output` setting acceptable, or should the stream replace the single JSON document once proven?
2. What `max_stream_bytes` default would you accept (a few MiB is assumed)?
3. Do you agree to decline R14 for now?
