"""The database: accounts, sessions, tokens, grants, reopens and the audit table.

**The database is not the record.** `weeks/` is the record and the git history is the audit trail;
this file holds who may read whose week, and a log of what the server did. Losing it costs the
team its passwords and its grants, not one line of anybody's report. Everything here is written so
that stays true — nothing in these tables is needed to render a single page.

Concurrency, decided once and written down here because guessing it later is how a database gets
corrupted:

  * **One connection for the whole process.** `check_same_thread=False`, because FastAPI runs
    synchronous endpoints on a threadpool and the connection outlives any one of those threads.
    Python's sqlite3 reports `threadsafety == 3` (SERIALIZED) against a normally built SQLite, so
    a single statement from two threads is safe at the C level — but ONLY if the two threads are
    not handed the same prepared statement, which is why `cached_statements=0` below is part of
    this decision and not a performance knob. See the comment on it; a shared statement cache is
    how "safe at the C level" turns into a SELECT that answers "no such user" about a user who is
    there. `test_race.py` is the test that keeps this honest.
  * **WAL**, so a reader never blocks a writer or another reader. Reads take no lock of ours.
  * **Every write transaction holds `WRITE_LOCK`**, a module-level `threading.RLock`, and runs
    `BEGIN IMMEDIATE`. Use the `writing(conn)` context manager and nothing else. The lock is what
    makes read-modify-write sequences (mint a session, revoke a grant, fill in a git commit)
    atomic against each other inside this process; `BEGIN IMMEDIATE` plus `busy_timeout` is what
    makes them atomic against the CLI, which is a second process on the same file.
  * **Autocommit at the driver level** (`isolation_level=None`): sqlite3's implicit transactions
    would open one behind our backs on the first INSERT and leave it open until somebody called
    commit, which is exactly the state that turns a crash into a lost write. Transactions here are
    the ones written out in this file, and there are no others.

Law 5 still holds — one server process per data directory — so `WRITE_LOCK` really does cover
every writer except the CLI, and the CLI waits on `busy_timeout` like a polite second process.

Timestamps are UTC ISO 8601 with a `Z`: `2026-08-05T09:14:02Z`. Fixed width and fixed offset, so
`expires_at > ?` as a string comparison is the same question as "has it expired". A local-time
column would sort wrongly for one hour every autumn.
"""
from __future__ import annotations

import datetime
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# For FILE_MODE only. weekfs imports gitstore and config and nothing else in this package, so
# there is no cycle back to here.
from . import weekfs

DB_RELPATH = Path("db") / "weekly.sqlite3"

# Bumped when a migration is added below. Stored in settings, and the only thing `migrate` reads
# to decide what to do.
SCHEMA_VERSION = 1

# How long a writer waits for another process's transaction before giving up. The other process is
# the CLI or the server, and neither holds a write transaction for more than a few milliseconds —
# so five seconds is not a tuning knob, it is "something is wrong" expressed as a duration.
BUSY_TIMEOUT_MS = 5000

# One lock for every write in this process. See the module docstring. Reentrant because a write
# helper is allowed to call another one — `writing()` nests without deadlocking itself.
WRITE_LOCK = threading.RLock()

# How deep the current thread is inside `writing()`. Only ever read or changed while WRITE_LOCK is
# held, and the lock admits one thread at a time, so a plain int needs no protection of its own.
_depth = 0


class DbError(RuntimeError):
    """The database cannot be opened or migrated. One line, exit 2 — see __main__ and cli."""


# --- opening ------------------------------------------------------------------------------------


def db_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / DB_RELPATH


def open_db(data_dir: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the database under `data_dir`, with the pragmas that matter.

    Does NOT migrate: opening and migrating are separate so a caller can open a database, look at
    its schema_version, and decide. Everything that actually uses the database calls `connect`.
    """
    path = db_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DbError(
            f"cannot create {path.parent}, where the database lives: {exc.strerror or exc}"
        ) from exc

    try:
        conn = sqlite3.connect(
            path,
            check_same_thread=False,
            # Driver-level autocommit. Transactions are the explicit ones in `writing()`.
            isolation_level=None,
            timeout=BUSY_TIMEOUT_MS / 1000,
            # NO STATEMENT CACHE. This is a correctness setting, not a tuning one — see the
            # module docstring. sqlite3 caches prepared statements per CONNECTION, so two threads
            # running the same SQL text share one `sqlite3_stmt`, and `sqlite3_step` runs with the
            # GIL released: one thread resets and rebinds the statement the other is stepping.
            # Measured on this build (CPython 3.14, SQLite 3.46, threadsafety 3), a reader and a
            # writer sharing one connection for 4000 rounds produced 100 SELECTs that returned no
            # row for a row that was there, and 774 `InterfaceError: bad parameter or other API
            # misuse`. In this server that reads as "No user named nora" on a save, or a bearer
            # token that is suddenly not a token — at random, whenever two requests overlap.
            # With no cache each execute prepares its own statement and there is nothing to share;
            # the same run then measures zero of both.
            cached_statements=0,
        )
    except sqlite3.Error as exc:
        raise DbError(f"cannot open the database {path}: {exc}") from exc

    # Row objects: indexable by name and by position, and `dict(row)` works. Enough dict for
    # everything here without pulling a mapping layer in.
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        # Not a preference: without it, `REFERENCES` is decoration. A session row pointing at a
        # user id that is not there would be a login as nobody.
        conn.execute("PRAGMA foreign_keys = ON")
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
    except sqlite3.Error as exc:
        conn.close()
        raise DbError(f"cannot configure the database {path}: {exc}") from exc

    if str(mode).lower() != "wal":
        # A network filesystem is the usual reason. Say so rather than running in rollback-journal
        # mode, where one writer blocks every reader and the server looks hung under load.
        conn.close()
        raise DbError(
            f"the database {path} would not go into WAL mode (it is in {mode!r}). This usually "
            f"means the data directory is on a filesystem that cannot do shared memory, such as "
            f"an NFS mount. Put the data directory on local storage."
        )

    # This file holds scrypt password records, every live session id and the CSRF token beside it.
    # A session id is a bearer credential — whoever reads it is that person until it expires — so
    # a world-readable database is every account on this machine holding a manager's session.
    #
    # `weekfs.bootstrap` sets a umask that covers this and the WAL and shm files SQLite opens
    # beside it, and `weekfs.harden` repairs a directory that predates that. This is the third
    # lock on the same door, for the one path that reaches a database without either: a test, a
    # tool, or a caller that opened the file directly. Failures are ignored on purpose — a
    # filesystem with no modes to set (a mounted share) must not stop the server, and on such a
    # filesystem there was nothing here to protect the file with anyway.
    try:
        path.chmod(weekfs.FILE_MODE)
    except OSError:
        pass
    return conn


def connect(data_dir: str | Path) -> sqlite3.Connection:
    """`open_db` + `migrate`. What every entry point calls."""
    conn = open_db(data_dir)
    try:
        migrate(conn)
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def writing(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One write transaction: WRITE_LOCK held, `BEGIN IMMEDIATE`, commit or roll all of it back.

    `BEGIN IMMEDIATE` and not a bare `BEGIN`: a deferred transaction takes its write lock at the
    first INSERT, which is after the SELECTs it decided on, and two processes can both get that
    far and then one of them fails with SQLITE_BUSY having already read what it needed. IMMEDIATE
    makes the wait happen at the start, where `busy_timeout` covers it.

    **Nesting joins the enclosing transaction; it is not a savepoint.** A write helper is allowed
    to call another one — and they do, which is why the lock is reentrant — so only the outermost
    block issues BEGIN and COMMIT. An inner block that raises rolls the WHOLE thing back, because
    there is one transaction and it is the outer one. If a caller ever needs an inner failure it
    can swallow and carry on from, it needs a SAVEPOINT and this is the place to add one; nothing
    here pretends to offer that today.
    """
    global _depth
    with WRITE_LOCK:
        outermost = _depth == 0
        if outermost:
            conn.execute("BEGIN IMMEDIATE")
        _depth += 1
        try:
            yield conn
        except BaseException:
            _depth -= 1
            if outermost:
                conn.execute("ROLLBACK")
            raise
        _depth -= 1
        if outermost:
            conn.execute("COMMIT")


# --- time ----------------------------------------------------------------------------------------


def utcnow() -> str:
    """Now, as the string every timestamp column in this database holds."""
    return to_utc(datetime.datetime.now(datetime.UTC))


def to_utc(when: datetime.datetime) -> str:
    """A datetime as `2026-08-05T09:14:02Z`. Naive input is read as UTC, never as local time."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.UTC)
    return (
        when.astimezone(datetime.UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def from_utc(text: str) -> datetime.datetime:
    """Back to a datetime. Raises ValueError on anything this module did not write."""
    return datetime.datetime.fromisoformat(text)


# --- the schema ------------------------------------------------------------------------------------
#
# A tuple of whole statements rather than one script, for two reasons. `executescript` commits any
# open transaction before it runs, so a migration written that way could not be atomic and a
# failure halfway would leave a schema at no version at all. And `execute` prepares exactly one
# statement, so the split has to happen somewhere — done by hand here, where the trigger bodies
# with their embedded semicolons are obvious, rather than by a parser that would have to be right
# about them.
#
# Every CHECK is a fact this system would otherwise have to remember. A role outside the two, a
# `via` outside the four, or an audit row somebody edited are all things that would be discovered
# a month later while reading a log, so they are refused by the database and not by a convention.

SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE users (
        id            INTEGER PRIMARY KEY,
        username      TEXT    NOT NULL UNIQUE,
        display_name  TEXT    NOT NULL DEFAULT '',
        role          TEXT    NOT NULL CHECK(role IN ('manager','reporter')),
        password_hash TEXT    NOT NULL,
        is_active     INTEGER NOT NULL DEFAULT 1,
        created_at    TEXT    NOT NULL,
        created_by    INTEGER REFERENCES users(id)
    )
    """,
    """
    CREATE TABLE sessions (
        id           TEXT    PRIMARY KEY,
        user_id      INTEGER NOT NULL REFERENCES users(id),
        csrf         TEXT    NOT NULL,
        created_at   TEXT    NOT NULL,
        last_seen_at TEXT    NOT NULL,
        expires_at   TEXT    NOT NULL,
        ip           TEXT    NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX sessions_user ON sessions(user_id)",
    """
    CREATE TABLE tokens (
        id           INTEGER PRIMARY KEY,
        user_id      INTEGER NOT NULL REFERENCES users(id),
        name         TEXT    NOT NULL,
        token_hash   TEXT    NOT NULL UNIQUE,
        created_at   TEXT    NOT NULL,
        last_used_at TEXT,
        revoked_at   TEXT
    )
    """,
    "CREATE INDEX tokens_user ON tokens(user_id)",
    """
    CREATE TABLE view_grants (
        id         INTEGER PRIMARY KEY,
        viewer_id  INTEGER NOT NULL REFERENCES users(id),
        subject_id INTEGER NOT NULL REFERENCES users(id),
        granted_by INTEGER NOT NULL REFERENCES users(id),
        granted_at TEXT    NOT NULL,
        revoked_at TEXT,
        revoked_by INTEGER REFERENCES users(id)
    )
    """,
    # Partial, so a grant can be given, revoked and given again — all three stay as rows — while
    # only one of them is ever live for a pair.
    "CREATE UNIQUE INDEX view_grants_live ON view_grants(viewer_id, subject_id) "
    "WHERE revoked_at IS NULL",
    """
    CREATE TABLE reopens (
        id        INTEGER PRIMARY KEY,
        user_id   INTEGER NOT NULL REFERENCES users(id),
        iso       TEXT    NOT NULL,
        note      TEXT    NOT NULL,
        opened_by INTEGER NOT NULL REFERENCES users(id),
        opened_at TEXT    NOT NULL,
        closed_at TEXT,
        closed_by INTEGER REFERENCES users(id)
    )
    """,
    # One week can only be open once at a time. Two live reopens for the same week would make
    # "is this week writable" a question with two answers.
    "CREATE UNIQUE INDEX reopens_live ON reopens(user_id, iso) WHERE closed_at IS NULL",
    # actor_id has no REFERENCES on purpose: an audit row outlives whatever it names, and `cli`
    # and `system` have no user id at all. actor_name is the copy that survives, which is why it
    # is NOT NULL and why it is text rather than a join.
    """
    CREATE TABLE audit (
        id         INTEGER PRIMARY KEY,
        at         TEXT    NOT NULL,
        actor_id   INTEGER,
        actor_name TEXT    NOT NULL,
        via        TEXT    NOT NULL CHECK(via IN ('web','token','cli','system')),
        action     TEXT    NOT NULL,
        subject    TEXT    NOT NULL DEFAULT '',
        detail     TEXT    NOT NULL DEFAULT '{}',
        git_commit TEXT
    )
    """,
    "CREATE INDEX audit_subject ON audit(subject, at)",
    "CREATE INDEX audit_action ON audit(action, at)",
    # Append-only, enforced by the database and not by everybody remembering.
    """
    CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
    BEGIN
        SELECT RAISE(ABORT, 'the audit table is append-only: nothing is ever deleted from it');
    END
    """,
    # The one permitted update: filling in a git commit that did not exist when the row was
    # written, on a row that does not have one yet. Everything else about the row is what
    # happened. `IS NOT` and not `<>`, because `<>` is NULL when either side is and a NULL WHEN
    # clause does not fire — which would let exactly the columns that are allowed to be empty be
    # rewritten silently.
    """
    CREATE TRIGGER audit_only_git_commit BEFORE UPDATE ON audit
    WHEN OLD.git_commit IS NOT NULL
         OR NEW.id         IS NOT OLD.id
         OR NEW.at         IS NOT OLD.at
         OR NEW.actor_id   IS NOT OLD.actor_id
         OR NEW.actor_name IS NOT OLD.actor_name
         OR NEW.via        IS NOT OLD.via
         OR NEW.action     IS NOT OLD.action
         OR NEW.subject    IS NOT OLD.subject
         OR NEW.detail     IS NOT OLD.detail
    BEGIN
        SELECT RAISE(ABORT, 'the audit table is append-only: the only change allowed to a row is filling in a git_commit it did not have');
    END
    """,
    """
    CREATE TABLE settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)

# version -> the statements that take the schema to it. A migration is added, never edited:
# somebody's database is already at the version above it.
MIGRATIONS: dict[int, tuple[str, ...]] = {1: SCHEMA_V1}


def migrate(conn: sqlite3.Connection) -> int:
    """Bring the schema up to SCHEMA_VERSION. Returns the version it ends on.

    Idempotent, and safe to call on every start — which is what happens, because a server that
    starts against a database one version behind and does not say so is a server that writes into
    the wrong shape.
    """
    have = schema_version(conn)
    if have > SCHEMA_VERSION:
        raise DbError(
            f"this database is at schema version {have} and this server understands "
            f"{SCHEMA_VERSION}. It was written by a newer version of the server. Nothing was "
            f"changed — run the newer server, or restore a backup from before the upgrade."
        )
    try:
        for version in range(have + 1, SCHEMA_VERSION + 1):
            statements = MIGRATIONS.get(version)
            if statements is None:
                raise DbError(f"no migration to schema version {version}; this build is broken.")
            # One transaction for the whole step. SQLite makes DDL transactional, so a migration
            # that fails on its ninth statement leaves the database at the version it started at
            # rather than at a shape nothing knows the name of.
            with writing(conn):
                for statement in statements:
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES('schema_version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(version),),
                )
        _mint_instance_id(conn)
    except sqlite3.Error as exc:
        raise DbError(f"cannot migrate the database: {exc}") from exc
    return SCHEMA_VERSION


def schema_version(conn: sqlite3.Connection) -> int:
    """The version this database is at; 0 for one that has never been migrated.

    Asked of `settings` and not of `PRAGMA user_version`, because `settings` is where the instance
    id lives too and one place to look is better than two. A settings table that does not exist
    yet is version 0, which is the same answer as an empty file.
    """
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'schema_version'").fetchone()
    except sqlite3.OperationalError:
        return 0  # no settings table: nothing has been created yet
    if row is None:
        return 0
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        raise DbError(
            f"settings.schema_version is {row['value']!r}, which is not a version number. This "
            f"database was not written by this server."
        )


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def instance_id(conn: sqlite3.Connection) -> str:
    """This data directory's identity, minted once and never changed.

    A backup restored somewhere else keeps it, which is how two servers accidentally pointed at
    copies of the same directory can be told apart in a log — and how a token or a session
    exported from one is recognisably not from the other.
    """
    value = get_setting(conn, "instance_id")
    if value is None:
        raise DbError("this database has no instance_id; it has not been migrated.")
    return value


def _mint_instance_id(conn: sqlite3.Connection) -> None:
    """Once, ever. `INSERT OR IGNORE` rather than a read-then-write, so two processes racing to
    open a fresh database end up with one id and not with the second one overwriting the first."""
    with writing(conn):
        conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES('instance_id', ?)",
            (secrets.token_hex(16),),
        )


# --- the one probe healthz makes ------------------------------------------------------------------


def alive(conn: sqlite3.Connection) -> bool:
    """Can this connection still answer? A read, so it says nothing about a read-only disk —
    `data_dir_writable` is the check that covers that, and the two mean different things."""
    try:
        return conn.execute("SELECT 1").fetchone()[0] == 1
    except sqlite3.Error:
        return False
