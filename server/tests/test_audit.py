"""The audit table as it is written: one row per event, the actor's name copied in, nothing edited.

db.py's tests prove the triggers refuse a rewrite. These prove that what `record` puts in the row
is what a person reading the table a year later would need — including a name that still means
something after the account it refers to has been renamed or turned off.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from server import audit, auth, db


def rows(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM audit ORDER BY id").fetchall()


def test_record_writes_one_row_with_the_time_and_the_channel(conn):
    rowid = audit.record(conn, "cli", audit.VIA_CLI, audit.USER_CREATE, subject="nora")
    (row,) = rows(conn)
    assert row["id"] == rowid
    assert (row["actor_id"], row["actor_name"], row["via"]) == (None, "cli", "cli")
    assert (row["action"], row["subject"]) == ("user_create", "nora")
    assert row["at"].endswith("Z") and len(row["at"]) == 20
    assert row["detail"] == "{}"
    assert row["git_commit"] is None


def test_a_principal_actor_gives_both_the_id_and_the_name(conn, reporter):
    principal = auth.Principal(
        id=int(reporter["id"]), username="nora", display_name="Tinh", role="reporter",
        via=audit.VIA_WEB,
    )
    audit.record(conn, principal, principal.via, audit.LOGIN)
    (row,) = rows(conn)
    assert (row["actor_id"], row["actor_name"], row["via"]) == (principal.id, "nora", "web")


def test_a_users_row_works_as_an_actor_straight_out_of_a_select(conn, reporter):
    audit.record(conn, reporter, audit.VIA_WEB, audit.LOGIN)
    (row,) = rows(conn)
    assert (row["actor_id"], row["actor_name"]) == (int(reporter["id"]), "nora")


def test_none_is_the_server_itself(conn):
    audit.record(conn, None, audit.VIA_SYSTEM, audit.SERVER_START)
    (row,) = rows(conn)
    assert (row["actor_id"], row["actor_name"], row["via"]) == (None, "system", "system")


def test_something_that_is_not_an_actor_is_refused_rather_than_guessed(conn):
    with pytest.raises(TypeError, match="audit actor"):
        audit.record(conn, 17, audit.VIA_CLI, audit.LOGIN)


def test_the_actor_name_is_a_copy_and_survives_the_account_changing(conn, reporter):
    """A line saying `actor_id 3` with no name attached is not a record of anything."""
    audit.record(conn, reporter, audit.VIA_WEB, audit.DRAFT_WRITE, subject="nora/2026-W32")
    auth.set_active(conn, int(reporter["id"]), False)
    with db.writing(conn):
        conn.execute("UPDATE users SET display_name = 'somebody else' WHERE id = ?",
                     (int(reporter["id"]),))
    (row,) = rows(conn)
    assert row["actor_name"] == "nora"


def test_detail_is_compact_json_and_round_trips(conn):
    audit.record(
        conn, "cli", audit.VIA_CLI, audit.IMPORT, subject="nora",
        detail={"files": ["nora-2026-W28.md"], "refused": 0, "source": "/tmp/x"},
    )
    (row,) = rows(conn)
    assert ", " not in row["detail"] and '": ' not in row["detail"], "detail is stored compact"
    assert json.loads(row["detail"]) == {
        "files": ["nora-2026-W28.md"], "refused": 0, "source": "/tmp/x",
    }


def test_a_non_ascii_detail_is_stored_as_text_not_as_escapes(conn):
    audit.record(conn, "cli", audit.VIA_CLI, audit.IMPORT, detail={"note": "Nguyễn"})
    assert json.loads(rows(conn)[0]["detail"])["note"] == "Nguyễn"
    assert "Nguyễn" in rows(conn)[0]["detail"], "ensure_ascii would have hidden it from grep"


def test_set_git_commit_is_the_one_permitted_update(conn):
    rowid = audit.record(conn, "cli", audit.VIA_CLI, audit.IMPORT, subject="nora")
    audit.set_git_commit(conn, rowid, "0123456789abcdef")
    assert rows(conn)[0]["git_commit"] == "0123456789abcdef"

    # A row that already has one is refused by the trigger, not silently re-pointed and not
    # quietly matched by a `WHERE git_commit IS NULL` that hides the caller's bug.
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        audit.set_git_commit(conn, rowid, "ffffffffffffffff")
    assert rows(conn)[0]["git_commit"] == "0123456789abcdef"

    with pytest.raises(ValueError, match="no audit row"):
        audit.set_git_commit(conn, 9999, "abc")


def test_a_commit_can_be_passed_at_insert_time_for_a_write_that_already_landed(conn):
    rowid = audit.record(
        conn, "cli", audit.VIA_CLI, audit.IMPORT, subject="nora", git_commit="abc123"
    )
    assert rows(conn)[0]["git_commit"] == "abc123"
    assert rowid == rows(conn)[0]["id"]


def test_the_action_constants_are_all_there_and_all_distinct():
    for name in (
        "SERVER_START", "WEEKPY_SYNC", "LOGIN", "LOGIN_FAILED", "LOGOUT", "USER_CREATE",
        "USER_DEACTIVATE", "USER_REACTIVATE", "PASSWORD_RESET", "TOKEN_CREATE", "TOKEN_REVOKE",
        "GRANT_CREATE", "GRANT_REVOKE", "WEEK_CREATE", "DRAFT_WRITE", "WEEK_REOPEN",
        "WEEK_RELOCK", "IMPORT", "BACKUP", "EXPORT",
    ):
        assert hasattr(audit, name), f"audit.{name} is missing"
        assert getattr(audit, name) in audit.ACTIONS
    assert len(set(audit.ACTIONS)) == len(audit.ACTIONS) == 20
    assert audit.VIA == ("web", "token", "cli", "system")


def test_the_subject_index_makes_one_weeks_history_one_query(conn, reporter):
    for action in (audit.WEEK_CREATE, audit.DRAFT_WRITE, audit.WEEK_REOPEN):
        audit.record(conn, reporter, audit.VIA_WEB, action, subject="nora/2026-W31")
    audit.record(conn, reporter, audit.VIA_WEB, audit.DRAFT_WRITE, subject="nora/2026-W32")

    found = conn.execute(
        "SELECT action FROM audit WHERE subject = ? ORDER BY at, id", ("nora/2026-W31",)
    ).fetchall()
    assert [r["action"] for r in found] == ["week_create", "draft_write", "week_reopen"]

    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM audit WHERE subject = ? ORDER BY at", ("nora/2026-W31",)
    ).fetchall()
    assert any("audit_subject" in str(dict(r)) for r in plan), "the (subject, at) index is unused"


def test_weekpy_sync_is_recorded_only_when_the_copy_was_actually_replaced(conn, boot):
    """The ordinary start replaces nothing and is not an event. Bootstrap runs before the database
    is open, so the row for it is written by whoever opened both."""
    assert boot.weekpy_commit is not None, "the fixture directory was created by this bootstrap"
    rowid = audit.record_weekpy_sync(conn, boot)
    row = conn.execute("SELECT * FROM audit WHERE id = ?", (rowid,)).fetchone()
    assert (row["action"], row["via"], row["actor_name"]) == ("weekpy_sync", "system", "system")
    assert row["git_commit"] == boot.weekpy_commit
    assert json.loads(row["detail"]) == {"sha256": boot.weekpy_sha, "by": "server"}
    assert row["actor_id"] is None, "nobody asked for this; it is what opening a directory does"

    boot.weekpy_commit = None
    assert audit.record_weekpy_sync(conn, boot) is None
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == 1
