# Thread linking plan: one conversation, one session view

**Status:** draft v5.3 (2026-11-10). P0.1 and P0.2 are built (PR #49). P0.3 is built (PR #53) in
`thread_moves.py` and `job_threads.py`; it names the split-old-ID error `thread_ambiguous` and records
`thread_source` (`new`, `argument`, `alias`, `operator`) on every job ahead of P0.4. P0.4 is built with
grouping in `conversations.py` (PR #55) and ships off. The owner decided to keep the folder lock on 2026-11-09 and to
group rather than merge on 2026-11-10; the other decisions await approval (see "Decisions"). The plan went
through four review rounds (see "Review history" at the end).
It changes one decision of the [thread carry-over design](thread-carryover-design.md) (R10): carrying
context into a follow-up turn becomes automatic instead of opt-in.

Line numbers refer to `main` at d04ff57.

**v5.2 (2026-11-09):** P0.1 and P0.2 passed a real ChatGPT test (see "Test of P0.1 and P0.2"). This
version records the results and proposes changes to P0.4, P0.5 and Phase 1 (see "Decisions").

## Problem

Every job belongs to a thread, and the control center already shows a thread as one conversation, turns in
order (`viewer.py` `group_threads`). But a job joins an existing thread only when the client passes
`thread_id`; without it, `submit` opens a new thread (`jobs.py:518-519`). A client that never sends
`thread_id` again splits one conversation into many one-turn threads.

Even when turns share a thread, each job starts a fresh provider session. `carry_context=true` prepends a
capped tail of the previous report, but it is off by default and fails the job when the previous turn is
not completed.

## Evidence (2026-11-07)

From the owner's installed 0.3.0rc2 jobs folder, counted from metadata only (no prompt text read):

- One ChatGPT chat (confirmed by the owner) produced 8 jobs. Each one is turn 1 of its own thread, and
  none used `carry_context`.
- The last 6 ran `read_only` in the same working folder within about 80 minutes (gaps of 1, 32, 22, 8 and
  6 minutes between one job finishing and the next starting). ChatGPT passed the `folder` argument on all
  6 and `thread_id` on none.
- The installed `start_task` takes `thread_id`, `carry_context` and `folder` in the same signature, so
  ChatGPT's tool list has `thread_id`. This is not a stale schema: the model chooses not to send it. A
  likely reason is the tool description, which calls a thread "for grouping only" and says a job does not
  remember earlier turns.
- The first 2 jobs ran on an older build that day and have no folder recorded; they ran in the workspace.

## Test of P0.1 and P0.2 (2026-11-09)

The owner installed a dev build of `main` at 73a93db (labelled `0.3.0rc3.dev1`, installed with the
installer's `--wheel`) and turned the probe on. Whether the ChatGPT connector was refreshed first was not
recorded. 14 jobs in two chats, all `read_only`, $0.49 in total.

- **Follow-ups pass.** In chat A, one prompt started three independent tasks within 7 seconds, each turn 1
  of its own thread in the same working folder. That is parallel work, so no `thread_id` was expected.
  Then 9 follow-ups in chat A (three per thread, turns 2 to 4) and 1 in chat B all passed `thread_id` and
  joined the right thread: 10 of 10, against 0 of 8 on 2026-11-07. ChatGPT passed `carry_context=true`
  every time.
- **Strict carry refuses a follow-up while its predecessor runs.** 6 calls sent while the thread's
  previous turn was still running were refused with `carry_context_unavailable`; ChatGPT then sent the
  follow-ups one at a time. The server log does not record why a call was refused, so the code was
  inferred from timing and from ChatGPT's own summary.
- **Carry passes the report, not the files.** Three turn-2 jobs came out incomplete because the work they
  built on was in the previous turn's returned files (Markdown, CSV), and the carried report only named
  them. One could not be done at all. ChatGPT then pasted the material into its later prompts.
- **The path warning fires on quoted text.** A document names a path on another drive. When ChatGPT
  pasted that text into three prompts, each job got a warning that the path is outside every working
  folder. The warning is computed from the client's text only, before carry (`jobs.py:418`, `:435`), so
  it works as designed, but it reads as an error.
- **The probe passes.** The client is `openai-mcp` 1.0.0 and sends eight `_meta` keys: `openai/session`,
  `openai/subject`, `openai/organization`, `openai/locale`, `openai/userAgent`, `openai/userLocation`,
  `timezone` and `timezone_offset_minutes`. `openai/session` was the same on all 18 calls in chat A
  (17 minutes), different in chat B, and unchanged in chat B across a page reload. `openai/subject` and
  `openai/organization` were the same in both chats: they identify the user and the organization and must
  never link jobs.
- Not tested yet: a chat resumed days later, a tunnel restart or connector refresh, the mobile app.

## Goals

1. One ChatGPT chat shows as one conversation in the control center, with one thread per line of work in
   one folder, turns in order.
2. Follow-up turns get bounded memory of their thread automatically, at a fixed cost per turn.
3. A wrong grouping never feeds one conversation's output into another conversation's job.
4. The operator can join threads that are already fragmented, and undo it.

Not goals: replaying the full history into every turn; a thread that moves between folders; grouping by
guesswork.

## Rules

- **One thread is one line of work in one chat and one folder.** A chat that touches two folders becomes
  at least two threads. The
  folder lock stays (owner decision, 2026-11-09; `thread_folder_mismatch`, `job_policy.py:255-268`): a
  thread's folder bounds its permission ceiling and what it can read, so a follow-up must never gain a
  new folder through the model's choice. Had ChatGPT sent `thread_id`, the 2026-11-07 chat would have
  become two readable threads (workspace, then the working folder) instead of 8.
- **Prefer fragmentation over a wrong merge.** Fragmentation costs one click to fix. A wrong merge feeds
  one chat's report into another chat's job, and context that was already sent cannot be recalled.

## Explicit signals

A signal is explicit when someone directly states which thread a job belongs to. Only explicit signals
link jobs automatically.

| Signal | Who asserts it | Trusted when |
|---|---|---|
| `thread_id` argument | The client's model | It is well formed (`valid_job_id`), names a known thread or alias, and the job's folder matches the thread's |
| Conversation key in the request's `_meta` (`openai/session` for ChatGPT) | The platform, not the model | The probe passed on 2026-11-09: the same value within one chat and across a reload, a different value in another chat. Stability over days and reconnects is still to be seen, so P0.4 ships off |
| Operator action (Group, Split out, accepting a suggestion) | The operator, in the control center | Always, within the guards below |

Inferred, so never linked automatically: time proximity, same folder, similar prompt text, the MCP
session (one stdio session behind the tunnel serves every chat), the client name or user agent.

## Resolution order at submit

Thread resolution runs before `_choose_folder` (`jobs.py:346`), because a continued thread decides the
folder.

1. **`thread_id` argument.** Resolve aliases (see Safeguards), then check that the thread exists and the
   folder matches, as today. If a conversation key is also present and the thread belongs to a different
   conversation, reject with a new error code, `thread_conversation_mismatch`: two explicit signals that
   disagree are rejected, as `folder_conflict` is. A thread with no conversation key (older, or from
   another client) is accepted.
2. **Conversation key only** (P0.4, when switched on). The key names the chat, not the thread: the job
   starts a new thread recorded under that chat, in whatever folder the folder rules choose. The key never
   continues a thread by itself (owner decision 5, 2026-11-10), because one chat often runs several
   unrelated tasks at once; carry stays inside one thread.
3. **No signal:** a new thread.
4. **Operator actions** change membership afterwards.

Every job records `thread_source` (`new`, `argument`, `alias` or `operator`), and the `start_task` response
returns it, as `folder_source` is returned today. A key never continues a thread, so there is no
`conversation` source.

## Safeguards against grouping mistakes

1. Only the three explicit signals link automatically. Inferred patterns may only become suggestions that
   the operator accepts (P0.5).
2. When in doubt, start a new thread. These all lead to a new thread or a clear rejection, never a
   guessed merge: an unknown key, a missing or unreadable registry, an alias that became ambiguous after a
   split, an unverified conversation key, conversation linking switched off.
3. Explicit signals that disagree are rejected, with an error that says which one to drop.
4. The folder is a hard boundary. Nothing links across folders: Group splits a mixed selection by folder,
   and a conversation key opens sibling threads.
5. The conversation key is earned. It stays off until the probe proves it is per conversation. Only a
   salted HMAC of it is stored, under a secret kept on the server's machine, as `conversation_ref` in job
   metadata. The raw value is never logged or stored.
6. Every link is visible. The viewer shows `thread_source` as a chip on each turn, so a wrong link stands
   out.
7. Operator actions are safe to use:
   - the control center shows a preview of the resulting threads before anything is applied;
   - only finished jobs move;
   - a request is all-or-nothing: if one job fails a guard, nothing moves;
   - the server applies it under its lock, through a request file, as cancel works today. The control
     center is a separate process with no job manager (`cancel_requests.py:1-9`); if it rewrote
     `metadata.json` itself, the running server would keep the old thread IDs in memory;
   - applying the same request twice is harmless, so a crash halfway through is repaired by applying it
     again at the next start. A request written while the server is stopped is applied, with its guards
     checked again, when the server starts;
   - Split out reverses any move.
8. Old thread IDs keep working. A moved job records `former_thread_ids`, and the alias map is rebuilt
   from job metadata at startup, so there is no separate registry to lose. An old ID that ChatGPT still
   holds resolves to the job's new thread. If a split leaves an old ID pointing at more than one thread,
   the job is rejected and told to omit `thread_id`.
9. Context follows links only. Carry happens inside one thread, so it crosses only links made by explicit
   signals, and never crosses folders.
10. Suggestions, if built, are cautious. A suggestion needs the same folder, no thread signal on the job, a
    gap under N minutes, and no overlapping signal-less jobs in that folder (overlap suggests two chats
    running in parallel). It takes one click and can be dismissed.

Remaining risk: with no conversation key available, a wrong `thread_id` from the model is accepted. It is
visible through the provenance chip and fixable with Split out.

## Plan

Each item ships its own README, CLAUDE.md and CHANGELOG changes in the same pull request.

### Phase 0: tie jobs to threads

**P0.1 and P0.2 (one pull request)**

- Add a `follow_up` field to the results of `start_task`, `check_task` and `get_task_result`. The server
  writes it from its own state and names only `thread_id`: "This work is thread `<id>`, turn `<n>`. For a
  follow-up in this same conversation, pass `thread_id="<id>"`." It does not mention `carry_context`.
- Reword the `start_task` description so a thread is the conversation, not "for grouping only".
- ChatGPT sees a new description only after it fetches the tool list again; the `follow_up` field reaches
  it on the next result. Record whether the connector was refreshed when judging the test.
- Pass mark: `thread_id` sent on 3 of 3 follow-ups in a real multi-turn chat. Anything less means Group
  (and suggestions) carry the load.
- Probe, behind a debug setting that is off by default (`TASKWEAVE_DEBUG_REQUEST_META`): each `start_task`
  call appends a line to `request-meta-probe.jsonl` in the jobs folder with the client's name and version
  and, for each `_meta` key, its type and a short salted hash of its value, never the value itself. The salt
  is kept next to the file, so hashes compare across restarts. The pinned SDK exposes `_meta` on every tool
  call (`RequestContext.meta`, reachable through FastMCP's `Context`). Test with two calls in chat A, one
  in chat B, then one in chat A after a reload. It passes when A matches A, A differs from B, and A
  survives the reload. This tests the whole path, tunnel client included. Steps: the README's "Checking
  what the client sends".
- **Result (2026-11-09): both passed.** See "Test of P0.1 and P0.2".

**P0.3: Group and Split out**

- Control center: tick several threads, see the preview, apply. The server splits the selection by folder
  and makes one thread per folder, turns renumbered 1 to n by `created_at`. The newest job's thread ID is
  kept, because that is the one the client saw last; the others become aliases.
- Split out moves one job into a new thread of its own.
- Request file, all-or-nothing apply, re-apply after a crash, `former_thread_ids`, as in Safeguards.
- Emptying a thread through a move never writes a retention tombstone, so `thread_expired` stays truthful.
- Jobs with no recorded folder count as the workspace and can join only workspace threads; the UI says so.
- The thread list is grouped under folder headings, newest activity first in each folder. Today it is one
  flat list sorted by last activity (`viewer.py:329`) and does not show the folder (`viewer_page.js:93-99`).
- The control center shows these actions only behind its page token, as it does for cancel.

**P0.4: conversation linking (built 2026-11-10, with grouping)**

- The key is `_meta["openai/session"]` from the client `openai-mcp`. Read only that key, and only from
  that client; another client gets its own probe first. Never `openai/subject` or `openai/organization`.
- `conversation_ref` (salted HMAC) on every job, and `thread_conversation_mismatch` when a `thread_id`
  belongs to another conversation.
- **The key groups threads; it never merges them (owner decision, 2026-11-10).** Chat A ran three independent
  tasks in parallel in one folder, and ChatGPT kept each in its own thread with `thread_id`. Under
  "Resolution order" step 2 as written, the second and third tasks would have continued the first task's
  thread, and automatic carry would then feed one task's report into another task's turn. Instead:
  - a job with the key and no `thread_id` opens a new thread recorded under that conversation, in any
    folder;
  - the control center shows a conversation's threads together under one heading, oldest first;
  - only `thread_id` continues a thread, and carry stays inside one thread.

  The cost: a follow-up that arrives without `thread_id` gets no carried context, only the grouped view.
  ChatGPT sent `thread_id` on every follow-up in the test, so this should be the rare case. Goal 1 and the
  first rule now read: one ChatGPT chat shows as one conversation, with one thread per line of work in one
  folder.
- A live setting controls it. Ship it off in its first release and change the default after real use.
- Built: `TASKWEAVE_CONVERSATION_LINKING` (Settings, *Threads*), in `LIVE_FOLDER_ENVS`. A thread belongs to
  the chats its jobs recorded; a thread with none, or a call with no key, never triggers
  `thread_conversation_mismatch`, and after Group either chat may continue the result. An unreadable salt
  records no chat. The Jobs list puts a chat's threads under a "Chat started" heading and the thread view
  shows a `chat` chip. Not tested yet: the key over days, after a tunnel restart or a connector refresh; if
  it changes, follow-ups are refused and the chat shows under two headings.

**P0.5: suggestions (not needed after the 2026-11-09 test)**

- The rule in "When to build them" does not hold: ChatGPT now sends `thread_id`, and the probe found a
  per-chat key. Proposed: do not build them. "How suggestions would work" stays below for the record.

**Small fixes found in the test (any time)**

- Log the error code of every refused `start_task` call (never the prompt) and add it to the probe line,
  so a refusal can be explained without the client's chat.
- Reword the unreachable-path warning so quoted text does not read as an error, for example: "The prompt
  mentions `X:\other`, which this job cannot reach. If the job needs it, add it as a working folder in the
  control center."
- The Settings page did not show the probe setting, with six others. Fixed in PR #50.

### Phase 1: carry engine

- The setting ships here, with the behavior it controls:
  - `Config.thread_context` and `TASKWEAVE_THREAD_CONTEXT`, validated with a clear error the way
    `folder_routing` is (`config.py:761-765`).
  - Phase 1 accepts `off | tail` only. `tail_and_digest` arrives with Phase 2, so no accepted value does
    nothing.
  - Default `tail`. The CHANGELOG flags that an upgrade switches carry from off to on.
- The setting is live, which takes more than the Field's restart flag:
  - add the variable to `LIVE_FOLDER_ENVS` (`config.py:93-94`);
  - return it from `folder_settings()` (`config.py:748-771`), which is how `settings.reload_folders` and
    `_refresh_folders` (`job_policy.py:98-119`) bring it into the running config;
  - set the Field's restart flag to `False`, following `default_permission_mode` (`settings.py:106`);
  - help text: a server started without a profile needs a restart (`job_policy.py:105`), and a value set
    in the launcher's environment overrides the profile (`settings.reload_folders`).
- Docs in this pull request: README, CLAUDE.md, CHANGELOG and the `server.py` tool description, which
  today promises a fresh session and carry off by default.
- `prompt.txt` stays the composed prompt, because the launcher reads it (`job_process.py:55`) and restart
  recovery requires it (`job_recovery.py:53-59`). A new `client_prompt.txt` holds the client's own text;
  the viewer prefers it and falls back to `prompt.txt` for older jobs. `prompt_chars` keeps measuring the
  composed prompt.
- `carry_context` semantics: omitted and `false` both mean automatic (no schema change); `true` means
  strict and keeps today's errors (`carry_context_unavailable`, `prompt_too_long`).
- Automatic carry never goes into a broader permission mode than the narrowest mode that produced the
  context. When it would, it skips and the response tells the model to pass `carry_context=true`. Cost:
  the common "read_only investigation, then read_write: now implement it" flow gets no automatic context.
- The predecessor is the latest completed turn, not the highest turn number (`_previous_turn`,
  `job_threads.py:100-109`, ignores status).
- Automatic carry never fails a job. A missing or unreadable piece, including a job folder that retention
  is deleting, is skipped with a reason in metadata and a warning in the response. When the client's
  prompt leaves no room, the context shrinks or is skipped; `prompt_too_long` stays strict-only.
- Fencing and redaction stay as in `_with_carry_context` (`job_threads.py:148-175`).
- **The previous turn's files (proposed after the test).** Carry also attaches the predecessor's returned
  text files (Markdown, CSV, JSON, Mermaid, plain text) through the read-only attachment path that the
  client's own attachments use (`attachments.py`), capped by count and total size, and the carried block
  names them. A file over the cap is listed by name, not attached. The mode guard applies to the files as
  it does to the report. A `read_only` job writes nothing into its folder, so for those jobs the returned
  files are the only record of the work.
- **A follow-up waits for a running predecessor (proposed after the test).** Today a follow-up sent while
  the previous turn is queued or running is refused (6 refusals in the test). Carrying an older completed
  turn instead would feed stale context. The new job is queued behind its predecessor and starts when that
  turn finishes. If the predecessor fails or is cancelled, automatic mode carries the latest completed
  turn with a warning, and strict mode fails the job with `carry_context_unavailable`.

### Phase 2: digest

- Written at the end of `_prepare_finish`, only when the final status is completed and `report_persisted`
  is true, outside the lock. The status at `job_process.py:342` is provisional: `_prepare_finish` can still
  turn it into failed (`job_process.py:491`, `:501`, `:515`, `:534`). On `OSError`, log once and leave the
  file absent; no retry. The next turn falls back to the tail alone.
- `digest.txt` lives in the job folder of the thread's latest completed turn, so retention removes it with
  the job.
- The header carries the thread ID. The reader ignores a digest from another thread (after Group or Split
  out), and copy-forward reads only a digest from the same thread.
- Each entry is tagged with its job ID and mode, and holds the first line of the client's request plus the
  opening of the report. The reader drops the entry of the turn whose tail is carried (no duplicate text),
  drops entries from narrower modes in automatic mode, and works out the narrowest source mode from the
  entries it actually carries.
- Capped at 2,000 characters: when an entry would overflow, the oldest entries go first.
- Strict mode requires the tail and adds the digest when one is available.
- This phase adds `tail_and_digest` to the accepted values, with its docs.

### Phase 3: surfaces

- A "Thread memory" fold in the viewer's turn view, read through `TEXT_FILES` (`viewer.py:43`).
- The suggestions UI, if P0.5 is chosen.

## How suggestions would work (P0.5)

Suggestions are a tidy-up aid in the control center. Each one pre-fills the Group action for jobs that
look like one chat; nothing is linked until the operator clicks.

**What they can and cannot do.** A job that arrives with no thread signal starts at once in a new thread,
with no carried context; the server never waits for the operator, so a suggestion can only appear after
the job has started. Accepting it fixes the session view, and later follow-ups that do carry that thread's
ID continue the joined thread. It gives no memory to that job, or to the next job that arrives without a
signal: that one opens a new thread again. Automatic context for ChatGPT comes only from P0.1
(`thread_id`) or P0.4 (the conversation key).

**Walkthrough.** The 2026-11-07 chat, replayed as if neither P0.1 nor P0.4 worked:

1. 13:51: ChatGPT starts job 1 in the working folder. It becomes thread A. No suggestion: nothing came
   before it in that folder.
2. 13:53: job 2 arrives without `thread_id` and becomes thread B. Once it finishes, its row in the thread
   list gets a small "Same chat?" mark. Opening it shows a banner: possibly a follow-up to thread A, same
   folder, started 1 minute after A finished, with the first line of each request side by side and two
   buttons, **Add to that thread** and **Not the same chat**.
3. **Add to that thread**: the job becomes turn 2 of thread A at once, and a short notice offers Undo
   (Split out).
4. **Not the same chat**: the mark goes away, and that pair is never suggested again.
5. Coming back later to several pending suggestions: one "Tidy up" card under the folder heading, "5 jobs
   look like follow-ups in one chat", listing each job's first line, with **Group all** and a **Not this
   one** per job. For 2026-11-07 that is one card for the 6 jobs in the working folder; the 2 workspace
   jobs (7 minutes apart) get their own card.

**What makes a suggestion.** All of: the same folder; the job carried no thread signal; it started within
N minutes (proposed: 60) of the previous job in that folder finishing; no other signal-less job in that
folder overlapped it in time (overlap suggests two chats running in parallel); the pair was never
dismissed; the job has finished. Suggestions show only in the control center, never as desktop
notifications.

**How mistakes are caught.** The first line of each request is shown side by side before the click; a
wrong click is one Undo away; and a grouping changes context only for later follow-ups that carry that
thread's ID, never for jobs that already ran.

**How often they would appear.** With P0.1 working: rarely, only when ChatGPT forgets `thread_id`. With
P0.4: never. With neither: about once per follow-up; the 2026-11-07 chat would have produced 5 in the
working folder and 1 in the workspace.

**When to build them (proposed).** Build P0.1, P0.2 and P0.3 first. Build suggestions only if, after the
P0.1 test, all three hold: ChatGPT still forgets `thread_id`; the probe finds no per-conversation key; and
grouping by hand with P0.3 feels like a chore in real use. Otherwise P0.3 alone is enough.

## Costs and accepted risks

- Fixed cost per follow-up: at most 4,000 characters of tail plus 2,000 of digest, about 1.5k tokens. It
  never grows with the thread.
- The injection surface widens to every automatically carried turn. Mitigated by fencing, redaction and
  the permission-mode guard.
- The deterministic digest loses detail; the thread's working folder is the real memory. The docs say so.
- Attaching the previous turn's files costs more when they are large; the caps bound it.
- With no conversation key, a wrong `thread_id` from the model is accepted (see Safeguards).

## Tests

- Every test that starts jobs sets the stub `TASKWEAVE_CLAUDE_BIN` itself; `conftest.py` provides no
  default. Missing it is what broke the Linux run after folder routing.
- CI policy: Windows 3.12 on every update, 3.10 and 3.13 before merge, the GitHub Linux job; macOS on
  Azure only with the owner's OK.
- Phase 0: `follow_up` in all three results; probe logs key names and hashes, never values; alias
  resolution and the ambiguous case; conversation mapping, sibling threads and
  `thread_conversation_mismatch`; Group splitting a selection by folder; Split out; all-or-nothing apply;
  a request applied with the server stopped and after a crash; no tombstone when a move empties a thread.
- Phase 1: `client_prompt.txt` across launch, restart and a job queued before the upgrade; automatic
  carry (the skip-and-reason matrix) against strict (today's errors unchanged); the mode guard; latest
  completed predecessor; live reload of `thread_context`; restart needed without a profile; the config
  validation message; `off` restores today's behavior exactly; the predecessor's files attached under the
  caps and the mode guard; a follow-up queued behind a running predecessor, including a predecessor that
  fails or is cancelled.
- Phase 2: the write trigger (`report_persisted`, final status); cap and oldest-first compaction; the
  reader's entry dropping and mode filtering; a digest from another thread is ignored.

## Build order

1. P0.1 and P0.2 in one pull request, then one real ChatGPT chat to test both. Done: both passed on
   2026-11-09.
2. P0.3 while the results come in. Done: merged in PR #53 on 2026-11-10.
3. P0.4 with grouping. Done: merged in PR #55 on 2026-11-10; ships off until the chat key is tested
   over days (see `docs/release/0.3.0-tests-before-final.md`).
4. Phase 1 with the two additions from the test, then Phase 2, then Phase 3.
5. The small fixes from the test whenever convenient. P0.5 is not built unless the owner decides otherwise.

## Alternatives considered

- **Prompt tag `#tw:<32 hex>`.** Dropped from the build order: the model must still choose to include it,
  the same failure as `thread_id`, and its one advantage (surviving a stale tool list) was ruled out by
  the evidence. Kept as a contingency for a client shown to cache a stale schema. If built: the `tw:`
  prefix is required (a bare 32-hex tag is folder-tag shaped; `folder_refs.py:33` never matches
  `#name:...`), parse it before `_choose_folder`, reject a tag that disagrees with the argument or several
  distinct tags, and strip it from the prompt (folder tags are extracted, not stripped).
- **Grouping by time window, automatically.** Rejected: two chats running in parallel in one folder would
  be merged and their context mixed. Allowed only as a suggestion (P0.5).
- **The MCP session ID.** Behind the tunnel, one stdio session serves every chat, so it cannot tell
  conversations apart.
- **Resuming the provider's CLI session** (R10 option 2). Not revisited: Claude-specific, and a resumed
  session must keep its original permission mode.
- **An LLM-written digest.** Later, if the deterministic one proves too lossy; the file format lets the
  writer change without changing readers.
- **Moving the composed prompt out of `prompt.txt`.** Rejected: the launcher and restart recovery read it.

## Decisions

Decided by the owner:

1. (2026-11-09) Keep the folder lock; a chat across folders becomes one thread per folder. If the split
   into one thread per folder proves annoying in real use, the answer is an operator action in the control
   center (with the same guards as Group), not a looser automatic rule.
5. (2026-11-10) The conversation key groups threads into a conversation and never merges them into one
   thread (P0.4).

Done:

2. P0.1 and P0.2 were built first and passed a real chat test on 2026-11-09.

Proposed, awaiting the owner:

3. `thread_context` defaults to `tail`.
4. Conversation linking ships off in its first release (built that way).
6. Suggestions (P0.5) are not built: the test met none of the conditions for building them.
7. Carry attaches the previous turn's text files, within caps (Phase 1).
8. A follow-up sent while its predecessor runs waits for it instead of being refused (Phase 1).

## Review history (2026-11-09)

- **v1:** carry engine only (automatic tail plus a rolling digest). It did not address grouping: it
  worked only for clients that already send `thread_id`.
- **v2:** added Phase 0 (prompt tag, move to thread). Fixed: omitted and `false` cannot differ with a
  `bool = False` parameter; latest completed turn as predecessor; digest written after the final status;
  no `prompt_too_long` in automatic mode; corrected cost figures.
- **v3:** `client_prompt.txt` instead of moving `prompt.txt`; mode comparison direction corrected; tag
  rules tightened (32-hex, reject conflicts).
- **v4:** the evidence showed ChatGPT has `thread_id` in its tool list, so the `follow_up` field went
  first, the `_meta` probe was added and the prompt tag dropped. Folder lock kept.
- **v5:** explicit signals, resolution order and safeguards; the probe hashes values so it can tell a
  per-chat key from a per-user one; Group and Split out through a server-applied request file, with
  aliases; the setting and docs ship with Phase 1 and the setting is registered as live; the digest header
  carries the thread ID; strict mode plus digest defined.
- **v5.1:** the owner decided to keep the folder lock; added a walkthrough of how suggestions would work
  and a rule for when to build them.
- **v5.2:** results of the first real ChatGPT test: P0.1 and P0.2 passed. Proposed: group threads by
  conversation instead of merging them, drop suggestions, carry the previous turn's files, and queue a
  follow-up behind a running turn. Two small fixes listed.
- **v5.3 (2026-11-10):** the owner chose grouping (decision 5). P0.4 built with it; resolution order step 2,
  Goal 1 and the first rule rewritten to match.
