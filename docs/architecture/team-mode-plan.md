# Team mode (design note)

**Status:** design only, nothing built (review item 5.6, 2026-11-03). It builds on [OAuth for the HTTP transport](oauth-http-plan.md), which gives each caller an identity. Owner decisions are listed at the end.

## Why

TaskWeave is built for one person: one workspace owner, one Claude sign-in, one static HTTP token. A small team that wants one shared TaskWeave (a build machine, a container, a team server) runs into this today:

- every caller is the same identity, so everyone can list, read and cancel everyone's jobs (`list_tasks` returns all jobs);
- the permission ceiling, the cost cap and the budgets are the same for everyone;
- the queue is first come, first served, so one person's batch can hold everyone else's work;
- the spending ledger and the control center cannot say who spent what.

Team mode makes one TaskWeave serve several people safely. It is off by default; without it nothing changes.

## What stays the same

- One TaskWeave process, one jobs folder, one Claude sign-in for all jobs. For a team that sign-in should be an API key, Amazon Bedrock or Google Vertex AI (README, "Sign in with an API key, Bedrock or Vertex"), billed to the team's account. A personal subscription is for its owner; whether its terms allow it to serve a team is for the owner to check, and `doctor` should warn when team mode runs on a `claude.ai` sign-in.
- Modes are still enforced by the server and the CLI flags. The control center stays a local, loopback-only page for the operator; a remote web interface is a separate project with its own security review.

## Identity

A member is identified by either:

- an **OAuth subject** (issuer and `sub`, or a group claim) from the OAuth verifier; or
- a **personal static token**, for teams without an identity provider: the team file stores the token's SHA-256, never the token, and the HTTP middleware compares in constant time against each entry.

Jobs record `owner` as a stable, salted hash of the identity plus the member's display name from the team file. No e-mail address is stored unless the operator puts one in the display name.

## The team file

`TASKWEAVE_TEAM_FILE` points to a TOML file the operator edits (the control center gets a Team page in a later step):

```toml
[defaults]
max_permission_mode = "read_only"
daily_budget_usd = 5
max_running = 1          # at most this many running jobs per member
max_queued = 5

[members.ana]
display_name = "Ana"
oauth_subject = "auth0|123..."       # or: token_sha256 = "..."
max_permission_mode = "read_write"
folders = ["workspace", "docs-site"]  # named working folders this member may use
admin = true                          # sees and cancels every job

[members.ben]
display_name = "Ben"
oauth_group = "taskweave-users"
```

Start-up refuses a team file with no members, duplicate identities, a mode above the server ceiling, or a folder that does not exist. Every member setting can only narrow the server's own limits.

## Behaviour

| Area | In team mode |
|---|---|
| Seeing jobs | `check_task`, `get_task_result`, `cancel_task`, the artifact tools and `list_tasks` act only on the caller's own jobs; an admin sees all. Another member's job answers `job_not_found`, so its existence does not leak. |
| Threads | A thread belongs to the member who started it; a follow-up from someone else is refused like an unknown thread. |
| Permission | The job's mode is capped by the server ceiling, the folder's limit, the member's `max_permission_mode` and, with OAuth, the token's scope. |
| Folders | A member may run jobs only in their listed folders. A folder allows one job at a time in `read_write` or `full_repository`, so two members' writes never interleave; read-only jobs can run beside it. |
| Cost | `spend.jsonl` gains `owner`; a member's daily and monthly budget is checked alongside the team budgets. The per-job cost cap still bounds one job. |
| Queue | Fair across members: the next job to start is the oldest queued job of the member with the fewest running jobs, within `max_running`, so a batch from one member cannot hold the others. `max_queued` caps one member's waiting jobs. |
| Audit | `audit.jsonl` in the jobs folder records who started, cancelled or was refused a job, with the mode and folder, never the prompt (the prompt stays in the job folder). Retention keeps it like `spend.jsonl`. |
| Control center | Jobs show the member's display name and can be filtered by member; Health shows each member's spending. |

## Plan

1. **Identity and ownership.** The team file (members, identities, admin), personal static tokens in the HTTP middleware, `owner` in metadata and the ledger, filtering in every job tool, thread ownership. Tests: two members never see each other's jobs or threads; an admin sees both; an unknown token is refused; existing single-user setups behave exactly as before.
2. **Limits.** Member ceilings, folders and budgets; the fair queue and per-member caps; the write lock per folder. Tests for each limit, the queue order with three members, and the refusal codes.
3. **Audit and control center.** `audit.jsonl`, member columns and filters, per-member spending in Health, and a Team page for editing the file.
4. **With OAuth.** Members by subject or group once the [OAuth verifier](oauth-http-plan.md) exists; scopes cap modes as described there.

## Owner decisions

- Whether team mode is part of the free product or a paid edition. The EULA draft already allows use "for the internal business purposes of your organisation", so a team inside one organisation is covered; serving people outside it is not.
- Whether personal static tokens are acceptable, or team mode requires OAuth.
- The default per-member limits.
