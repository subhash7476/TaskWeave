# Provider foundation

TaskWeave currently enables one provider, **Claude Code**. The provider layer is
an additive foundation for later Codex and Gemini adapters; it does not change the
existing Claude flags, environment scrubbing, permission modes, job fields, or
stored jobs.

## Contract

A provider adapter owns:

- provider identity and capability discovery;
- executable/version readiness;
- validation of model and provider-specific options;
- safe argv and child-environment construction;
- parsing provider stdout into a normalized report/usage envelope.

`JobManager` continues to own queuing, concurrency, persistence, restart
recovery, timeouts, cancellation, process-tree termination, output limits,
attachments, artifacts, and result retrieval. Provider-normalized session IDs
are stored as provider-neutral `session_id`; Claude keeps the legacy
`claude_session_id` alias as well.

```text
MCP request
  -> JobManager validation (mode, prompt, limits, attachment bytes)
  -> ProviderRegistry -> ClaudeProvider.validate()
  -> ClaudeProvider.build_launch() -> generic runner.spawn()
  -> ClaudeProvider.parse_output() -> JobManager finalization
```

## Current capability schema

`list_providers` returns the provider descriptor, implemented capabilities, and
status. Capabilities are intentionally conservative: they describe what this
release implements and tests, not everything the upstream CLI documents.

Current Claude capabilities:

- text input: yes
- attachments: validation/staging foundation exists, but **not enabled** for
  Claude in this release; attachment requests are rejected before job creation
- direct image input: no
- document/PDF input: no
- direct video input: no
- artifact output: yes, text files only. Claude returns each requested file inline in
  its report between `<taskweave-artifact filename="...">` and `</taskweave-artifact>`
  lines; after the run the server saves it under the job-local `artifacts/` directory
  (see "Files Claude returns" in the README). Claude itself never writes there.
- artifact retrieval: yes (report plus files already staged under the job-local `artifacts/` directory)
- permission modes: `read_only`, `read_write`, `full_repository`

Provider/model selection and provider-specific options are additive. Existing
clients that omit `provider` continue to use Claude. Jobs without provider
metadata (or with an empty value) are treated as Claude jobs for backward
compatibility. A recovered job with an unknown, non-empty provider is failed
with `unknown_provider_after_restart`; its output is never parsed as Claude.

Model values are validated before job creation (non-empty, at most 200
characters, no leading/trailing whitespace, no control characters). Claude
rejects any non-empty `provider_options`; an empty object is accepted.

The operator's model policy (`TASKWEAVE_MODELS`, `TASKWEAVE_DEFAULT_MODEL`,
`TASKWEAVE_EFFORTS`, `TASKWEAVE_DEFAULT_EFFORT`, `TASKWEAVE_MAX_COST_USD`,
`TASKWEAVE_FALLBACK_MODEL`, or the same fields in a settings profile) is applied
by the job manager before the provider sees the request: a `model` or `effort`
outside the allowed lists is rejected, and defaults fill in what the client did
not choose. `list_providers` reports the result under `job_choices`. The Claude
adapter passes the values as `--model`, `--effort`, `--max-budget-usd` and
`--fallback-model`.

## Planned sequence

1. Artifact retrieval (this batch).
2. Safe attachment staging (this batch).
3. Verified Claude image/PDF support.
4. Codex adapter and verified image input.
5. Gemini adapter and verified image/PDF input.
6. Diagram/chart artifact workflows.
7. Video frame extraction only if a real need justifies it.

## Safety boundaries

- Attachments are accepted as base64 bytes only; client filesystem paths are
  rejected. Canonical bytes live under the job directory.
- Only text/Markdown/CSV/PDF/PNG/JPEG/WebP/GIF are accepted, with signature
  validation and strict size/count limits.
- No provider-visible workspace copies are created in this batch.
- Only `jobs_dir/<job_id>/artifacts/` and the report are scanned for artifacts.
  Files a provider writes elsewhere in the workspace are not copied into the
  artifact directory in this batch.
- Symlinks and Windows junctions are rejected at the `artifacts/` directory and
  during the walk. The scanner never hashes or retrieves a path that resolves
  outside the job-local artifact directory.
- Artifact retrieval never exposes absolute host paths. The response budget
  (`TASKWEAVE_MAX_INLINE_ARTIFACT_RESPONSE_BYTES`) bounds the actual
  returned JSON, including Base64 expansion and metadata. Artifacts over the raw
  or response limit return the `too_large` shape with `content: null`; they are
  not silently truncated. There is no HTTP download endpoint in this batch.
- HTML, XHTML and SVG are returned as inert plain text or download-only Base64
  with `trusted_renderable: false` and an explicit message; the server does not
  render them. This does not make the content safe.
- CSV bytes are never modified. Risk detection conservatively checks comma-,
  semicolon- and tab-delimited forms; when a cell begins with a spreadsheet
  formula prefix, the response sets `csv_formula_risk: true` and warns the
  client to neutralize the file before opening it in a spreadsheet. This is a
  warning, not sanitization.
- Text artifact retrieval applies best-effort redaction to the returned text and
  sets `redacted` accordingly. Base64 retrieval returns the original artifact
  bytes encoded as Base64 and does not apply text redaction to the payload.
  CSV formula-risk metadata is advisory detection, not sanitization. Consumers
  must treat all retrieved artifacts as untrusted content.
- Report text returned through MCP is best-effort redacted. Redaction is not a
  guarantee that arbitrary secrets are removed.
