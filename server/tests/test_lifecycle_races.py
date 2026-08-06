"""What happens to a week's STATE while somebody is in the middle of writing it.

test_race.py is about two people saving one week. This is about the other kind of collision: the
save is fine, the week under it moves. A manager relocks while a save is queued behind another
one's git commit; two managers click reopen together; two click relock together. None of those is
exotic — a save holds `DATA_LOCK` through an atomic write, a commit and a render, so "queued behind
somebody" is the ordinary state of the second request in a busy minute, and a button clicked twice
is what a button is.

Three rules are being defended, and each of these tests failed before the line that defends it:

  * **Law 7 is enforced at the instant the bytes land**, not at the instant the request arrived.
    `put_draft` asks `_require_writable` inside `DATA_LOCK` for exactly this reason.
  * **A reopen that is already open is not a failure.** `services.reopen` says so in its docstring;
    the partial unique index is what makes it true even when two of them arrive together.
  * **A relock closes a reopen once.** The row carries who closed it and when, and that is the trail
    for law 7's one sanctioned exception — so the second relock must be refused, not allowed to
    overwrite the first one's name.
"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from server import audit, clock, errors, services

from .conftest import WHO, git_subjects, other_client

MONDAY_W33 = "2026-08-10T00:00:00"   # W32 has ended; W33 is the current week
W32, W33 = "2026-W32", "2026-W33"


def audit_rows(conn: sqlite3.Connection, action: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM audit WHERE action = ? ORDER BY id", (action,)).fetchall()


def live_reopens(conn: sqlite3.Connection, iso: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT r.* FROM reopens r JOIN users u ON u.id = r.user_id "
        "WHERE u.username = ? AND r.iso = ? AND r.closed_at IS NULL",
        (WHO, iso),
    ).fetchall()


# --- a relock landing while a save is queued --------------------------------------------------


def test_a_relock_during_a_queued_save_refuses_the_save_and_writes_nothing(
    client: TestClient, conn, reporter, manager, seeded_dir, fake_now, monkeypatch
):
    """The week closes while the save is waiting its turn, and the save is refused.

    Three requests, in a shape a busy minute produces by itself:

      A  saves the CURRENT week and is held inside its commit, holding `DATA_LOCK`
      B  saves a REOPENED past week — passes routing, then queues on the same lock
      C  the manager relocks that past week, which touches the database only and does not queue

    B's answer must come from the world as it is when B writes, not as it was when B arrived. If
    the state is read before the lock, B writes and commits a week that was closed while it waited,
    and the audit trail ends up holding the relock row and then a committed write of the week it
    closed — which is law 7 broken with the evidence attached.
    """
    fake_now(MONDAY_W33)
    saver = other_client(client.app, conn, reporter)
    holder = other_client(client.app, conn, reporter)
    boss_client = other_client(client.app, conn, manager)

    # W33 is the current week and has no file yet; make one so the holder has something to save.
    assert holder.post(f"/api/weeks/{WHO}/{W33}").status_code == 201
    reopened = boss_client.post(
        "/api/admin/reopen", json={"username": WHO, "iso": W32, "note": "a correction"}
    )
    assert reopened.status_code == 200, reopened.text
    assert clock.week_state(conn, client.app.state.cfg, WHO, W32) == clock.REOPENED

    past = seeded_dir / "weeks" / f"{WHO}-{W32}.md"
    past_before = past.read_bytes()
    current_url = f"/api/draft/{WHO}/{W33}"
    past_url = f"/api/draft/{WHO}/{W32}"
    current_revision = holder.get(current_url).json()["revision"]
    past_revision = saver.get(past_url).json()["revision"]

    real_commit = services.gitstore.commit
    inside = threading.Event()
    held = 0.6

    def slow_commit(*args, **kwargs):
        inside.set()
        time.sleep(held)
        return real_commit(*args, **kwargs)

    monkeypatch.setattr(services.gitstore, "commit", slow_commit)

    results: dict[str, object] = {}
    waited: dict[str, float] = {}
    commits_before = len(git_subjects(seeded_dir))

    def hold_the_lock() -> None:
        results["A"] = holder.put(
            current_url, content=b"# holding the lock\n", headers={"If-Match": current_revision}
        )

    def queued_save() -> None:
        assert inside.wait(timeout=30), "the first save never reached its commit"
        started = time.monotonic()
        results["B"] = saver.put(
            past_url, content=past_before + b"\n> written while it was being closed\n",
            headers={"If-Match": past_revision},
        )
        waited["B"] = time.monotonic() - started

    def relock() -> None:
        assert inside.wait(timeout=30)
        time.sleep(held / 4)          # B is queued on the lock by now; A still holds it
        results["C"] = boss_client.post("/api/admin/relock", json={"username": WHO, "iso": W32})

    threads = [threading.Thread(target=f) for f in (hold_the_lock, queued_save, relock)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
        assert not t.is_alive(), "a request thread did not finish"

    assert results["A"].status_code == 200
    assert results["C"].status_code == 200
    # It really did queue — otherwise this test proves nothing about the order of anything.
    assert waited["B"] >= held / 2, waited

    refusal = results["B"]
    assert refusal.status_code == 423, refusal.text
    assert refusal.json() == {
        "error": "locked",
        "message": errors.locked(W32, clock.sunday_of(W32), file_exists=True).text,
        "detail": {"iso": W32, "sunday": clock.sunday_of(W32), "file_exists": True},
    }

    # Nothing of B's landed: not in the file, not in git, not in the trail.
    assert past.read_bytes() == past_before
    subjects = git_subjects(seeded_dir)
    assert len(subjects) == commits_before + 1
    assert subjects[0] == f"week: draft {WHO} {W33}"
    assert [str(r["subject"]) for r in audit_rows(conn, audit.DRAFT_WRITE)] == [f"{WHO}/{W33}"]


# --- two managers, one button ------------------------------------------------------------------


def test_a_second_reopen_that_loses_the_index_race_is_told_it_is_already_open(
    ctx: services.Ctx, boss, reporter, seeded_dir, fake_now, monkeypatch
):
    """Two reopens arriving together: one row, one audit row, and nobody sees a failure.

    The sequential double-click returns early on the live row it finds. The concurrent one cannot:
    both callers look, both find nothing, and the second INSERT meets `reopens_live`. Forced here
    rather than raced, because a race that reproduces fifteen times in a hundred is not a
    regression test — `_active_reopen` is made to answer "nothing open" once, which is exactly what
    the losing caller sees.
    """
    fake_now(MONDAY_W33)
    first = services.reopen(ctx, boss, WHO, W32, "the first click")
    assert first["already"] is False

    real = services._active_reopen
    blind = {"left": 1}

    def once_blind(*args, **kwargs):
        if blind["left"]:
            blind["left"] -= 1
            return None
        return real(*args, **kwargs)

    monkeypatch.setattr(services, "_active_reopen", once_blind)

    second = services.reopen(ctx, boss, WHO, W32, "the second click")

    assert second["already"] is True
    assert second["note"] == "the first click", "the second click rewrote the first one's note"
    assert second["state"] == clock.REOPENED
    assert len(live_reopens(ctx.conn, W32)) == 1
    # One reopen happened, so the trail says it once.
    assert len(audit_rows(ctx.conn, audit.WEEK_REOPEN)) == 1


def test_a_second_relock_that_loses_the_race_is_refused_and_keeps_the_first_ones_name(
    ctx: services.Ctx, boss, manager, reporter, conn, seeded_dir, fake_now, monkeypatch
):
    """Two relocks arriving together: the second is told there is nothing open.

    The row is the trail for law 7's one exception, and `closed_by` and `closed_at` on it are the
    manager who ended the exception and the minute they did. A second UPDATE that matched on the id
    alone would overwrite both with somebody else's — and write a second audit row saying the week
    was closed twice. `AND closed_at IS NULL` is what makes the UPDATE the thing that decides.
    """
    fake_now(MONDAY_W33)
    services.reopen(ctx, boss, WHO, W32, "a correction")
    services.relock(ctx, boss, WHO, W32)

    closed = conn.execute(
        "SELECT r.* FROM reopens r JOIN users u ON u.id = r.user_id "
        "WHERE u.username = ? AND r.iso = ? ORDER BY r.id DESC LIMIT 1",
        (WHO, W32),
    ).fetchone()
    assert closed["closed_at"] and closed["closed_by"] == int(manager["id"])
    relocks_before = len(audit_rows(conn, audit.WEEK_RELOCK))

    # What the losing caller saw: the row, still looking open, a moment before the winner's UPDATE.
    monkeypatch.setattr(services, "_active_reopen", lambda *a, **k: closed)

    with pytest.raises(errors.WrError) as raised:
        services.relock(ctx, boss, WHO, W32)
    assert raised.value.code == "no_reopen"
    assert raised.value.http_status == 404
    assert raised.value.text == errors.no_reopen(WHO, W32).text

    after = conn.execute("SELECT * FROM reopens WHERE id = ?", (int(closed["id"]),)).fetchone()
    assert after["closed_at"] == closed["closed_at"]
    assert after["closed_by"] == closed["closed_by"]
    assert len(audit_rows(conn, audit.WEEK_RELOCK)) == relocks_before
