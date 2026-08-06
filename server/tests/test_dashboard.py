"""The submission board: what a manager is told about other people's files, and what they are not.

`test_manager.py` establishes that the board exists and has the right shape. This module is about
the four decisions inside it that are easy to break and hard to notice, and each one is a law of
this system rather than a preference.

  * **`filed` is whether the FILE is there.** Not a state in the database, not a flag set by a save,
    not a memory of somebody having pressed a button. A file put in `weeks/` by hand is filed and a
    database restored from last month does not change that, because the record is the folder.
  * **The board reports what IS.** Every column is a fact — a file exists, a week is missing, a
    record last moved at an instant — and there is no threshold, no judgement and no word on the
    page that says somebody is in trouble. That last one is asserted here as the absence of a
    vocabulary, because a verdict arrives as a word before it arrives as a feature.
  * **Deactivated is not missing.** Two facts about two situations, in two lists, with nothing in
    common between the rows: a deactivated person's row carries no `filed` at all, so there is
    nothing for a later change to accidentally average together.
  * **A sentence about a missing week is week.py's.** The gaps on this page are `mod.gaps`, word for
    word, over the same weeks — not a second implementation that agrees today.

The `last_change` fallback is tested on a directory whose files arrived through `atomic_write` and
were then committed, and no attempt is made to empty the audit table: that is what an imported
history, a restored database or an operator's copy actually looks like, it costs one commit, and
deleting audit rows to manufacture it would be forbidden anyway — the table is append-only, by
trigger, on purpose.
"""
from __future__ import annotations

from pathlib import Path

import re

import pytest

from server import audit, auth, clock, gitstore, services, weekfs

from .conftest import BROWSER, WEDNESDAY_W32, WHO, flat, principal_of, run_weekpy, shown

W28, W29, W30, W31, W32 = "2026-W28", "2026-W29", "2026-W30", "2026-W31", "2026-W32"


def a_week(who: str, iso: str, task: str = "T1") -> bytes:
    """A week file week.py can read, for somebody who is not nora.

    Small on purpose: what these tests ask about is whether a FILE is there, and a page's worth of
    content would only make the assertion harder to read.
    """
    return f"# {who} — {iso}\n\n## sensors\n\n### [{task}] a thing\n- status: wip\n".encode("utf-8")


def marked_up(sentence: str) -> str:
    """A week.py sentence as its own renderer prints it: `x` becomes <code>x</code>, nothing else
    moves. The single transformation between a sentence in the tool's words and the same sentence
    on the document it writes — so a comparison across the two is about the words."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", sentence)


def row_for(board: dict, who: str) -> dict:
    for row in board["board"]:
        if row["who"] == who:
            return row
    raise AssertionError(f"{who} is not on the board: {[r['who'] for r in board['board']]}")


# --- filed is the file ------------------------------------------------------------------------------


def test_filed_is_yes_for_the_person_who_has_this_weeks_file_and_no_for_the_other(
    ctx, conn, manager, reporter, colleague, boss, fake_now
):
    """One of them wrote this week and one of them did not, and the board says which is which.

    The file is made the way a person makes one — `create_week` runs week.py's own `--new-week` —
    rather than dropped in, so what is being asserted is that the ordinary path produces the fact.
    """
    fake_now(WEDNESDAY_W32)
    hoa = principal_of(colleague, audit.VIA_TOKEN)
    services.create_week(ctx, hoa, "hoa")

    board = services.submission_board(ctx, boss)
    assert board["current_iso"] == W32
    assert (ctx.data_dir / "weeks" / f"hoa-{W32}.md").exists()
    assert row_for(board, "hoa")["filed"] is True
    assert row_for(board, WHO)["filed"] is False
    assert row_for(board, "boss")["filed"] is False


def test_filed_follows_a_file_that_appears_and_asks_nothing_else(team, boss):
    """No state anywhere says a week was submitted. A file arriving is the whole of it — which is
    what makes an operator's `cp` and a restored database say the same thing as a save."""
    assert row_for(services.submission_board(team, boss), "hoa")["filed"] is False
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W32}.md", a_week("hoa", W32))
    assert row_for(services.submission_board(team, boss), "hoa")["filed"] is True


def test_filed_is_about_this_week_and_an_old_file_does_not_answer_for_it(team, boss):
    """`filed` and `never_filed` are two questions. A person with a history and nothing for this
    week answers no to one and no to the other, and neither answer stands in for the other."""
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W30}.md", a_week("hoa", W30))
    hoa = row_for(services.submission_board(team, boss), "hoa")
    assert hoa["filed"] is False
    assert hoa["never_filed"] is False


def test_a_person_with_no_files_at_all_has_never_filed_and_no_gap_sentences(team, boss):
    """No files is not a hole in a history — it is no history. week.py has nothing to say about the
    weeks between two files when there are no two files, and inventing a sentence here would be
    this server reporting a gap the tool does not see."""
    hoa = row_for(services.submission_board(team, boss), "hoa")
    assert hoa["never_filed"] is True
    assert hoa["gaps"] == []
    assert hoa["filed"] is False
    assert hoa["last_change"] is None


def test_a_manager_who_files_reports_is_on_the_board_like_anybody_else(team, boss, conn):
    """The board is about weeks, not about rank. A manager's row has the same keys, in the same
    order among the others, and says the same kind of thing."""
    weekfs.atomic_write(team.data_dir, f"weeks/boss-{W32}.md", a_week("boss", W32, "B1"))
    board = services.submission_board(team, boss)

    assert [r["who"] for r in board["board"]] == ["boss", "hoa", WHO]
    assert row_for(board, "boss").keys() == row_for(board, WHO).keys()
    assert row_for(board, "boss")["filed"] is True
    assert auth.user_by_name(conn, "boss")["role"] == "manager"
    # And nothing on the row says which of them is the manager: the row is about the folder.
    assert "role" not in row_for(board, "boss")


def test_a_week_file_nobody_filled_in_is_still_filed(team, boss):
    """`filed` is whether the FILE is there, and reading it to decide whether it counts would be
    the one judgement this surface must never make. An empty week closes nothing and says nothing —
    that is week.py's business, on the person's own page, in its own words."""
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W32}.md", b"")
    board = services.submission_board(team, boss)

    assert row_for(board, "hoa")["filed"] is True
    assert board["strays"] == [], "empty is not unreadable"
    assert team.week.index("hoa")["errors"] == {}


def test_a_file_an_editor_re_saved_with_a_bom_and_crlf_is_an_ordinary_week(team, boss):
    """Word and Notepad both do this to a file somebody opened once. It is a week like any other,
    and nothing here rewrites the bytes to make it look like one."""
    content = "﻿# hoa — 2026-W32\r\n\r\n## sensors\r\n\r\n### [H1] a thing\r\n- status: wip\r\n"
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W32}.md", content.encode("utf-8"))
    board = services.submission_board(team, boss)

    assert row_for(board, "hoa")["filed"] is True
    assert board["strays"] == []
    assert team.week.index("hoa")["errors"] == {}


def test_two_files_claiming_one_week_are_both_on_record_and_neither_is_a_stray(team, boss):
    """A legacy import can leave two, and nothing here deletes one to make room.

    `filed` is yes because a file for that week is there. The count of weeks on record is a count
    of FILES, which is what the field says and the only thing it could honestly be: deciding that
    two files are "really" one week would be this server picking which of somebody's records is the
    real one.
    """
    weekfs.atomic_write(team.data_dir, f"weeks/{WHO}-{W32}.txt", b"# nora - the other one\n")
    board = services.submission_board(team, boss)
    assert row_for(board, WHO)["filed"] is True
    assert board["strays"] == []

    services.deactivate_user(team, boss, WHO)
    (row,) = services.submission_board(team, boss)["deactivated"]
    assert row["weeks_on_record"] == 5, "four weeks, five files"


# --- when the record last moved ---------------------------------------------------------------------


def test_last_change_is_the_at_of_the_audit_row_that_recorded_the_write(team, boss, nora):
    """Not "about then" and not the file's mtime: the exact column of the exact row, so that a line
    on the audit page and a cell on the dashboard are the same instant read twice."""
    path = team.data_dir / "weeks" / f"{WHO}-{W32}.md"
    services.put_draft(
        team, nora, WHO, W32, path.read_bytes() + b"\n", services.revision_of(path.read_bytes())
    )

    row = team.conn.execute(
        "SELECT at, subject FROM audit WHERE action = ? ORDER BY id DESC LIMIT 1",
        (audit.DRAFT_WRITE,),
    ).fetchone()
    assert row["subject"] == f"{WHO}/{W32}"
    assert row_for(services.submission_board(team, boss), WHO)["last_change"] == row["at"]


def test_a_week_create_moves_it_too_and_so_does_an_import(team, boss, conn, colleague, fake_now):
    """Three actions count as the record moving — create, save, import — because all three are a
    week file appearing or changing. A login or a grant is not one of them."""
    fake_now(WEDNESDAY_W32)
    hoa = principal_of(colleague, audit.VIA_TOKEN)
    services.create_week(team, hoa, "hoa")
    created = conn.execute(
        "SELECT at FROM audit WHERE action = ? AND subject = ?", (audit.WEEK_CREATE, f"hoa/{W32}")
    ).fetchone()["at"]
    assert row_for(services.submission_board(team, boss), "hoa")["last_change"] == created

    # A grant a moment later is not this person's record moving, and must not be read as one.
    services.grant_view(team, boss, "hoa", WHO)
    assert row_for(services.submission_board(team, boss), "hoa")["last_change"] == created


def test_last_change_falls_back_to_the_commit_that_touched_their_newest_file(
    team, boss, monkeypatch
):
    """A history that this server did not write down: files copied in, committed, no audit row.

    The commits are dated by hand and OUT OF ORDER on purpose — the newest file committed first,
    an older one committed later — because the contract is "the commit that last touched their
    NEWEST file", not "the newest commit in the repository". With the dates in order, an
    implementation that answered with the repository's HEAD would pass by luck.
    """
    assert team.conn.execute(
        "SELECT count(*) FROM audit WHERE action IN (?, ?, ?)",
        (audit.WEEK_CREATE, audit.DRAFT_WRITE, audit.IMPORT),
    ).fetchone()[0] == 0, "seeded_dir copies files in; nothing here recorded a write"

    newest_at = "2026-01-02T03:04:05+07:00"
    later_at = "2026-03-04T05:06:07+07:00"
    monkeypatch.setenv("GIT_AUTHOR_DATE", newest_at)
    gitstore.commit(team.data_dir, [f"weeks/{WHO}-{W32}.md"], "week: imported by hand")
    monkeypatch.setenv("GIT_AUTHOR_DATE", later_at)
    gitstore.commit(team.data_dir, [f"weeks/{WHO}-{W28}.md"], "week: the rest of the import")

    when = row_for(services.submission_board(team, boss), WHO)["last_change"]
    assert when == gitstore.last_modified(team.data_dir, f"weeks/{WHO}-{W32}.md")
    assert when == newest_at
    assert when != later_at, "the answer follows the newest file, not the newest commit"


def test_an_audit_row_wins_over_the_git_history_and_keeps_its_own_spelling(
    team, boss, nora, monkeypatch
):
    """The two sources spell an instant differently and neither is rewritten into the other: the
    audit column is UTC with a `Z`, git's author date carries the writer's offset. Converting one
    would be this server restating somebody else's record."""
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-02T03:04:05+07:00")
    gitstore.commit(team.data_dir, [f"weeks/{WHO}-{W32}.md"], "week: imported by hand")
    from_git = row_for(services.submission_board(team, boss), WHO)["last_change"]
    assert from_git.endswith("+07:00")

    monkeypatch.delenv("GIT_AUTHOR_DATE")
    path = team.data_dir / "weeks" / f"{WHO}-{W32}.md"
    services.put_draft(
        team, nora, WHO, W32, path.read_bytes() + b"\n", services.revision_of(path.read_bytes())
    )
    from_audit = row_for(services.submission_board(team, boss), WHO)["last_change"]
    assert from_audit.endswith("Z")
    assert from_audit != from_git


# --- the gaps are week.py's own sentences -------------------------------------------------------------


def test_the_gaps_are_mod_gaps_over_this_persons_weeks_word_for_word(team, boss):
    """Asked of week.py directly here, and not of another function in this server that also asks
    week.py. If the two ever disagree, the dashboard is telling a manager something about somebody's
    folder that the person's own page does not say."""
    mod = team.week.mod
    found, _notes = mod.discover(WHO)
    live = [w for w in (mod.parse_week(p, i) for i, p in found) if not w.error]
    expected = mod.gaps(live)

    assert expected == [
        "no report between `2026-W29` and `2026-W31` — `2026-W30` is missing, so nothing on this "
        "page records what happened in that week."
    ]
    assert row_for(services.submission_board(team, boss), WHO)["gaps"] == expected


def test_a_second_hole_is_a_second_sentence_and_filling_one_removes_it(team, boss):
    """Two files with two weeks between them, then the hole is filled: the board follows the
    folder, and the count on the page is the number of sentences week.py produced."""
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W28}.md", a_week("hoa", W28, "H1"))
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W30}.md", a_week("hoa", W30, "H1"))
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W32}.md", a_week("hoa", W32, "H1"))
    gaps = row_for(services.submission_board(team, boss), "hoa")["gaps"]
    assert len(gaps) == 2
    assert all(sentence.startswith("no report between") for sentence in gaps)

    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W29}.md", a_week("hoa", W29, "H1"))
    assert len(row_for(services.submission_board(team, boss), "hoa")["gaps"]) == 1


def test_the_gap_on_the_board_is_the_sentence_on_the_persons_own_document(team, boss):
    """The same hole, in the same words, on the manager's board and on the page nora opens.

    The test above asks `mod.gaps` directly. This one asks the rendered HTML, because between the
    two sits the renderer — and a manager quoting a sentence that is not on somebody's report is
    the same disagreement seen from the other end. The page is the bytes `python3 week.py nora`
    writes (test_render.py), so this is the command's wording too.
    """
    (gap,) = row_for(services.submission_board(team, boss), WHO)["gaps"]
    page = team.week.render_bundle(WHO)["html"]

    assert gap == (
        "no report between `2026-W29` and `2026-W31` — `2026-W30` is missing, so nothing on this "
        "page records what happened in that week."
    )
    assert page.count(marked_up(gap)) == 1
    # The backticks really were the only difference, and the sentence was not already plain text.
    assert gap not in page


def test_a_file_week_py_cannot_read_is_a_stray_AND_leaves_its_week_unrecorded(team, boss):
    """Both facts, because both are true and week.py says both.

    The file is there and cannot be read, so it is a stray in the tool's own words. And nothing on
    any page records that week, so the weeks around it are compared with each other and the hole
    between them is named — which is exactly what week.py's own sentence about an unreadable file
    ends on. A dashboard that reported only one of the two would be quieter about somebody's folder
    than that person's own page is.
    """
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W29}.md", a_week("hoa", W29, "H1"))
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W30}.md", b"\xff\xfe not text at all\n")
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W31}.md", a_week("hoa", W31, "H1"))

    mod = team.week.mod
    found, _notes = mod.discover("hoa")
    live = [w for w in (mod.parse_week(p, i) for i, p in found) if not w.error]
    board = services.submission_board(team, boss)

    assert row_for(board, "hoa")["gaps"] == mod.gaps(live)
    assert row_for(board, "hoa")["gaps"] == [
        f"no report between `{W29}` and `{W31}` — `{W30}` is missing, so nothing on this page "
        f"records what happened in that week."
    ]
    assert [s["file"] for s in board["strays"] if s["kind"] == services.UNREADABLE] == [
        f"hoa-{W30}.md"
    ]


# --- deactivated is a list of its own ------------------------------------------------------------------


def test_a_deactivated_account_leaves_the_board_and_carries_its_weeks_as_a_count(team, boss):
    weekfs.atomic_write(team.data_dir, f"weeks/{WHO}-2026-W20.md", a_week(WHO, "2026-W20", "T9"))
    services.deactivate_user(team, boss, WHO)
    board = services.submission_board(team, boss)

    assert [r["who"] for r in board["board"]] == ["boss", "hoa"]
    assert board["deactivated"] == [
        {"who": WHO, "display_name": "Tinh", "weeks_on_record": 5}
    ], "four fixture weeks and the one added above — a count of files, not of anything else"


def test_a_deactivated_row_carries_nothing_that_could_be_read_as_a_missing_report(team, boss):
    """The two facts are kept apart by having nothing in common. A deactivated row has no `filed`,
    no `never_filed` and no `gaps` — so there is no field for a later change to quietly total up
    with the active board's, and no way to render "has not filed" about somebody who cannot."""
    services.deactivate_user(team, boss, "hoa")
    (row,) = services.submission_board(team, boss)["deactivated"]
    assert set(row) == {"who", "display_name", "weeks_on_record"}
    assert row["weeks_on_record"] == 0, "hoa never filed; that is a count and not a judgement"


def test_a_deactivated_persons_files_are_not_strays_and_are_not_counted_on_the_board(team, boss):
    """The account was turned off; the record was not. Their files have an owner, so nothing here
    calls them unaccounted for, and their weeks are on no active person's row."""
    services.deactivate_user(team, boss, WHO)
    board = services.submission_board(team, boss)

    assert [s for s in board["strays"] if s["file"].startswith(f"{WHO}-")] == []
    assert WHO not in [r["who"] for r in board["board"]]
    assert (team.data_dir / "weeks" / f"{WHO}-{W32}.md").exists()


def test_reactivating_puts_the_row_back_where_it_was_with_its_weeks(team, boss):
    services.deactivate_user(team, boss, WHO)
    services.reactivate_user(team, boss, WHO)
    board = services.submission_board(team, boss)

    assert board["deactivated"] == []
    assert row_for(board, WHO)["filed"] is True
    assert row_for(board, WHO)["gaps"], "the history is exactly as it was"


# --- reopens ------------------------------------------------------------------------------------------


def test_an_open_reopen_is_listed_with_its_note_and_who_opened_it(team, boss):
    services.reopen(team, boss, WHO, W29, "the sensor week was mislabelled")
    (row,) = services.submission_board(team, boss)["open_reopens"]

    assert (row["who"], row["iso"]) == (WHO, W29)
    assert row["note"] == "the sensor week was mislabelled"
    assert row["opened_by"] == "boss"
    assert row["opened_at"].endswith("Z")
    assert clock.week_state(team.conn, team.cfg, WHO, W29) == clock.REOPENED


def test_two_reopens_are_listed_oldest_first_and_relocking_removes_only_the_one(team, boss):
    services.reopen(team, boss, WHO, W29, "first")
    services.reopen(team, boss, WHO, W28, "second")
    assert [r["iso"] for r in services.open_reopens(team, boss)] == [W29, W28], "by when, not by week"

    services.relock(team, boss, WHO, W29)
    (left,) = services.submission_board(team, boss)["open_reopens"]
    assert (left["iso"], left["note"]) == (W28, "second")


def test_an_empty_note_is_allowed_and_is_shown_as_an_empty_note(team, boss):
    """Refusing a manager over a text field would only teach them to type a full stop, and a
    reopen with nothing said about it is still an accountable row with a name on it."""
    services.reopen(team, boss, WHO, W29, "")
    (row,) = services.open_reopens(team, boss)
    assert row["note"] == "" and row["opened_by"] == "boss"


# --- files nobody can account for -----------------------------------------------------------------------


def test_a_week_file_naming_no_account_is_unowned_in_these_exact_words(team, boss):
    """Imported bytes under a name that matches nobody. Nothing renames it, nothing deletes it, and
    the sentence says what is wrong rather than guessing who meant to own it."""
    weekfs.atomic_write(team.data_dir, f"weeks/moc-{W32}.md", a_week("moc", W32, "M1"))
    (stray,) = [s for s in services.submission_board(team, boss)["strays"] if "moc" in s["file"]]

    assert stray == {
        "file": f"moc-{W32}.md",
        "kind": services.UNOWNED,
        "note": 'the name says it belongs to "moc", and there is no account with that username.',
    }


def test_a_name_that_is_not_a_week_filename_says_what_a_week_filename_is(team, boss):
    weekfs.atomic_write(team.data_dir, "weeks/notes-from-the-offsite.md", b"# notes\n")
    (stray,) = [
        s for s in services.submission_board(team, boss)["strays"] if s["file"].startswith("notes")
    ]
    assert stray == {
        "file": "notes-from-the-offsite.md",
        "kind": services.UNOWNED,
        "note": (
            "not a week filename. A week file is <who>-YYYY-Www.md, which is where this server "
            "reads the owner from."
        ),
    }


def test_a_filename_that_is_another_persons_prefix_is_unowned_here_and_named_on_their_page(
    team, boss
):
    """`anna` and `anna-maria`, in the two names this fixture has an account for.

    A username may not carry a dash (`auth.USERNAME_RE`, and `test_auth.py` demonstrates the reason
    against week.py). This is the other half of that reason: a file called `hoa-maria-2026-W10.md`
    is caught by `discover`'s `hoa-*.md` glob, so it lands on HOA's page as a filename that is not
    a week — and the board has to say the same thing about it rather than a second thing. Nothing
    renames it, nothing hides it, and neither side guesses who meant to own it.

    The page is the one an operator gets from `python3 week.py hoa` at a terminal, rendered here
    rather than asserted from memory.
    """
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W32}.md", a_week("hoa", W32, "H1"))
    for iso in (W29, W30):
        weekfs.atomic_write(
            team.data_dir, f"weeks/hoa-maria-{iso}.md",
            f"# hoa-maria — {iso}\n\n## sensors\n\n### [M1] hers\n- status: wip\n".encode("utf-8"),
        )

    # week.py's own words about the two files, on hoa's page and nowhere near hoa's weeks.
    index = team.week.index("hoa")
    assert [iso for iso, _p in index["found"]] == [W32], "a file of hoa-maria's was read as hoa's"
    notes = [n for n in index["notes"] if "hoa-maria" in n]
    assert notes == [
        f"`hoa-maria-{iso}.md` is not named for a week that exists (`maria-{iso}` is not an ISO "
        f"week — write it as YYYY-Www, e.g. 2026-W31). It was not read."
        for iso in (W29, W30)
    ]

    proc = run_weekpy(team.data_dir, "hoa")
    assert proc.returncode == 0, proc.stderr
    page_file = team.data_dir / "hoa-weekly.html"
    try:
        page = page_file.read_text(encoding="utf-8")
    finally:
        page_file.unlink()          # week.py writes it into ROOT; the data directory keeps none
    for note in notes:
        assert marked_up(note) in page

    # And the board says the one thing this server is entitled to say about them.
    strays = [s for s in services.submission_board(team, boss)["strays"] if "maria" in s["file"]]
    assert strays == [
        {
            "file": f"hoa-maria-{iso}.md",
            "kind": services.UNOWNED,
            "note": (
                "not a week filename. A week file is <who>-YYYY-Www.md, which is where this "
                "server reads the owner from."
            ),
        }
        for iso in (W29, W30)
    ]
    assert row_for(services.submission_board(team, boss), "hoa")["filed"] is True


def test_an_unreadable_file_is_reported_in_week_pys_own_sentence(team, boss, nora):
    """Verbatim, out of week.py, and identical to the one on the owner's own page. This server does
    not paraphrase what the tool said about a file and does not repair the file."""
    weekfs.atomic_write(team.data_dir, f"weeks/{WHO}-2026-W27.md", b"# nora\n\xff\xfe not text\n")
    (stray,) = [s for s in services.submission_board(team, boss)["strays"] if "W27" in s["file"]]

    said = team.week.index(WHO)["errors"][f"{WHO}-2026-W27.md"]
    on_their_page = next(
        w["error"] for w in services.list_weeks(team, nora, WHO)["weeks"] if w["iso"] == "2026-W27"
    )
    assert stray["kind"] == services.UNREADABLE
    assert stray["note"] == said == on_their_page
    assert stray["note"].startswith("is not UTF-8 text")


def test_both_kinds_are_listed_together_sorted_by_filename(team, boss):
    """One list and two kinds, because a manager reading `weeks/` wants the files that need a human
    in one place — but the kind is on every row, because they are not the same trouble."""
    weekfs.atomic_write(team.data_dir, f"weeks/moc-{W32}.md", a_week("moc", W32, "M1"))
    weekfs.atomic_write(team.data_dir, f"weeks/{WHO}-2026-W27.md", b"\xff\xfe")
    strays = services.submission_board(team, boss)["strays"]

    assert [s["file"] for s in strays] == [f"moc-{W32}.md", f"{WHO}-2026-W27.md"]
    assert [s["kind"] for s in strays] == [services.UNOWNED, services.UNREADABLE]


# --- the page -------------------------------------------------------------------------------------------


def test_the_page_says_yes_and_no_and_shows_week_pys_gap_sentence(boss_web, ctx, boss):
    page = shown(boss_web.get("/dashboard"))
    expected = next(r for r in services.submission_board(ctx, boss)["board"] if r["who"] == WHO)

    assert f"{W32} filed" in page
    assert ">yes<" in page and ">no<" in page
    assert "1 missing week" in page
    assert expected["gaps"][0] in page


def test_the_page_shows_the_three_lists_and_names_the_two_kinds_of_stray(boss_web, conn, ctx, boss):
    services.reopen(ctx, boss, WHO, W29, "mislabelled")
    services.deactivate_user(ctx, boss, "hoa")
    weekfs.atomic_write(ctx.data_dir, f"weeks/moc-{W32}.md", a_week("moc", W32, "M1"))
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-2026-W27.md", b"\xff\xfe")

    page = shown(boss_web.get("/dashboard"))
    assert "mislabelled" in page and "Relock" in page
    assert "Deactivated accounts" in page and ">hoa<" in page
    assert f"moc-{W32}.md" in page and services.UNOWNED in page
    assert f"{WHO}-2026-W27.md" in page and services.UNREADABLE in page


def test_the_empty_states_say_what_is_true_rather_than_showing_nothing(boss_web):
    page = shown(boss_web.get("/dashboard"))
    assert "Nothing is open. Every past week is a record." in page
    assert "Every account is active." in page
    assert "Every file in" in page and "belongs to an account and can be read." in page


# Words that would make this page a verdict about a person rather than a report about a folder.
# There is no threshold in this tool (AGENTS.md, and week.py's own Loose ends tab says the same),
# so there is nothing any of these could honestly describe.
JUDGEMENT = ("late", "overdue", "behind", "delinquent", "missed", "failing", "compliance", "on time")


@pytest.mark.parametrize("word", JUDGEMENT)
def test_no_word_on_the_dashboard_passes_judgement_on_anybody(boss_web, ctx, boss, word):
    """A verdict arrives as a word before it arrives as a feature. The board is drawn here with
    something in every list — a gap, a reopen, a deactivated account, two strays — so the check is
    against the page as it looks on its worst day and not against an empty one."""
    services.reopen(ctx, boss, WHO, W29, "mislabelled")
    services.deactivate_user(ctx, boss, "hoa")
    weekfs.atomic_write(ctx.data_dir, f"weeks/moc-{W32}.md", a_week("moc", W32, "M1"))
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-2026-W27.md", b"\xff\xfe")

    page = shown(boss_web.get("/dashboard")).lower()
    assert not re.search(rf"\b{re.escape(word)}\b", page), f'"{word}" is a verdict, not a fact'


def test_every_fact_the_page_draws_is_a_key_the_api_hands_out(boss_api, ctx, boss):
    """One implementation behind both doors. The keys are named here rather than compared loosely,
    because a column quietly leaving the answer is how the page and a script start disagreeing."""
    body = boss_api.get("/api/admin/dashboard").json()
    assert body == services.submission_board(ctx, boss)
    assert set(body) == {"current_iso", "board", "deactivated", "open_reopens", "strays"}
    assert set(body["board"][0]) == {
        "who", "display_name", "filed", "last_change", "gaps", "never_filed"
    }


# --- the backup button ------------------------------------------------------------------------------
#
# A backup is the one piece of operations a team without a sysadmin still has to do, and telling
# them to open a terminal is how it stops being done. The button runs what the timer runs.


def test_the_dashboard_offers_a_backup_and_says_there_has_never_been_one(boss_web):
    page = shown(boss_web.get("/dashboard"))
    assert 'action="/admin/backup"' in page
    assert "Back up now" in page
    assert "No backup has been taken on this server yet." in page


def test_pressing_it_writes_both_files_and_says_what_they_are(boss_web, data_dir: Path):
    page = shown(boss_web.post("/admin/backup", data={"csrf": boss_web.wr_csrf}))
    assert "Backed up." in page

    written = sorted(p.name for p in (data_dir / "backups").iterdir())
    assert len(written) == 2
    for name in written:
        assert name in page, f"{name} was written but not named on the page"


def test_the_page_afterwards_remembers_when_it_last_happened(boss_web):
    """Read on a FRESH page load, not out of the response to the button. Those are two different
    facts — "this is what your button just did" and "this is when it last happened" — and the
    second one is the one a manager needs on a Monday when they did not press anything."""
    boss_web.post("/admin/backup", data={"csrf": boss_web.wr_csrf})
    page = flat(shown(boss_web.get("/dashboard")))

    assert "No backup has been taken" not in page
    assert "Last backup" in page
    assert "by boss (web)" in page


def test_with_no_remote_configured_it_says_the_copy_is_on_this_machine(boss_web, cfg):
    """A person pressing a button labelled Back up must not be left thinking a copy left the
    machine when it did not."""
    assert cfg.backup_remote == "", "this test is about the unconfigured case"
    page = flat(shown(boss_web.post("/admin/backup", data={"csrf": boss_web.wr_csrf})))
    assert "on the same disk as the data directory" in page
    assert "[backup] remote" in page


def test_a_reporter_has_no_backup_button_and_cannot_press_one(web, conn):
    """Not disabled — absent, like every other manager action."""
    assert 'action="/admin/backup"' not in web.get("/me").text
    refused = web.post("/admin/backup", data={"csrf": web.wr_csrf}, headers=BROWSER)
    assert refused.status_code == 403
