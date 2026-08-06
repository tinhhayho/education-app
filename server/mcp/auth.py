"""Who the assistant is. One bearer token, resolved once, before any tool runs.

**Which door shipped, and why.** The SDK can verify bearer tokens itself, through `AuthSettings`
plus a `TokenVerifier`. This server does not use it, for two reasons that are both about what would
happen on the wire rather than about taste.

  * `AuthSettings` is OAuth. It requires an `issuer_url` naming an authorisation server, and it
    publishes `/.well-known/oauth-protected-resource` telling every client to go there and
    negotiate. There is no such server here and there is not going to be one: a token is a string a
    person mints on their own `/me` page and pastes into a config file. Advertising a discovery
    endpoint that points at nothing would send a well-behaved agent into a handshake that 404s, and
    the sentence it printed afterwards would be about OAuth metadata rather than about the token
    somebody forgot to paste.
  * The SDK's own bearer check is Starlette middleware on the Starlette app that
    `streamable_http_app()` builds. This server does not serve that app — it takes its route onto
    the main FastAPI app so that `/mcp` is on the same port as everything else — and app-level
    middleware does not survive that. Auth that silently stops applying when a route is moved is
    not auth.

So the door is thirty lines of ASGI, wrapped around the mounted transport, and it resolves a token
into exactly the `Principal` the web UI and the JSON API resolve it into — `auth.lookup_token`, one
implementation, one answer to "is this token still good". A tool reads `current_principal_mcp()`.

The contextvar is how the principal reaches a tool, and it is the SDK's own pattern rather than an
invention: `mcp.server.auth.middleware.auth_context` does the same thing for the OAuth door. The
transport starts the session in a task spawned from inside this call, and a task inherits the
context it was created in, so a tool three frames down sees what was set here.
"""
from __future__ import annotations

import contextvars
import json
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from .. import audit, auth as server_auth, errors, services
from ..auth import Principal

# Set for the length of one MCP request, by the middleware below, and read by every tool.
#
# The Ctx travels with it rather than being a module global: an app carries its own database
# connection and its own loaded copy of week.py, and two of them in one process — which is what a
# test suite is — must not be able to see each other's.
_CURRENT: contextvars.ContextVar[tuple[Principal, services.Ctx] | None] = contextvars.ContextVar(
    "wr_mcp_principal", default=None
)


class NotAuthenticated(RuntimeError):
    """No usable bearer token on this call. Only raised where there is no request to answer."""


def current_principal_mcp() -> Principal:
    """The signed-in caller of the tool being run. Raises if there is none.

    Nothing reaches a tool without passing the middleware below, so the raise is a bug in this
    package rather than a refusal a caller can provoke: an unauthenticated request is answered with
    401 before the transport is even asked to parse it.
    """
    current = _CURRENT.get()
    if current is None:
        raise NotAuthenticated("no MCP principal in this context")
    return current[0]


def current_ctx() -> services.Ctx:
    """The service seam this call belongs to. Same lifetime and same reason as the principal."""
    current = _CURRENT.get()
    if current is None:
        raise NotAuthenticated("no MCP context in this context")
    return current[1]


class BearerPrincipal:
    """Resolve `Authorization: Bearer` into a Principal, or answer 401 and stop.

    Refused BEFORE the transport sees the body, which is the whole point of putting it here: a bad
    token must not get as far as a JSON-RPC parse, a session, or a tool. The refusal is
    `errors.not_authenticated()` — the same sentence the web UI and the API give, naming both
    doors — as a JSON body, because the caller here is a program.
    """

    def __init__(self, app: ASGIApp, ctx: services.Ctx) -> None:
        self.app = app
        self.ctx = ctx

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        principal = self._principal(scope)
        if principal is None:
            await _refuse(errors.not_authenticated(), send)
            return

        token = _CURRENT.set((principal, self.ctx))
        try:
            await self.app(scope, receive, send)
        finally:
            _CURRENT.reset(token)

    def _principal(self, scope: Scope) -> Principal | None:
        """The bearer token on this request, resolved. Cookies are deliberately not read.

        A browser session is ambient authority: it travels on every request a page can cause, and
        `/mcp` is a POST endpoint that a page on another origin can reach. The API and this surface
        take the credential the caller chose to send, and nothing else.
        """
        header = ""
        for key, value in scope.get("headers", ()):
            if key == b"authorization":
                header = value.decode("latin-1")
                break
        scheme, _, secret = header.partition(" ")
        if scheme.lower() != "bearer" or not secret.strip():
            return None
        user = server_auth.lookup_token(self.ctx.conn, secret.strip())
        if user is None:
            return None
        return Principal(
            id=int(user["id"]),
            username=str(user["username"]),
            display_name=str(user["display_name"] or ""),
            role=str(user["role"]),
            via=audit.VIA_TOKEN,
        )


async def _refuse(exc: errors.WrError, send: Send) -> None:
    """The one refusal this file makes, in errors.py's words and at errors.py's status.

    `ensure_ascii=False`, which is not a detail. Starlette's `JSONResponse` — every refusal the web
    UI and the JSON API make — renders with it off, so their em dash goes out as one UTF-8
    character. Left at the default, this door would escape the same sentence to `\\u2014` and the
    two doors would say the same thing in different bytes. It shows: the stdio bridge quotes the
    body of a failed call into the JSON-RPC error it synthesises, verbatim and without parsing it,
    because it is a pipe and not a client — so `\\u2014` is what an assistant reads back to somebody
    whose token was wrong, which is the first sentence this system ever says to them.
    """
    body: dict[str, Any] = {"error": exc.code, "message": exc.text}
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": exc.http_status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode("ascii")),
            # RFC 9110: a 401 says how to authenticate. `Bearer` and nothing else — no realm, no
            # metadata URL, because there is no authorisation server to send anybody to.
            (b"www-authenticate", b"Bearer"),
        ],
    })
    await send({"type": "http.response.body", "body": payload})
