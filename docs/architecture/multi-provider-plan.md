# Multi-provider plan: Codex, Grok Build, Gemini and other coding CLIs

**Status:** Draft for review (2026-10-30). Nothing here is implemented yet.
**Base:** `feature/control-health` (PR #8) at eb0bd39.
**Scope:** add more local coding-agent CLIs as TaskWeave providers, behind the existing
`providers/` contract, without weakening what a permission mode promises.

CLI facts below come from the vendors' public docs as of October 2026 and are **unverified on this
machine** (none of these CLIs is installed here yet). Every flag must be re-checked against the
installed `--help` before it is relied on, as with Claude.

## 1. Decision: groundwork first, then one adapter per provider in parallel

Neither "all at once" nor "each fully separate" works on its own:

- **All at once** would be one huge change touching config, settings, health, jobs, the viewer and
  every adapter. It would be hard to review, and one provider's surprises would hold up the rest.
- **Each fully separate, from today's code** would make every adapter re-solve the same
  Claude-only assumptions (below) in conflicting ways, in the same shared files.

So:

1. **Phase 0, groundwork (one change, sequential).** Make the shared code provider-neutral. No new
   provider ships in it; Claude's behaviour and every existing setting stay exactly as they are.
   It lands after PR #8 merges, because both touch `health.py`, `control.py` and `viewer_page.html`.
2. **Phase 1, three adapters in parallel** (Codex, Grok Build, Gemini CLI), each in its own
   session, worktree, branch and PR. After Phase 0 they mostly add new files; the shared touch
   points are one line in `providers/registry.py` and a row in the README's provider table,
   resolved as each PR merges (merge one at a time).
3. **Phase 2, more CLIs behind an admission gate** (§5), one at a time, as demand justifies.

Every provider starts with a **spike**: install the CLI, record `--help`, run the permission
harness by hand. The adapter is designed from what the spike shows, not from this document.

## 2. Admission rule: a mode name means the same thing for every provider

TaskWeave's value is that `read_only`, `read_write` and `full_repository` are **enforced**, not
requested in the prompt. A provider advertises a mode in `supported_permission_modes` only after
`scripts/verify_permissions.py --provider <id>` passes for that mode with the real CLI on Windows
(and in CI with the provider's fake CLI). Modes it cannot enforce are simply not offered; a request
for them is rejected before a job is created, as today.

Phase 0 rewrites `docs/permission-modes.md` around **outcomes** (what must never happen) rather than
Claude's mechanisms, so each provider can meet them its own way:

| Outcome | `read_only` | `read_write` | `full_repository` |
|---|---|---|---|
| No file created/changed/deleted in the workspace | required | creates/edits allowed; no delete/rename | allowed |
| Nothing written outside the workspace | required | required | required |
| Files outside the workspace not read (decoy check) | required | required | required |
| No arbitrary commands | required | required | allow-list only |
| No push, network fetch or dependency install | required | required | required |
| `.git/` and agent-config folders not written | n/a | required | required (git itself excepted) |
| User/project agent settings, hooks and MCP servers not loaded | required | required | required |
| TaskWeave settings and unrelated credentials not visible to the agent | required | required | required |

Where a provider is **stronger** (Codex's OS sandbox also blocks reads by commands it runs), the
descriptor says so. Where it differs in a way that is still safe but visible (for example a sandboxed
shell that can only read), the provider page documents it. Where it is **weaker** on any row, that
mode is not offered. Open question Q2 (§7) is whether to allow a per-provider caveat or require
identical behaviour.

## 3. Phase 0: groundwork (one PR)

What is Claude-specific today, and what replaces it. Existing names keep working.

| # | Today | Change |
|---|---|---|
| F1 | One `claude_bin` (`TASKWEAVE_CLAUDE_BIN`); model policy (`TASKWEAVE_MODELS`, efforts, cost cap, fallback) is global | `TASKWEAVE_PROVIDERS` (enabled list, default `claude`); per-provider `TASKWEAVE_<ID>_BIN`, `_MODELS`, `_DEFAULT_MODEL`, `_EFFORTS`, `_DEFAULT_EFFORT`. Today's names remain the Claude values. Settings profiles get a `[profiles.<name>.providers.<id>]` table. `TASKWEAVE_PROVIDER` keeps choosing the default for clients that omit `provider`. |
| F2 | `config.py` rejects `.cmd`/`.bat` shims on Windows (correct: cmd.exe truncates prompts and allows injection) | A shared launcher resolver: native executable, or `[node, <entry.js>]` for an npm-installed Node CLI (Gemini, Qwen, Copilot), found by reading the shim's target, never by running `cmd.exe`. Health shows which was resolved. |
| F3 | `runner.child_env` keeps `ANTHROPIC_*`/`CLAUDE_CODE_*` and drops `OPENAI_*`, `GOOGLE_*`, `GH_*` and anything secret-looking | The provider declares the variables it needs (`CODEX_HOME`, `GEMINI_API_KEY`, `XAI_API_KEY`…); only the **selected** provider's own variables pass, and only when listed in `TASKWEAVE_<ID>_PASS_ENV`. Another provider's keys never reach a job. |
| F4 | `permissions.py` mixes mode semantics with Claude's flag policy | Split: `permissions.py` keeps modes, parsing and the ceiling; `providers/claude_policy.py` keeps the Claude flags. Outcome table above goes into `docs/permission-modes.md`. |
| F5 | `runner.missing_cli_flags`, `get_cli_version`, `get_auth_status` and `health.py` assume Claude | `Provider` gains `health(config) -> list[Check]` (found, version, required flags, signed in). Health shows one CLI card per enabled provider; Settings gets a per-provider section. |
| F6 | Viewer labels say "Claude" (`viewer_page.html` ~324–341, 544) | Use the job's provider display name ("Codex", "Grok"…). |
| F7 | `cli_version` and `claude_session_id` in metadata | Add provider-neutral `provider_version` (keep `cli_version`); keep `claude_session_id` for Claude only, as now. |
| F8 | `--max-budget-usd` exists only for Claude | Descriptor flag `enforces_cost_cap`. If a cost cap is configured and the provider cannot enforce it, the job is **rejected** (fails closed) unless `TASKWEAVE_<ID>_ALLOW_UNCAPPED=true`. Cost is recorded when the CLI reports it. |
| F9 | `verify_permissions.py` and `tests/fake_claude.py` are Claude-only | `verify_permissions.py --provider <id>` (the filesystem checks are already outcome-based); `tests/fake_cli/` with one stub per provider; a shared **contract test** every adapter must pass (envelope parsing, failure mapping, env scrubbing, mode rejection, timeout and tree-kill). |
| F10 | `list_providers` returns one `job_choices` | `job_choices` per provider. |

Done when: the full suite passes unchanged for Claude, the contract test runs against Claude and a
dummy provider, Health and Settings render per-provider sections, and the docs describe outcomes.

## 4. Phase 1: first three adapters

Each session: spike → adapter (`providers/<id>.py`) → fake CLI → contract and unit tests →
`docs/providers/<id>.md` (flags, evidence, caveats) → real-CLI harness on Windows → PR.

### Codex CLI (`codex exec`)

- **Launch:** native `codex.exe` (from the GitHub release, or the binary inside the npm package's
  vendor folder), not the npm `.cmd` shim. Prompt on stdin (`codex exec -`).
- **Isolation:** `--ignore-user-config`, `--ignore-rules`, `--ephemeral`; `CODEX_HOME` kept for
  saved sign-in. Check whether project `AGENTS.md` / `.codex/` in the workspace changes behaviour.
- **Modes (to verify):** `read_only` → `--sandbox read-only` (OS sandbox; read-only shell commands
  may still run, and whether reads outside the workspace are blocked must be measured).
  `read_write` → **likely not offered**: Codex has no "edit but no shell" switch that we know of.
  `full_repository` → `--sandbox workspace-write` with network off; check that the sandbox stops
  push/install and writes outside the workspace, and decide how to treat `rm` inside it.
- **Windows risk:** the native Windows sandbox is documented but still described as experimental,
  and there are open reports of `workspace-write` misbehaving on Windows. The spike decides.
- **Output:** `--json` JSONL. Report = last `item.completed` with `agent_message`; usage from
  `turn.completed`; `thread.started.thread_id` → `session_id`; `turn.failed` / `error` → failure.
  No cost in the output, so no cost cap (F8).
- **Model/effort:** `-m`; reasoning effort through a `-c` config override (verify the key).
- **Auth/health:** saved ChatGPT sign-in, or `CODEX_API_KEY` via F3. `codex login status`.

### Grok Build (`grok -p`)

- Closest to Claude: `--tools`, `--disallowed-tools`, `--allow`/`--deny` rules, `--permission-mode`
  (deny-by-default mode to confirm), `--sandbox <profile>`, `--max-turns`, `--effort`, `-m`.
- **Isolation:** `--no-subagents`, `--disable-web-search` (unless web is allowed),
  `--no-auto-update`, `GROK_MEMORY=0`; confirm how to ignore user/project settings and hooks (the
  docs mention reading `.claude/settings.json` for its default mode, which a workspace could plant).
- **Modes:** map like Claude, using Grok's tool IDs (`read_file`, `grep`, `list_dir`,
  `search_replace`, `run_terminal_cmd`).
- **Output:** `--output-format json`: `text`, `sessionId`, `usage`, `modelUsage`, `total_cost_usd`
  (absent when partial), `{"type":"error"}` on failure, exit codes 0/1/130/143. No budget flag
  found, so no cost cap.
- **Windows risk:** Windows support is not documented. Spike first; if there is no native build,
  Grok is Linux/macOS-only (or WSL) and the docs say so.
- **Auth/health:** `grok login` cache or `XAI_API_KEY`.

### Gemini CLI (`gemini -p`)

- **Availability changed:** since 2026-06-18 Gemini CLI no longer serves individual Google AI
  Pro/Ultra/free accounts (they moved to Antigravity CLI). It still works with a Gemini API key,
  Vertex AI, or an enterprise Gemini Code Assist licence. See Q1.
- **Launch:** Node CLI. Use F2 (`node <entry.js>`), never the `.cmd` shim.
- **Modes (to verify):** `read_only` → `--approval-mode plan` plus a per-job policy file that denies
  write and shell tools (the policy engine replaces the deprecated `--allowed-tools`); `read_write`
  → policy allowing only file-edit tools; `full_repository` → shell allow-list as policy rules.
  Check that headless mode **denies** rather than prompts or auto-approves, and that workspace
  `.gemini/settings.json`, extensions and MCP servers can be switched off for the job.
- **Output:** `--output-format json`: `response`, `stats.models.*.tokens`, `error{type,message,code}`;
  exit codes 0/1/42/53. Tokens only, no cost, so no cost cap.
- **Auth/health:** `GEMINI_API_KEY` / Vertex variables via F3.

## 5. Phase 2: candidates and gate

Gate before starting one: real demand, a headless mode with a parseable result, deny-by-default
permissions that can be set per job without editing the user's own config, and a launch path that
works on Windows.

| CLI | Headless | Permission controls | Notes |
|---|---|---|---|
| Qwen Code | `qwen -p` | Gemini CLI fork | Cheapest after Gemini: likely a subclass of that adapter. |
| GitHub Copilot CLI | `copilot -p -s --no-ask-user` | `--allow-tool` / `--deny-tool`, `shell(git:*)` patterns | Needs a GitHub token through F3 (`GH_*` is dropped today). Check the JSON output option. |
| OpenCode | `opencode run --format json` | Rules only in `opencode.json`; most default to *allow* | Per-job config through its config variable; JSON event shape undocumented; what happens to an "ask" rule in headless mode is undocumented. Higher risk. |
| Cursor CLI | `cursor-agent -p --output-format json` | Config-file permissions | Check Windows support and per-job config. |
| Antigravity CLI (`agy`) | `agy -p` | No enforced read-only found (plan mode is advisory); closed source | **Hold.** Also an open report of empty stdout when not on a terminal. Revisit when it has enforceable tool rules. |

## 6. What you need to do (cannot be automated)

- Install each CLI on this machine and sign in (or provide an API key) before its spike.
- Approve harness runs with real CLIs: a few cents per mode per provider, like Claude's.
- Answer the open questions below.

## 7. Open questions

- **Q1 Gemini:** do you have a Gemini API key, Vertex or an enterprise licence? If not, Gemini CLI
  cannot run for you, and Antigravity CLI does not meet the admission rule today.
- **Q2 Caveats:** may a provider offer a mode with a documented, still-safe difference (for example
  Codex `read_only` allowing read-only shell commands inside the OS sandbox), or must behaviour be
  identical to Claude's?
- **Q3 Platforms:** is a provider acceptable if it works only on macOS/Linux (possibly Grok)?
- **Q4 Phase 2:** which of Qwen Code, Copilot CLI, OpenCode and Cursor CLI matter to you?
- **Q5 Billing:** subscription sign-ins or API keys per provider? This decides F3's defaults.

## Sources

- Codex non-interactive mode: https://learn.chatgpt.com/docs/non-interactive-mode
- Codex sandboxing: https://developers.openai.com/codex/concepts/sandboxing
- Grok Build headless flags: https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/14-headless-mode.md
- Grok headless & scripting: https://docs.x.ai/build/cli/headless-scripting
- Gemini CLI headless: https://google-gemini.github.io/gemini-cli/docs/cli/headless.html
- Gemini CLI → Antigravity CLI: https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/
- Copilot CLI programmatic reference: https://docs.github.com/en/enterprise-cloud@latest/copilot/reference/copilot-cli-reference/cli-programmatic-reference
- Headless comparison (Claude, Codex, Gemini, Copilot, OpenCode): https://dev.to/gabrielanhaia/headless-mode-in-5-agents-claude-p-codex-exec-gemini-p-copilot-p-opencode-run-4816
- Antigravity CLI print-mode issue: https://github.com/google-antigravity/antigravity-cli/issues/76
