# TaskWeave Configuration Inventory

**Status:** Draft for review
**Source of truth:** Current `src/claude_research_bridge/config.py` and `.env.example`
**Purpose:** Establish an evidence-based migration map before application-code changes.

## 1. Scope and interpretation

The current configuration module defines 27 distinct environment-variable names: 26 `CLAUDE_BRIDGE_*` names and `CLAUDE_BIN`.

This inventory distinguishes:
- **Current name:** the variable accepted by the current implementation.
- **Target name:** the proposed provider-neutral name, not yet implemented.
- **Default and validation:** current behavior as read from `config.py`.
- **Migration rule:** the proposed behavior that must be implemented and tested.

The current implementation remains the authority for existing behavior. This document does not claim that target names or migration behavior are already supported.

## 2. Target naming and precedence

Shared configuration variables should use the `MODEL_CLI_` prefix. The Claude executable variable becomes `MODEL_CLI_CLAUDE_BIN`. Provider selection uses `MODEL_CLI_PROVIDER`; provider-specific executables use separate variables.

For ordinary legacy/new pairs:
- The new variable wins when both names are supplied.
- Any use of a legacy variable produces a visible deprecation warning, including when the new variable is also supplied.
- Warnings must not expose secret values.

For security-sensitive settings:
- Conflicting explicitly supplied old and new values produce a configuration error.
- Equivalent values may be accepted with a visible deprecation warning.
- Do not silently choose a value when doing so could weaken authentication, permission limits, workspace restrictions, or another security control.

The existing `CLAUDE_BRIDGE_ALLOW_EDITS` alias is a special case described in section 4. A complete mapping and conflict test plan must be implemented before changing configuration behavior.

## 3. Current environment-variable inventory

| Current variable | Proposed target | Current default / behavior | Current validation and sensitivity |
|---|---|---|---|
| `CLAUDE_BRIDGE_WORKSPACE` | `MODEL_CLI_WORKSPACE` | Required | Must exist and be a directory; security-sensitive path boundary |
| `CLAUDE_BIN` | `MODEL_CLI_CLAUDE_BIN` | If unset, discover `claude` on `PATH`; failure to discover it is fatal during configuration loading | Explicit values are tried as file paths and then as `PATH` lookups; empty or whitespace-only values are fatal configuration errors; Windows `.cmd` and `.bat` shims are rejected |
| `CLAUDE_BRIDGE_PROVIDER` | `MODEL_CLI_PROVIDER` | `claude` | Only `claude` is currently accepted |
| `CLAUDE_BRIDGE_JOBS_DIR` | `MODEL_CLI_JOBS_DIR` | Per-user data directory plus `jobs` | Must not be an existing file; must remain outside the workspace |
| `CLAUDE_BRIDGE_MAX_CONCURRENT` | `MODEL_CLI_MAX_CONCURRENT` | `1` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_JOB_TIMEOUT_SECONDS` | `MODEL_CLI_JOB_TIMEOUT_SECONDS` | `1800` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_ALLOW_EDITS` | `MODEL_CLI_ALLOW_EDITS` (temporary deprecated alias) | `false` | Boolean; if the newer permission-mode variable is absent, true selects `read_write` |
| `CLAUDE_BRIDGE_MAX_PERMISSION_MODE` | `MODEL_CLI_MAX_PERMISSION_MODE` | `read_only` | Must be a supported permission mode; security-sensitive |
| `CLAUDE_BRIDGE_ALLOW_WEB` | `MODEL_CLI_ALLOW_WEB` | `false` | Boolean; affects available web capabilities |
| `CLAUDE_BRIDGE_PASS_ENV` | `MODEL_CLI_PASS_ENV` | Empty list | Comma-separated variable names; security-sensitive |
| `CLAUDE_BRIDGE_AUTH_TOKEN` | `MODEL_CLI_AUTH_TOKEN` | Unset | Secret; HTTP transport requires a token, although `load_config` itself does not enforce that requirement |
| `CLAUDE_BRIDGE_MAX_QUEUE` | `MODEL_CLI_MAX_QUEUE` | `20` | Integer, minimum `0` |
| `CLAUDE_BRIDGE_MAX_JOBS` | `MODEL_CLI_MAX_JOBS` | `200` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_RETENTION_DAYS` | `MODEL_CLI_RETENTION_DAYS` | `14` | Integer, minimum `0` |
| `CLAUDE_BRIDGE_MAX_PROMPT_CHARS` | `MODEL_CLI_MAX_PROMPT_CHARS` | `12000` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_RESULT_CHARS` | `MODEL_CLI_MAX_RESULT_CHARS` | `30000` | Integer, minimum `100` |
| `CLAUDE_BRIDGE_MAX_STDOUT_BYTES` | `MODEL_CLI_MAX_STDOUT_BYTES` | `10000000` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_STDERR_BYTES` | `MODEL_CLI_MAX_STDERR_BYTES` | `1000000` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_ARTIFACTS` | `MODEL_CLI_MAX_ARTIFACTS` | `50` | Integer, minimum `0` |
| `CLAUDE_BRIDGE_MAX_ARTIFACT_BYTES` | `MODEL_CLI_MAX_ARTIFACT_BYTES` | `25000000` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_TOTAL_ARTIFACT_BYTES` | `MODEL_CLI_MAX_TOTAL_ARTIFACT_BYTES` | `50000000` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_INLINE_ARTIFACT_BYTES` | `MODEL_CLI_MAX_INLINE_ARTIFACT_BYTES` | `1000000` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES` | `MODEL_CLI_MAX_INLINE_ARTIFACT_RESPONSE_BYTES` | `2000000` | Integer, minimum `1`; limits returned JSON response size |
| `CLAUDE_BRIDGE_MAX_ATTACHMENTS` | `MODEL_CLI_MAX_ATTACHMENTS` | `10` | Integer, minimum `0` |
| `CLAUDE_BRIDGE_MAX_ATTACHMENT_BYTES` | `MODEL_CLI_MAX_ATTACHMENT_BYTES` | `10485760` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_TOTAL_ATTACHMENT_BYTES` | `MODEL_CLI_MAX_TOTAL_ATTACHMENT_BYTES` | `26214400` | Integer, minimum `1` |
| `CLAUDE_BRIDGE_MAX_ATTACHMENT_FILENAME_CHARS` | `MODEL_CLI_MAX_ATTACHMENT_FILENAME_CHARS` | `120` | Integer, minimum `1` |

The minimums above are current parser arguments. They are not a substitute for testing parsing behavior, boundary values, and invalid inputs.

## 4. Special migration cases

### 4.1 Deprecated permission alias

Current behavior: `CLAUDE_BRIDGE_ALLOW_EDITS` is a deprecated alias. When `CLAUDE_BRIDGE_MAX_PERMISSION_MODE` is absent, the alias's boolean value determines whether the mode is `read_write` or `read_only`. If the current mode variable is present and valid, it currently takes precedence over the alias.

Target migration behavior (proposed; not a claim about current enforcement): treat every explicitly supplied setting among `MODEL_CLI_MAX_PERMISSION_MODE`, `CLAUDE_BRIDGE_MAX_PERMISSION_MODE`, `MODEL_CLI_ALLOW_EDITS`, and `CLAUDE_BRIDGE_ALLOW_EDITS` as a permission constraint. Convert valid mode settings to their effective modes and boolean aliases to `read_write` when true or `read_only` when false. If the supplied constraints produce more than one distinct effective mode, configuration must fail rather than silently selecting a value. Equivalent effective modes may be accepted, but any deprecated setting used must produce a visible deprecation warning, including when old and new settings are both supplied. Invalid values must produce a configuration error. Conflict diagnostics should identify contributing variable names and derived effective modes without exposing secret values.

The target migration should temporarily support both `CLAUDE_BRIDGE_ALLOW_EDITS` and `MODEL_CLI_ALLOW_EDITS` as deprecated aliases for compatibility. `MODEL_CLI_MAX_PERMISSION_MODE` is the preferred setting.

The migration must explicitly define and test:
- New setting only.
- Legacy setting only.
- Equivalent old and new settings.
- Conflicting old and new settings.
- Invalid mode values.
- Omitted values.
- Invalid boolean values.

Conflicts that could broaden permissions must fail rather than silently select a permissive mode. Do not assume the current implementation already enforces this new conflict policy.

### 4.2 Executable selection

`CLAUDE_BIN` currently accepts an explicit executable path or falls back to `claude` on `PATH`. On Windows, `.cmd` and `.bat` shims are rejected because launching through `cmd.exe` can truncate multiline prompts and introduce command-injection risk.

`MODEL_CLI_CLAUDE_BIN` should preserve the established Claude behavior. Codex and Gemini require separate executable discovery, validation, status reporting, and security verification before they are enabled.

A missing executable should be represented as unavailable or misconfigured in provider status where possible; it must not cause an unexpected application crash.

### 4.3 Provider selection

`CLAUDE_BRIDGE_PROVIDER` currently defaults to `claude` and rejects other values. Renaming the variable must not enable Codex or Gemini by itself. Unsupported providers must fail clearly without falling back to Claude.

### 4.4 Environment pass-through

`MODEL_CLI_PASS_ENV` is the proposed shared replacement for the current pass-through setting. It allows explicitly named environment variables to be forwarded under documented security rules.

The shared child environment must be controlled and deny-by-default. Provider adapters must declare narrow, provider-specific environment allowlists. These allowlists require individual security review and tests and must not bypass common secret-handling restrictions.

### 4.5 Application identity and default job storage

The current `APP_NAME` is `claude-research-bridge`. It is used both in configuration error text and by `default_jobs_dir()`, which constructs the default jobs directory from `platformdirs.user_data_dir(APP_NAME, appauthor=False)` plus `jobs`.

Renaming `APP_NAME` may change the default storage path for users who do not explicitly configure `CLAUDE_BRIDGE_JOBS_DIR`. Existing jobs could then appear to be missing even though their files remain on disk.

Migration rule:
- Preserve the existing default storage anchor during the compatibility period.
- Do not silently move job data as a side effect of renaming the Python package or distribution.
- Respect an explicitly configured jobs directory.
- Verify the exact platform-specific paths and existing lookup behavior before implementation.
- Any future storage migration must be a separately reviewed and tested change with operator guidance and a recovery plan.

The check that prevents the jobs directory from being inside the workspace is skipped while the workspace remains unresolved; the workspace validation error already reports that failure state.

## 5. Validation and error semantics

Current `_int` and `_bool` helpers collect validation problems. They may use a default as an internal fallback while collecting errors, but `load_config` raises a combined `ConfigError` if any problem exists. Invalid values therefore are not silently accepted as their defaults.

Migration tests must verify:
- Invalid integer and boolean values produce a combined configuration error.
- Values below and above accepted bounds behave as documented.
- Empty strings and whitespace-only values are handled intentionally. The current boolean parser treats an empty string as false; whitespace-only handling must be checked against `_get` and the helper implementation.
- Missing required values fail clearly.
- Error messages do not expose authentication tokens or other secrets.

### Error redaction hardening note

Current configuration errors can include raw invalid values for some settings. Although the authentication-token variable is not currently subjected to numeric or boolean validation, future configuration changes could accidentally echo secret-like values. Review whether values sourced from secret-like variable names should be redacted centrally. Treat this as a defense-in-depth item; do not claim a demonstrated authentication-token leak without evidence.

## 6. `.env.example` coverage

The current `.env.example` includes 21 of the 27 discovered variable names. These six are defined in `config.py` but absent from the example:

- `CLAUDE_BRIDGE_ALLOW_EDITS`
- `CLAUDE_BRIDGE_MAX_JOBS`
- `CLAUDE_BRIDGE_MAX_PROMPT_CHARS`
- `CLAUDE_BRIDGE_MAX_QUEUE`
- `CLAUDE_BRIDGE_MAX_RESULT_CHARS`
- `CLAUDE_BRIDGE_RETENTION_DAYS`

Their absence is not automatically a defect. When `.env.example` is updated as part of the migration:
- Include `MODEL_CLI_MAX_QUEUE` and `MODEL_CLI_MAX_RESULT_CHARS` because they affect observable operational behavior.
- Decide whether the other optional limits should be shown in a grouped optional-overrides section.
- If a deprecated alias is documented, label it clearly as deprecated.
- Keep the example aligned with the supported configuration and do not imply that unimplemented providers are enabled.

No `.env.example` change is authorized by this inventory creation step.

## 7. Required migration tests

Before configuration migration is accepted:

1. Compare every mapping against the source constants and tests.
2. Test new-only, legacy-only, equivalent dual-setting, and conflicting dual-setting cases as applicable.
3. Verify the security-sensitive conflict rule for workspace, authentication, permission mode, and environment pass-through settings.
4. Verify deprecation warnings appear whenever a legacy variable is used, including when the new variable wins.
5. Verify invalid integers and booleans produce combined configuration errors rather than silently accepting defaults.
6. Verify empty and whitespace-only values according to the documented parsing rules.
7. Verify secret redaction in errors, warnings, logs, and configuration representations.
8. Verify executable discovery, invalid paths, Windows shim rejection, and unavailable-provider status.
9. Verify existing default jobs-directory paths and explicitly configured jobs-directory behavior across the migration.
10. Verify `.env.example` documents the intended supported settings and labels deprecated aliases.
11. Record interpreter path, interpreter version, exact commands, and results for acceptance checks.

## 8. Change boundaries and status

This inventory is a planning document. It does not change application behavior, enable providers, move job data, modify `.env.example`, authorize real provider jobs, or authorize publishing.

The naming contract and this inventory must be reviewed together before application-code changes begin. Protected repositories and release bundles remain out of scope.