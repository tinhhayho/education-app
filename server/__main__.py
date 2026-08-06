"""`python -m server` — read the configuration, say where we are listening, serve.

ONE PROCESS. There is deliberately no --workers option and there never should be: the render lock
and the file locks this system takes later (RENDER_LOCK, flock on the week files) coordinate
writers inside a single process image. A second worker would hold its own lock object, believe it
was alone, and let two writers into the same week file at once. If this ever needs to scale past
one process, the locking has to be moved out of the process first, not the flag added back.
"""
from __future__ import annotations

import argparse
import sys

import uvicorn

from . import db, weekfs
from .app import create_app
from .config import PROG, load_config


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m server",
        description="Run the weekly-report server.",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        default=None,
        help="TOML config file (default: $WEEKLY_CONFIG, then environment variables and defaults)",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)

    # Before uvicorn, deliberately. Opening the data directory takes an exclusive flock on it, and
    # a second instance has to die on that lock rather than bind the port first and then discover
    # it cannot work — a port that answers is how a monitor decides the old instance was replaced.
    try:
        boot = weekfs.bootstrap(cfg)
    except weekfs.BootstrapError as exc:
        print(f"{PROG}: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(2)

    # The database too, for the same reason: a schema this build does not understand, or a data
    # directory on a filesystem that cannot do WAL, is a server that comes up and then cannot
    # record anything. One line, exit 2, and no port bound.
    try:
        app = create_app(cfg, boot=boot)
    except db.DbError as exc:
        boot.release()
        print(f"{PROG}: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(2)

    # Printed before uvicorn takes over, flushed because systemd reads this through a pipe and an
    # operator watching `journalctl -f` should see it at once, not when the buffer happens to fill.
    print(f"serving on http://{cfg.bind}:{cfg.port} (data: {cfg.data_dir})", flush=True)

    # Passing the app object rather than an import string is what keeps this to one process:
    # uvicorn's reload and workers modes both require an import string and are unavailable here.
    uvicorn.run(app, host=cfg.bind, port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
