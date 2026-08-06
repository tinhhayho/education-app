"""The audit table: one row per thing that happened, and nothing that ever changes afterwards.

There are two audit trails in this system and they are not the same trail.

  * **The git history in the data directory** is the record of what the FILES say — every accepted
    write is a commit whose author is the person whose week it is. It survives losing the database.
  * **This table** is the record of what the SERVER did — who signed in, who was given a grant, who
    reopened a week and why. It survives losing nothing; it is the derived half.

They meet at `git_commit`. A row that changed a file carries the hash of the commit that changed
it, so a line here can be followed into the history and the history can be read back to a name.

Append-only is enforced by triggers in db.py, not by everybody remembering: `DELETE` is refused
outright, and `UPDATE` is refused unless it is exactly one thing — filling in a `git_commit` that
was NULL. `set_git_commit` below is the only function that performs that update, and it exists
because the commit hash is not known until after the write, while the row has to be written first
in case the process dies between the two.

Nothing here raises for a bad action name. The `via` column has a CHECK and the database refuses a
fifth channel, but `action` is deliberately open: a phase that adds an operation adds a constant
below, and an audit row is never worth failing a user's request over.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import db

# --- the four channels ----------------------------------------------------------------------------
# Constrained by a CHECK in the schema, so a typo here is a refused INSERT and not a row nobody
# can filter on.

VIA_WEB = "web"        # a browser session, cookie `wr_session`
VIA_TOKEN = "token"    # Authorization: Bearer — the API and MCP
VIA_CLI = "cli"        # python -m server.cli, at a terminal, by whoever has the machine
VIA_SYSTEM = "system"  # the server itself: startup, the week.py sync
VIA = (VIA_WEB, VIA_TOKEN, VIA_CLI, VIA_SYSTEM)

# --- what can happen --------------------------------------------------------------------------------
# Values are what goes in the column and what an operator greps for, so they are lowercase and
# stable. The constant is what code refers to, so a rename is a change in one place.

SERVER_START = "server_start"
WEEKPY_SYNC = "weekpy_sync"

LOGIN = "login"
LOGIN_FAILED = "login_failed"
LOGOUT = "logout"

USER_CREATE = "user_create"
USER_DEACTIVATE = "user_deactivate"
USER_REACTIVATE = "user_reactivate"
PASSWORD_RESET = "password_reset"

TOKEN_CREATE = "token_create"
TOKEN_REVOKE = "token_revoke"

GRANT_CREATE = "grant_create"
GRANT_REVOKE = "grant_revoke"

WEEK_CREATE = "week_create"
DRAFT_WRITE = "draft_write"
WEEK_REOPEN = "week_reopen"
WEEK_RELOCK = "week_relock"

IMPORT = "import"
BACKUP = "backup"
BACKUP_PUSH = "backup_push"
EXPORT = "export"

ACTIONS = (
    SERVER_START, WEEKPY_SYNC,
    LOGIN, LOGIN_FAILED, LOGOUT,
    USER_CREATE, USER_DEACTIVATE, USER_REACTIVATE, PASSWORD_RESET,
    TOKEN_CREATE, TOKEN_REVOKE,
    GRANT_CREATE, GRANT_REVOKE,
    WEEK_CREATE, DRAFT_WRITE, WEEK_REOPEN, WEEK_RELOCK,
    IMPORT, BACKUP, BACKUP_PUSH, EXPORT,
)


def record(
    conn: sqlite3.Connection,
    actor: Any,
    via: str,
    action: str,
    subject: str = "",
    detail: Any = None,
    git_commit: str | None = None,
) -> int:
    """Write one audit row. Returns its id, which is what `set_git_commit` needs later.

    `actor` is whoever caused this, in whatever form the caller has one:

        a Principal (or anything with `.id` and `.username`)  the signed-in person
        a users row / mapping with those keys                 the same, straight out of a SELECT
        a plain string                                        a name with no user id: 'cli'
        None                                                  the server itself: 'system'

    The name is COPIED into the row rather than joined to `users`. An audit line has to still read
    as a sentence in five years, when the account has been renamed or deactivated, and a row saying
    `actor_id 7` with no name attached is not a record of anything.

    `subject` is what was acted on, and it is one string on purpose: a username for an account
    operation, `who/iso` for a week, a token name. It is indexed with `at`, so "everything that
    ever happened to nora/2026-W31" is one query.
    """
    actor_id, actor_name = actor_fields(actor)
    # Compact: this is a log column, not a document, and the separators are what stops a hundred
    # thousand rows from being mostly spaces.
    payload = json.dumps(detail or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with db.writing(conn):
        cur = conn.execute(
            "INSERT INTO audit(at, actor_id, actor_name, via, action, subject, detail, git_commit) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (db.utcnow(), actor_id, actor_name, via, action, subject, payload, git_commit),
        )
    return int(cur.lastrowid or 0)


def set_git_commit(conn: sqlite3.Connection, audit_id: int, git_commit: str) -> None:
    """Fill in the commit hash of the write this row describes. The ONE permitted update.

    The order is write the file, commit it, then come back here — so that a process that dies
    mid-sequence leaves a row saying an attempt was made rather than no trace of it at all.

    A row that already has a hash raises `sqlite3.IntegrityError` from the trigger, and an id that
    is not there raises ValueError. Neither is caught here and neither should be: this is called
    with an id `record` returned moments ago, so both mean a bug in the caller, and a silent
    `WHERE git_commit IS NULL` that quietly matched nothing would hide it.
    """
    with db.writing(conn):
        cur = conn.execute(
            "UPDATE audit SET git_commit = ? WHERE id = ?", (git_commit, audit_id)
        )
        if cur.rowcount == 0:
            raise ValueError(f"there is no audit row {audit_id} to put a commit hash on.")


def actor_fields(actor: Any) -> tuple[int | None, str]:
    """`actor` in whatever shape it arrived -> (actor_id, actor_name). See `record`."""
    if actor is None:
        return None, VIA_SYSTEM
    if isinstance(actor, str):
        return None, actor
    ident = getattr(actor, "id", None)
    name = getattr(actor, "username", None)
    if name is None:
        try:
            ident, name = actor["id"], actor["username"]
        except (TypeError, KeyError, IndexError):
            raise TypeError(
                f"an audit actor is a Principal, a users row, a name, or None — not "
                f"{type(actor).__name__}."
            )
    return (None if ident is None else int(ident)), str(name)


def record_weekpy_sync(conn: sqlite3.Connection, boot: Any, by: str = "server") -> int | None:
    """Record that this process replaced the data directory's copy of `week.py`, if it did.

    Bootstrap happens before the database is open — it has to, because the lock it takes is what
    says this process may touch the directory at all — so the row for it is written here, by
    whoever opened both. Returns None when the copy was already correct, which is the ordinary
    case and is not an event.

    The actor is `system` whatever opened the directory, because nobody asked for this: it is what
    opening a data directory does. Which program was holding the lock at the time goes in the
    detail, where it is a fact about the event and not a claim that somebody performed it.
    """
    commit = getattr(boot, "weekpy_commit", None)
    if not commit:
        return None
    return record(
        conn, None, VIA_SYSTEM, WEEKPY_SYNC,
        subject=str(getattr(boot, "weekpy_path", "week.py")),
        detail={"sha256": getattr(boot, "weekpy_sha", ""), "by": by},
        git_commit=commit,
    )
