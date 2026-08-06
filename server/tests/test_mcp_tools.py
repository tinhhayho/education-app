"""All fourteen tools, over the wire: what each one answers, and every way it refuses.

Two rules hold in every test below, and between them they are what this file is for.

  * **A refusal is compared against `errors.py`, not against a substring.** Every expected sentence
    is built by calling the factory that raises it — `errors.locked(...).bracketed` — so a message
    that was reworded anywhere between `services.py` and the wire fails here rather than being
    matched by a `startswith` that still passes. The bracketed form is the MCP form: a tool result
    has no HTTP status and no JSON envelope, so the code travels inside the string.
  * **Week-file text is compared against the bytes on disk.** Not against a fixture string, not
    stripped, not normalised. What `read_draft` hands an assistant has to BE the file, and what
    `write_draft` was given has to be what is stored, down to a byte-order mark.

`_reading`, the answer `read_draft` and `read_week` share, is checked once per tool and not once
per field: the interesting halves are `carries` (what the text cannot say) and `readable` (whether
the text is even the file), and both are here.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import audit, auth as server_auth, clock, errors, gitstore, services, weekfs, weekmod
from server.config import Config
from server.mcp import content as texts

from .conftest import (
    WEDNESDAY_W32,
    flat,
    grant_view,
    other_client,
    principal_of,
    repo_week_files,
    signed_in,
)
from .mcpwire import call, config_for, ok, refused

# Monday of 2026-W33 and Sunday of 2026-W32: the two instants the lifecycle answers differ on.
MONDAY_W33 = "2026-08-10T09:00:00"
SUNDAY_W32 = "2026-08-09T21:00:00"

# One week of somebody else's, for the questions that need two people: a name only hoa's file
# carries, so "nora could not see it" is provable by the string never appearing in an answer.
HOA_MARK = "kestrel-lane"
HOA_WEEK = (
    "# hoa — 2026-W32 (2026-08-03 .. 2026-08-09)\n"
    "\n"
    f"## {HOA_MARK}\n"
    "\n"
    "### [T1] antenna rig: return loss on the new mast\n"
    "- status: wip\n"
    "- did: measured it at three heights; the mast is the problem, not the cable\n"
    "- next: repeat with the spare mast\n"
    "- blocked:\n"
    "- effort: 2\n"
    "- link:\n"
)


@pytest.fixture
def cfg(scratch: Path) -> Config:
    """The Host `TestClient` sends, or the transport refuses every request in this file."""
    return config_for(scratch)


@pytest.fixture
def agent(client: TestClient, conn, reporter, colleague, seeded_dir, fake_now) -> TestClient:
    """`nora` with a bearer token, on Wednesday of 2026-W32 — midweek, nothing on a boundary."""
    fake_now(WEDNESDAY_W32)
    return signed_in(client, conn, reporter)


@pytest.fixture
def boss_agent(agent: TestClient, conn, manager) -> TestClient:
    """The manager, holding a token, as a SECOND client over the same application.

    Not the same client with a swapped header: half of what these tests are about is two people
    asking about each other's weeks, and one object holding whichever token was set last would
    quietly assert the wrong one.
    """
    return other_client(agent.app, conn, manager)


@pytest.fixture
def hoa_has_a_week(seeded_dir: Path) -> bytes:
    """One week of hoa's on disk. Written the way every accepted byte gets in."""
    weekfs.atomic_write(seeded_dir, Path("weeks") / "hoa-2026-W32.md", HOA_WEEK.encode("utf-8"))
    return HOA_WEEK.encode("utf-8")


def seam(client: TestClient, row: sqlite3.Row) -> tuple[services.Ctx, server_auth.Principal]:
    """The Ctx the tools themselves run on, and this person as the tools see them.

    `app.state.ctx` and not a second `services.Ctx`: an expectation built on a different loaded
    copy of week.py would be checking that two copies agree, which is not the question.
    """
    return client.app.state.ctx, principal_of(row, audit.VIA_TOKEN)


def newcomer(client: TestClient, conn: sqlite3.Connection, name: str = "moc") -> TestClient:
    """Somebody's first day: an account, a token, and no weeks at all."""
    user = server_auth.create_user(conn, name, f"{name}-password", display_name=name.title())
    return other_client(client.app, conn, user)


def week_bytes(data_dir: Path, name: str) -> bytes:
    return (Path(data_dir) / "weeks" / name).read_bytes()


def bad_iso_sentence(ctx: services.Ctx, iso: str) -> str:
    """week.py's own sentence about a week that does not exist, in the form a tool returns it."""
    try:
        ctx.mod.iso_span(iso)
    except ValueError as exc:
        return errors.bad_iso(iso, str(exc)).bracketed
    raise AssertionError(f"{iso} is a week that exists")


def no_weeks_sentence(ctx: services.Ctx, who: str) -> str:
    """week.py's "there is no report yet", which is a different fact from "no file for that week"."""
    try:
        ctx.week.render_bundle(who)
    except weekmod.NoWeeks as exc:
        return errors.no_weeks(str(exc)).bracketed
    raise AssertionError(f"{who} has weeks")


# --- whoami ---------------------------------------------------------------------------------------


def test_whoami_is_the_person_the_week_and_the_doctrine_in_one_answer(agent, cfg):
    """The first call an assistant makes, and the one every other tool's default comes from."""
    me = ok(agent, "whoami")
    assert me == {
        "who": "nora",
        "display_name": "Tinh",
        "role": "reporter",
        "current_iso": "2026-W32",
        "week_span": "2026-08-03 .. 2026-08-09",
        "locks_at": clock.locks_at(cfg, "2026-W32").isoformat(),
        "timezone": "Asia/Ho_Chi_Minh",
        "have_weeks": True,
        "can_read": ["nora"],
        "capabilities": texts.CAPABILITIES,
    }
    assert me["locks_at"].startswith("2026-08-10T00:00:00")


def test_whoami_says_the_things_this_surface_will_not_do(agent):
    """Not paraphrased here: the doctrine is one paragraph in content.py and this is it, whole.

    Read flattened, because the paragraph wraps where its author's editor did and a sentence
    quoted in a test is one line.
    """
    said = flat(ok(agent, "whoami")["capabilities"])
    assert "You write ONE report: the report of the person whose token you are holding." in said
    assert "There is no submit tool, and there is not going to be one. SAVING IS FILING" in said
    assert (
        "Managing the team — accounts, grants, reopens, the dashboard — is the web UI's job and "
        "is not on this surface at all" in said
    )
    assert "Every write leaves an audit row and a git commit" in said
    assert "Warnings never block." in said


def test_can_read_grows_with_a_grant_and_writing_does_not(agent, conn, reporter, colleague, manager):
    """Reading is wider than writing on purpose. A grant adds a name here and nowhere else."""
    assert ok(agent, "whoami")["can_read"] == ["nora"]
    grant_view(conn, reporter, colleague, manager)
    assert ok(agent, "whoami")["can_read"] == ["hoa", "nora"]
    assert [t for t in ok(agent, "whoami") if "write" in t] == []


def test_a_manager_reads_everybody(boss_agent):
    me = ok(boss_agent, "whoami")
    assert me["who"] == "boss" and me["role"] == "manager"
    assert me["can_read"] == ["boss", "hoa", "nora"]


# --- get_started ----------------------------------------------------------------------------------


def test_get_started_for_somebody_with_a_history(agent):
    started = ok(agent, "get_started")
    assert started["who"] == "nora"
    assert started["have_weeks"] is True
    assert started["current_iso"] == "2026-W32"
    assert started["next_steps"] == texts.onboarding_steps(True)
    assert started["manual_resource"] == "wr://manual"
    assert started["laws_resource"] == "wr://laws"


def test_get_started_on_somebodys_first_day_is_a_different_list(agent, conn):
    """The branch is decided before the text is read, because an assistant reading it has to act."""
    fresh = ok(newcomer(agent, conn), "get_started")
    assert fresh["have_weeks"] is False
    assert fresh["next_steps"] == texts.onboarding_steps(False)
    assert "start_week(sample=true)" in fresh["next_steps"][0]
    assert fresh["next_steps"] != texts.onboarding_steps(True)


# --- list_visible_users ---------------------------------------------------------------------------


def test_list_visible_users_is_you_alone_until_somebody_grants_you_something(
    agent, conn, reporter, colleague, manager
):
    assert ok(agent, "list_visible_users")["users"] == [
        {"who": "nora", "display_name": "Tinh", "relation": "self"}
    ]
    grant_view(conn, reporter, colleague, manager)
    assert ok(agent, "list_visible_users")["users"] == [
        {"who": "hoa", "display_name": "Hoa", "relation": "granted"},
        {"who": "nora", "display_name": "Tinh", "relation": "self"},
    ]


def test_a_managers_list_says_why_each_name_is_on_it(boss_agent):
    assert ok(boss_agent, "list_visible_users")["users"] == [
        {"who": "boss", "display_name": "The Boss", "relation": "self"},
        {"who": "hoa", "display_name": "Hoa", "relation": "manager-all"},
        {"who": "nora", "display_name": "Tinh", "relation": "manager-all"},
    ]


# --- get_form_manual ------------------------------------------------------------------------------


def test_the_manual_is_week_pys_own_text_for_this_person_byte_for_byte(agent, reporter):
    ctx, principal = seam(agent, reporter)
    manual = ok(agent, "get_form_manual")
    assert manual["manual"] == services.manual(ctx, principal, "nora")["text"]
    assert manual["who"] == "nora" and manual["iso"] == "2026-W32"
    assert manual["manual"].startswith("> weekly report — YOUR work")


def test_the_next_free_id_is_a_fact_about_this_persons_weeks(agent):
    """Counted across every week on record, from the TASK HEADINGS and nowhere else.

    Two traps, and week.py falls into neither. The manual at the top of every form says
    "`### [T7] title` starts a task inside it" — an example in a `>` line, not an id anybody used —
    and the count is of the T-series wherever it appears, so a question written as `[T9]` would
    take that number out of circulation while `[Q2]` does not. What comes out for these four weeks
    is T6.
    """
    used = {
        int(m.group(1))
        for path in repo_week_files()
        for m in re.finditer(r"(?m)^### \[T(\d+)\]", path.read_text("utf-8"))
    }
    expected = f"T{max(used) + 1}"
    assert expected == "T6", "the fixture weeks stop at T5; if that changed, so does this test"
    assert f"The next free id is {expected}." in ok(agent, "get_form_manual")["manual"]


def test_the_vocabulary_comes_out_of_week_py_and_the_rules_out_of_content_py(agent, reporter):
    ctx, _principal = seam(agent, reporter)
    manual = ok(agent, "get_form_manual")
    assert [s["word"] for s in manual["statuses"]] == list(ctx.mod.STATUSES)
    assert manual["closed"] == list(ctx.mod.CLOSED) == ["done", "dropped"]
    assert manual["fields"]["task"] == list(ctx.mod.TASK_FIELDS)
    assert manual["fields"]["question"] == list(ctx.mod.ASK_FIELDS)
    assert manual["fields"]["never_carried_forward"] == ["did", "effort"]
    assert manual["grammar"] == texts.grammar_lines(ctx.mod)
    assert manual["three_answers"] == texts.THREE_ANSWERS
    assert manual["blank"] == texts.BLANK_RULE
    assert manual["unknown_word"] == texts.UNKNOWN_WORD_RULE


# --- get_current_week -----------------------------------------------------------------------------


def test_get_current_week_is_the_week_the_clock_says_it_is(agent, seeded_dir, cfg):
    week = ok(agent, "get_current_week")
    stored = week_bytes(seeded_dir, "nora-2026-W32.md")
    assert week == {
        "who": "nora",
        "iso": "2026-W32",
        "start": "2026-08-03",
        "end": "2026-08-09",
        "today": "2026-08-05",
        "locks_at": clock.locks_at(cfg, "2026-W32").isoformat(),
        "days_until_lock": 5,  # Wednesday, Thursday, Friday, Saturday, Sunday
        "file_exists": True,
        "state": "open",
        "filename": "nora-2026-W32.md",
        "revision": weekfs.sha256_bytes(stored),
    }


def test_the_last_day_of_the_week_counts_as_one_day_and_never_as_none(agent, fake_now):
    """A difference of instants would answer "0 days" all Sunday afternoon, which reads as closed."""
    fake_now(SUNDAY_W32)
    assert ok(agent, "get_current_week")["days_until_lock"] == 1


def test_the_new_week_has_no_file_and_says_so_rather_than_refusing(agent, fake_now):
    fake_now(MONDAY_W33)
    week = ok(agent, "get_current_week")
    assert week["iso"] == "2026-W33"
    assert week["file_exists"] is False
    assert week["state"] == "missing-open"
    assert "filename" not in week and "revision" not in week
    assert week["days_until_lock"] == 7


# --- start_week -----------------------------------------------------------------------------------


def test_start_week_writes_this_weeks_form_and_says_what_it_carried(agent, fake_now, seeded_dir):
    """The form is week.py's `--new-week`, and `tool_output` is the line it printed."""
    fake_now(MONDAY_W33)
    started = ok(agent, "start_week")
    assert started["created"] is True
    assert started["filename"] == "nora-2026-W33.md"
    assert started["carry"] == "carry-forward from 2026-W32"
    assert started["tool_output"] == (
        "wrote weeks/nora-2026-W33.md — carrying 3 tasks forward from 2026-W32, with every "
        "`did` and `effort` blank"
    )
    assert started["state"] == "open"
    stored = week_bytes(seeded_dir, "nora-2026-W33.md")
    assert started["content"] == stored.decode("utf-8")
    assert started["revision"] == weekfs.sha256_bytes(stored)


def test_the_carried_board_arrives_with_every_did_and_effort_blank(agent, fake_now):
    """Law 1, on the wire. The tasks come forward; what happened to them last week does not."""
    fake_now(MONDAY_W33)
    content = ok(agent, "start_week")["content"]
    body = content[content.index("# nora"):]
    assert "[T5]" in body and "[T3]" in body, "the open board came forward"
    assert "[T1]" not in body, "a task that was done stays in the week that finished it"
    for line in body.splitlines():
        if line.startswith(("- did:", "- effort:")):
            assert line in ("- did:", "- effort:"), f"carried forward: {line!r}"
    assert "!231 merged Monday" not in body


def test_start_week_on_a_week_that_exists_is_an_answer_and_not_a_refusal(agent, seeded_dir):
    """week.py refuses to overwrite a week. That refusal is a FACT — here is the draft — and the
    sentence it was refused with is carried through unedited in `tool_output`."""
    stored = week_bytes(seeded_dir, "nora-2026-W32.md")
    started = ok(agent, "start_week")
    assert started["created"] is False
    assert started["tool_output"] == errors.create_exists(
        "weeks/nora-2026-W32.md", weekfs.sha256_bytes(stored)
    ).text
    assert started["hint"] == (
        "That file IS this week's draft — read it and continue; do not make room."
    )
    assert started["content"] == stored.decode("utf-8")
    assert started["revision"] == weekfs.sha256_bytes(stored)
    assert started["readable"] is True
    assert started["carries"] == []


def test_a_first_week_filled_with_an_example_is_for_somebody_with_no_weeks(agent, conn, seeded_dir):
    fresh = newcomer(agent, conn)
    started = ok(fresh, "start_week", sample=True)
    assert started["created"] is True
    assert started["carry"] == "sample first week"
    assert started["tool_output"] == (
        "wrote weeks/moc-2026-W32.md — filled with an illustrative example — overwrite every "
        "line of it"
    )
    assert "[T1] SPI driver: DMA descriptor path" in started["content"]
    assert week_bytes(seeded_dir, "moc-2026-W32.md").decode("utf-8") == started["content"]


def test_a_sample_week_is_refused_for_somebody_who_already_has_weeks(agent, fake_now, boot):
    """week.py's own refusal, carried through by `errors.sample_not_first` and not reworded.

    Asked for 2026-W33, because a week that already has a file is refused for that reason first —
    and this is the other refusal, the one that is about the person's history.
    """
    fake_now(MONDAY_W33)
    _content, _out, stderr, code = weekfs.staged_new_week(boot, "nora", "2026-W33", sample=True)
    assert code != 0, "week.py is what refuses this, not the server"
    assert refused(agent, "start_week", sample=True) == errors.sample_not_first(stderr.strip()).bracketed


def test_a_past_week_cannot_be_started_and_the_refusal_names_the_reopen(agent):
    assert refused(agent, "start_week", iso="2026-W28") == errors.locked(
        "2026-W28", clock.sunday_of("2026-W28"), file_exists=True
    ).bracketed


def test_a_week_that_has_not_happened_cannot_be_started(agent, cfg):
    weekday, date, current = clock.today_words(cfg)
    assert refused(agent, "start_week", iso="2026-W40") == errors.future_week(
        "2026-W40", weekday, date, current
    ).bracketed


def test_a_week_that_does_not_exist_is_week_pys_own_sentence(agent, reporter):
    ctx, _principal = seam(agent, reporter)
    assert refused(agent, "start_week", iso="2025-W53") == bad_iso_sentence(ctx, "2025-W53")


# --- read_draft -----------------------------------------------------------------------------------


def test_read_draft_is_the_file_and_the_revision_that_saves_it(agent, seeded_dir, cfg):
    stored = week_bytes(seeded_dir, "nora-2026-W32.md")
    draft = ok(agent, "read_draft")
    assert draft["content"] == stored.decode("utf-8")
    assert draft["revision"] == weekfs.sha256_bytes(stored)
    assert draft["bytes"] == len(stored)
    assert draft["filename"] == "nora-2026-W32.md"
    assert draft["state"] == "open"
    assert draft["locks_at"] == clock.locks_at(cfg, "2026-W32").isoformat()
    assert draft["carries"] == []
    assert draft["readable"] is True


def test_a_file_with_a_bom_and_crlf_says_what_the_text_cannot(agent, seeded_dir):
    """The two things a decode loses. An assistant that handed this text back would save a file
    without them — a change to the record with no word moved — so they are named."""
    raw = ("﻿# nora — 2026-W32\r\n\r\n## lsio-driver\r\n\r\n### [T5] a task\r\n"
           "- status: wip\r\n- did: three things\r\n  - one\r\n  - two\r\n").encode("utf-8")
    weekfs.atomic_write(seeded_dir, Path("weeks") / "nora-2026-W32.md", raw)

    draft = ok(agent, "read_draft")
    assert draft["carries"] == ["bom", "crlf"]
    assert draft["content"] == raw.decode("utf-8-sig")
    assert "﻿" + draft["content"] == raw.decode("utf-8")
    assert "  - one\r\n" in draft["content"], "an indented bullet inside `did` survives whole"
    assert draft["bytes"] == len(raw)
    assert draft["readable"] is True


def test_a_week_with_no_file_names_the_span_that_is_on_record(agent):
    assert refused(agent, "read_draft", iso="2026-W27") == errors.no_file(
        "nora", "2026-W27", "2026-W28", "2026-W32"
    ).bracketed


def test_reading_a_week_that_is_not_a_week_is_week_pys_sentence(agent, reporter):
    ctx, _principal = seam(agent, reporter)
    assert refused(agent, "read_draft", iso="2025-W53") == bad_iso_sentence(ctx, "2025-W53")
    # 2026 has 53 weeks and 2025 does not. Only week.py gets to say which.
    assert refused(agent, "read_draft", iso="2026-W53").startswith("[no_file] ")


# --- read_week ------------------------------------------------------------------------------------


def test_read_week_hands_over_a_colleagues_file_when_there_is_a_grant(
    agent, conn, reporter, colleague, manager, hoa_has_a_week
):
    assert refused(agent, "read_week", iso="2026-W32", who="hoa") == errors.permission_denied(
        "nora", "hoa"
    ).bracketed

    grant_view(conn, reporter, colleague, manager)
    week = ok(agent, "read_week", iso="2026-W32", who="hoa")
    assert week["who"] == "hoa"
    assert week["content"] == hoa_has_a_week.decode("utf-8")
    assert week["revision"] == weekfs.sha256_bytes(hoa_has_a_week)


def test_a_name_that_is_not_an_account_is_a_different_refusal_from_a_grant_that_is_missing(agent):
    assert refused(agent, "read_week", iso="2026-W32", who="nobody") == errors.unknown_who(
        "nobody"
    ).bracketed


def test_a_manager_reads_anybodys_week(boss_agent, seeded_dir):
    week = ok(boss_agent, "read_week", iso="2026-W29", who="nora")
    assert week["content"] == week_bytes(seeded_dir, "nora-2026-W29.md").decode("utf-8")


def test_a_file_that_will_not_decode_is_read_back_as_not_the_file(agent, seeded_dir, reporter):
    """The one answer that would cause this server to repair somebody's record. `readable: false`
    and `errors.file_unreadable` — week.py's sentence about the byte, the filename in front of it,
    and "Nothing here will save over it" after it, which is why nothing hands that text back to
    `write_draft`. The same call the editor page makes, so both doors say it the same way."""
    raw = "# nora\n\n## radio\n\n### [T9] caf\xe9 pinmux\n".encode("latin-1")
    weekfs.atomic_write(seeded_dir, Path("weeks") / "nora-2026-W27.md", raw)
    ctx, _principal = seam(agent, reporter)

    week = ok(agent, "read_week", iso="2026-W27")
    assert week["readable"] is False
    said = str(ctx.mod.parse_week(seeded_dir / "weeks" / "nora-2026-W27.md", "2026-W27").error)
    assert week["unreadable"] == errors.file_unreadable("nora-2026-W27.md", said).text
    assert week["unreadable"].startswith("nora-2026-W27.md ")
    assert said.rstrip(".") in week["unreadable"], "week.py's own words, carried through"
    assert "is not UTF-8 text (byte" in week["unreadable"]
    assert "Nothing here will save over it" in week["unreadable"]
    assert "�" in week["content"], "what could be decoded, which is not what is in the file"


def test_read_week_wants_a_week_and_will_not_guess_one(agent):
    """`iso` has no default here, unlike `read_draft`: this tool is for looking at a named week of
    somebody's, and defaulting it would answer about a week nobody asked for."""
    errored, said, structured = call(agent, "read_week", who="nora")
    assert errored and structured is None
    assert "iso" in said and "Field required" in said


# --- list_weeks -----------------------------------------------------------------------------------


def test_list_weeks_is_every_week_on_record_with_the_state_of_each(agent, seeded_dir):
    listed = ok(agent, "list_weeks")
    assert [w["iso"] for w in listed["weeks"]] == ["2026-W28", "2026-W29", "2026-W31", "2026-W32"]
    assert [w["state"] for w in listed["weeks"]] == ["locked", "locked", "locked", "open"]
    assert listed["current_week"] == "2026-W32"
    for week in listed["weeks"]:
        stored = week_bytes(seeded_dir, week["filename"])
        assert week["revision"] == weekfs.sha256_bytes(stored)
        assert week["bytes"] == len(stored)
        assert week["error"] == ""


def test_the_notes_and_the_gaps_are_week_pys_own_sentences(agent, seeded_dir, reporter):
    """A file named for a week that does not exist, and a week nobody reported in the middle of a
    history. Both are facts about the folder and neither is repaired by anything here."""
    weekfs.atomic_write(seeded_dir, Path("weeks") / "nora-2025-W53.md", b"# nora\n")
    ctx, _principal = seam(agent, reporter)

    listed = ok(agent, "list_weeks")
    index = ctx.week.index("nora")
    assert listed["notes"] == index["notes"]
    assert listed["gaps"] == index["gaps"]
    assert len(listed["notes"]) == 1 and "nora-2025-W53.md" in listed["notes"][0]
    assert "is not named for a week that exists" in listed["notes"][0]
    assert len(listed["gaps"]) == 1 and "2026-W30" in listed["gaps"][0]


def test_listing_somebody_you_may_not_read_is_refused_and_listing_a_stranger_is_not_the_same(agent):
    assert refused(agent, "list_weeks", who="hoa") == errors.permission_denied("nora", "hoa").bracketed
    assert refused(agent, "list_weeks", who="nobody") == errors.unknown_who("nobody").bracketed


# --- search_weeks ---------------------------------------------------------------------------------


def test_a_match_is_the_whole_line_verbatim_with_the_number_it_is_on(agent, seeded_dir):
    found = ok(agent, "search_weeks", query="pinmux")
    assert found["matches"], "the fixture weeks say pinmux"
    for match in found["matches"]:
        lines = week_bytes(seeded_dir, match["filename"]).decode("utf-8").splitlines()
        assert lines[match["line_no"] - 1] == match["line"]
        assert match["who"] == "nora"
    assert found["searched"] == ["nora"]
    assert found["truncated"] is False
    assert found["cap"] == services.SEARCH_CAP
    assert found["unsearchable"] == []


def test_a_search_is_a_substring_and_never_a_pattern(agent):
    """`MR !214` and `T7` are searched for as typed. A regex engine would answer a different
    question, and nobody searching a week file is thinking about one."""
    assert ok(agent, "search_weeks", query="pinmux")["matches"]
    assert ok(agent, "search_weeks", query="p.nmux")["matches"] == []
    assert ok(agent, "search_weeks", query="MR !214")["matches"]


def test_case_is_ignored_unless_the_caller_says_otherwise(agent):
    assert ok(agent, "search_weeks", query="PINMUX")["matches"]
    insensitive = ok(agent, "search_weeks", query="PINMUX", case_sensitive=False)
    assert insensitive["case_sensitive"] is False and insensitive["matches"]
    sensitive = ok(agent, "search_weeks", query="PINMUX", case_sensitive=True)
    assert sensitive["case_sensitive"] is True and sensitive["matches"] == []


def test_a_search_only_ever_sees_the_weeks_this_token_may_read(
    agent, conn, reporter, colleague, manager, hoa_has_a_week
):
    """The wrong answer here is not a refusal — it is a line of somebody else's report appearing
    in an answer. So the assertion is that the text is not anywhere in it."""
    blind = ok(agent, "search_weeks", query=HOA_MARK)
    assert blind["matches"] == []
    assert blind["searched"] == ["nora"]
    assert HOA_MARK not in json.dumps(blind["matches"])
    assert "antenna rig" not in json.dumps(blind)

    grant_view(conn, reporter, colleague, manager)
    seeing = ok(agent, "search_weeks", query=HOA_MARK)
    assert seeing["searched"] == ["hoa", "nora"]
    assert [m["filename"] for m in seeing["matches"]] == ["hoa-2026-W32.md"]
    assert seeing["matches"][0]["line"] == f"## {HOA_MARK}"


def test_naming_somebody_you_may_not_read_is_refused_before_anything_is_searched(agent):
    assert refused(agent, "search_weeks", query="x", who="hoa") == errors.permission_denied(
        "nora", "hoa"
    ).bracketed
    assert refused(agent, "search_weeks", query="x", who="nobody") == errors.unknown_who(
        "nobody"
    ).bracketed


def test_a_search_that_hits_the_cap_says_that_it_did(agent, seeded_dir):
    """200 hits is the wrong question rather than page one, and `truncated` is what stops a short
    list being read as a whole one."""
    lines = "".join(f"- link: MR !{n} needle\n" for n in range(300))
    weekfs.atomic_write(
        seeded_dir, Path("weeks") / "nora-2026-W26.md",
        f"# nora — 2026-W26\n\n## lsio-driver\n\n### [T9] a task\n{lines}".encode("utf-8"),
    )
    found = ok(agent, "search_weeks", query="needle")
    assert len(found["matches"]) == services.SEARCH_CAP == 200
    assert found["truncated"] is True


def test_a_file_that_cannot_be_decoded_is_named_and_never_silently_skipped(agent, seeded_dir):
    """A search that ignored a file would answer "no" to a question it never asked."""
    weekfs.atomic_write(
        seeded_dir, Path("weeks") / "nora-2026-W27.md",
        "# nora\n\n## radio\n\n### [T9] caf\xe9 pinmux\n".encode("latin-1"),
    )
    found = ok(agent, "search_weeks", query="pinmux")
    assert [u["filename"] for u in found["unsearchable"]] == ["nora-2026-W27.md"]
    assert found["unsearchable"][0]["who"] == "nora"
    assert found["unsearchable"][0]["error"].startswith("nora-2026-W27.md is not UTF-8 text (byte")
    assert "Nothing here will save over it" in found["unsearchable"][0]["error"]
    assert all(m["filename"] != "nora-2026-W27.md" for m in found["matches"])


# --- write_draft ----------------------------------------------------------------------------------


def test_the_bytes_that_arrive_are_the_bytes_that_are_stored(agent, seeded_dir):
    """A BOM, CRLF, an indented bullet list, `Status:` in the wrong case and `- next :` with a
    space. Every one of them is a thing a person typed, and none of them is tidied on the way in."""
    text = (
        "﻿> manual\r\n\r\n# nora — 2026-W32 (2026-08-03 .. 2026-08-09)\r\n\r\n"
        "## lsio-driver\r\n\r\n### [T9] a task\r\n- Status: WIP\r\n"
        "- did: three things\r\n  - one\r\n  - two\r\n- next : keep going\r\n- effort: -\r\n"
    )
    before = ok(agent, "read_draft")["revision"]
    saved = ok(agent, "write_draft", content=text, if_match=before)

    stored = week_bytes(seeded_dir, "nora-2026-W32.md")
    assert stored == text.encode("utf-8")
    assert saved["revision"] == weekfs.sha256_bytes(stored)
    assert saved["bytes"] == len(stored)
    assert saved["filename"] == "nora-2026-W32.md"
    assert saved["unchanged"] is False
    assert saved["commit"] is not None
    assert saved["state"] == "open"


def test_a_save_reports_what_week_py_noticed_and_saves_anyway(agent, reporter):
    """Findings inform and never block: every one of them is a judgement only the author can make."""
    ctx, principal = seam(agent, reporter)
    text = "# nora — 2026-W32\n\n## lsio-driver\n\n### [T5] a task\n- status: fnished\n- did:\n"
    before = ok(agent, "read_draft")["revision"]
    saved = ok(agent, "write_draft", content=text, if_match=before)

    assert saved["findings"] == ctx.week.findings_for_content("nora", "2026-W32", text.encode())["findings"]
    assert any("fnished" in f["text"] for f in saved["findings"])
    assert saved["error"] == ""
    assert saved["unchanged"] is False


def test_dropping_the_whole_board_is_warned_about_and_still_saved(agent):
    """The warning names the tasks that left with no outcome recorded — law 4, as a sentence."""
    before = ok(agent, "read_draft")["revision"]
    saved = ok(agent, "write_draft", content="# nora\n\n## lsio-driver\n", if_match=before)
    assert saved["unchanged"] is False
    assert any("left this draft without an outcome recorded" in w for w in saved["warnings"])


def test_saving_the_same_bytes_again_is_a_write_that_changed_nothing(agent):
    draft = ok(agent, "read_draft")
    saved = ok(agent, "write_draft", content=draft["content"], if_match=draft["revision"])
    assert saved["unchanged"] is True
    assert saved["commit"] is None
    assert saved["revision"] == draft["revision"]


def test_if_match_has_no_default_and_the_schema_is_what_says_so(agent, seeded_dir):
    """Neither possible default is acceptable — one overwrites somebody's newer text and the other
    refuses a file that is there — so the argument is required and the SDK refuses the call."""
    before = week_bytes(seeded_dir, "nora-2026-W32.md")
    errored, said, structured = call(agent, "write_draft", content="# nora\n")
    assert errored and structured is None
    assert "if_match" in said and "Field required" in said
    assert week_bytes(seeded_dir, "nora-2026-W32.md") == before


def test_a_stale_revision_is_refused_and_nothing_is_written(agent, seeded_dir):
    before = week_bytes(seeded_dir, "nora-2026-W32.md")
    stale = "0" * 64
    assert refused(agent, "write_draft", content="anything", if_match=stale) == (
        errors.revision_mismatch(stale, weekfs.sha256_bytes(before)).bracketed
    )
    assert week_bytes(seeded_dir, "nora-2026-W32.md") == before


def test_new_is_refused_when_the_file_is_already_there(agent, seeded_dir):
    stored = week_bytes(seeded_dir, "nora-2026-W32.md")
    assert refused(agent, "write_draft", content="x", if_match="new") == errors.already_exists(
        "nora", "2026-W32", weekfs.sha256_bytes(stored)
    ).bracketed


def test_a_past_week_is_refused_and_the_refusal_names_the_reopen(agent, seeded_dir):
    before = week_bytes(seeded_dir, "nora-2026-W28.md")
    assert refused(agent, "write_draft", content="x", if_match="new", iso="2026-W28") == (
        errors.locked("2026-W28", clock.sunday_of("2026-W28"), file_exists=True).bracketed
    )
    assert week_bytes(seeded_dir, "nora-2026-W28.md") == before


def test_a_week_that_has_not_started_is_refused(agent, cfg):
    weekday, date, current = clock.today_words(cfg)
    assert refused(agent, "write_draft", content="x", if_match="new", iso="2026-W40") == (
        errors.future_week("2026-W40", weekday, date, current).bracketed
    )


def test_something_far_too_big_to_be_a_week_is_refused_by_size(agent, cfg, seeded_dir):
    """The check `not_utf8` cannot be reached through this door — see the test below — so this is
    the one that catches somebody pasting the wrong thing entirely."""
    before = ok(agent, "read_draft")["revision"]
    huge = "x" * (cfg.max_draft_bytes + 1)
    assert refused(agent, "write_draft", content=huge, if_match=before) == errors.too_large(
        len(huge.encode("utf-8")), cfg.max_draft_bytes
    ).bracketed
    assert ok(agent, "read_draft")["revision"] == before


def test_bytes_that_are_not_utf_8_cannot_arrive_through_this_door_at_all(agent, seeded_dir):
    """`content` is a JSON string, so there is no byte here that is not text.

    The nearest thing to one is a lone surrogate — `"\\ud800"` is legal JSON syntax and not a
    character — and the transport's parser refuses it before any tool is looked up. So the file is
    untouched and `[not_utf8]`, which the HTTP API can reach with a raw body, is unreachable here.
    """
    before = week_bytes(seeded_dir, "nora-2026-W32.md")
    revision = ok(agent, "read_draft")["revision"]
    body = (
        '{"jsonrpc":"2.0","id":99,"method":"tools/call","params":{"name":"write_draft",'
        '"arguments":{"content":"# nora\\n\\ud800\\n","if_match":"%s"}}}' % revision
    )
    response = agent.post(
        "/mcp", content=body.encode("ascii"),
        headers={"Accept": "application/json, text/event-stream",
                 "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32700
    assert week_bytes(seeded_dir, "nora-2026-W32.md") == before


# --- validate_draft -------------------------------------------------------------------------------


def test_validate_reads_the_text_you_sent_and_writes_nothing(agent, seeded_dir, data_dir, reporter):
    ctx, principal = seam(agent, reporter)
    before_files = weekfs.manifest(data_dir)
    before_head = gitstore.head(data_dir)
    text = (
        "## d\n\n### [T1] x\n- status: fnished\n- did:\n"
        "\n### [T2] y\n- status: wip\n- did:\n"
    )

    checked = ok(agent, "validate_draft", content=text)
    assert checked["checked"] == "the text you sent"
    assert checked["note"] == "week.py's own findings, verbatim; nothing was written."
    assert checked["findings"] == services.validate_content(
        ctx, principal, "nora", "2026-W32", text.encode("utf-8")
    )["findings"]
    assert checked["counts_by_kind"] == {"badstatus": 1, "silent": 1, "noplan": 1}
    assert any("fnished" in f["text"] for f in checked["findings"])

    assert weekfs.manifest(data_dir) == before_files
    assert gitstore.head(data_dir) == before_head


def test_validate_with_no_content_asks_about_the_file_that_is_saved(agent, reporter):
    ctx, principal = seam(agent, reporter)
    checked = ok(agent, "validate_draft")
    assert checked["checked"] == "saved file"
    assert checked["filename"] == "nora-2026-W32.md"
    assert checked["findings"] == services.findings(ctx, principal, "nora", "2026-W32")["findings"]
    assert checked["counts_by_kind"] == {
        kind: sum(1 for f in checked["findings"] if f["kind"] == kind)
        for kind in {f["kind"] for f in checked["findings"]}
    }


def test_asking_about_a_past_week_is_reading_and_is_allowed(agent):
    """A locked week refuses a WRITE. Asking week.py what it makes of one produces no file and is
    exactly what somebody about to request a reopen needs to be able to do."""
    checked = ok(agent, "validate_draft", iso="2026-W28")
    assert checked["checked"] == "saved file"
    assert checked["filename"] == "nora-2026-W28.md"


def test_validate_refuses_the_same_things_a_save_would_refuse_about_the_bytes(agent, cfg):
    huge = "x" * (cfg.max_draft_bytes + 1)
    assert refused(agent, "validate_draft", content=huge) == errors.too_large(
        len(huge.encode("utf-8")), cfg.max_draft_bytes
    ).bracketed
    assert refused(agent, "validate_draft", iso="2026-W27") == errors.no_file(
        "nora", "2026-W27", "2026-W28", "2026-W32"
    ).bracketed


# --- preview --------------------------------------------------------------------------------------


def test_preview_is_the_email_block_and_a_link_and_never_the_document(agent, cfg, reporter):
    ctx, principal = seam(agent, reporter)
    bundle = ctx.week.render_bundle("nora")
    shown = ok(agent, "preview")

    assert shown["plain_text"] == bundle["plain_text"]
    assert shown["plain_text"] == services.email_text(ctx, principal, "nora")
    assert shown["summary_line"] == bundle["summary_line"]
    assert shown["html_url"] == f"{cfg.base_url}/report/nora"
    assert shown["iso"] == "2026-W32"
    assert "<html" not in shown["plain_text"].lower()


def test_preview_carries_the_revision_so_a_save_needs_no_second_call(agent, seeded_dir):
    stored = week_bytes(seeded_dir, "nora-2026-W32.md")
    shown = ok(agent, "preview")
    assert shown["filename"] == "nora-2026-W32.md"
    assert shown["revision"] == weekfs.sha256_bytes(stored)


def test_previewing_a_week_with_no_file_still_reads_the_report(agent, fake_now):
    """The report is the folder, not the week: `preview` is what the whole page says right now,
    and the week only decides which revision comes back with it."""
    fake_now(MONDAY_W33)
    shown = ok(agent, "preview")
    assert shown["iso"] == "2026-W33"
    assert "filename" not in shown and "revision" not in shown
    assert shown["summary_line"].startswith("4 weeks (2026-W28 -> 2026-W32)")


def test_previewing_when_there_is_no_report_at_all_is_week_pys_sentence(agent, conn, reporter):
    ctx, _principal = seam(agent, reporter)
    fresh = newcomer(agent, conn, "lan")
    assert refused(fresh, "preview") == no_weeks_sentence(ctx, "lan")


# --- get_report -----------------------------------------------------------------------------------


def test_get_report_is_the_line_week_py_prints_and_the_numbers_behind_it(agent, cfg, reporter):
    ctx, _principal = seam(agent, reporter)
    bundle = ctx.week.render_bundle("nora")
    report = ok(agent, "get_report")
    assert report == {
        "who": "nora",
        "summary_line": bundle["summary_line"],
        "plain_text": bundle["plain_text"],
        "weeks": bundle["weeks"],
        "board": bundle["board"],
        "finished": bundle["finished"],
        "loose": bundle["loose"],
        "html_url": f"{cfg.base_url}/report/nora",
    }
    assert report["summary_line"] == (
        f"{report['weeks']} weeks (2026-W28 -> 2026-W32), {report['board']} tasks on the board, "
        f"{report['finished']} finished this week, {report['loose']} loose ends"
    )


def test_a_manager_reads_a_colleagues_report_and_a_reporter_needs_a_grant(
    boss_agent, agent, conn, reporter, colleague, manager, hoa_has_a_week
):
    assert ok(boss_agent, "get_report", who="nora")["who"] == "nora"
    assert refused(agent, "get_report", who="hoa") == errors.permission_denied(
        "nora", "hoa"
    ).bracketed

    grant_view(conn, reporter, colleague, manager)
    theirs = ok(agent, "get_report", who="hoa")
    assert theirs["who"] == "hoa"
    assert theirs["weeks"] == 1
    assert HOA_MARK in theirs["plain_text"]


def test_a_report_that_does_not_exist_yet_and_a_person_who_does_not_are_two_refusals(
    boss_agent, agent, reporter
):
    ctx, _principal = seam(agent, reporter)
    assert refused(boss_agent, "get_report", who="hoa") == no_weeks_sentence(ctx, "hoa")
    assert refused(agent, "get_report", who="nobody") == errors.unknown_who("nobody").bracketed


# --- the ugly cases -------------------------------------------------------------------------------
#
# The folder is not always tidy. A legacy import leaves a second file for one week, somebody files
# a form they never filled in, somebody types an id that is already taken. None of these is
# repaired by anything on this surface, and all three are reported as exactly what they are.


def test_two_files_claiming_one_week_are_both_on_record_and_the_canonical_one_is_the_draft(
    agent, seeded_dir
):
    """Nothing in a data directory is deleted to make room, so both files stay and both are said.

    `read_draft` resolves to `{who}-{iso}.md` — which is also the name a save writes — and the
    other keeps its name and its place. A search reads both, because a file that was skipped is a
    question nobody asked.
    """
    legacy = "# nora — 2026-W31\n\n## lsio-driver\n\n### [T5] the older import\n- status: wip\n"
    weekfs.atomic_write(seeded_dir, Path("weeks") / "nora-2026-W31.txt", legacy.encode("utf-8"))

    listed = ok(agent, "list_weeks")["weeks"]
    for_w31 = [w for w in listed if w["iso"] == "2026-W31"]
    assert [w["filename"] for w in for_w31] == ["nora-2026-W31.md", "nora-2026-W31.txt"]

    draft = ok(agent, "read_week", iso="2026-W31")
    assert draft["filename"] == "nora-2026-W31.md"
    assert draft["content"] == week_bytes(seeded_dir, "nora-2026-W31.md").decode("utf-8")

    found = ok(agent, "search_weeks", query="the older import")
    assert [m["filename"] for m in found["matches"]] == ["nora-2026-W31.txt"]


def test_a_week_nobody_filled_in_is_reported_as_recording_nothing(agent, conn, seeded_dir):
    """A blank form filed as it arrived. week.py says the file records nothing about that week —
    which is not the same as a week in which nothing happened — and closes not one task."""
    fresh = newcomer(agent, conn, "lan")
    started = ok(fresh, "start_week")
    assert started["carry"] == "blank first week"
    assert "domain-1" in started["content"]

    checked = ok(fresh, "validate_draft")
    said = [f["text"] for f in checked["findings"] if f["kind"] == "form"]
    assert any("nobody filled this week in" in text for text in said)
    assert any("is still the placeholder name the blank form arrives with" in text for text in said)
    assert week_bytes(seeded_dir, "lan-2026-W32.md").decode("utf-8") == started["content"]


def test_an_id_typed_twice_is_reported_and_nothing_is_renamed(agent, seeded_dir):
    """Law 2 and the Never list: an id is typed by a person, and a tool that quietly renumbered
    the second one would break the only thing that makes a task the same task next week."""
    before = week_bytes(seeded_dir, "nora-2026-W32.md")
    text = (
        "# nora — 2026-W32\n\n## lsio-driver\n\n"
        "### [T4] one thing\n- status: wip\n- did: a\n\n"
        "### [T4] a different thing\n- status: wip\n- did: b\n"
    )
    checked = ok(agent, "validate_draft", content=text)
    said = [f["text"] for f in checked["findings"] if f["kind"] == "form"]
    assert any("the id `T4` is used twice on this form" in text for text in said)
    assert week_bytes(seeded_dir, "nora-2026-W32.md") == before
