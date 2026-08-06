"""`/healthz`, and what starting the server writes down.

The health check is the one endpoint with no authentication, so it is also the one that has to be
tested for what it does NOT say. And startup is the first thing in the audit table: a log that
cannot tell you when the process came up cannot tell you what happened before or after it.
"""
from __future__ import annotations

import json
import os

import pytest

from server import __version__, audit, db, gitstore, weekfs


def test_healthz_reports_the_database_alongside_the_directory(client, data_dir):
    body = client.get("/healthz").json()
    assert body["ok"] is True
    assert body["version"] == __version__
    assert body["checks"]["db"] is True
    assert body["checks"]["data_dir_writable"] is True
    assert body["checks"]["flock_held"] is True
    assert body["checks"]["weekpy_sha_match"] is True
    # The MCP session manager, started by the lifespan `client` has run. A process that serves
    # every page and cannot answer a single agent is running and half-useless.
    assert body["checks"]["mcp"] is True
    assert body["checks"]["git_head"] == gitstore.head(data_dir)


def test_ok_is_every_boolean_check_and_git_head_is_not_one_of_them(client, app):
    """`git_head` is a string an operator reads, and there is no value of it that means unhealthy."""
    body = client.get("/healthz").json()
    booleans = {k: v for k, v in body["checks"].items() if isinstance(v, bool)}
    assert set(booleans) == {"data_dir_writable", "flock_held", "weekpy_sha_match", "db", "mcp"}
    assert body["ok"] == all(booleans.values())

    app.state.db.close()  # the connection goes; the process is still alive and still answers
    after = client.get("/healthz")
    assert after.status_code == 200, "healthz answers 200 while the process lives; read `ok`"
    assert after.json()["checks"]["db"] is False
    assert after.json()["ok"] is False


def test_a_tampered_copy_of_week_py_makes_ok_false_and_the_status_stays_200(client, data_dir):
    """Everything is probed live, not remembered from startup.

    A copy of week.py that changed underneath the process is the one failure here that says
    nothing has gone wrong yet AND that every render from now on is being done by a tool nobody
    checked. The server keeps answering — it is running and reachable — and `ok` is how an
    operator finds out. Restored at the end, because a fixture that leaves a broken directory
    behind fails the NEXT test somewhere that says nothing about why.
    """
    weekpy = data_dir / "week.py"
    original = weekpy.read_bytes()
    assert client.get("/healthz").json()["checks"]["weekpy_sha_match"] is True
    try:
        weekpy.write_bytes(original + b"\n# somebody edited the copy\n")
        response = client.get("/healthz")
        assert response.status_code == 200, "the process is alive; 200 with ok:false is the answer"
        assert response.json()["checks"]["weekpy_sha_match"] is False
        assert response.json()["ok"] is False
        # And nothing else was dragged down with it: one check failing is one fact.
        assert response.json()["checks"]["db"] is True
        assert response.json()["checks"]["data_dir_writable"] is True
    finally:
        weekpy.write_bytes(original)
    assert client.get("/healthz").json()["ok"] is True


def test_a_lock_file_that_is_no_longer_ours_makes_ok_false(client, data_dir):
    """Both ways the lock stops meaning anything, and the second is the dangerous one.

    The check is identity — same device, same inode — and not "can I lock it": re-locking our own
    descriptor would always succeed and prove nothing. What actually goes wrong is that somebody
    deletes or replaces `.lock` while we run, after which our flock is on an unlinked inode and
    the NEXT process locks a different file and starts happily. Two servers, one directory,
    law 5 gone, and nothing in any log.

    Moved aside rather than deleted, so the original inode — the one this process is holding —
    comes back at the end.
    """
    lock = data_dir / weekfs.LOCK_NAME
    aside = data_dir / "lock-moved-aside"
    assert client.get("/healthz").json()["checks"]["flock_held"] is True
    try:
        lock.rename(aside)  # gone: nothing to compare against
        gone = client.get("/healthz")
        assert gone.status_code == 200
        assert gone.json()["checks"]["flock_held"] is False
        assert gone.json()["ok"] is False

        lock.write_bytes(b"")  # replaced: a file is there, and it is not the one we locked
        impostor = client.get("/healthz")
        assert impostor.status_code == 200
        assert impostor.json()["checks"]["flock_held"] is False, (
            "a NEW .lock reads as held; the check is a stat and not an identity"
        )
        assert impostor.json()["ok"] is False
    finally:
        lock.unlink(missing_ok=True)
        aside.rename(lock)
    restored = client.get("/healthz").json()
    assert restored["checks"]["flock_held"] is True
    assert restored["ok"] is True


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a read-only directory anyway")
def test_a_data_directory_that_went_read_only_makes_ok_false(client, data_dir):
    """The failure this endpoint exists for: a server that is running, reachable, and cannot
    record a single week. Mode bits are not the question — `probe_writable` writes a file, which
    is the only honest way to ask."""
    before = data_dir.stat().st_mode
    try:
        data_dir.chmod(0o555)
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json()["checks"]["data_dir_writable"] is False
        assert response.json()["ok"] is False
    finally:
        data_dir.chmod(before)
    assert client.get("/healthz").json()["ok"] is True


def test_healthz_still_says_nothing_a_stranger_could_not_learn_by_connecting(client, reporter):
    text = client.get("/healthz").text
    for secret in ("password", "scrypt", "token", "instance_id", "nora"):
        assert secret not in text, f"{secret!r} is on the open endpoint"


def test_starting_the_server_is_written_down(client, data_dir):
    """One row per startup, via='system' — nobody asked for it, the server did it because it
    started. It is what makes "what happened before the restart" a question with an answer."""
    conn = db.connect(data_dir)
    try:
        rows = conn.execute(
            "SELECT * FROM audit WHERE action = ? ORDER BY id", (audit.SERVER_START,)
        ).fetchall()
        assert len(rows) == 1
        assert (rows[0]["via"], rows[0]["actor_name"], rows[0]["actor_id"]) == (
            "system", "system", None,
        )
        assert rows[0]["subject"] == str(data_dir)
        detail = json.loads(rows[0]["detail"])
        assert detail["version"] == __version__
        assert detail["instance_id"] == db.instance_id(conn)
        assert detail["pid"] > 0
    finally:
        conn.close()


def test_the_weekpy_sync_that_opened_the_directory_is_written_down(client, data_dir, boot):
    """Bootstrap runs before the database exists, so the row for it is written at startup, with
    the commit that made the change already in it."""
    conn = db.connect(data_dir)
    try:
        rows = conn.execute(
            "SELECT * FROM audit WHERE action = ? ORDER BY id", (audit.WEEKPY_SYNC,)
        ).fetchall()
        assert len(rows) == 1, "the fixture directory was created by this bootstrap"
        assert (rows[0]["via"], rows[0]["actor_name"]) == ("system", "system")
        assert rows[0]["git_commit"] == boot.weekpy_commit
        assert json.loads(rows[0]["detail"]) == {"sha256": boot.weekpy_sha, "by": "server"}
    finally:
        conn.close()


def test_an_unknown_route_is_a_404_and_not_a_login_prompt(client):
    assert client.get("/nothing-here").status_code == 404
