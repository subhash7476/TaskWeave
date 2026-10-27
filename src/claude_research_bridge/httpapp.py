"""Streamable HTTP transport: bearer-token middleware, startup guards, uvicorn runner."""

from __future__ import annotations

import hmac
import ipaddress
import json

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

MIN_TOKEN_LENGTH = 16


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def validate_http_settings(host: str, token: str | None) -> list[str]:
    """Return a list of problems that must stop an HTTP server from starting."""
    problems: list[str] = []
    if not token:
        where = "" if is_loopback(host) else f" (binding to non-loopback host {host!r} makes this critical)"
        problems.append(
            "CLAUDE_BRIDGE_AUTH_TOKEN is required for --transport http" + where
            + ". Generate one, e.g.: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
        )
    elif len(token) < MIN_TOKEN_LENGTH:
        problems.append(f"CLAUDE_BRIDGE_AUTH_TOKEN must be at least {MIN_TOKEN_LENGTH} characters.")
    return problems


class BearerAuthMiddleware:
    """Pure-ASGI middleware requiring `Authorization: Bearer <token>` on every HTTP request."""

    def __init__(self, app, token: str):
        if not token:
            raise ValueError("token must not be empty")
        self.app = app
        self._token = token.encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan etc.
            await self.app(scope, receive, send)
            return
        supplied = b""
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                scheme, _, rest = value.partition(b" ")
                if scheme.lower() == b"bearer":
                    supplied = rest.strip()
                break
        # compare_digest on every request, including empty input, so timing does not reveal length-0 shortcuts
        if not hmac.compare_digest(supplied, self._token):
            body = json.dumps({"error": "unauthorized"}).encode()
            await send({
                "type": "http.response.start", "status": 401,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                            (b"www-authenticate", b"Bearer")],
            })
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def no_rebinding_protection() -> TransportSecuritySettings:
    """Host-header allow-listing is disabled: requests already need the bearer token, which a
    DNS-rebinding page cannot supply, and tunnels/proxies present arbitrary Host headers."""
    return TransportSecuritySettings(enable_dns_rebinding_protection=False)


def build_http_app(mcp: FastMCP, token: str):
    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuthMiddleware, token=token)
    return app


def serve(mcp: FastMCP, host: str, port: int, token: str) -> None:
    import uvicorn

    uvicorn.run(build_http_app(mcp, token), host=host, port=port, log_level="warning")
