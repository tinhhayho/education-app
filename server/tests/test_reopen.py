"""Law 7's one sanctioned exception, end to end: a manager opens a past week, the OWNER writes it.

A past week is a record. The only way one changes is that a manager reopens it, and the whole
value of that hole is that it is accountable — a row with two names and a note on it, an audit
line for opening it, an audit line for the save, an audit line for closing it again, and a commit
whose body says the week was reopened when it was written.

The two halves are done by two different people in every test here, over two clients. A fixture
that quietly turned the reporter into the manager would pass whether or not that was true, and
"a manager reopens a week, a manager never rewrites one" is exactly what would stop being tested.
"""
from __future__ import annotations

import sqlite3
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import audit, clock, services

from .conftest import WHO, other_client, signed_in

WEDNESDAY_W32 = "2026-08-05T09:00:00"
MONDAY_W33 = "2026-08-10T09:00:00"
W30, W32 = "2026-W30", "2026-W32"

WEEK_ACTIONS = (audit.WEEK_CREATE, audit.DRAFT_WRITE, audit.WEEK_REOPEN, audit.WEEK_RELOCK)


@pytest.fixture
def api(client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir) -> TestClient:
    """`nora`, the person whose weeks these are."""
    return signed_in(client, conn, reporter)


@pytest.fixture
def boss_api(api: TestClient, app: FastAPI, conn: sqlite3.Connection, manager) -> TestClient:
    """`boss`, on the same application, through their own door."""
    return other_client(app, conn, manager)


def draft_path(data_dir):
    return data_dir / "weeks" / f"{WHO}-{W32}.md"


def week_audit(conn) -> list[tuple[str, str]]:
    """Everything that happened to a week, in order, as (action, subject)."""
    rows = conn.execute(
        "SELECT action, subject FROM audit WHERE action IN (?, ?, ?, ?) ORDER BY id", WEEK_ACTIONS
    ).fetchall()
    return [(str(r["action"]), str(r["subject"])) for r in rows]


def reopen_rows(conn):
    return conn.execute("SELECT * FROM reopens ORDER BY id").fetchall()


def newest_body(data_dir) -> str:
    return subprocess.run(
        ["git", "-C", str(data_dir), "log", "-1", "--format=%B"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


# --- the whole flow --------------------------------------------------------------------------------


def test_locked_then_reopened_then_written_then_locked_again(api, boss_api, conn, seeded_dir,
                                                             fake_now):
    """423 → reopen → 200 → relock → 423, with the trail each step leaves.

    The audit rows are asserted as a SEQUENCE, because the order is the story: the week was opened,
    then it was written by its owner, then it was closed. Any two of those three in the wrong order
    would be a different and much worse account of what happened.
    """
    fake_now(MONDAY_W33)
    url = f"/api/draft/{WHO}/{W32}"
    before = draft_path(seeded_dir).read_bytes()
    corrected = before + b"\n> the effort on [T5] was wrong; corrected after the fact\n"

    # 1. It has ended, so it is a record.
    refused = api.put(url, content=corrected, headers={"If-Match": services.revision_of(before)})
    assert refused.status_code == 423
    assert refused.json()["error"] == "locked"
    assert draft_path(seeded_dir).read_bytes() == before

    # 2. A manager opens it, with a note saying why.
    opened = boss_api.post("/api/admin/reopen", json={
        "username": WHO, "iso": W32, "note": "the effort figures were wrong",
    })
    assert opened.status_code == 200
    assert opened.json()["reopened"] is True and opened.json()["already"] is False
    assert opened.json()["state"] == clock.REOPENED
    assert opened.json()["note"] == "the effort figures were wrong"
    assert api.get(url).json()["state"] == clock.REOPENED

    # 3. The OWNER writes it, and the commit says the week was reopened when they did.
    saved = api.put(url, content=corrected, headers={"If-Match": services.revision_of(before)})
    assert saved.status_code == 200 and saved.json()["state"] == clock.REOPENED
    assert draft_path(seeded_dir).read_bytes() == corrected
    assert newest_body(seeded_dir).endswith("reopened=yes")

    # 4. The manager closes it, and it is a record again.
    relocked = boss_api.post("/api/admin/relock", json={"username": WHO, "iso": W32})
    assert relocked.status_code == 200
    assert relocked.json() == {"relocked": True, "who": WHO, "iso": W32, "state": clock.LOCKED}

    again = api.put(url, content=corrected + b"> and again\n",
                    headers={"If-Match": saved.json()["revision"]})
    assert again.status_code == 423
    assert draft_path(seeded_dir).read_bytes() == corrected

    assert week_audit(conn) == [
        (audit.WEEK_REOPEN, f"{WHO}/{W32}"),
        (audit.DRAFT_WRITE, f"{WHO}/{W32}"),
        (audit.WEEK_RELOCK, f"{WHO}/{W32}"),
    ]
    reopen_row, write_row, relock_row = conn.execute(
        "SELECT * FROM audit WHERE action IN (?, ?, ?, ?) ORDER BY id", WEEK_ACTIONS
    ).fetchall()
    assert reopen_row["actor_name"] == "boss" and relock_row["actor_name"] == "boss"
    assert write_row["actor_name"] == WHO
    assert '"reopened":true' in write_row["detail"]
    assert '"note":"the effort figures were wrong"' in reopen_row["detail"]


def test_the_reopen_row_is_closed_and_never_deleted(api, boss_api, conn, fake_now):
    """The row is the trail. Closing it is a second fact written beside the first, not a tidy-up:
    "who opened this and when" has to still be answerable a year later."""
    fake_now(MONDAY_W33)
    boss_api.post("/api/admin/reopen", json={"username": WHO, "iso": W32, "note": "wrong figures"})
    boss_api.post("/api/admin/relock", json={"username": WHO, "iso": W32})

    rows = reopen_rows(conn)
    assert len(rows) == 1
    row = rows[0]
    assert row["iso"] == W32 and row["note"] == "wrong figures"
    assert row["opened_at"] and row["opened_by"]
    assert row["closed_at"] and row["closed_by"]


def test_a_week_nobody_ever_wrote_can_be_written_late_once_it_is_reopened(api, boss_api, seeded_dir,
                                                                          fake_now):
    """Which is what makes the last sentence of `errors.locked` true. 2026-W30 has no file at all;
    the refusal says so and says a reopen is what changes it."""
    fake_now(WEDNESDAY_W32)
    url = f"/api/draft/{WHO}/{W30}"
    late = b"# nora - 2026-W30\n\n## lsio-driver\n\n### [T1] SPI driver\n- status: wip\n- did: -\n"

    refused = api.put(url, content=late, headers={"If-Match": "new"})
    assert refused.status_code == 423
    assert refused.json()["message"].endswith(
        "2026-W30 has no file; once reopened, a create or a Save in the editor can write it late."
    )

    boss_api.post("/api/admin/reopen", json={
        "username": WHO, "iso": W30, "note": "she was on leave; writing it up now",
    })
    saved = api.put(url, content=late, headers={"If-Match": "new"})
    assert saved.status_code == 200
    assert (seeded_dir / "weeks" / f"{WHO}-{W30}.md").read_bytes() == late


# --- what a reopen is not ----------------------------------------------------------------------------


def test_reopening_the_current_week_says_it_is_already_open(api, boss_api, conn, fake_now):
    fake_now(WEDNESDAY_W32)
    response = boss_api.post("/api/admin/reopen", json={"username": WHO, "iso": W32, "note": ""})

    assert response.status_code == 409
    assert response.json() == {
        "error": "already_open",
        "message": (
            '"2026-W32" is the current week — it is already open. Nothing was changed: a reopen '
            "is for a week that has ended."
        ),
        "detail": {"iso": W32},
    }
    assert reopen_rows(conn) == []


def test_reopening_a_week_that_has_not_started_is_refused(api, boss_api, conn, fake_now):
    fake_now(WEDNESDAY_W32)
    response = boss_api.post("/api/admin/reopen", json={"username": WHO, "iso": "2026-W40",
                                                        "note": ""})
    assert response.status_code == 422
    assert response.json()["error"] == "future_week"
    assert reopen_rows(conn) == []


def test_reopening_for_a_name_that_has_no_account_is_404(api, boss_api, conn, fake_now):
    fake_now(MONDAY_W33)
    response = boss_api.post("/api/admin/reopen", json={"username": "nobody", "iso": W32,
                                                        "note": ""})
    assert response.status_code == 404
    assert response.json() == {
        "error": "unknown_who",
        "message": 'No user named "nobody". Users are created by the manager in the web UI.',
        "detail": {"who": "nobody"},
    }
    assert reopen_rows(conn) == []


def test_a_reporter_cannot_reopen_anything_not_even_their_own_week(api, conn, fake_now):
    """Not `permission_denied`, which is about one person's reports and would read as nonsense
    here. This names which jobs are a manager's, so somebody who expected to be one knows what to
    ask for."""
    fake_now(MONDAY_W33)
    response = api.post("/api/admin/reopen", json={"username": WHO, "iso": W32, "note": "please"})

    assert response.status_code == 403
    assert response.json() == {
        "error": "not_a_manager",
        "message": (
            "You are signed in as nora, who is not a manager. Creating users, granting access and "
            "reopening a week are a manager's job."
        ),
        "detail": {"actor": WHO},
    }
    assert reopen_rows(conn) == []
    assert api.post("/api/admin/relock", json={"username": WHO, "iso": W32}).status_code == 403


def test_reopening_twice_is_one_reopen_and_the_first_note_is_the_record(api, boss_api, conn,
                                                                        fake_now):
    """A manager clicking twice meant it once. One live row per week — the partial unique index in
    db.py says so, and this says what the caller sees when it happens."""
    fake_now(MONDAY_W33)
    payload = {"username": WHO, "iso": W32, "note": "the effort figures"}
    first = boss_api.post("/api/admin/reopen", json=payload)
    second = boss_api.post("/api/admin/reopen", json={**payload, "note": "a different note"})

    assert first.status_code == second.status_code == 200
    assert first.json()["already"] is False and second.json()["already"] is True
    assert second.json()["note"] == "the effort figures"
    assert first.json()["opened_at"] == second.json()["opened_at"]

    assert len(reopen_rows(conn)) == 1
    assert [a for a, _s in week_audit(conn)] == [audit.WEEK_REOPEN]


def test_relocking_a_week_that_is_not_open_says_so_and_changes_nothing(api, boss_api, conn,
                                                                       fake_now):
    fake_now(MONDAY_W33)
    response = boss_api.post("/api/admin/relock", json={"username": WHO, "iso": "2026-W28"})

    assert response.status_code == 404
    assert response.json() == {
        "error": "no_reopen",
        "message": (
            "There is no open reopen for nora 2026-W28. Nothing was changed — that week is locked "
            "already."
        ),
        "detail": {"who": WHO, "iso": "2026-W28"},
    }
    assert week_audit(conn) == []


def test_a_reopen_is_about_one_person_and_one_week(api, boss_api, conn, colleague, fake_now):
    """It opens nora's 2026-W32 and nothing else — not hoa's week of the same name, and not nora's
    week before it."""
    fake_now(MONDAY_W33)
    boss_api.post("/api/admin/reopen", json={"username": WHO, "iso": W32, "note": ""})

    cfg = api.app.state.cfg
    assert clock.week_state(conn, cfg, WHO, W32) == clock.REOPENED
    assert clock.week_state(conn, cfg, WHO, "2026-W31") == clock.LOCKED
    assert clock.week_state(conn, cfg, "hoa", W32) == clock.LOCKED
