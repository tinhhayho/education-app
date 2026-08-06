"""The four warnings about a law. Every sentence asserted whole, for the same reason errors.py's are.

A guard is what this server is allowed to do about a law it is not allowed to enforce. Blank is not
`-`; a deletion is not a finish; a `did` describes one week; an id is never reused. Each of those
is a judgement only the person doing the work can make — so the file is saved, and then it is said.

There is a fifth warning and it is not about a law at all: it is about the bytes a save from a
browser cannot help dropping, and it lives in test_encoding_warning.py with the notice the edit
page shows before anybody presses anything.

**A warning never blocks a save.** Every test here saves first and reads the warnings afterwards,
because that is the order the thing actually happens in, and a test that called `guards` on its own
could not tell whether the save had been refused.
"""
from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from server import services, weekfs

from .conftest import WHO, signed_in

WEDNESDAY_W32 = "2026-08-05T09:00:00"
W31, W32 = "2026-W31", "2026-W32"


def week_file(iso: str, tasks: str) -> bytes:
    """A minimal, valid week file. Small on purpose: a guard is about one changed line."""
    return (f"# nora — {iso}\n\n## lsio-driver\n{tasks}").encode("utf-8")


TASK = (
    "\n### [T1] SPI driver\n"
    "- status: {status}\n"
    "- did: {did}\n"
    "- next: keep going\n"
    "- blocked:\n"
    "- effort:\n"
    "- link:\n"
)


def task(status="wip", did="", tid="T1", title="SPI driver") -> str:
    return (
        f"\n### [{tid}] {title}\n"
        f"- status: {status}\n"
        f"- did: {did}\n"
        f"- next: keep going\n"
        f"- blocked:\n"
        f"- effort:\n"
        f"- link:\n"
    )


def save(ctx, principal, iso, content, previous=None) -> list[str]:
    """Save `content` as `iso` and return the warnings. The write really happens."""
    if previous is None:
        result = services.put_draft(ctx, principal, WHO, iso, content, services.NEW)
    else:
        result = services.put_draft(ctx, principal, WHO, iso, content,
                                    services.revision_of(previous))
    return result["warnings"]


def seed(ctx, iso, content) -> bytes:
    """Put a week into `weeks/` without going through the write path — a file that is simply
    already there, which is what every one of these guards is comparing against."""
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-{iso}.md", content)
    return content


# --- blank and "-" are two different answers -----------------------------------------------------------


def test_blank_becoming_a_dash_is_said_in_full(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    first = seed(ctx, W32, week_file(W32, task(did="")))
    warnings = save(ctx, nora, W32, week_file(W32, task(did="-")), previous=first)

    assert warnings == [
        'did of [T1] changed from blank to "-" in this save. Blank means nobody said; "-" means '
        "deliberately not touched. Only the person doing the work chooses — confirm they did."
    ]


def test_a_dash_becoming_blank_is_said_the_other_way_round(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    first = seed(ctx, W32, week_file(W32, task(did="-")))
    warnings = save(ctx, nora, W32, week_file(W32, task(did="")), previous=first)

    assert warnings == [
        'did of [T1] changed from "-" to blank in this save. Blank means nobody said; "-" means '
        "deliberately not touched. Only the person doing the work chooses — confirm they did."
    ]


def test_the_same_rule_holds_for_every_field_and_not_only_did(ctx, nora, fake_now):
    """`about` is on the Never list in AGENTS.md for the same reason `did` is. A rule that covered
    two field names would stop covering the third the day somebody added one."""
    fake_now(WEDNESDAY_W32)
    first = seed(ctx, W32, week_file(W32, task(did="wrote it")))
    second = week_file(W32, task(did="wrote it")).replace(b"- effort:\n", b"- effort: -\n")
    warnings = save(ctx, nora, W32, second, previous=first)

    assert warnings == [
        'effort of [T1] changed from blank to "-" in this save. Blank means nobody said; "-" means '
        "deliberately not touched. Only the person doing the work chooses — confirm they did."
    ]


def test_prose_replacing_a_blank_is_not_a_warning(ctx, nora, fake_now):
    """Somebody writing down what they did is the thing this tool is for."""
    fake_now(WEDNESDAY_W32)
    first = seed(ctx, W32, week_file(W32, task(did="")))
    assert save(ctx, nora, W32, week_file(W32, task(did="soaked it for four nights")),
                previous=first) == []


# --- a deletion is never a finish ---------------------------------------------------------------------


def test_a_task_that_left_the_draft_without_an_outcome_is_said(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    both = week_file(W32, task(tid="T1", title="SPI driver") + task(tid="T2", title="pinmux table"))
    first = seed(ctx, W32, both)
    warnings = save(ctx, nora, W32, week_file(W32, task(tid="T1", title="SPI driver")),
                    previous=first)

    assert warnings == [
        '"[T2] pinmux table" left this draft without an outcome recorded. A task is finished by '
        '"status: done"; a deleted task is reported as gone, which is a worse fact. If the human '
        "asked for the deletion, keep it."
    ]


def test_a_task_that_was_already_done_may_leave_without_a_word(ctx, nora, fake_now):
    """It was closed by somebody typing `status: done`, which is the only way a task is closed.
    Warning about its removal would be warning about the tool working."""
    fake_now(WEDNESDAY_W32)
    both = week_file(
        W32, task(tid="T1") + task(tid="T2", title="pinmux table", status="done", did="merged"),
    )
    first = seed(ctx, W32, both)
    assert save(ctx, nora, W32, week_file(W32, task(tid="T1")), previous=first) == []

    dropped = week_file(
        W32, task(tid="T1") + task(tid="T3", title="vendor BSP", status="dropped", did="not worth it"),
    )
    second = services.put_draft(ctx, nora, WHO, W32, dropped,
                                services.revision_of(week_file(W32, task(tid="T1"))))
    assert save(ctx, nora, W32, week_file(W32, task(tid="T1")), previous=dropped) == []
    assert second["warnings"] == []


# --- a did describes ONE week ---------------------------------------------------------------------------


def test_a_did_repeated_from_last_week_is_said_with_the_week_it_came_from(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    seed(ctx, W31, week_file(W31, task(did="rewrote the descriptor ring")))
    warnings = save(ctx, nora, W32, week_file(W32, task(did="rewrote the descriptor ring")))

    assert warnings == [
        "did of [T1] is identical to 2026-W31's did. A did describes one week; the same line two "
        "weeks running claims the work happened twice, and the page will say so."
    ]


def test_a_dash_two_weeks_running_is_not_a_repeated_did(ctx, nora, fake_now):
    """"I deliberately did not touch it" is a true thing to say twice. Only identical PROSE is a
    claim that the same work happened in both weeks."""
    fake_now(WEDNESDAY_W32)
    seed(ctx, W31, week_file(W31, task(did="-")))
    assert save(ctx, nora, W32, week_file(W32, task(did="-"))) == []


def test_two_blank_dids_are_not_a_repeated_did(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    seed(ctx, W31, week_file(W31, task(did="")))
    assert save(ctx, nora, W32, week_file(W32, task(did=""))) == []


def test_a_different_did_is_not_a_warning(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    seed(ctx, W31, week_file(W31, task(did="rewrote the descriptor ring")))
    assert save(ctx, nora, W32, week_file(W32, task(did="ran it on the board"))) == []


# --- an id is never reused --------------------------------------------------------------------------------


def test_an_id_that_was_closed_in_an_earlier_week_coming_back_is_said(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    seed(ctx, "2026-W29", week_file("2026-W29", task(tid="T4", status="done", did="merged it")))
    seed(ctx, W31, week_file(W31, task(tid="T1", did="something else")))

    warnings = save(ctx, nora, W32, week_file(W32, task(tid="T4", did="new work, wrong id")))
    assert warnings == [
        "[T4] was closed in 2026-W29 (done). An id is never reused; new work takes the next free "
        "id — the form's manual prints it."
    ]


def test_a_dropped_id_reads_the_same_way_with_its_own_word(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    seed(ctx, W31, week_file(W31, task(tid="T7", status="dropped", did="not worth finishing")))
    warnings = save(ctx, nora, W32, week_file(W32, task(tid="T7", did="picked it up again")))
    assert warnings == [
        "[T7] was closed in 2026-W31 (dropped). An id is never reused; new work takes the next "
        "free id — the form's manual prints it."
    ]


def test_an_id_that_was_closed_and_already_came_back_is_not_said_again(ctx, nora, fake_now):
    """LAST seen, not ever seen. A task re-opened by its owner in W31 is a fact those two files
    already record; saying it again every week afterwards would be noise nobody reads."""
    fake_now(WEDNESDAY_W32)
    seed(ctx, "2026-W29", week_file("2026-W29", task(tid="T4", status="done", did="merged")))
    seed(ctx, W31, week_file(W31, task(tid="T4", status="wip", did="reopened it, the fix was bad")))
    assert save(ctx, nora, W32, week_file(W32, task(tid="T4", did="still on it"))) == []


def test_an_id_still_open_in_an_earlier_week_is_not_a_warning(ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    seed(ctx, W31, week_file(W31, task(tid="T1", status="wip", did="started")))
    assert save(ctx, nora, W32, week_file(W32, task(tid="T1", did="carried on"))) == []


# --- what a guard is not ------------------------------------------------------------------------------------


def test_warnings_never_block_a_save(ctx, nora, fake_now):
    """Every warning at once, and the file is still on disk with the bytes that were sent."""
    fake_now(WEDNESDAY_W32)
    seed(ctx, W31, week_file(W31, task(tid="T1", did="rewrote the descriptor ring")))
    first = seed(ctx, W32, week_file(W32, task(tid="T1", did="") + task(tid="T2", title="pinmux")))
    new = week_file(W32, task(tid="T1", did="rewrote the descriptor ring"))

    result = services.put_draft(ctx, nora, WHO, W32, new, services.revision_of(first))
    assert (ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == new
    assert len(result["warnings"]) == 2
    assert any("left this draft without an outcome recorded" in w for w in result["warnings"])
    assert any("is identical to 2026-W31's did" in w for w in result["warnings"])


def test_a_save_that_empties_the_file_says_every_task_left_without_an_outcome(ctx, nora, fake_now):
    """Somebody pasting the wrong thing over their week. It is still saved — the bytes are theirs —
    and week.py's own finding about a file with no tasks arrives beside the warnings."""
    fake_now(WEDNESDAY_W32)
    first = seed(ctx, W32, week_file(W32, task(tid="T1") + task(tid="T2", title="pinmux")))
    result = services.put_draft(ctx, nora, WHO, W32, b"no headings, no tasks, nothing\n",
                                services.revision_of(first))

    assert (ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == (
        b"no headings, no tasks, nothing\n"
    )
    assert result["error"] == ""            # it decodes; it is simply not a week
    assert {f["kind"] for f in result["findings"]} == {"form"}
    assert len(result["warnings"]) == 2
    assert all("left this draft without an outcome recorded" in w for w in result["warnings"])


def test_a_warning_never_blocks_a_save_over_http_either(client: TestClient,
                                                        conn: sqlite3.Connection, reporter,
                                                        seeded_dir, fake_now):
    """The same rule at the door it will actually be met at: 200, the bytes on disk, the warning in
    the body. A warning is a sentence beside the answer, never an answer of its own.

    The save deletes a `wip` task from the real 2026-W32 file — which is the one thing this system
    can never decide about, because a deleted task is either finished and unrecorded or abandoned,
    and only the person who did the work knows which.
    """
    fake_now(WEDNESDAY_W32)
    api = signed_in(client, conn, reporter)
    path = seeded_dir / "weeks" / f"{WHO}-{W32}.md"
    before = path.read_bytes()
    without_t5 = before[:before.index(b"### [T5]")] + before[before.index(b"## zephyr-port"):]
    assert b"[T5]" not in without_t5

    response = api.put(f"/api/draft/{WHO}/{W32}", content=without_t5,
                       headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 200
    assert path.read_bytes() == without_t5
    assert response.json()["warnings"] == [
        '"[T5] I2C: move the PMIC bus off the shared segment" left this draft without an outcome '
        'recorded. A task is finished by "status: done"; a deleted task is reported as gone, which '
        "is a worse fact. If the human asked for the deletion, keep it."
    ]
    # …and it is a warning, not a finding: week.py read the file perfectly well.
    assert response.json()["error"] == ""


def test_an_ordinary_edit_of_a_real_week_warns_about_nothing(client: TestClient,
                                                             conn: sqlite3.Connection, reporter,
                                                             seeded_dir, fake_now):
    """The false-positive check, on the file this repository actually ships rather than on a
    two-line fixture built to be quiet.

    Somebody writing down what they did on Friday must not be told four things look wrong. If any
    guard ever fires on a save like this one, it is noise, and noise is how a warning that matters
    stops being read.
    """
    fake_now(WEDNESDAY_W32)
    api = signed_in(client, conn, reporter)
    path = seeded_dir / "weeks" / f"{WHO}-{W32}.md"
    before = path.read_bytes()
    friday = before.replace(
        b"- did: read the schematic and the erratum; the bus is shared with the NTC sensor today\n",
        b"- did: read the schematic and the erratum; moved the NTC sensor off the segment\n",
    ).replace(
        b"### review the vendor BSP patch set, v2\n- status: next\n- did:\n",
        b"### review the vendor BSP patch set, v2\n- status: wip\n- did: read half of it\n",
    )
    assert friday != before

    response = api.put(f"/api/draft/{WHO}/{W32}", content=friday,
                       headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 200
    assert path.read_bytes() == friday
    assert response.json()["warnings"] == []


def test_a_task_with_no_id_is_named_by_its_title(ctx, nora, fake_now):
    """week.py already reports a task with no id. A warning about one still has to say which."""
    fake_now(WEDNESDAY_W32)
    body = "\n### review the vendor BSP patch set\n- status: wip\n- did:\n- next: read it\n"
    first = seed(ctx, W32, week_file(W32, body))
    warnings = save(ctx, nora, W32, week_file(W32, body.replace("- did:", "- did: -")),
                    previous=first)
    assert warnings == [
        'did of "review the vendor BSP patch set" changed from blank to "-" in this save. Blank '
        'means nobody said; "-" means deliberately not touched. Only the person doing the work '
        "chooses — confirm they did."
    ]
