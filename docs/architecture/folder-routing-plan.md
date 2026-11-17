# Folder routing plan: many repos, one TaskWeave

**Status:** approved by the owner on 2026-11-07, with one change: the folder tag is `#name`, not `@name`,
because `@` in the ChatGPT composer calls an app or GPT. See "Decisions" at the end.
PR 1 (folder visibility) is merged (#42). PR 2 (prompt routing, #43), PR 3 (one writing job per folder, #44),
PR 4 (live registry and control center, #45) and PR 5 (folder groups, on `feature/folder-groups`) are
implemented as stacked pull requests.

## Problem

Today a job runs in exactly one folder. The folder is picked from the `folder` argument of `start_task`,
or failing that from the single `default_folder` setting. Working folders are copied into the launcher when
it is written and read once when the server starts.

A real ChatGPT test on 0.3.0rc1 (2026-11-07) showed why that is not enough:

- ChatGPT never sent `folder`, in two tries. It wrote the folder's path, then its name, into the prompt
  text instead, so both jobs ran in the workspace and the read-only tools refused the path.
- ChatGPT never called `tools/list` during either tunnel session (0 calls), and never called
  `list_providers`. It works from the tool list it saved when the connector was set up, so a server-side
  change to the tool descriptions reaches it only after the user refreshes the connector.
- Adding a working folder in the control center meant rewriting the launcher and restarting the tunnel.

The owner's use case makes it worse. Someone working on two or more repos, in parallel conversations,
cannot flip `default_folder` between tasks. `max_concurrent` defaults to 1. A follow-up turn in a thread
does not remember the thread's folder: it falls back to the default.

## Goals

1. A caller can target any approved folder per job, including a client that sends only a prompt and has a
   stale tool list.
2. A conversation (thread) stays in its folder without restating it.
3. Jobs in different folders run at the same time; two writing jobs never share a folder.
4. A folder added or changed in the control center applies to the next job, with no launcher rewrite and
   no tunnel restart.
5. Every response says which folder was used and why, lists the folders that exist, and warns when the
   prompt names a path the job cannot read.

Not goals: several folders in one job (Claude Code 2.1.286 did not enforce deny rules for extra folders,
so one folder per job stays), accepting arbitrary paths, guessing a folder from loose wording.

## Security invariant (unchanged)

Only operator-approved folders are ever used. Each folder's highest mode and the server's permission cap
bound every job. A caller can already pass `folder=<any approved name>`, so letting the prompt *select*
among approved folders grants nothing new. What must never happen:

- a path in the prompt that is outside the approved folders widening access;
- an ambiguous match being settled by a guess.

Both cases are refused or warned about, never resolved silently.

## Design

### 1. Resolution order (server side, deterministic)

For each `start_task`, the first rule that matches wins:

| # | Source | Rule |
|---|---|---|
| 1 | `folder` argument | Unknown name: `unknown_folder` error, listing the names. When the prompt's paths lie in one working folder (`folder_refs.path_route`), the message also suggests that folder (omit `folder` and let the path choose it, or pass its name); text only, no path is opened or accepted as the argument. |
| 2 | Folder tag in the prompt | `#name`, a whole token, case-insensitive, matching a folder name or alias. Two different tags: `folder_ambiguous`. A tag that disagrees with the argument: `folder_conflict`. |
| 3 | Thread | `thread_id` with an earlier turn: that thread's folder. A follow-up whose argument or tag names another folder: `thread_folder_mismatch` ("start a new thread"). |
| 4 | Path in the prompt | The normalized prompt contains the normalized path of exactly one folder, followed by a boundary (end, separator, space, quote, punctuation). Longest folder path wins when folders nest. Two unrelated folders: `folder_ambiguous`. |
| 5 | Default folder | As today. |

Notes:

- **Tag syntax and boundary.** A tag is `#` followed straight away by a folder name, which follows the
  existing name rule (`config.FOLDER_NAME_RE`: a letter or digit first, then letters, digits, `-` or `_`,
  up to 40). It must start the prompt or follow whitespace or opening punctuation (`(`, `[`, `"`,
  `'`), and it ends at whitespace, punctuation or the end of the prompt. Only configured folder names and
  aliases count. So `C#`, `#42`, `issue #12`, a Markdown heading (`# Title`, which has a space) and
  `#include` never pick a folder unless a folder has exactly that name.
- **Why `#`, not `@`.** In the ChatGPT composer, typing `@` calls an app or GPT, so `@name` would trigger
  ChatGPT's own mention menu instead of reaching TaskWeave as text.
- **Unknown tags.** A `#word` that matches no folder is ignored, so ordinary hashtags do not break a job.
  When the job then falls back to the default folder, `warnings` names each unknown tag that looks like a
  folder name (a close match, which catches typos like `#nifyt`) and lists the folder names. Other
  hashtags (`#42`, `#todo`) stay quiet, so a coding prompt is not flooded with warnings.
- The prompt is passed to the model unchanged.
- **Path matching.** Paths are matched as substrings of the normalized prompt, not parsed out of it, so
  folder paths with spaces work. Normalization covers case on Windows, `/` versus `\`, the case of the
  drive letter, trailing separators, and 8.3 short names (each folder's long and short forms are both
  matched).
- **No bare-name matching.** A word like "alpha" or an index name is too easily ordinary text.
  The 2026-11-07 prompt even had to tell the model not to read the folder name as a market index.
  A `#name` tag is explicit; a bare word is not.
- **Setting.** `folder_routing = "prompt"` (rules 1-5, the default) or `"explicit"` (rules 1, 3 and 5
  only; a tag naming another folder then only adds a warning).
- **Nested folders and several paths.** A path picks the innermost folder that holds every path the
  prompt names: one path inside a nested folder picks the inner one, and paths in the inner and the
  outer folder pick the outer one, which holds both. Paths in no working folder do not count.
- **Default mode.** When the client names no mode, the default mode is lowered to the chosen folder's
  own mode if that is lower, never raised, so a tag for a `read_only` folder works under a `read_write`
  default.

The start response gains:

- `folder_source`: `argument`, `prompt_tag`, `thread`, `prompt_path` or `default`;
- `folders_available`: name, highest mode and description of each folder;
- `warnings`: for example, "The prompt names E:\Other, which is not a working folder; this job cannot read
  it. Put #name in the prompt or pass folder=<name>."

`metadata.json` always records `folder` and `folder_source`, including for the workspace (PR 1;
before it the workspace was not recorded).

### 2. A thread keeps its folder

A thread's folder is its first turn's folder. Follow-ups inherit it (rule 3). `carry_context` already
stays within one thread, so its report never crosses folders. `list_tasks` shows each job's folder.

### 3. Discoverability for clients that cache tools

- The `start_task` description, built at server start, names each folder, its highest mode and its
  description, and explains `#name`. This reaches clients that refresh their tool list.
- Every start, check and result response carries `folders_available`. This reaches ChatGPT without a
  refresh.
- A warning on any prompt that names a path in no folder (see above).
- Control center: an optional **description** per folder ("NSE market data scripts") and optional
  **aliases**. A **Copy ChatGPT instructions** button produces a short text the owner pastes into
  ChatGPT's project or custom instructions:
  "TaskWeave folders: #alpha (read and write), #beta (read only). Put #name at the start of the prompt."
- Docs: after upgrading TaskWeave, refresh the connector in ChatGPT, because it caches tools.
- Folder paths are never sent to callers unless the operator turns on `show_folder_paths`. Matching
  happens on the server, so callers do not need the paths. The copied instructions may include them,
  because the owner pastes that text personally.

### 4. Folder groups (many repos at once)

A **folder group** is a parent folder registered once, for example `E:\Repos`, with one highest mode.
Every immediate subfolder becomes a working folder named after it (`#alpha`, `#beta`), and new subfolders
appear without any settings change.

- Hidden subfolders and the jobs folder are skipped.
- Names that collide with a named folder must be resolved: the named folder wins, and Health shows a
  warning.
- Optional per-group filter: only subfolders that contain `.git`.
- As built: entries are `mode|filter|path` (`TASKWEAVE_FOLDER_GROUPS`, separated like `PATH`). Links and
  junctions inside a group are skipped too, since only the parent was approved. At most 10 groups and 200
  subfolders per group. A group's subfolders are listed again before each job, so a new repository counts
  at once.

This is what makes "more than one repo" a one-time setup instead of a per-repo chore.

### 5. Live folder registry (no restart)

- The server reads working folders, groups, descriptions and the default folder from the settings
  profile when a job is submitted. It caches them by file modification time.
- The tunnel launcher points at the profile (`TASKWEAVE_CONFIG` and `TASKWEAVE_PROFILE`). If
  `TASKWEAVE_FOLDERS` is set in the environment, it pins the list and live reload is off for it, with one
  exception: as built, the Connect page's launcher still writes its copies of the folder settings and adds
  `TASKWEAVE_FOLDER_SETTINGS=profile`, which makes the profile win and keeps the copies only as a fallback
  while the settings file cannot be read. A tunnel client started from the Microsoft Store PowerShell
  cannot see `%LOCALAPPDATA%`, where the settings file lives by default, and a launcher without copies
  would stop the server there.
- As built, the default permission mode is live too: it is checked against the default folder, and the
  cap that bounds it stays restart-only.
- A reload runs the same checks as startup (folder exists, does not overlap the jobs folder, mode valid).
  A broken edit keeps the last good list and shows the error in Health and the control center. It never
  widens access.
- Restart-only, as today: workspace, jobs folder, permission cap, CLI paths, transport.
  The cap stays fixed, so a live edit can never raise a job above it.
- Known trap: a process started from inside the Claude desktop MSIX package can read a stale private copy
  of the settings file (Windows package virtualization). Health shows which settings file the server
  reads and its modification time as the server sees it (both carried in the server's heartbeat), and
  warns when that differs from the file the control center edits.

### 6. Concurrency

- `max_concurrent` stays the global ceiling. The multi-repo setup needs it at 2 or more, and the control
  center should suggest that when more than one folder exists.
- New rule: at most one **writing** job (`read_write` or `full_repository`) per folder at a time.
  `read_only` jobs may run alongside it.
- The queue starts the first queued job whose folder is free, so a busy folder never blocks the others.
- `check_task` on a waiting job says why, in `queued_reason`: which job holds the folder, or that every
  job slot is in use. A folder nested in another counts as the same folder for this rule.
- Optional later: a per-folder concurrency limit.

### 7. Control center

- Working folders table: name, path, highest mode, description, aliases, group, and a "job running here"
  marker.
- Jobs tab: a folder column and a folder filter.
- Folder edits say "applies to the next job" instead of "restart needed".

## Pull requests

1. **Folder visibility.** `folder` and `folder_source` always recorded and returned;
   `folders_available` in responses; thread inheritance; folders in the `start_task` description;
   outside-path warnings. Small, and it alone lets ChatGPT correct itself on the next call.
2. **Prompt routing.** `#name` tags and path matching, the `folder_routing` setting, and the
   ambiguity, conflict and mismatch errors.
3. **Per-folder writer lock** and a queue that skips busy folders.
4. **Live registry and control center.** Read folders from the profile per job, change the launcher,
   add descriptions, aliases and the Copy ChatGPT instructions button.
5. **Folder groups.**

Each PR updates README, CLAUDE.md, CHANGELOG and the guides in the same PR, and adds tests: resolution
order, Windows path normalization (case, slashes, short names, spaces), tag boundaries, a reload with a
broken file, and a queue with two folders.

## Alternatives considered

- **One server, tunnel and connector per repo.** Works today, but every repo costs a tunnel, a runtime key
  and a ChatGPT connector, and the user has to pick the right connector each time.
- **Accept any path under an allowlisted root.** Folder groups give the same reach with named,
  reviewable folders and a per-group mode.
- **Bare-name matching in prompts.** Rejected: ordinary words collide with folder names.

## Decisions (owner, 2026-11-07)

1. Prompt routing is on by default (`folder_routing = "prompt"`): `#name` tags and full folder paths.
   Bare names are never matched.
2. Tag syntax is `#name`, not the proposed `@name`, because `@` calls an app or GPT in ChatGPT.
3. A follow-up that names another folder is rejected with `thread_folder_mismatch`; the caller starts a
   new thread.
4. Folder paths are hidden from callers by default (`show_folder_paths` off).
5. Live reload covers working folders, folder groups, descriptions, aliases and the default folder.
   The workspace, jobs folder, permission cap, CLI paths and transport stay restart-only.
6. At most one writing job per folder; `read_only` jobs may run alongside it.
7. Folder groups are in scope, as PR 5.
