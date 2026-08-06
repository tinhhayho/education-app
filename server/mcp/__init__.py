"""The MCP surface: the same weeks, the same rules, for an assistant instead of a browser.

`mount_mcp(app, ctx)` is the whole of the wiring — see `app.py`. Everything an assistant can do is
in `tools.py`, everything it can read without asking is in `resources.py`, and every word this
surface says that is not week.py's or errors.py's is in `content.py`.

This package is `server.mcp` and must only ever be imported as that. The guard below is the one
trap the name sets: if `server/` itself lands on `sys.path` — which is what `cd server && pytest`
does — then `import mcp` finds THIS directory instead of the SDK, and the failure that follows is
`No module named 'mcp.server'`, three frames away from the cause. One sentence here is worth more
than the twenty minutes that costs. Run from the repository root, where `server` is a package.
"""
from __future__ import annotations

if __name__ == "mcp":  # pragma: no cover - only reachable from a wrong working directory
    raise ImportError(
        "server/mcp was imported as the top-level package `mcp`, which shadows the MCP SDK. "
        "`server/` is on sys.path — almost always because the working directory is `server/`. "
        "Run from the repository root instead, e.g. "
        "`server/.venv/bin/python -m pytest server/tests`."
    )

from .app import MCP_PATH, SERVER, mcp_running, mount_mcp

__all__ = ["MCP_PATH", "SERVER", "mcp_running", "mount_mcp"]
