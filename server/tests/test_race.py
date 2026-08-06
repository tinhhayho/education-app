"""Two saves of one week landing at the same moment, twenty-five times over.

Never two people: nobody writes somebody else's report, so both racers here are the same person
signed in twice — a browser tab left open next to a second one, an editor and an assistant, a
retry that was not as lost as it looked. That is the collision this system will actually meet.

There is no merge in it and there never will be: two drafts of one week are two accounts of what
somebody did, and picking bytes out of each would produce a third that nobody wrote. So the
contract is exactly this — one save lands, the other is told the file moved, and the person who was
refused still has their text in front of them.

What makes this a real test rather than a description of one is that the two requests go through
the real application from two threads, each with its own event loop (a `TestClient` that was never
entered as a context manager starts one per request — see `conftest.other_client`). The window
between reading a revision and committing new bytes is genuinely open, and `services.DATA_LOCK`
plus the revision check are what close it.

Twenty-five rounds rather than one, because a race that is lost half the time still passes once.
"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from server import audit, services, weekfs

from .conftest import WHO, git_subjects, other_client

WEDNESDAY_W32 = "2026-08-05T09:00:00"
W32 = "2026-W32"

# Each round is one commit and one re-render of the whole folder. Twenty-five is what the phase
# asks for and it runs in a few seconds; there is nothing magic about the number beyond "more than
# enough for a fifty-fifty race to have come out both ways".
ROUNDS = 25


@pytest.fixture
def racers(client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir) -> tuple:
    """Two independently signed-in clients over one running application, and a third for reading.

    `client` is here to have run the lifespan — the ctx and the loaded week.py live on the app —
    and is not used for the racing itself.
    """
    return (
        other_client(client.app, conn, reporter),
        other_client(client.app, conn, reporter),
        other_client(client.app, conn, reporter),
    )


def draft_path(data_dir):
    return data_dir / "weeks" / f"{WHO}-{W32}.md"


def audit_rows(conn, action):
    return conn.execute(
        "SELECT * FROM audit WHERE action = ? ORDER BY id", (action,)
    ).fetchall()


def run_together(calls) -> None:
    """Start every callable and release them at the same instant. Raises what any of them raised."""
    gate = threading.Barrier(len(calls))
    failures: list[BaseException] = []

    def wrapped(fn):
        def go() -> None:
            gate.wait(timeout=60)
            try:
                fn()
            except BaseException as exc:            # noqa: BLE001 - re-raised on the main thread
                failures.append(exc)
        return go

    threads = [threading.Thread(target=wrapped(fn)) for fn in calls]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
        assert not t.is_alive(), "a request thread did not finish"
    if failures:
        raise failures[0]


def test_two_saves_from_one_revision_leave_one_winner_one_412_and_one_commit(
    racers, conn, seeded_dir, fake_now
):
    """The whole contract, twenty-five times.

    Round by round: both clients read the same revision, both PUT different bytes against it, and
    afterwards exactly one 200 and one 412 came back, the file holds the winner's bytes and only
    the winner's, git gained exactly one commit, and exactly one row was written down as a save.
    The refusal names the revision that is now current, which is the one the winner just made — so
    the person who was refused can re-read, carry their changes over and save again.
    """
    fake_now(WEDNESDAY_W32)
    first, second, _reader = racers
    url = f"/api/draft/{WHO}/{W32}"
    outcomes: list[tuple[str, str]] = []

    for round_number in range(ROUNDS):
        base = draft_path(seeded_dir).read_bytes()
        revision = services.revision_of(base)
        assert first.get(url).json()["revision"] == revision == second.get(url).json()["revision"]

        bodies = {
            "a": base + f"\n> A was here in round {round_number}\n".encode(),
            "b": base + f"\n> B was here in round {round_number}\n".encode(),
        }
        commits_before = len(git_subjects(seeded_dir))
        saves_before = len(audit_rows(conn, audit.DRAFT_WRITE))
        results: dict[str, object] = {}

        def put(tag: str, client: TestClient):
            def go() -> None:
                results[tag] = client.put(
                    url, content=bodies[tag], headers={"If-Match": revision}
                )
            return go

        run_together([put("a", first), put("b", second)])

        assert sorted(r.status_code for r in results.values()) == [200, 412], round_number
        winner = next(t for t, r in results.items() if r.status_code == 200)
        loser = next(t for t, r in results.items() if r.status_code == 412)
        outcomes.append((winner, loser))

        # The file is one of the two drafts, whole, and it is the winner's.
        stored = draft_path(seeded_dir).read_bytes()
        assert stored == bodies[winner], round_number
        assert results[winner].json()["revision"] == services.revision_of(stored)
        assert results[winner].headers["ETag"].strip('"') == services.revision_of(stored)

        # The other one was told what happened, in the words errors.py wrote, and nothing of theirs
        # was written.
        refusal = results[loser].json()
        assert refusal["error"] == "revision_mismatch"
        assert refusal["detail"] == {"based_on": revision, "current": services.revision_of(stored)}
        assert stored != bodies[loser], "the refused draft was written anyway"

        # One save, one commit, one row. Not two, and not none.
        subjects = git_subjects(seeded_dir)
        assert len(subjects) == commits_before + 1, round_number
        assert subjects[0] == f"week: draft {WHO} {W32}"
        assert len(audit_rows(conn, audit.DRAFT_WRITE)) == saves_before + 1, round_number

    assert len(outcomes) == ROUNDS
    assert {loser for _winner, loser in outcomes} <= {"a", "b"}


def test_a_reader_never_sees_half_a_file_while_saves_are_landing(racers, seeded_dir, fake_now):
    """`atomic_write` promises a reader sees either the old file or the new one, never half of
    either. Reads take no lock at all — that is deliberate — so the promise is the only thing
    standing between somebody opening their report mid-save and a truncated week.

    The reader goes through the API, which reads the bytes, hashes them and hands back a revision;
    every revision it ever sees must be one that was actually written.
    """
    fake_now(WEDNESDAY_W32)
    writer, _second, reader = racers
    url = f"/api/draft/{WHO}/{W32}"
    base = draft_path(seeded_dir).read_bytes()

    written = [base]
    seen: list[str] = []
    stop = threading.Event()

    def save() -> None:
        try:
            for n in range(8):
                content = base + f"\n> save number {n}\n".encode()
                response = writer.put(
                    url, content=content,
                    headers={"If-Match": services.revision_of(written[-1])},
                )
                assert response.status_code == 200, response.text
                written.append(content)
        finally:
            stop.set()

    def read() -> None:
        while not stop.is_set():
            body = reader.get(url).json()
            seen.append(body["revision"])
            assert body["bytes"] == len(body["content"].encode("utf-8"))

    run_together([save, read])

    known = {services.revision_of(c) for c in written}
    assert seen, "the reader never got a response"
    assert set(seen) <= known, "a read returned bytes that were never saved"
    assert draft_path(seeded_dir).read_bytes() == written[-1]


def test_the_second_save_waits_for_the_first_and_is_then_refused_on_the_revision(
    racers, seeded_dir, fake_now, monkeypatch
):
    """The round above proves the outcome; this one proves the mechanism.

    The first save is held open inside its commit, and the second is not started until it is
    definitely in there. The second one therefore begins while the first holds `DATA_LOCK`, and
    what happens to it — waiting, then being refused because the file moved — is the behaviour the
    lock exists for. Without it the second request would read the file the first had not written
    yet, find its revision current, and overwrite a save that was in flight.
    """
    fake_now(WEDNESDAY_W32)
    first, second, _reader = racers
    url = f"/api/draft/{WHO}/{W32}"
    base = draft_path(seeded_dir).read_bytes()
    revision = services.revision_of(base)

    real_commit = services.gitstore.commit
    inside = threading.Event()
    held = 0.2

    def slow_commit(*args, **kwargs):
        inside.set()
        time.sleep(held)
        return real_commit(*args, **kwargs)

    monkeypatch.setattr(services.gitstore, "commit", slow_commit)
    results: dict[str, object] = {}
    waited: dict[str, float] = {}

    def save_a() -> None:
        results["a"] = first.put(url, content=base + b"\n> A\n", headers={"If-Match": revision})

    def save_b() -> None:
        assert inside.wait(timeout=30), "the first save never reached its commit"
        started = time.monotonic()
        results["b"] = second.put(url, content=base + b"\n> B\n", headers={"If-Match": revision})
        waited["b"] = time.monotonic() - started

    run_together([save_a, save_b])

    assert results["a"].status_code == 200
    assert results["b"].status_code == 412
    assert results["b"].json()["detail"]["current"] == services.revision_of(base + b"\n> A\n")
    assert draft_path(seeded_dir).read_bytes() == base + b"\n> A\n"
    # It really waited: it could not have been refused any earlier than the moment the first save
    # let go of the lock.
    assert waited["b"] >= held / 2, waited


def test_the_manifest_a_page_is_cached_under_follows_the_saves(racers, seeded_dir, fake_now):
    """One page per person in the cache, keyed by the whole folder. After a burst of saves there is
    exactly one cached page and it is the one for the folder as it now stands — an old key left
    lying about is a page somebody could be handed after their week changed."""
    fake_now(WEDNESDAY_W32)
    first, second, _reader = racers
    url = f"/api/draft/{WHO}/{W32}"

    for round_number in range(3):
        base = draft_path(seeded_dir).read_bytes()
        revision = services.revision_of(base)
        results: dict[str, object] = {}

        def put(tag: str, client: TestClient, marker: str):
            def go() -> None:
                results[tag] = client.put(
                    url, content=base + f"\n> {marker} {round_number}\n".encode(),
                    headers={"If-Match": revision},
                )
            return go

        run_together([put("a", first, "A"), put("b", second, "B")])
        assert sorted(r.status_code for r in results.values()) == [200, 412]

    cached = sorted((seeded_dir / "cache" / "render" / WHO).iterdir())
    assert [p.stem for p in cached] == [weekfs.manifest(seeded_dir)[:16]]
