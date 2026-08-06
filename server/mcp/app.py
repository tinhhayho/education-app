"""The MCP server instance, and how it gets onto the same port as everything else.

`/mcp` is a route on the main FastAPI application, not a second app on a second port. One process,
one address, one token: the colleague who pasted `http://weekly.lan:8383` into a browser pastes the
same host into an agent's config, and the bearer token they made on their own `/me` page works in
both places.

Two things about the SDK are load-bearing here, and both are the kind of thing that fails on the
first request rather than at startup if they are got wrong.

  * **The transport has a lifespan and mounting does not run it.** `streamable_http_app()` returns a
    Starlette app whose lifespan is `session_manager.run()`; a Starlette app that is mounted, or
    whose routes are lifted out of it as they are here, never has its lifespan entered, and the
    first POST fails with "Task group is not initialized". So `mount_mcp` hands back an async
    context manager and the main app's lifespan enters it. That is also what makes the sessions
    stop when the process is asked to stop, instead of leaking into shutdown.
  * **DNS-rebinding protection is on, and its default guest list is localhost.** Agents connect by
    whatever LAN address their owner typed, and a Host header that is not on the list is refused
    with a 421 before any tool runs. `cfg.allowed_hosts` is that list; `config.py` derives it from
    the bind address, the port and `base_url` when nobody has written one down.

The route is appended to the main app rather than mounted under a prefix because `/mcp` is one
exact path: a `Mount` matches a prefix and would answer `/mcp/anything`, and a request to `/mcp`
itself would take a 307 redirect that a POST does not survive intact.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route

from .. import __version__, services

MCP_PATH = "/mcp"

# What a client reads before it calls anything. Deliberately short: the doctrine in full is
# `whoami()`'s `capabilities`, and the laws are `wr://laws`. This is the sentence that tells an
# assistant which of those to read.
INSTRUCTIONS = (
    "One engineer's weekly report, in week.py's format. Call whoami() first: it names you, the "
    "week you are in, and what this surface will and will not do. You write ONE report — the "
    "report of the person whose token you hold — and saving is filing: there is no submit step "
    "and the week locks by itself when it ends. Read wr://laws before the first write; the first "
    "law is that `did` and `effort` describe ONE week and are never carried forward."
)

SERVER: MCPServer = MCPServer(
    name="weekly-report",
    title="Weekly report",
    description="Read and write one engineer's weekly report, in week.py's own format.",
    instructions=INSTRUCTIONS,
    version=__version__,
    # A tool registered twice would be a rename that did not land, and two answers to one name.
    warn_on_duplicate_tools=True,
    warn_on_duplicate_resources=True,
    warn_on_duplicate_prompts=True,
)


def mount_mcp(app: FastAPI, ctx: services.Ctx):
    """Put `/mcp` on `app` and hand back the context manager its lifespan must enter.

    Called from the main app's lifespan, because `ctx` does not exist before then: it carries the
    database connection and the loaded copy of week.py, and both are opened at startup. Routes may
    be added there safely — nothing is served until the lifespan has yielded.

    The session manager is captured as a local and the returned context manager closes over THAT
    object rather than over `SERVER.session_manager`. `streamable_http_app()` replaces the
    instance every time it is called, and a process that built two applications — which is what a
    test suite is — must not have the second one's mount shut the first one's manager down.
    """
    # Importing these is what registers them: the decorators run at import time. Imported here and
    # not at the top of the file because they import `SERVER` from this module, and a module cannot
    # be halfway through its own import when they do.
    from . import prompts, resources, tools  # noqa: F401  (registration by import)
    from .auth import BearerPrincipal

    http_app = SERVER.streamable_http_app(
        streamable_http_path=MCP_PATH,
        # One request, one transport, no session state to keep in step across a restart. An agent
        # that reconnects after this server was upgraded gets a working call rather than a dead
        # session id, and there is nothing here that needs to remember anything between calls: the
        # record is the files.
        stateless_http=True,
        # A plain JSON body rather than an event stream. Nothing on this surface streams — every
        # tool answers in one piece — and a JSON response is what the stdlib bridge, curl and a
        # log all read without ceremony.
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(ctx.cfg.allowed_hosts),
            # Our own origins, and only ours. A browser page elsewhere sends an Origin this list
            # does not have and is refused; an agent sends none at all, which is allowed. Nothing
            # is gained by a page on this origin calling /mcp — the door reads bearer tokens and
            # never cookies — but a 421 for our own address would be a puzzle with no message.
            allowed_origins=[
                f"{scheme}://{host}"
                for host in ctx.cfg.allowed_hosts
                for scheme in ("http", "https")
            ],
        ),
    )
    manager = SERVER.session_manager

    # The transport's own ASGI app, out of the Starlette app the SDK just built, wrapped in the one
    # door this surface has. Taken by path rather than by position so a future SDK that adds a
    # route ahead of it does not silently hand us the wrong one.
    inner = next(r.app for r in http_app.routes if isinstance(r, Route) and r.path == MCP_PATH)
    app.router.routes.append(
        Route(MCP_PATH, endpoint=BearerPrincipal(inner, ctx), name="mcp")
    )

    @asynccontextmanager
    async def running() -> AsyncIterator[None]:
        await _check_registry(tools.TOOL_NAMES, resources, prompts.PROMPT_NAMES)
        async with manager.run():
            app.state.mcp_running = True
            try:
                yield
            finally:
                app.state.mcp_running = False

    return running()


async def _check_registry(tool_names, resource_module, prompt_names) -> None:
    """Fail at startup if what is registered is not what those modules say they registered.

    Cheap, and it catches the one mistake this arrangement invites: a tool renamed in `tools.py`
    without its name being changed in `TOOL_NAMES`, or a resource whose decorator was edited and
    whose URI list was not. Both would otherwise be found by an assistant, at a person's desk, on
    a Friday.
    """
    have_tools = sorted(t.name for t in await SERVER.list_tools())
    if have_tools != sorted(tool_names):
        raise RuntimeError(f"MCP tools registered {have_tools}, expected {sorted(tool_names)}")
    have_resources = sorted(str(r.uri) for r in await SERVER.list_resources())
    if have_resources != sorted(resource_module.RESOURCE_URIS):
        raise RuntimeError(
            f"MCP resources registered {have_resources}, "
            f"expected {sorted(resource_module.RESOURCE_URIS)}"
        )
    have_templates = sorted(t.uri_template for t in await SERVER.list_resource_templates())
    if have_templates != [resource_module.PLAYBOOK_TEMPLATE]:
        raise RuntimeError(
            f"MCP resource templates registered {have_templates}, "
            f"expected {[resource_module.PLAYBOOK_TEMPLATE]}"
        )
    have_prompts = sorted(p.name for p in await SERVER.list_prompts())
    if have_prompts != sorted(prompt_names):
        raise RuntimeError(f"MCP prompts registered {have_prompts}, expected {sorted(prompt_names)}")


def mcp_running(app: FastAPI) -> bool:
    """Is the session manager up? What `/healthz` reports as `mcp`.

    True exactly while the lifespan is inside `session_manager.run()`, which is the only state in
    which a tool call can be served. A process that is running and cannot answer `/mcp` is a
    process an operator wants to see the difference on.
    """
    return bool(getattr(app.state, "mcp_running", False))
