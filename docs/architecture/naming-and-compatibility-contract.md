# TaskWeave Naming and Compatibility Contract

**Status:** Draft for repository review
**Scope:** Provider-neutral naming and migration
**Product:** TaskWeave

## 1. Purpose

TaskWeave is evolving from a Claude-focused research project into a provider-neutral MCP orchestration system. Shared infrastructure must not depend on a single provider's identity. Migration must preserve existing functionality and security guarantees wherever practical.

This contract defines target names, provider-selection semantics, compatibility rules, security requirements, and acceptance criteria.

## 2. Target naming and legacy interfaces

| Interface | Target | Existing interface |
|---|---|---|
| Product | TaskWeave | TaskWeave |
| Python namespace | `model_cli` | `claude_research_bridge` |
| Distribution | `model-cli-mcp` | `claude-research-bridge` |
| MCP server command | `model-cli` | `claude-research-bridge` |
| Viewer command | `model-cli-viewer` | `claude-research-bridge-viewer` |
| Shared configuration prefix | `MODEL_CLI_` | `CLAUDE_BRIDGE_` |
| Claude executable variable | `MODEL_CLI_CLAUDE_BIN` | `CLAUDE_BIN` |

These are proposed target names, not evidence that migration is complete. Before release, check distribution-name availability and command collisions on supported platforms. A confirmed naming collision is a release blocker. Do not publish as part of these checks.

## 3. Provider and model semantics

`provider` selects an execution integration: `claude`, `codex`, or `gemini`.

`model` identifies a model within the selected provider. A model name must never implicitly switch providers, even if the same string is used by multiple providers. The selected adapter validates and normalizes its own model identifiers.

Claude remains the only enabled provider until each additional adapter passes implementation, compatibility, and security verification. Unsupported or disabled providers must fail clearly and must never silently fall back to another provider.

## 4. Configuration migration

The target executable variables are:

- `MODEL_CLI_CLAUDE_BIN`
- `MODEL_CLI_CODEX_BIN`
- `MODEL_CLI_GEMINI_BIN`

The target provider selector is `MODEL_CLI_PROVIDER`. Shared settings use the `MODEL_CLI_` prefix, including `MODEL_CLI_WORKSPACE`, `MODEL_CLI_AUTH_TOKEN`, `MODEL_CLI_MAX_PERMISSION_MODE`, and `MODEL_CLI_PASS_ENV`.

This list is illustrative. A separate configuration inventory must be completed before code changes. It must enumerate every existing variable, target mapping, default, validation, sensitivity, precedence rule, and `.env.example` change.

### 4.1 Precedence and conflicts

For ordinary legacy/new variable pairs, the new variable takes precedence when both are set, and a visible configuration warning identifies use of the legacy variable.

For security-sensitive pairs, conflicting explicitly set values must produce a configuration error. Do not silently select a value if doing so could weaken authentication, permissions, workspace restrictions, or another security control. Equivalent values may be accepted with an appropriate deprecation warning.

Existing alias behavior, including `CLAUDE_BRIDGE_ALLOW_EDITS` and `CLAUDE_BRIDGE_MAX_PERMISSION_MODE`, must be inventoried and tested before its migration rules are changed. This describes current behavior and the target migration policy separately; the target rule is not a claim about current enforcement.

For the target migration, treat every explicitly supplied setting among `MODEL_CLI_MAX_PERMISSION_MODE`, `CLAUDE_BRIDGE_MAX_PERMISSION_MODE`, `MODEL_CLI_ALLOW_EDITS`, and `CLAUDE_BRIDGE_ALLOW_EDITS` as a permission constraint. Convert each valid mode setting to its effective mode and each boolean alias to `read_write` when true or `read_only` when false. If the supplied constraints produce more than one distinct effective mode, configuration must fail rather than silently selecting a value. Equivalent effective modes may be accepted, but any deprecated setting used must produce a visible deprecation warning, including when old and new settings are both supplied. Invalid values must produce a configuration error. Conflict diagnostics should identify the contributing variable names and derived effective modes without exposing secret values.

### 4.2 Executable validation

Each adapter owns validation and status reporting for its configured executable. A missing or invalid executable must be reported as unavailable or misconfigured, not cause an unexpected application crash. Preserve the established Claude behavior unless a separately reviewed change is necessary.

### 4.3 Pass-through environment variables

`MODEL_CLI_PASS_ENV` replaces the provider-neutral purpose of `CLAUDE_BRIDGE_PASS_ENV`: explicitly selected variables may be passed through under documented security rules.

The shared child-process environment must be controlled and deny-by-default. Provider adapters must declare narrow, provider-specific authentication/environment allowlists. These declarations must be capability-reported, reviewed for secret exposure, and tested individually. An adapter allowlist must not bypass common secret-handling restrictions. The Claude adapter's initial migration must preserve the current `ANTHROPIC_` and `CLAUDE_CODE_` environment-variable prefix keeps, while retaining the common deny-by-default scrubber and secret-handling rules; any change to those keeps requires separate review and tests.

## 5. Provider architecture

Shared infrastructure owns common job lifecycle, persistence, concurrency, metadata, and provider-independent validation.

Provider adapters own provider-specific executable discovery, command arguments, authentication requirements, environment allowlists, output parsing, error handling, version checks, and permission/capability reporting.

Claude-specific flags and authentication variables remain inside the Claude adapter where appropriate. They must not be generalized to Codex or Gemini without verification. A capability must not be advertised merely because the shared interface defines it.

## 6. Backward compatibility

The migration must assess legacy imports, console commands, environment variables, persisted jobs, scripts, and documentation.

The transition is one distribution carrying both the new interfaces and temporary legacy entry points. Legacy imports should use thin compatibility shims where feasible, not a separate implementation. Packaging tests must verify installation, imports, and command resolution together; overlapping entry points from competing distributions must be avoided.

Legacy interfaces should remain functional for at least one release cycle, measured from the first release that provides the renamed interfaces. Emit visible deprecation warnings through the established configuration-warning mechanism and startup/status reporting where appropriate. Removal requires a separate explicit decision and release notes; this contract does not preselect a removal release.

The existing provider metadata rules remain in force: jobs missing provider metadata continue to use the established Claude legacy fallback while that fallback remains safe; unknown nonempty provider identifiers fail closed. No bulk persisted-job migration is planned while this compatibility behavior remains safe. Retention and cleanup behavior should be documented and tested rather than assumed to remove all legacy records.

### 6.1 Provider-neutral result fields

`session_id` is canonical. `claude_session_id` is a deprecated compatibility alias written only for Claude jobs; it must not appear for any other provider and is scheduled for removal in the first release after a second provider ships, subject to a separate release decision. The historical `reason` value `claude_reported_error` also remains for compatibility; the new provider-neutral `error_code: provider_reported_error` is the field clients should read. Any future provider-named result key must follow the same rule: a neutral field first, at most one release of a provider-named alias, and a contract test proving non-Claude jobs carry no Claude-named keys.

Preserve the existing default job-storage anchor (`claude-research-bridge`) during the compatibility period, even as the Python namespace and distribution are renamed. Do not silently move or orphan existing job data; respect an explicitly configured `MODEL_CLI_JOBS_DIR`. Any future storage-path migration must be separately reviewed and tested, with operator guidance and a recovery plan. Acceptance testing must verify the default path before and after the rename on each supported platform, using the legacy anchor during the compatibility period.

## 7. Security and verification

Each provider requires its own assessment of authentication, executable resolution, environment filtering, permission enforcement, input/output validation, timeout and cancellation behavior, logging, secret exposure, job metadata, artifacts, and resource limits.

The shared environment scrubber and each provider's allowlist require tests. A provider is not considered verified solely because it implements the common interface.

Use stubbed CLI tests before real-provider tests. Real provider jobs may consume quota or incur cost and require explicit approval. Existing security limitations remain documented until evidence demonstrates they have been resolved.

## 8. Documentation and historical material

New shared architecture documentation uses provider-neutral terminology. Provider-specific documentation identifies the provider and tested version where relevant.

Historical evidence must not be rewritten to imply testing of another provider or version. Treat historical status notes in `CLAUDE.md`, prototype material in `reference/`, and `docs/prototype-notes.md` as historical material unless a separately reviewed change explicitly addresses them. Preserve existing source-distribution exclusion rules unless separately approved.

TaskWeave is the product name; it is not interchangeable with the Python namespace, distribution name, or executable commands.

## 9. Acceptance criteria

The naming migration is accepted only when:

1. Distribution-name availability and command-collision checks are recorded; confirmed collisions block release.
2. The new distribution builds and installs in a clean environment.
3. The new Python namespace and both new commands work.
4. Legacy imports, commands, and configuration aliases work as documented.
5. Configuration precedence and security-sensitive conflict behavior are tested, including a matrix of all four permission settings: `MODEL_CLI_MAX_PERMISSION_MODE`, `CLAUDE_BRIDGE_MAX_PERMISSION_MODE`, `MODEL_CLI_ALLOW_EDITS`, and `CLAUDE_BRIDGE_ALLOW_EDITS`. Equivalent effective modes are accepted with the required deprecation warnings; conflicting effective modes in any pairing produce a combined configuration error.
6. Permission-conflict diagnostics identify contributing variable names and derived effective modes without exposing secret values.
7. Executable migration tests cover `MODEL_CLI_CLAUDE_BIN` unset with no executable discoverable on `PATH` (fatal configuration error), explicitly empty or whitespace-only (fatal configuration error), executable discovery through `PATH`, and rejection of Windows `.cmd` and `.bat` shims.
8. Deprecated-variable warnings are verified end to end from configuration warnings through startup/status reporting, including when both old and new variables are supplied.
9. Unsupported providers fail clearly without fallback.
10. Identical model strings cannot cause a provider switch; a valid but nonexistent model identifier is handled as a validation error by the selected provider adapter, never by switching providers.
11. The Claude adapter preserves the current `ANTHROPIC_` and `CLAUDE_CODE_` environment-variable prefix keeps, while the common child-environment scrubber remains deny-by-default.
12. Persisted job compatibility and fail-closed handling of unknown providers are tested.
13. The default jobs directory retains the existing `claude-research-bridge` storage anchor during the compatibility period; tests verify the resolved path before and after the rename on each supported platform and verify that an explicitly configured `MODEL_CLI_JOBS_DIR` is respected.
14. Existing Claude behavior and security controls remain intact.
15. Package contents and release artifacts are inspected.
16. Documentation accurately distinguishes implemented, enabled, and verified providers.
17. Acceptance evidence records the interpreter path, interpreter version, exact commands, and results for clean-environment checks.
18. The first `model-cli-mcp` artifact has an explicit version decision; release notes enumerate renamed interfaces and alias lifetimes.
19. Protected repositories and release bundles remain untouched.

## 10. Change control

Make small, reviewable changes. Before each implementation step, identify scope, affected files, risks, and tests. Afterward, inspect the diff and results before proceeding.

This contract does not authorize remote pushes, publishing, protected-path modifications, or real provider jobs.

## 11. Repository standards follow-up

After the first provider-neutral build, establish proportionate repository standards for formatting, linting, type checking where useful, tests, security review, documentation, packaging, and Git change control. Introduce tools only when they provide a clear maintenance or safety benefit.

## 12. Open decisions

The following decisions remain open and must be resolved before the corresponding implementation or release:

1. Whether the viewer remains a separately installed command or is packaged differently.
2. The provider-specific capability and permission contracts for Codex and Gemini.
3. The order of Codex and Gemini implementation.
4. Whether and when legacy namespace compatibility can be retired after legacy jobs and integrations no longer require it.

The following are settled contract decisions, not open questions: one distribution carries both new and temporary legacy entry points; compatibility imports use thin shims/re-exports where feasible; ordinary new/legacy variable pairs prefer the new variable with a visible warning; security-sensitive conflicting explicit values fail configuration; and the compatibility period lasts at least one release cycle from the first release containing the new interfaces. The exact removal release still requires a separate explicit decision and release notes.
