"""The database: its pragmas, its schema, its migration, and the append-only audit table.

The audit tests are the ones that matter. Append-only is a promise made in three places — the
docs, the module docstring and the code that writes rows — and only the triggers here make it
true of a database somebody opens with `sqlite3` at a terminal.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from pathlib import Path

import pytest

from server import auth, db


# --- opening ------------------------------------------------------------------------------------


def test_the_database_lands_where_the_layout_says(conn, data_dir):
    assert db.db_path(data_dir) == data_dir / "db" / "weekly.sqlite3"
    assert (data_dir / "db" / "weekly.sqlite3").is_file()


def test_open_db_creates_the_db_directory_itself(scratch):
    """`init-admin` runs on a data directory the server has never opened. It has to work."""
    fresh = scratch / "never-bootstrapped"
    fresh.mkdir()
    c = db.connect(fresh)
    try:
        assert (fresh / "db").is_dir()
        assert db.schema_version(c) == db.SCHEMA_VERSION
    finally:
        c.close()


def test_the_pragmas_that_are_not_preferences(conn):
    assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == db.BUSY_TIMEOUT_MS


def test_rows_are_dict_ish(conn):
    row = conn.execute("SELECT 1 AS one, 'x' AS two").fetchone()
    assert row["one"] == 1 and row[0] == 1
    assert dict(row) == {"one": 1, "two": "x"}


def test_a_foreign_key_is_enforced_and_not_decoration(conn):
    """Without `foreign_keys = ON`, REFERENCES is a comment. A session row pointing at a user id
    that is not there would be a signed-in nobody."""
    with pytest.raises(sqlite3.IntegrityError):
        with db.writing(conn):
            conn.execute(
                "INSERT INTO sessions(id, user_id, csrf, created_at, last_seen_at, expires_at) "
                "VALUES('s', 4242, 'c', ?, ?, ?)",
                (db.utcnow(), db.utcnow(), db.utcnow()),
            )


def test_a_user_something_points_at_cannot_be_deleted(conn, manager, reporter):
    """The other direction of the same pragma, and the one that matters more.

    There is deliberately no code path in this server that deletes a user — `set_active` is the
    whole of "this person has left", because the weeks stay and a name in `weeks/nora-*.md` has to
    keep meaning somebody. This test is what happens if one is ever added by hand at a terminal:
    the database refuses, and the audit rows, the grants and the sessions that name that person do
    not turn into rows about nobody.
    """
    nora, boss = int(reporter["id"]), int(manager["id"])
    with db.writing(conn):
        conn.execute(
            "INSERT INTO sessions(id, user_id, csrf, created_at, last_seen_at, expires_at) "
            "VALUES('s1', ?, 'c', ?, ?, ?)", (nora, db.utcnow(), db.utcnow(), db.utcnow()),
        )
        conn.execute(
            "INSERT INTO tokens(user_id, name, token_hash, created_at) VALUES(?, 'laptop', 'h', ?)",
            (nora, db.utcnow()),
        )
        conn.execute(
            "INSERT INTO view_grants(viewer_id, subject_id, granted_by, granted_at) "
            "VALUES(?, ?, ?, ?)", (boss, nora, boss, db.utcnow()),
        )
        conn.execute(
            "INSERT INTO reopens(user_id, iso, note, opened_by, opened_at) VALUES(?,?,?,?,?)",
            (nora, "2026-W28", "a task was missed", boss, db.utcnow()),
        )

    for name, user_id in (("nora", nora), ("boss", boss)):
        with pytest.raises(sqlite3.IntegrityError):
            with db.writing(conn):
                conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        assert auth.user_by_id(conn, user_id) is not None, f"{name} was deleted anyway"

    # `boss` is only reachable through created_by, granted_by and opened_by — none of which is a
    # NOT NULL column. A referenced row is a referenced row either way.
    assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 2


def test_no_code_in_this_server_deletes_a_user(scratch):
    """Stated as a grep because it is a design decision and not a behaviour: deactivating is the
    whole of leaving. A DELETE would either be refused by the test above or, worse, succeed on a
    person who had no sessions and no grants — and take the only record of who wrote weeks/hoa-*.md
    with it."""
    package = Path(db.__file__).resolve().parent
    offenders = [
        path.relative_to(package)
        for path in sorted(package.rglob("*.py"))
        if "tests" not in path.parts
        and re.search(r"DELETE\s+FROM\s+users", path.read_text(encoding="utf-8"), re.IGNORECASE)
    ]
    assert offenders == []


# --- migration ----------------------------------------------------------------------------------


def test_migrate_creates_every_table_and_index_the_spec_names(conn):
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
    for table in ("users", "sessions", "tokens", "view_grants", "reopens", "audit", "settings"):
        assert table in names, f"{table} is missing"
    for index in ("view_grants_live", "reopens_live", "audit_subject", "audit_action"):
        assert index in names, f"{index} is missing"


def test_migrate_is_idempotent_and_keeps_the_instance_id(conn):
    first = db.instance_id(conn)
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert db.instance_id(conn) == first
    assert len(first) == 32 and all(c in "0123456789abcdef" for c in first)


def test_a_second_migrate_changes_nothing_at_all(conn):
    """Idempotent is not "does not crash". `connect` migrates on every start, so the second run
    has to leave the schema, the version and the settings exactly as the first one left them —
    otherwise a restart would be a migration and a restart is not an event."""

    def snapshot() -> tuple:
        return (
            db.schema_version(conn),
            [tuple(r) for r in conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            )],
            [tuple(r) for r in conn.execute("SELECT key, value FROM settings ORDER BY key")],
        )

    before = snapshot()
    assert before[0] == db.SCHEMA_VERSION
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert snapshot() == before


def test_an_unmigrated_database_is_version_zero(scratch):
    (scratch / "raw").mkdir()
    c = db.open_db(scratch / "raw")  # open, not connect: no migration
    try:
        assert db.schema_version(c) == 0
    finally:
        c.close()


def test_a_database_from_a_newer_server_stops_this_one(conn):
    """One line an operator can act on, not a crash halfway through writing the wrong shape."""
    with db.writing(conn):
        conn.execute("UPDATE settings SET value = '99' WHERE key = 'schema_version'")
    with pytest.raises(db.DbError) as exc:
        db.migrate(conn)
    assert "newer version of the server" in str(exc.value)
    assert "Nothing was changed" in str(exc.value)


def test_a_failed_migration_leaves_the_version_where_it_was(scratch, monkeypatch):
    """DDL is transactional in SQLite, and the migration is one transaction on purpose: a step
    that fails on its ninth statement must not leave a schema at a version nothing knows."""
    monkeypatch.setitem(db.MIGRATIONS, 1, db.SCHEMA_V1 + ("CREATE TABLE this is not sql",))
    (scratch / "broken").mkdir()
    with pytest.raises(db.DbError):
        db.connect(scratch / "broken")

    monkeypatch.undo()
    c = db.open_db(scratch / "broken")
    try:
        assert db.schema_version(c) == 0, "a half-applied migration was left behind"
        assert db.migrate(c) == db.SCHEMA_VERSION  # and the repaired one still works
    finally:
        c.close()


# --- transactions --------------------------------------------------------------------------------


def test_writing_rolls_the_whole_thing_back(conn):
    with pytest.raises(RuntimeError):
        with db.writing(conn):
            conn.execute("INSERT INTO settings(key, value) VALUES('half', '1')")
            raise RuntimeError("something went wrong after the first statement")
    assert db.get_setting(conn, "half") is None
    assert conn.in_transaction is False


def test_writing_nests_without_deadlocking_itself(conn):
    """A write helper may call another one, so `writing()` has to nest — and nesting joins the
    enclosing transaction rather than opening a second one, which SQLite would refuse."""
    with db.writing(conn):
        with db.writing(conn):
            conn.execute("INSERT INTO settings(key, value) VALUES('nested', 'yes')")
        assert conn.in_transaction, "the inner block committed; there is only one transaction"
    assert db.get_setting(conn, "nested") == "yes"
    assert db._depth == 0


def test_a_failure_inside_a_nested_write_rolls_the_whole_thing_back(conn):
    """One transaction means one outcome. An inner block is not a savepoint and does not pretend
    to be: if it fails, everything the outer block did goes back too."""
    with pytest.raises(RuntimeError):
        with db.writing(conn):
            conn.execute("INSERT INTO settings(key, value) VALUES('outer', '1')")
            with db.writing(conn):
                conn.execute("INSERT INTO settings(key, value) VALUES('inner', '1')")
                raise RuntimeError("the inner helper failed")
    assert db.get_setting(conn, "outer") is None
    assert db.get_setting(conn, "inner") is None
    assert conn.in_transaction is False
    assert db._depth == 0


def test_two_threads_writing_do_not_lose_a_row(conn):
    """The whole point of WRITE_LOCK. Endpoints run on a threadpool and share one connection."""
    errors: list[str] = []

    def insert(n: int) -> None:
        for i in range(20):
            try:
                with db.writing(conn):
                    conn.execute(
                        "INSERT INTO audit(at, actor_name, via, action) VALUES(?, ?, 'system', ?)",
                        (db.utcnow(), f"t{n}", f"probe{n}-{i}"),
                    )
            except Exception as exc:  # noqa: BLE001 - the failure is what we are testing for
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=insert, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == 80


# --- timestamps ----------------------------------------------------------------------------------


def test_timestamps_are_fixed_width_utc_so_string_order_is_time_order(conn):
    import datetime

    now = db.utcnow()
    assert now.endswith("Z") and len(now) == 20, now
    later = db.to_utc(db.from_utc(now) + datetime.timedelta(hours=1))
    assert later > now  # as strings, which is how sessions.expires_at is compared

    # Same instant, written in another zone, is the same string. A session issued in Hanoi and
    # read in UTC has to expire at the same moment.
    hanoi = datetime.datetime(2026, 8, 5, 16, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=7)))
    assert db.to_utc(hanoi) == "2026-08-05T09:30:00Z"
    # A naive datetime is read as UTC, never as the machine's local time.
    assert db.to_utc(datetime.datetime(2026, 8, 5, 9, 30)) == "2026-08-05T09:30:00Z"


# --- the audit table is append-only ------------------------------------------------------------------


def one_row(conn) -> int:
    with db.writing(conn):
        cur = conn.execute(
            "INSERT INTO audit(at, actor_id, actor_name, via, action, subject, detail) "
            "VALUES(?, NULL, 'cli', 'cli', 'user_create', 'nora', '{}')",
            (db.utcnow(),),
        )
    return int(cur.lastrowid)


def test_nothing_is_ever_deleted_from_audit(conn):
    one_row(conn)
    for sql in ("DELETE FROM audit", "DELETE FROM audit WHERE id = 1"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            with db.writing(conn):
                conn.execute(sql)
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == 1


def test_no_column_of_an_audit_row_can_be_rewritten(conn):
    one_row(conn)
    for column, value in (
        ("at", "2000-01-01T00:00:00Z"),
        ("actor_id", 1),
        ("actor_name", "somebody else"),
        ("via", "web"),
        ("action", "login"),
        ("subject", "hoa"),
        ("detail", '{"tidied":true}'),
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            with db.writing(conn):
                conn.execute(f"UPDATE audit SET {column} = ?", (value,))


def test_the_one_permitted_update_is_filling_an_empty_git_commit(conn):
    rowid = one_row(conn)
    with db.writing(conn):
        conn.execute("UPDATE audit SET git_commit = 'abc123' WHERE id = ?", (rowid,))
    assert conn.execute("SELECT git_commit FROM audit").fetchone()[0] == "abc123"

    # And only once. This is not a way to re-point an old line at a new commit.
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with db.writing(conn):
            conn.execute("UPDATE audit SET git_commit = 'def456' WHERE id = ?", (rowid,))


def test_the_via_column_admits_four_channels_and_no_fifth(conn):
    for via in ("web", "token", "cli", "system"):
        with db.writing(conn):
            conn.execute(
                "INSERT INTO audit(at, actor_name, via, action) VALUES(?, 'x', ?, 'probe')",
                (db.utcnow(), via),
            )
    with pytest.raises(sqlite3.IntegrityError):
        with db.writing(conn):
            conn.execute(
                "INSERT INTO audit(at, actor_name, via, action) VALUES(?, 'x', 'email', 'probe')",
                (db.utcnow(),),
            )


# --- the partial unique indexes -------------------------------------------------------------------


def test_a_grant_can_be_given_revoked_and_given_again_but_only_one_is_live(conn, manager, reporter):
    viewer, subject = int(manager["id"]), int(reporter["id"])

    def grant() -> None:
        with db.writing(conn):
            conn.execute(
                "INSERT INTO view_grants(viewer_id, subject_id, granted_by, granted_at) "
                "VALUES(?, ?, ?, ?)",
                (viewer, subject, viewer, db.utcnow()),
            )

    grant()
    with pytest.raises(sqlite3.IntegrityError):
        grant()  # two live grants for one pair would make "may they read it" have two answers

    with db.writing(conn):
        conn.execute("UPDATE view_grants SET revoked_at = ? WHERE revoked_at IS NULL", (db.utcnow(),))
    grant()  # the revoked one stays as a row: giving, taking away and giving back are three facts

    rows = conn.execute("SELECT id, revoked_at FROM view_grants ORDER BY id").fetchall()
    assert len(rows) == 2, "the refused insert must not have left a row, and neither may be gone"
    assert rows[0]["revoked_at"] is not None, "the first grant is on the record as revoked"
    assert rows[1]["revoked_at"] is None, "and exactly the newest one is live"


def test_one_week_can_only_be_open_once_at_a_time(conn, manager, reporter):
    who, by = int(reporter["id"]), int(manager["id"])

    def reopen() -> None:
        with db.writing(conn):
            conn.execute(
                "INSERT INTO reopens(user_id, iso, note, opened_by, opened_at) VALUES(?,?,?,?,?)",
                (who, "2026-W28", "a task was missed", by, db.utcnow()),
            )

    reopen()
    with pytest.raises(sqlite3.IntegrityError):
        reopen()
    with db.writing(conn):
        conn.execute("UPDATE reopens SET closed_at = ? WHERE closed_at IS NULL", (db.utcnow(),))
    reopen()  # closed, so it can be reopened again, and both attempts are on the record


def test_a_role_outside_the_two_is_refused_by_the_database(conn):
    with pytest.raises(sqlite3.IntegrityError):
        with db.writing(conn):
            conn.execute(
                "INSERT INTO users(username, role, password_hash, created_at) "
                "VALUES('x', 'admin', 'h', ?)",
                (db.utcnow(),),
            )


def test_alive_says_yes_on_a_live_connection_and_no_on_a_closed_one(scratch):
    (scratch / "probe").mkdir()
    c = db.connect(scratch / "probe")
    assert db.alive(c) is True
    c.close()
    assert db.alive(c) is False


def test_the_database_is_not_the_record(conn, data_dir, week):
    """Stated as a test because it is the thing that keeps this system honest: deleting the whole
    database costs the team its accounts and not one line of anybody's report."""
    before = week.render_bundle("nora")["html"]
    conn.close()
    for name in ("weekly.sqlite3", "weekly.sqlite3-wal", "weekly.sqlite3-shm"):
        Path(data_dir / "db" / name).unlink(missing_ok=True)
    assert week.render_bundle("nora")["html"] == before
