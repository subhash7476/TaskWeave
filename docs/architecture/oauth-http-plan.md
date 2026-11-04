# OAuth for the HTTP transport (design note)

**Status:** design only, nothing built (review item 5.6, 2026-11-03). It is the route the 2.6 decision named for remote and cross-platform reach while the Windows tunnel path stays frozen. Owner decisions are listed at the end.

## Why

Today the HTTP transport accepts one static bearer token (`TASKWEAVE_AUTH_TOKEN`). That suits one operator and clients that let you set a header: scripts, the Docker image, and the OpenAI tunnel client, which adds its own key. It does not suit the clients that reach a remote MCP server by URL alone, which is where most new users are:

- ChatGPT connectors on any operating system (today TaskWeave reaches ChatGPT only through the tunnel client, verified on Windows);
- Claude's own custom connectors (claude.ai, Claude Desktop, the mobile apps);
- hosted agents and other MCP clients that follow the MCP authorization specification.

These clients speak OAuth 2.1 as the MCP specification describes it. Without it, a public TaskWeave URL could only be unauthenticated, which TaskWeave refuses, or protected by a header the client cannot send.

## What the MCP specification asks (version 2025-11-25)

Read from the specification's source (`docs/specification/2025-11-25/basic/authorization.mdx` in the `modelcontextprotocol` repository) on 2026-11-03:

- The MCP server is an OAuth 2.1 **resource server**. It **must** publish Protected Resource Metadata (RFC 9728) naming its authorization server, and answer an unauthenticated request with `401` and a `WWW-Authenticate` header that points to that metadata.
- The client discovers the **authorization server** from its metadata (RFC 8414 or OpenID Connect discovery), **must** use PKCE (and refuses an authorization server whose metadata lacks `code_challenge_methods_supported`), and **must** send the `resource` parameter (RFC 8707) with the server's canonical URI.
- The server **must** accept only tokens issued for it as the audience, answer invalid or expired tokens with `401`, and **must not** pass tokens on to anything else.
- Client registration, in the client's order of preference: a pre-registered client; **Client ID Metadata Documents** (the client ID is an HTTPS URL; the authorization server advertises `client_id_metadata_document_supported`); **Dynamic Client Registration** (RFC 7591), kept for compatibility.
- Scopes: the client asks for the scopes in the `401` challenge, or else all of `scopes_supported`; a `403` with `insufficient_scope` asks for more (step-up).

The pinned MCP SDK (1.30.0, `mcp>=1.28,<2`) already has the resource-server half: `FastMCP(token_verifier=..., auth=AuthSettings(issuer_url=..., resource_server_url=..., required_scopes=[...], validate_token_resource=True))` serves `/.well-known/oauth-protected-resource`, adds the `WWW-Authenticate` challenge and checks scopes and the token's resource. PyJWT 2.15 and cryptography are already in `constraints.txt` (the SDK needs them), so validating signed tokens needs no new dependency.

## Options for the authorization server

**A. An identity provider the operator already has (recommended first).** Auth0, Okta, Microsoft Entra ID, Keycloak, Google, or any provider whose metadata advertises PKCE and which can bind tokens to an audience. TaskWeave implements only a `TokenVerifier`:

- fetch the provider's metadata and signing keys (JWKS) from the configured issuer over HTTPS, with timeouts and a cache;
- check the signature, `iss`, `exp` and `nbf` (with a small clock allowance), the audience or resource against TaskWeave's canonical URL, and the scopes;
- require the caller to be on an allow-list (subjects, or a group claim), because a provider tenant may let anyone in it sign in.

Smallest attack surface: TaskWeave never sees a password, never stores a refresh token and never runs a login page. The cost is that the operator needs a provider account and one application registration, and the provider must support the registration method the client uses.

**B. A built-in single-user authorization server (later, separate review).** The SDK's `auth_server_provider` lets TaskWeave run the authorization, token and registration endpoints itself, with consent approved by a one-time code shown in the control center. It suits a single person without a provider, but it makes TaskWeave responsible for login security on the internet (guessing, CSRF, token storage and rotation, revocation). Not before A has shipped and been used.

**Keep the static token** for header-capable clients. One setting picks the mode, so a server is never accidentally open in both.

## Settings (proposed)

| Setting | Meaning |
|---|---|
| `TASKWEAVE_HTTP_AUTH` | `token` (default, today's behaviour) or `oauth`. |
| `TASKWEAVE_OAUTH_ISSUER` | The provider's issuer URL (HTTPS). Metadata and keys are discovered from it. |
| `TASKWEAVE_OAUTH_RESOURCE` | TaskWeave's public canonical URL, for example `https://taskweave.example.com/mcp`. Configured, never derived from request headers. |
| `TASKWEAVE_OAUTH_AUDIENCE` | The `aud` value tokens must carry, when the provider uses an API identifier instead of the resource URL. Default: the resource. |
| `TASKWEAVE_OAUTH_ALLOWED_SUBJECTS`, `TASKWEAVE_OAUTH_ALLOWED_GROUPS` (+ `TASKWEAVE_OAUTH_GROUP_CLAIM`) | Who may call. At least one is required: start-up refuses an OAuth server that anyone in the tenant could use. |
| `TASKWEAVE_OAUTH_SCOPES` | The scope names (defaults below). |

Start-up guards, in the style of `httpapp.validate_http_settings`: HTTPS issuer and resource; the resource ends with the streamable path; an allow-list is set; the issuer's metadata is reachable and advertises PKCE (a warning, not a stop, so a provider outage does not block start-up; tokens then fail closed). `taskweave doctor` gets the same checks.

## Scopes and permission modes

| Scope | Highest mode for that caller |
|---|---|
| `taskweave:read` | `read_only` |
| `taskweave:write` | `read_write` |
| `taskweave:repo` | `full_repository` |

A job's mode stays capped by the server ceiling and the folder's limit; the token can only lower it. `scopes_supported` lists only `taskweave:read`, so clients ask for the least by default; a request for a broader mode answers `403 insufficient_scope` with the scope it needs (step-up), never a silent downgrade.

## Identity in jobs

Each job records the caller as a salted hash of `issuer` and `sub` (`caller` in `metadata.json`), never an e-mail address or a name. This is the hook [team mode](team-mode-plan.md) builds on; on its own it changes no behaviour.

## Deployment shape

TaskWeave keeps listening on `127.0.0.1`. A TLS reverse proxy or tunnel publishes it: Caddy or nginx with a certificate, Cloudflare Tunnel, Tailscale Funnel, or ngrok. DNS-rebinding protection stays as today (`no_rebinding_protection`): every request needs a valid token, which a rebinding page cannot get. The Docker image (`docs/docker.md`) is the recommended way to run a public server, with the read-only ceiling and the spending limits it already sets.

## ChatGPT on macOS and Linux

The documented ChatGPT path uses OpenAI's tunnel client, verified on Windows only and frozen (2.6). With OAuth, ChatGPT on any operating system connects the same way as any remote MCP client: TaskWeave's HTTP server on the user's machine or a server, published at an HTTPS URL, added as a connector with OAuth.

To verify against OpenAI's current documentation before the first PR (it could not be read from this environment):

- which registration methods ChatGPT's connector uses today (Client ID Metadata Documents, Dynamic Client Registration, or a client ID and secret typed into the connector form), and its redirect URI;
- whether it sends the `resource` parameter, and which scopes it asks for;
- which plans and workspace roles may add a custom connector, and whether a workspace admin must approve it;
- how it shows a `403 insufficient_scope` step-up.

The answers decide which providers the guide can recommend: a provider that supports only pre-registration works only if ChatGPT lets the user type a client ID.

## Threats and answers

| Threat | Answer |
|---|---|
| A token issued for another service is replayed here | Audience or resource check (`validate_token_resource`); issuer pinned by the operator. |
| Anyone in the provider tenant signs in | Mandatory allow-list of subjects or groups. |
| The signing-key fetch is abused (SSRF) or slow | Issuer fixed in settings, HTTPS only, timeouts, cached keys, no redirects to other hosts. |
| Tokens leak through logs or jobs | `Authorization` never logged; the token is never put in a job's environment (the child environment filter already drops `*_TOKEN`) or passed to Claude Code. |
| A remote caller asks for `full_repository` | Server ceiling `read_only` by default; `taskweave:repo` scope needed on top. |
| A flood of jobs | The existing queue cap, concurrency limit, cost cap and budgets; per-caller limits come with team mode. |
| Prompt injection through a remote prompt | Unchanged from today: modes are enforced by the server and the CLI flags, not the prompt. |

## Plan

1. **Verifier.** `TASKWEAVE_HTTP_AUTH=oauth`, the settings and guards, the SDK's protected-resource metadata and challenge, a JWT verifier with key caching, the allow-list, and `doctor` checks. Tests use a local test authorization server: an RSA key made in the test, JWKS and metadata served by a stub on loopback, tokens signed per case (good, wrong audience, expired, wrong issuer, unknown key, not on the allow-list, missing scope). No network.
2. **Scopes and identity.** Scope-to-mode capping with step-up, the `caller` hash in metadata, and the control center showing it.
3. **Guide and release check.** A guide "Connect from anywhere with OAuth" with recipes for two providers, the README and the Docker page, and a release verification step: ChatGPT on macOS through a public URL, and a Claude custom connector.
4. **Later:** option B, after its own security review.

## Owner decisions

- Which provider to document first (a free tier matters for individuals; Entra ID or Okta for companies).
- Whether a server may accept the static token and OAuth at the same time (proposed: no).
- Whether option B is wanted at all.
