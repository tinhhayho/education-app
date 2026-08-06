"""The first day: an account, no files, and nothing to render.

This page exists because week.py's own refusal is the wrong answer here, not because a blank screen
looks unfinished. `no week files: looked for weeks/<who>-YYYY-Www.md — run: python3 week.py
--new-week <who> --sample` names a command somebody with a browser and no terminal cannot run. So
the report is replaced by the three ways to make a first week — and by nothing else, because a
fourth choice on the first day is a decision nobody has the information to make yet.

What the three do is week.py's, run as `--new-week` in a staged snapshot: the sample form, the
blank two-domain form, and the manual. Each test below compares what landed in `weeks/` with what
the tool itself produces for that person, so the server is never the thing that decides what a
first week looks like.

And the fourth case, which is the one that damages a record if it is wrong: pressing Start on a
week that already has a file. That file IS this week's draft — the playbook in AGENTS.md says so in
as many words — so it opens, carrying week.py's refusal as a sentence, and not one byte moves.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import audit, auth, errors, weekfs

from .conftest import (
    WEDNESDAY_W32, WHO, git_subjects, run_weekpy, shown, sign_in_web, textarea_of,
)

W32 = "2026-W32"


@pytest.fixture
def second_fresh(
    client: TestClient, conn: sqlite3.Connection, manager, seeded_dir, fake_now
) -> TestClient:
    """A SECOND first day, in its own browser. `fresh` is `moc`; this one is `lan`.

    Two of them because the two ways of starting a week are exclusive — `--sample` refuses to run
    for somebody who already has weeks — so testing both on one account would test the refusal
    rather than the two forms.
    """
    fake_now(WEDNESDAY_W32)
    other = TestClient(client.app)
    user = auth.create_user(conn, "lan", "lan-password", display_name="Lan")
    other.wr_csrf = sign_in_web(other, conn, user)  # type: ignore[attr-defined]
    return other


def week_of(data_dir: Path, who: str, iso: str = W32) -> Path:
    return data_dir / "weeks" / f"{who}-{iso}.md"


# --- what the first day looks like -----------------------------------------------------------------


def test_somebody_with_no_weeks_gets_exactly_three_choices_and_no_report(fresh: TestClient):
    """Three, and no fourth. There is nothing to frame, so there is no frame."""
    page = fresh.get("/me").text
    assert "<iframe" not in page
    assert page.count('<section class="choice">') == 3
    assert "Nothing on record yet" in page

    # The three, each of them a thing that can actually be pressed.
    assert 'name="sample" value="1"' in page              # a filled example
    assert page.count('action="/start-week"') == 2        # and a blank one
    assert '<a class="btn" href="/manual">Read the form manual</a>' in page
    # The whole toolbar is not drawn: every button on it leads to a page about weeks that do not
    # exist yet. Signing out is the exception, because it always has to be possible.
    assert "Edit this week" not in page
    assert 'action="/logout"' in page


def test_the_filled_example_is_offered_in_week_pys_own_words(fresh: TestClient, data_dir: Path):
    """The phrase on the page is a quotation, so this checks the tool still says it."""
    phrase = "filled with an illustrative example — overwrite every line of it"
    assert phrase in fresh.get("/me").text
    proc = run_weekpy(data_dir, "--new-week", "sam", "--sample")
    assert proc.returncode == 0, proc.stderr
    assert phrase in proc.stdout


def test_somebody_who_has_weeks_never_sees_the_first_day(web: TestClient):
    """The onboarding page is about having nothing, not about being new. nora has four files, so
    the report is what is drawn — and none of the three choices is anywhere on it."""
    page = web.get("/me").text
    assert f'<iframe class="frame" src="/report/{WHO}"' in page
    assert "Nothing on record yet" not in page
    assert '<section class="choice">' not in page


# --- the two forms ---------------------------------------------------------------------------------


def test_the_filled_example_writes_week_pys_own_sample_and_opens_the_editor(
    fresh: TestClient, seeded_dir: Path, boot
):
    """Byte for byte what `week.py --new-week moc 2026-W32 --sample` writes. Not a copy of the
    sample kept here — a second implementation of the form is a second answer to what it says."""
    response = fresh.post(
        "/start-week", data={"csrf": fresh.wr_csrf, "sample": "1"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/me/edit?iso={W32}"

    written = week_of(seeded_dir, "moc").read_bytes()
    # The same command, run again against a snapshot of the weeks OLDER than this one — which for
    # a first week is none of them, so what comes back is what week.py writes for a first week.
    theirs, _out, _err, code = weekfs.staged_new_week(boot, "moc", W32, sample=True)
    assert code == 0 and theirs is not None
    assert written == theirs

    assert b"[T1] SPI driver: DMA descriptor path" in written
    assert b"[Q1] does the next FPGA image carry the new pinmux table?" in written
    assert textarea_of(fresh.get(f"/me/edit?iso={W32}").text) == written.decode("utf-8")


def test_starting_empty_writes_the_two_placeholder_domains(
    second_fresh: TestClient, seeded_dir: Path, boot, ctx
):
    """The blank first week: two placeholder domains to rename, the question section, and the
    manual at the top. No task, because nobody has said what they are working on."""
    response = second_fresh.post(
        "/start-week", data={"csrf": second_fresh.wr_csrf}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/me/edit?iso={W32}"

    written = week_of(seeded_dir, "lan").read_text(encoding="utf-8")
    for domain in ctx.mod.PLACEHOLDER_DOMAINS:
        assert f"## {domain}" in written
    assert f"## {ctx.mod.QUESTIONS}" in written
    # No task, and no sample. Past the manual, which quotes the task line shape at people.
    body = [ln for ln in written.splitlines() if not ln.startswith(ctx.mod.MANUAL_MARK)]
    assert not [ln for ln in body if ln.startswith(ctx.mod.TASK_MARK)]
    assert "SPI driver" not in written

    theirs, _out, _err, code = weekfs.staged_new_week(boot, "lan", W32)
    assert code == 0 and theirs is not None
    assert written.encode("utf-8") == theirs


def test_a_first_week_is_a_record_the_moment_it_is_written(
    fresh: TestClient, seeded_dir: Path, conn: sqlite3.Connection
):
    """A file in `weeks/` with no commit behind it is not a record. The order is audit row, bytes,
    commit, hash back onto the row — and the row is what says who asked for it."""
    fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)

    assert f"week: create moc {W32}" in git_subjects(seeded_dir)
    row = conn.execute(
        "SELECT * FROM audit WHERE action = ? ORDER BY id DESC", (audit.WEEK_CREATE,)
    ).fetchone()
    assert (row["actor_name"], row["via"], row["subject"]) == ("moc", "web", f"moc/{W32}")
    assert row["git_commit"]


# --- pressing Start on a week that is already there ------------------------------------------------


def test_starting_a_week_that_exists_opens_it_and_moves_nothing(
    fresh: TestClient, seeded_dir: Path, conn: sqlite3.Connection
):
    """That file IS this week's draft. It opens, week.py's refusal is carried onto the page as a
    sentence, and the bytes on disk are exactly the ones that were there."""
    made = fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)
    assert made.headers["location"] == f"/me/edit?iso={W32}"
    before = week_of(seeded_dir, "moc").read_bytes()
    commits = git_subjects(seeded_dir)
    creates = conn.execute(
        "SELECT count(*) FROM audit WHERE action = ?", (audit.WEEK_CREATE,)
    ).fetchone()[0]

    again = fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)
    assert again.status_code == 303
    assert again.headers["location"] == f"/me/edit?iso={W32}&flash=exists"

    # Nothing was written: not the file, not a commit, not a second create row.
    assert week_of(seeded_dir, "moc").read_bytes() == before
    assert git_subjects(seeded_dir) == commits
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ?", (audit.WEEK_CREATE,)
    ).fetchone()[0] == creates

    # And the sentence is on the page the redirect lands on, rebuilt from the file that is there.
    page = fresh.get(again.headers["location"])
    revision = weekfs.sha256_bytes(before)
    assert errors.create_exists(f"weeks/moc-{W32}.md", revision).text in shown(page)
    assert textarea_of(page.text) == before.decode("utf-8")


def test_the_url_carries_a_code_and_never_the_sentence(fresh: TestClient):
    """The wording lives in errors.py and is rebuilt on the page from the file it is about. A
    sentence in a query string would be a second copy of it, editable by whoever sent the link."""
    fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)
    again = fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)
    assert again.headers["location"].endswith("&flash=exists")
    assert "already exists" not in again.headers["location"]

    # A flash nobody set says nothing at all, and a made-up one is ignored rather than shown.
    quiet = fresh.get(f"/me/edit?iso={W32}&flash=whatever")
    assert quiet.status_code == 200
    assert "already exists" not in shown(quiet)


def test_asking_for_a_sample_when_you_already_have_weeks_is_week_pys_refusal(
    web: TestClient, seeded_dir: Path
):
    """`--sample` writes a FIRST week. nora has four, so the tool refuses and names the command
    that does what was actually wanted — and the server carries its words rather than its own."""
    week_of(seeded_dir, WHO).unlink()  # so the week is free and the refusal is about the sample
    response = web.post(
        "/start-week", data={"csrf": web.wr_csrf, "sample": "1"},
        headers={"Accept": "text/html"}, follow_redirects=False,
    )
    assert response.status_code == 409
    assert "--sample writes a FIRST week filled with an example" in shown(response)
    assert not week_of(seeded_dir, WHO).exists()
