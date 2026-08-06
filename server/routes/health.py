"""GET /healthz — the one endpoint that answers before anybody has logged in."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from .. import __version__, db, gitstore
from ..config import probe_writable
from ..mcp import mcp_running

router = APIRouter(tags=["ops"])


@router.get("/healthz", summary="Liveness and the checks that matter to an operator")
def healthz(request: Request) -> dict[str, Any]:
    """Report whether this process can actually do its job.

    No authentication: this is the one open endpoint, because the thing that needs to ask is a
    monitor or a systemd health check, and neither of them can hold a session. It says nothing
    a stranger could not learn by connecting to the port anyway.

    Always answers 200 while the process is alive; `ok` is the field to read. A server whose data
    directory has gone read-only is running and reachable and cannot record a single week, and
    that distinction is exactly what an operator is trying to make.

    Everything is probed live, not remembered from startup. A directory that went read-only, a
    lock file somebody deleted, or a copy of week.py that changed underneath us are all things
    that happen after a healthy start and would otherwise only show up in a stack trace.
    """
    cfg = request.app.state.cfg
    boot = request.app.state.boot
    checks: dict[str, Any] = {
        "data_dir_writable": probe_writable(cfg.data_dir),
        "flock_held": boot.lock_ok(),
        "weekpy_sha_match": boot.weekpy_matches(),
        # A `SELECT 1` on the live connection. It says the database is still answering, and
        # deliberately not that it can be written to — `data_dir_writable` is the check that
        # covers a full disk, and two checks that fail together say more than one that blurs them.
        "db": db.alive(request.app.state.db),
        # The MCP session manager, which is the whole of whether `/mcp` can answer. A process that
        # serves every page and refuses every agent is running and half-useless, and this is the
        # line that says which half.
        "mcp": mcp_running(request.app),
        # Not a boolean and not part of `ok`: an operator wants to see which commit the data
        # directory is on, and there is no value of it that means "this server is unhealthy".
        "git_head": gitstore.head(cfg.data_dir),
    }
    return {
        "ok": all(v for v in checks.values() if isinstance(v, bool)),
        "version": __version__,
        "timezone": cfg.timezone,
        "checks": checks,
    }
