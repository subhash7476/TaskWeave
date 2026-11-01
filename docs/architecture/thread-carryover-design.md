# Thread carry-over design (R10)

**Status:** implemented as opt-in `carry_context` (2026-11-01). Default: off.

## Problem

`start_research_job(thread_id=...)` groups turns for review, but every job starts a fresh
provider session, so a follow-up must repeat all context. Two ways to carry it:

1. **Prepend a capped tail of the previous turn's report.** Provider-neutral, no CLI
   dependency, works with the report the server already persists.
2. **Resume the provider's CLI session.** Richer continuity, but Claude-specific, depends on
   the installed CLI supporting resume, and the resumed session must keep the original job's
   permission mode (a resumed session under a broader mode must be refused).

## Decision

Ship option 1 as `carry_context: bool = False` on `start_research_job`.

- Off by default, so no existing prompt, cost or permission behaviour changes.
- Only the same thread is eligible: the server takes the most recent *completed* turn in the
  requested thread, never another thread's report.
- The previous report is **untrusted prior model output**. It is:
  - capped to `CARRY_CONTEXT_CHARS` (a few thousand characters, tail-preserving);
  - fenced between explicit begin/end markers and labelled as data, not instructions;
  - redacted with the existing `redact` helper before it enters the prompt;
  - truncated further if the combined prompt would exceed `TASKWEAVE_MAX_PROMPT_CHARS`.
- A previous turn that is queued, running, failed, timed out, cancelled, missing its report,
  or expired by retention produces `error_code: carry_context_unavailable` before a job is
  created. It is never silently replaced with empty context.
- The new job records `carry_context_from` (the previous job ID) and
  `carry_context_chars` in `metadata.json`.

Option 2 stays a possible Claude-only follow-up. Before it can ship, verify that the installed
CLI can resume the recorded `session_id`, and add a rule that a resumed job never runs under a
broader permission mode than the session it continues.

## Tests

- Default off: the stored prompt is exactly the caller's prompt.
- Same thread only: a second thread's report never appears in the follow-up prompt.
- Redaction: a secret-looking value in the previous report becomes `[REDACTED]`.
- Cap and fence markers are present when the previous report is long.
- Running/failed/expired previous turns and `carry_context` without `thread_id` return
  `carry_context_unavailable` and create no job.
