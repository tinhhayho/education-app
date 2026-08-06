"""The application factory. Everything the server is, assembled in one place from a Config."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path


from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__, audit, db, errors, services, weekfs, weekmod
from .config import Config
from .mcp import mount_mcp
from .routes import api, health, web

# On every response this server makes, whatever route produced it.
#
# `frame-ancestors 'self'` and `SAMEORIGIN` are one rule said twice, for browsers that read the CSP
# and browsers that only read the header: this UI is frames — `/me` puts `/report/{who}` in an
# iframe — so it says SAME ORIGIN rather than DENY, and our own frame keeps working while somebody
# else's page cannot put a signed-in person's report inside theirs and collect their clicks.
#
# `nosniff` matters here more than on most servers: `/report/{who}/file/{iso}` hands over a week
# file as text/plain, and a week file is somebody's prose. A browser that sniffed markup out of it
# would run it on this origin, with this session.
#
# And that is ALL. In particular there is no `script-src`: the page inside the frame is week.py's
# own document, which carries its own inline style and script, and a stricter policy would break
# the product to protect it. week.py is not modified for the server's convenience — law 12 — so
# the server does not set a header that would require it to be.
SECURITY_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'self'",
    "X-Frame-Options": "SAMEORIGIN",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class SecurityHeaders:
    """The four headers above, on every response, added as the response starts.

    Raw ASGI and not a `@app.middleware("http")` on purpose: this touches headers and must not go
    anywhere near a body. The report is served from a cache with an ETag and answers 304 with no
    body at all, the history zip streams, and a middleware that re-wrapped either of those to add a
    header would be paying for something it does not need and risking something it must not break.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, with_headers)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup and shutdown.

    The data directory and the database are opened in create_app rather than here, because opening
    them can fail and `python -m server` has to fail on that BEFORE uvicorn binds the port — a port
    that answers is how a monitor decides the old instance was replaced. What is left here is what
    only makes sense once the process really is starting: loading the data directory's week.py, and
    writing down that this process started.

    The MCP surface is started here and nowhere else. Its transport keeps a task group of its own —
    the SDK's session manager — and a Starlette app that is mounted, or whose route is lifted onto
    this one as `mount_mcp` does, never has its own lifespan entered: the first tool call would fail
    with "Task group is not initialized". So this lifespan enters it, and leaves it on the way out,
    which is also what stops a session leaking past shutdown. `/mcp` needs `ctx`, so the mount
    happens after it is built and before anything is served.

    Whatever is added must still leave the process able to start with an empty data directory,
    because that is what a new team has on day one.
    """
    app.state.week = weekmod.load(app.state.boot)
    # The seam every operation goes through — see services.py. Built here and not per request:
    # `week` is the imported copy of week.py and there is one of it, and the write locks only mean
    # anything while everybody is holding the same ones.
    app.state.ctx = services.Ctx(
        cfg=app.state.cfg, boot=app.state.boot, conn=app.state.db, week=app.state.week
    )

    # Two rows, in the order the events happened: the copy of week.py was replaced (if it was)
    # while the directory was being opened, and then this process came up. Both are via='system' —
    # nobody asked for either, the server did them because it started.
    audit.record_weekpy_sync(app.state.db, app.state.boot)
    audit.record(
        app.state.db, None, audit.VIA_SYSTEM, audit.SERVER_START,
        subject=str(app.state.cfg.data_dir),
        detail={
            "version": __version__,
            "pid": os.getpid(),
            "instance_id": db.instance_id(app.state.db),
            "weekpy_sha": app.state.boot.weekpy_sha,
            "timezone": app.state.cfg.timezone,
        },
    )
    async with mount_mcp(app, app.state.ctx):
        try:
            yield
        finally:
            # Only when this app opened them itself. When `python -m server` passed a Bootstrap in,
            # the lock belongs to the process and is held until it exits.
            app.state.db.close()
            if app.state.owns_boot:
                app.state.boot.release()


def create_app(cfg: Config, boot: weekfs.Bootstrap | None = None) -> FastAPI:
    """Build the ASGI app for `cfg`. Nothing reads configuration from the environment below here.

    `boot` is an already-opened data directory. `python -m server` opens it first so that a second
    instance dies on the lock without touching the port; a test that builds an app straight from a
    Config passes nothing and gets one here.

    Raises `weekfs.BootstrapError` or `db.DbError` if the directory or the database cannot be
    opened. Both are one sentence about what an operator has to fix, and `__main__` prints them as
    one line and exits 2.
    """
    app = FastAPI(
        title="weekly-report",
        version=__version__,
        lifespan=lifespan,
    )
    # The shared state, all of it. Routes read from request.app.state so that a test can build an
    # app on a temp directory without touching the environment.
    app.state.cfg = cfg
    app.state.owns_boot = boot is None
    app.state.boot = boot if boot is not None else weekfs.bootstrap(cfg)
    # One connection for the whole process; db.py's docstring is the concurrency contract.
    app.state.db = db.connect(cfg.data_dir)
    # Set by lifespan. Named here so they are one place, not surprise attributes appearing at
    # startup — and None until then, which is what an app used without its lifespan will see.
    app.state.week = None
    app.state.ctx = None
    # False until the MCP session manager is up. `/healthz` reads it, and an app whose lifespan was
    # never run answers False rather than raising — which is the truth about it.
    app.state.mcp_running = False

    # Outermost, so it is on refusals, redirects, 304s and static files as well as on pages — a
    # header that is only on the answers somebody remembered is not a policy.
    app.add_middleware(SecurityHeaders)

    # Every refusal this server makes leaves through here. `web.wr_error_handler` is a wrapper and
    # not a second wording: it renders errors.py's sentence into a page for a caller that asked for
    # HTML, and hands everything else — every /api call, every script, every assistant — to
    # `errors.wr_error_handler` untouched. Registered once, so no route ever formats a refusal.
    app.add_exception_handler(errors.WrError, web.wr_error_handler)

    app.include_router(health.router)
    app.include_router(api.router)
    app.include_router(web.router)
    # One stylesheet and one script, served from the package. Nothing here is fetched from the
    # internet at runtime: this server is expected to run on a network that has no way out to it.
    app.mount(
        "/static",
        StaticFiles(directory=str(Path(__file__).resolve().parent / "static")),
        name="static",
    )
    # The MCP transport is NOT added here. It is one route and a running task group, and the task
    # group only exists once the lifespan has entered it — see `lifespan` above and `mcp/app.py`.
    # Everything else that answers on this port is a router above, and all of it calls services.py
    # rather than each other: the manager surface added in P5 is inside `api` and `web` for exactly
    # that reason, and the MCP tools are the same service functions a third time.

    return app
