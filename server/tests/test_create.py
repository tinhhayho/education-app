"""Creating a week: the form week.py writes, and the two things the server adds to it.

The form itself is not this server's work and never will be — `week.py --new-week` decides which
tasks carry forward, that `did` and `effort` are blanked, and what the manual on the form says. So
what is asserted here is not "the form looks right in general" but the three claims the server
makes about it:

  * **The board that carries forward is the board that was live**, field by field, with `did` and
    `effort` blank and the closed tasks left in the week that closed them. Law 1, read out of the
    bytes that were actually stored rather than out of the line the tool printed.
  * **A backfill carries from the week BEFORE it**, not from the newest week there is. A create for
    a week that ended a month ago must not know about work nobody had done yet.
  * **A create is a create.** Two of them at once produce one file, one commit and one refusal —
    the check and the write are one step (`weekfs.create_exclusive`), because a create that looked
    first and wrote afterwards has a gap in it, and in that gap is somebody else's week.

The clock is frozen in every test that touches a lifecycle rule. A test that let the real one
through would pass this week and start failing on a Monday.
"""
from __future__ import annotations

import subprocess
import threading

import pytest

from server import audit, clock, errors, services, weekfs

from .conftest import WHO, git_subjects, principal_of

WEDNESDAY_W32 = "2026-08-05T09:00:00"   # inside 2026-W32
MONDAY_W33 = "2026-08-10T09:00:00"      # 2026-W32 has just ended

W29, W30, W32, W33 = "2026-W29", "2026-W30", "2026-W32", "2026-W33"


def newest_body(data_dir) -> str:
    return subprocess.run(
        ["git", "-C", str(data_dir), "log", "-1", "--format=%B"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def audit_rows(conn, action=None):
    sql = "SELECT * FROM audit"
    args: tuple = ()
    if action:
        sql += " WHERE action = ?"
        args = (action,)
    return conn.execute(sql + " ORDER BY id", args).fetchall()


def fields(**values: str) -> str:
    """Task fields the way a person types them: `- next:` when there is nothing to say, and
    `- next: calibrate it` when there is. Never `- next: ` with a space and nothing after it."""
    return "".join(f"- {k}:{(' ' + v) if v else ''}\n" for k, v in values.items())


def colleague_week(iso: str, body: str) -> bytes:
    """A small, valid week file for `hoa`. No manual block — week.py does not need one to read a
    file, and a fixture that carried one would be asserting week.py's form, not the carry."""
    return f"# hoa — {iso}\n\n## sensors\n{body}".encode("utf-8")


# --- the board that carries forward ---------------------------------------------------------------


def test_the_carry_forward_is_the_live_board_with_did_and_effort_blank(seeded_ctx, nora, fake_now):
    """Law 1 and law 4 together, checked field by field against the week it came from.

    Every task that was live in 2026-W32 is on 2026-W33's form, in the same order, with the same
    `status`, `next`, `blocked` and `link` — and with `did` and `effort` empty, because those two
    describe ONE week and copying either forward writes down work that nobody did. `[T1]` was
    `done`, so it is not on the new form at all: its record lives in the week that closed it.
    """
    fake_now(MONDAY_W33)
    result = services.create_week(seeded_ctx, nora, WHO, W33)

    mod = seeded_ctx.mod
    was = seeded_ctx.week.week_from_content(
        WHO, W32, (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    )
    made = seeded_ctx.week.week_from_content(WHO, W33, result["content"].encode("utf-8"))

    live = [k for k in was.order if was.tasks[k].status not in mod.CLOSED]
    assert made.order == live, "the form is the live board, in the order it was in"
    assert ("t", "T1") in was.tasks and was.tasks[("t", "T1")].status == "done"
    assert ("t", "T1") not in made.tasks

    for key in live:
        before, after = was.tasks[key], made.tasks[key]
        assert after.get(mod.STATUS) == before.get(mod.STATUS), key
        assert after.get(mod.NEXT) == before.get(mod.NEXT), key
        assert after.get(mod.BLOCKED) == before.get(mod.BLOCKED), key
        assert after.get(mod.LINK) == before.get(mod.LINK), key
        assert after.get(mod.DID) == "", key
        assert after.get(mod.EFFORT) == "", key

    # The three that actually carry something: a wip task with prose and an effort figure, a
    # blocked one naming who is blocking it, and a task nobody gave an id.
    assert made.tasks[("t", "T5")].get(mod.NEXT) == "write it up for the design review on the 14th"
    assert was.tasks[("t", "T5")].get(mod.EFFORT) == "1"      # …and it did not come along
    assert made.tasks[("t", "T3")].get(mod.BLOCKED) == (
        "the package team has not confirmed which pads the UART lands on"
    )
    assert made.tasks[("t?", "ci", "review the vendor BSP patch set, v2")].status == "next"

    # A `-` in a `did` is an answer about one week too, and it does not carry either.
    assert was.tasks[("t", "T3")].get(mod.DID) == "-"
    assert made.tasks[("t", "T3")].get(mod.DID) == ""


def test_an_unanswered_question_carries_with_the_scope_exactly_as_typed(seeded_ctx, nora, fake_now):
    """`about: -` means "this belongs to no task", which is a decision somebody made. It carries
    through as the dash it is; the answer does not, because that is next week's to write."""
    fake_now(MONDAY_W33)
    result = services.create_week(seeded_ctx, nora, WHO, W33)
    made = seeded_ctx.week.week_from_content(WHO, W33, result["content"].encode("utf-8"))

    assert [a.text for a in made.asks] == [
        "which of these is the design review on the 14th actually about?"
    ]
    assert made.asks[0].raw_about == "-"
    assert made.asks[0].answer == ""


def test_the_create_is_recorded_as_a_carry_forward_from_the_week_before(seeded_ctx, conn, nora,
                                                                        fake_now):
    fake_now(MONDAY_W33)
    result = services.create_week(seeded_ctx, nora, WHO, W33)

    assert result["carry"] == f"carry-forward from {W32}"
    assert result["state"] == clock.OPEN
    assert result["tool_output"] == (
        "wrote weeks/nora-2026-W33.md — carrying 3 tasks forward from 2026-W32, with every `did` "
        "and `effort` blank"
    )
    assert git_subjects(seeded_ctx.data_dir)[0] == f"week: create {WHO} {W33}"
    assert newest_body(seeded_ctx.data_dir).endswith(f"carry-forward from {W32}")

    row = audit_rows(conn, audit.WEEK_CREATE)[-1]
    assert row["git_commit"] and row["git_commit"].startswith(result["commit"])
    assert '"carry":"carry-forward from 2026-W32"' in row["detail"]


# --- the week is already there ---------------------------------------------------------------------


def test_creating_a_week_that_has_a_file_is_refused_with_the_revision_of_the_one_there(
    seeded_ctx, conn, nora, fake_now
):
    """week.py's own refusal, minus the sentence about deleting the file — this server has no
    deletion. The revision comes back so a client can go straight on editing what is there.

    And the subprocess is never run: `tmp/` is empty and nothing was committed.
    """
    fake_now(WEDNESDAY_W32)
    existing = (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    subjects = git_subjects(seeded_ctx.data_dir)

    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, W32)

    err = raised.value
    assert (err.code, err.http_status) == ("create_exists", 409)
    assert err.text == (
        f"weeks/{WHO}-{W32}.md already exists. A week that has been written is a record — nothing "
        f"here will overwrite it."
    )
    assert err.extra["revision"] == services.revision_of(existing)
    assert err.extra["relpath"] == f"weeks/{WHO}-{W32}.md"

    assert (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == existing
    assert git_subjects(seeded_ctx.data_dir) == subjects
    assert list((seeded_ctx.data_dir / "tmp").iterdir()) == []
    assert audit_rows(conn, audit.WEEK_CREATE) == []


def test_a_week_two_files_already_claim_is_refused_and_gains_no_third_one(
    seeded_ctx, conn, nora, fake_now
):
    """A bad import left `.md` and `.txt` for one week. A create is still refused, once.

    Nothing in a data directory is ever deleted, so two files claiming one week is a state this
    system has to keep working in rather than clean up. The refusal names the CANONICAL file — the
    one a save writes and a preview substitutes — so the person is sent to the file they would be
    editing, and the folder comes out of it with two files in it and not three.
    """
    fake_now(WEDNESDAY_W32)
    legacy = seeded_ctx.data_dir / "weeks" / f"{WHO}-{W32}.txt"
    weekfs.atomic_write(seeded_ctx.data_dir, f"weeks/{WHO}-{W32}.txt", b"# the old import\n")
    canonical = (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    subjects = git_subjects(seeded_ctx.data_dir)

    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, W32)

    err = raised.value
    assert (err.code, err.http_status) == ("create_exists", 409)
    assert err.extra["relpath"] == f"weeks/{WHO}-{W32}.md"
    assert err.extra["revision"] == services.revision_of(canonical)

    # Both files are exactly as they were, there is no third one, and nothing was committed.
    assert legacy.read_bytes() == b"# the old import\n"
    assert (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == canonical
    assert sorted(
        p.name for p in (seeded_ctx.data_dir / "weeks").iterdir() if W32 in p.name
    ) == [f"{WHO}-{W32}.md", f"{WHO}-{W32}.txt"]
    assert git_subjects(seeded_ctx.data_dir) == subjects
    assert audit_rows(conn, audit.WEEK_CREATE) == []


# --- the sample -------------------------------------------------------------------------------------


def test_a_first_week_for_somebody_with_no_weeks_is_the_blank_form(ctx, conn, nora, fake_now):
    """A new colleague on their first Friday. There is no board to carry, so there is none on the
    form — and the commit says `blank first week`, which is a different fact from a carry-forward
    that happened to be empty."""
    fake_now(WEDNESDAY_W32)
    result = services.create_week(ctx, nora, WHO, W32)

    assert result["carry"] == "blank first week"
    assert result["tool_output"].endswith(
        "a blank first week — rename the placeholder domains and add your tasks"
    )
    assert "## domain-1" in result["content"] and "## domain-2" in result["content"]
    assert newest_body(ctx.data_dir).endswith("blank first week")
    assert ctx.week.week_from_content(WHO, W32, result["content"].encode()).order == []


def test_sample_when_the_person_already_has_weeks_is_week_pys_sentence_verbatim(seeded_ctx, nora,
                                                                                fake_now):
    """It names the command that does what was actually wanted, and this server does not rephrase
    it: an operator has read that sentence at a terminal."""
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, W33, sample=True)

    err = raised.value
    assert (err.code, err.http_status) == ("sample_not_first", 409)
    assert err.text == (
        "--sample writes a FIRST week filled with an example, and nora already has 4. Run "
        "`python3 week.py --new-week nora 2026-W33` to carry the real board forward instead."
    )
    assert not (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W33}.md").exists()


def test_sample_on_an_empty_history_is_the_illustrative_first_week(ctx, conn, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    result = services.create_week(ctx, nora, WHO, W32, sample=True)

    assert result["carry"] == "sample first week"
    assert "[T1] SPI driver: DMA descriptor path" in result["content"]
    assert result["tool_output"].endswith(
        "filled with an illustrative example — overwrite every line of it"
    )
    assert (ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == result["content"].encode()
    assert newest_body(ctx.data_dir).endswith("sample first week")
    assert '"sample":true' in audit_rows(conn, audit.WEEK_CREATE)[-1]["detail"]


# --- the two weeks that cannot be created ------------------------------------------------------------


def test_a_future_week_is_refused_and_the_message_says_what_day_it_is(seeded_ctx, conn, nora,
                                                                      fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, "2026-W40")

    err = raised.value
    assert (err.code, err.http_status) == ("future_week", 422)
    assert err.text == (
        "2026-W40 has not started — today is Wednesday 5 August 2026, week 2026-W32. A report is "
        "written in its own week; a past week needs a manager reopen, a future week needs patience."
    )
    assert not (seeded_ctx.data_dir / "weeks" / f"{WHO}-2026-W40.md").exists()
    assert audit_rows(conn, audit.WEEK_CREATE) == []


def test_a_past_week_with_no_reopen_is_locked_and_the_message_names_the_reopen(seeded_ctx, nora,
                                                                               fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, W30)

    err = raised.value
    assert (err.code, err.http_status) == ("locked", 423)
    assert err.text == (
        "2026-W30 is locked: the week ended on Sunday 2026-07-26 and a past week is a record. "
        "Nothing was written. If this file really must change, ask your manager to reopen "
        "2026-W30 — a reopen is logged and nothing more. 2026-W30 has no file; once reopened, a "
        "create or a Save in the editor can write it late."
    )
    assert not (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W30}.md").exists()


# --- the backfill ---------------------------------------------------------------------------------------


def test_a_backfill_carries_from_the_week_before_it_and_not_from_the_newest(
    ctx, conn, colleague, boss, fake_now
):
    """R2, on a history built for exactly this question.

    `hoa` has 2026-W29 and 2026-W31 and nothing between them. `[H1]` was `wip` in W29 and `done` in
    W31; `[H2]` did not exist until W31. A backfill of W30 run against the real folder would carry
    W31's board — so `[H1]` would be missing (it is closed there) and `[H2]` would appear in a week
    before it existed, which is work nobody had done yet written into a past week's file.

    Carried from W29, the answer is the other way round: `[H1]` is there, `wip`, with W29's `next`
    and `link` and with `did` and `effort` blank; `[H2]` is nowhere.
    """
    fake_now(WEDNESDAY_W32)
    hoa = principal_of(colleague, audit.VIA_TOKEN)

    weekfs.atomic_write(ctx.data_dir, f"weeks/hoa-{W29}.md", colleague_week(
        W29,
        "\n### [H1] temperature probe\n" + fields(
            status="wip", did="wired it to the test rig", next="calibrate against the reference",
            blocked="", effort="2", link="MR !9",
        ),
    ))
    weekfs.atomic_write(ctx.data_dir, f"weeks/hoa-2026-W31.md", colleague_week(
        "2026-W31",
        "\n### [H1] temperature probe\n" + fields(
            status="done", did="calibrated and signed off", next="", blocked="", effort="1",
            link="MR !9",
        )
        + "\n### [H2] humidity sensor\n" + fields(
            status="wip", did="started the driver", next="read the datasheet", blocked="",
            effort="", link="",
        ),
    ))

    services.reopen(ctx, boss, "hoa", W30, "she was on leave and wrote it up afterwards")
    result = services.create_week(ctx, hoa, "hoa", W30)

    mod = ctx.mod
    made = ctx.week.week_from_content("hoa", W30, result["content"].encode("utf-8"))
    assert result["state"] == clock.REOPENED
    assert result["carry"] == f"backfill, carried from {W29}"
    assert result["tool_output"] == (
        "wrote weeks/hoa-2026-W30.md — carrying 1 task forward from 2026-W29, with every `did` "
        "and `effort` blank"
    )

    assert [k for k in made.order] == [("t", "H1")]
    carried = made.tasks[("t", "H1")]
    assert carried.status == "wip"                              # W29's answer, not W31's `done`
    assert carried.get(mod.NEXT) == "calibrate against the reference"
    assert carried.get(mod.LINK) == "MR !9"
    assert carried.get(mod.DID) == "" and carried.get(mod.EFFORT) == ""
    assert "[H2]" not in result["content"]

    # And the history says which week the board came from, so a year later this does not read as
    # today's board filed into last month.
    assert git_subjects(ctx.data_dir)[0] == f"week: create hoa {W30}"
    assert newest_body(ctx.data_dir).endswith(f"backfill, carried from {W29}")
    row = audit_rows(conn, audit.WEEK_CREATE)[-1]
    assert '"reopened":true' in row["detail"]
    assert '"carry":"backfill, carried from 2026-W29"' in row["detail"]

    # The weeks on either side are untouched: a backfill writes one file.
    assert sorted(p.name for p in (ctx.data_dir / "weeks").iterdir()) == [
        f"hoa-{W29}.md", f"hoa-{W30}.md", "hoa-2026-W31.md",
    ]


def test_a_backfill_still_needs_the_reopen(ctx, colleague, fake_now):
    """The hole in law 7 is a manager's to open, and it is the only way a past week is written."""
    fake_now(WEDNESDAY_W32)
    hoa = principal_of(colleague, audit.VIA_TOKEN)
    weekfs.atomic_write(ctx.data_dir, f"weeks/hoa-{W29}.md", colleague_week(
        W29, "\n### [H1] temperature probe\n" + fields(status="wip", did="", next="", blocked=""),
    ))
    with pytest.raises(errors.WrError) as raised:
        services.create_week(ctx, hoa, "hoa", W30)
    assert raised.value.code == "locked"
    assert not (ctx.data_dir / "weeks" / f"hoa-{W30}.md").exists()


# --- two at once -----------------------------------------------------------------------------------------


def test_two_creates_of_one_week_at_once_leave_one_file_one_commit_and_one_refusal(
    seeded_ctx, conn, nora, fake_now
):
    """Real threads, released together. One of them writes the week and one is told it is a record.

    What must not happen is two commits, two audit rows saying a week was created, or a file whose
    bytes are half of one form and half of another.
    """
    fake_now(MONDAY_W33)
    subjects_before = git_subjects(seeded_ctx.data_dir)
    ready = threading.Barrier(2)
    out: dict[str, object] = {}

    def create(tag: str) -> None:
        ready.wait(timeout=30)
        try:
            out[tag] = services.create_week(seeded_ctx, nora, WHO, W33)
        except errors.WrError as exc:
            out[tag] = exc

    threads = [threading.Thread(target=create, args=(tag,)) for tag in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
        assert not t.is_alive()

    winners = [r for r in out.values() if isinstance(r, dict)]
    losers = [r for r in out.values() if isinstance(r, errors.WrError)]
    assert len(winners) == 1 and len(losers) == 1
    assert losers[0].code == "create_exists"

    stored = (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W33}.md").read_bytes()
    assert services.revision_of(stored) == winners[0]["revision"]
    assert losers[0].extra["revision"] == services.revision_of(stored)

    subjects = git_subjects(seeded_ctx.data_dir)
    assert subjects[0] == f"week: create {WHO} {W33}"
    assert len(subjects) == len(subjects_before) + 1
    assert len(audit_rows(conn, audit.WEEK_CREATE)) == 1
    assert list((seeded_ctx.data_dir / "tmp").iterdir()) == []


def test_create_exclusive_refuses_a_name_that_was_taken_between_the_look_and_the_write(data_dir):
    """The primitive the paragraph above rests on: the check and the write are one operation.

    `atomic_write` ends in `os.replace`, which overwrites silently — right for saving a draft over
    its own previous version and the one thing a create must never do.
    """
    weekfs.create_exclusive(data_dir, "weeks/nora-2026-W33.md", b"the first one\n")
    with pytest.raises(FileExistsError):
        weekfs.create_exclusive(data_dir, "weeks/nora-2026-W33.md", b"the second one\n")
    assert (data_dir / "weeks" / "nora-2026-W33.md").read_bytes() == b"the first one\n"
    # Nothing left staged in tmp/ by the attempt that failed.
    assert list((data_dir / "tmp").iterdir()) == []


def test_only_one_of_eight_threads_can_create_one_name(data_dir):
    ready = threading.Barrier(8)
    made: list[int] = []
    refused: list[int] = []

    def create(n: int) -> None:
        ready.wait(timeout=30)
        try:
            weekfs.create_exclusive(data_dir, "weeks/nora-2026-W34.md", f"from {n}\n".encode())
            made.append(n)
        except FileExistsError:
            refused.append(n)

    threads = [threading.Thread(target=create, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive()

    assert len(made) == 1 and len(refused) == 7
    assert (data_dir / "weeks" / "nora-2026-W34.md").read_bytes() == f"from {made[0]}\n".encode()
    assert list((data_dir / "tmp").iterdir()) == []
