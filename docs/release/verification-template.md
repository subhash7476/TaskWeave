# TaskWeave 0.2.0 verification record

Copy this file to `docs/release/0.2.0-verification.md` before the first run, then fill one section per run. The pass criteria and the run list are in [`docs/architecture/release-plan.md`](../architecture/release-plan.md), part 6. Do not publish this file with a real key, tunnel ID or personal path in it.

## Tester instructions

- Follow the guide literally. Do not skip a step because it seems obvious.
- Write down every moment of confusion, with the guide name and step number.
- Do not read the repository's source to work out what to do. You are testing the guides and the product, not the code.
- Stop and report instead of improvising around a failure. A workaround that is not in the guide is a finding.
- Use a clean user account. Do not reuse the maintainer's settings file, jobs folder or Claude Desktop config.
- Remove secrets before you save evidence: runtime keys, tokens, tunnel IDs, personal paths and other people's data.
- Record the exact versions you ran. A result without versions is not evidence.

## Machine and build

| Field | Value |
|---|---|
| Run | A to I |
| Date | |
| Tester | |
| Machine | Clean Windows 11 user account; no personal path in this record |
| Candidate tag | `v0.2.0rc1` |
| Wheel version | `0.2.0rc1` |

## Versions

| Component | Version |
|---|---|
| TaskWeave wheel | |
| tunnel-client | |
| Claude Code | |
| Claude Desktop | |
| Operating system | |

## Steps and results

| Guide | Step | Expected | Actual | Pass |
|---|---|---|---|---|
| | | | | |

## Deviations

| Step | What happened | Cause | Fix | Where the fix landed |
|---|---|---|---|---|
| | | | | |

## Evidence (secrets removed)

```text
Paste the relevant command output here, with keys, tunnel IDs, personal paths
and other people's data removed.
```

## Follow-up

- Fix pull request:
- New candidate needed (shipped files changed beyond the D2 allowance): yes / no
- Runs to repeat:
- Notes for the next tester:

---

## Run A: browser install

Covers the browser path with nothing typed, the checksum, the `gh` path, a second run, `-Wheel`, two wheels, a renamed download and a missing prerequisite.

## Run B: setup wizard

Covers the test task with a real signed-in Claude Code, and the signed-out failure.

## Run C: Claude Desktop

Covers the Add to Claude Desktop button, the TaskWeave tools, a first prompt and the backup restore. Compare the **parsed JSON** of the config and the backup: only `mcpServers.taskweave` may differ. The backup is the byte-level undo, not the diff.

## Run D: Connect with the real tunnel client

Covers the launcher proof, offline check, profile, start script with a real key, `/readyz`, a wrong key and a broken launcher.

## Run E: ChatGPT

Covers the connector, the first job, a read-only job, a cancel, a rejected `read_write`, a second turn and a CSV.

## Run F: permission and attachment harnesses

Covers `scripts/verify_permissions.py` and `scripts/verify_attachments.py` against the real CLI.

## Run G: guide walkthrough

Covers guides 0 to 10 read literally by a person who did not write them, with the time targets.

## Run H: macOS or Linux

Covers the install and the Claude Desktop path, or the snippet on Linux, if a machine exists.

## Run I: upgrade

Covers a real 0.1.0 install to the candidate, and later the candidate to the final.

---

## Statements to update from this record

| Fact | Where it lives | Value in this record | Updated |
|---|---|---|---|
| Verified tunnel-client versions | `src/taskweave_mcp/verified_manifest.py` (`VERIFIED_VERSIONS`) | | |
| `/readyz` verified versions | `src/taskweave_mcp/verified_manifest.py` (`SURFACES`) | | |
| README "verified" paragraph | `README.md`, ChatGPT section | | |
| Guide "Verified with" lines | `docs/guides/*.md` | | |
| Manual checklist results | `README.md`, manual end-to-end checklist | | |
| Release notes known limits | `docs/release/release-notes-0.2.0.md` | | |
