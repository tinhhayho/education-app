"""The wording. Every message asserted as a whole string, on purpose.

These sentences are the product. They are what somebody reads at the moment a save failed, and
they are the same words in the web UI, in the JSON API and in an MCP tool result. A test that
checked for a substring would let the sentence around it drift until the browser and the assistant
were telling one person two different stories about their own week.

So: full equality, every one. If a message here has to change, it changes in errors.py and in this
file together, and the diff shows exactly what people will now be told.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import errors

from .conftest import run_weekpy


def test_locked_names_the_sunday_and_the_reopen():
    err = errors.locked("2026-W28", "12 July 2026", file_exists=True)
    assert err.code == "locked"
    assert err.http_status == 423
    assert err.text == (
        "2026-W28 is locked: the week ended on Sunday 12 July 2026 and a past week is a record. "
        "Nothing was written. If this file really must change, ask your manager to reopen 2026-W28 "
        "— a reopen is logged and nothing more."
    )


def test_locked_with_no_file_says_a_reopen_still_lets_it_be_written_late():
    err = errors.locked("2026-W30", "26 July 2026", file_exists=False)
    assert err.text == (
        "2026-W30 is locked: the week ended on Sunday 26 July 2026 and a past week is a record. "
        "Nothing was written. If this file really must change, ask your manager to reopen 2026-W30 "
        "— a reopen is logged and nothing more. 2026-W30 has no file; once reopened, a create or "
        "a Save in the editor can write it late."
    )


def test_revision_mismatch_says_read_it_again_and_never_offers_to_merge():
    err = errors.revision_mismatch("a1b2c3d", "9f8e7d6")
    assert (err.code, err.http_status) == ("revision_mismatch", 409)
    assert err.text == (
        "Your draft is based on revision a1b2c3d, but the file is now at revision 9f8e7d6 — "
        "something saved after you read it. Nothing was written. Read the draft again, carry your "
        "changes into that text, and save with the new revision."
    )
    assert "merge" not in err.text.lower()


def test_already_exists():
    err = errors.already_exists("nora", "2026-W32", "9f8e7d6")
    assert (err.code, err.http_status) == ("already_exists", 409)
    assert err.text == (
        'A file for nora 2026-W32 already exists (revision 9f8e7d6). "new" only creates a missing '
        'file. Nothing was written. Read the draft and save against its revision.'
    )


def test_create_exists_is_week_pys_refusal_without_the_offer_to_delete(week, seeded_dir):
    """week.py's sentence, and the server's powers stop one sentence earlier than the command's.

    Checked against week.py itself rather than pasted: the command is run in the data directory
    where the file really does exist, and its refusal has to contain ours word for word.
    """
    err = errors.create_exists("weeks/nora-2026-W32.md", "9f8e7d6")
    assert (err.code, err.http_status) == ("create_exists", 409)
    assert err.text == (
        "weeks/nora-2026-W32.md already exists. A week that has been written is a record — "
        "nothing here will overwrite it."
    )
    assert err.extra["revision"] == "9f8e7d6"

    proc = run_weekpy(seeded_dir, "--new-week", "nora", "2026-W32")
    assert proc.returncode != 0
    assert err.text in " ".join(proc.stderr.split())
    # The half this server does not have. It offers no deletion, so it does not mention one.
    assert "Delete it yourself" in proc.stderr and "Delete it yourself" not in err.text


def test_if_match_required_refuses_to_guess_which_file_was_meant():
    err = errors.if_match_required()
    assert (err.code, err.http_status) == ("if_match_required", 428)
    assert err.text == (
        'Save with an If-Match header: the revision you read, or "new" for a first file. Without '
        "it a save can overwrite somebody's newer text."
    )


def test_already_open_is_about_the_week_everybody_is_in():
    err = errors.already_open("2026-W32")
    assert (err.code, err.http_status) == ("already_open", 409)
    assert err.text == (
        '"2026-W32" is the current week — it is already open. Nothing was changed: a reopen is '
        "for a week that has ended."
    )


def test_no_reopen_says_the_week_is_already_locked():
    err = errors.no_reopen("nora", "2026-W28")
    assert (err.code, err.http_status) == ("no_reopen", 404)
    assert err.text == (
        "There is no open reopen for nora 2026-W28. Nothing was changed — that week is locked "
        "already."
    )


def test_tool_failed_carries_week_pys_stderr_and_never_a_blank_500():
    err = errors.tool_failed("unknown option `--sampel`. Usage: python3 week.py --new-week <who>")
    assert (err.code, err.http_status) == ("tool_failed", 500)
    assert err.text == "unknown option `--sampel`. Usage: python3 week.py --new-week <who>"
    # A tool that failed silently still has to say something. A blank 500 is not a message.
    assert errors.tool_failed("   ").text == (
        "week.py refused to write the form and said nothing about why. Nothing was written."
    )


def test_no_weeks_is_week_pys_own_two_refusals(week, seeded_dir):
    """Straight out of `cmd_report`, and both of them name the command that fixes them."""
    proc = run_weekpy(seeded_dir, "nobody")
    assert proc.returncode != 0
    said = proc.stderr.strip()
    err = errors.no_weeks(said)
    assert (err.code, err.http_status) == ("no_weeks", 404)
    assert err.text == said
    assert "--new-week nobody --sample" in err.text


def test_unknown_who():
    err = errors.unknown_who("hoa")
    assert (err.code, err.http_status) == ("unknown_who", 404)
    assert err.text == 'No user named "hoa". Users are created by the manager in the web UI.'


def test_permission_denied_names_the_actor_twice_because_it_is_about_them():
    err = errors.permission_denied("nora", "hoa")
    assert (err.code, err.http_status) == ("permission_denied", 403)
    assert err.text == (
        "You are signed in as nora. nora has no grant to read hoa's reports. Grants are given by "
        "the manager in the web UI."
    )


def test_not_your_report_says_what_a_manager_can_and_cannot_do():
    err = errors.not_your_report("hoa")
    assert (err.code, err.http_status) == ("not_your_report", 403)
    assert err.text == (
        "Reports are personal: hoa can only write hoa's file. Nobody edits another person's "
        "report — a manager can reopen a week, not rewrite it."
    )


def test_not_a_manager():
    err = errors.not_a_manager("nora")
    assert (err.code, err.http_status) == ("not_a_manager", 403)
    assert err.text == (
        "You are signed in as nora, who is not a manager. Creating users, granting access and "
        "reopening a week are a manager's job."
    )


def test_not_utf8_gives_the_offset():
    err = errors.not_utf8(1043)
    assert (err.code, err.http_status) == ("not_utf8", 422)
    assert err.text == (
        "The upload is not UTF-8 text (first undecodable byte at offset 1043). Nothing was "
        "written. Save the file as UTF-8 and try again."
    )


def test_too_large():
    err = errors.too_large(4_194_304, 262_144)
    assert (err.code, err.http_status) == ("too_large", 413)
    assert err.text == (
        "The draft is 4194304 bytes; the limit is 262144 bytes. Nothing was written. A week file "
        "is normally a few kilobytes — this is probably not a week file."
    )


def test_bad_iso_is_week_pys_own_sentence_and_nothing_added(week):
    """Not paraphrased, not wrapped, not prefixed. week.py already has words for this and an
    operator has read them at a terminal; a second spelling of the same fact is two tools telling
    one person two stories.

    Both ways `iso_span` refuses, computed by calling it rather than pasted: the grammar
    ("that is not written as YYYY-Www") and the calendar ("there is no week 53 in that year").
    They read very differently and only one of them is a sentence week.py wrote — the other comes
    up out of `date.fromisocalendar`. Carrying either through untouched is the rule; the day this
    server starts improving on one of them, this test is where it will be noticed.
    """
    for iso in ("2025-W53", "2026-w31", "not a week", ""):
        with pytest.raises(ValueError) as raised:
            week.mod.iso_span(iso)
        reason = str(raised.value)

        err = errors.bad_iso(iso, reason)
        assert (err.code, err.http_status) == ("bad_iso", 422)
        assert err.text == reason, iso
        assert err.extra["iso"] == iso
        # Nothing added at either end. Not even the week it was about.
        assert not err.text.startswith("bad_iso") and err.text.strip() == err.text


def test_the_week_that_looks_impossible_and_is_not_never_reaches_bad_iso(week):
    """`2025-W53` does not exist and `2026-W53` does. The pair is in the standard ugly set for
    exactly this reason: a server that refused both would be inventing a rule, and week.py is the
    only thing here that gets to answer the question."""
    assert week.mod.iso_span("2026-W53")[0].isoformat() == "2026-12-28"
    with pytest.raises(ValueError):
        week.mod.iso_span("2025-W53")


def test_future_week():
    err = errors.future_week("2026-W40", "Wednesday", "5 August 2026", "2026-W32")
    assert (err.code, err.http_status) == ("future_week", 422)
    assert err.text == (
        "2026-W40 has not started — today is Wednesday 5 August 2026, week 2026-W32. A report is "
        "written in its own week; a past week needs a manager reopen, a future week needs patience."
    )


def test_no_file_gives_the_span_when_there_is_one():
    err = errors.no_file("nora", "2026-W30", "2026-W28", "2026-W32")
    assert (err.code, err.http_status) == ("no_file", 404)
    assert err.text == "nora has no file for 2026-W30. Weeks on record: 2026-W28..2026-W32."


def test_no_file_for_somebody_with_no_weeks_at_all():
    assert errors.no_file("hoa", "2026-W30", None, None).text == "hoa has no weeks on record yet."


def test_sample_not_first_is_week_pys_refusal_verbatim():
    weekpy_said = (
        "--sample writes a FIRST week filled with an example, and nora already has 4. Run "
        "`python3 week.py --new-week nora 2026-W33` to carry the real board forward instead."
    )
    err = errors.sample_not_first(weekpy_said)
    assert (err.code, err.http_status) == ("sample_not_first", 409)
    assert err.text == weekpy_said


def test_not_authenticated_names_both_doors():
    err = errors.not_authenticated()
    assert (err.code, err.http_status) == ("not_authenticated", 401)
    assert err.text == (
        "Sign in first. Web: /login. API and MCP: send Authorization: Bearer <token> — tokens "
        "are created on your /me page."
    )


def test_file_unreadable_is_week_pys_sentence_plus_what_the_editor_will_not_do(week, seeded_dir):
    """The first half is week.py's own words about the file, checked against week.py itself.

    The second half is the server's, and it exists because the editor shows a lossy decode of a
    file like this — saving that back would be this server repairing somebody's record.
    """
    bad = seeded_dir / "weeks" / "nora-2026-W27.md"
    bad.write_bytes(b"# nora \xff\xfe not utf-8\n")
    said = week.mod.parse_week(bad, "2026-W27").error
    assert said == (
        "is not UTF-8 text (byte 7) — open it and save it as UTF-8, or if it is not a report at "
        "all, move it out of weeks/"
    )

    err = errors.file_unreadable("nora-2026-W27.md", said)
    assert (err.code, err.http_status) == ("file_unreadable", 422)
    assert err.text == (
        "nora-2026-W27.md is not UTF-8 text (byte 7) — open it and save it as UTF-8, or if it is "
        "not a report at all, move it out of weeks/. Nothing here will save over it: what the "
        "editor shows is what could be decoded, not what is in the file."
    )
    # A sentence that already ends in a full stop does not get a second one.
    assert errors.file_unreadable("x.md", "could not be read.").text.startswith(
        "x.md could not be read. Nothing"
    )


def test_login_failed_is_one_answer_for_three_different_facts():
    """A form that told "no such name" apart from "wrong password" is a way to enumerate the team.
    The sentence says outright that the three are one answer, so nobody reads it as a bug."""
    err = errors.login_failed()
    assert (err.code, err.http_status) == ("login_failed", 401)
    assert err.text == (
        "That username and password do not match an active account. Nobody was signed in. No "
        "such name, the wrong password and a deactivated account are deliberately one answer "
        "here — ask your manager to set a new password."
    )


def test_csrf_missing_is_the_same_sentence_for_absent_and_for_wrong():
    """One factory, and both cases raise it. Telling them apart tells whoever is probing which
    half of the attack is working."""
    err = errors.csrf_missing()
    assert (err.code, err.http_status) == ("csrf_missing", 403)
    assert err.text == (
        "This request needs the session's CSRF token. Forms send it as a hidden field; scripts "
        "send the X-WR-CSRF header. Reload the page and try again."
    )


def test_no_such_token_does_not_confirm_somebody_elses_token_exists():
    err = errors.no_such_token(7)
    assert (err.code, err.http_status) == ("no_such_token", 404)
    assert err.text == (
        "There is no token 7 on your account. Nothing was revoked — the tokens page lists the "
        "ones you can revoke."
    )
    assert err.extra["token_id"] == 7


# --- accounts, and who may read whom -----------------------------------------------------------------
#
# These were the CLI's own sentences before the manager's pages existed, and `test_cli.py` still
# asserts three of them at the terminal, through `die`, with `weekly-report: ` in front. Both files
# are the source of truth for the same string on purpose: the whole reason it moved into errors.py
# is that an operator and a manager must be told the same thing, and a change that broke one of the
# two spellings would fail here and there.


def test_a_dash_in_a_username_says_which_rule_and_why_that_rule_exists():
    err = errors.bad_username("anna-maria")
    assert (err.code, err.http_status) == ("bad_username", 422)
    assert err.text == (
        '"anna-maria" is not a usable username: lowercase letters, digits and underscore only '
        "(a dash would collide with the week-file naming)."
    )


def test_a_name_that_is_only_too_long_is_told_that_and_not_about_dashes():
    """A refusal that names the wrong rule sends somebody hunting for a dash that is not there."""
    err = errors.bad_username("a" * 33)
    assert err.text == (
        f'"{"a" * 33}" is not a usable username: it is 33 characters and the limit is 32.'
    )
    assert "dash" not in err.text


def test_bad_role_lists_the_roles_there_are():
    err = errors.bad_role("boss", ("manager", "reporter"))
    assert (err.code, err.http_status) == ("bad_role", 422)
    assert err.text == (
        '"boss" is not a role here: an account is one of manager, reporter. Nothing was created.'
    )


def test_username_taken_says_why_a_username_is_permanent():
    err = errors.username_taken("nora")
    assert (err.code, err.http_status) == ("username_taken", 409)
    assert err.text == (
        '"nora" is taken. Usernames are permanent here because they are in the filenames under '
        "weeks/ — pick another, or use `reset-password` if this is the same person."
    )


def test_already_deactivated_and_already_active_say_nothing_changed():
    assert errors.already_deactivated("nora").text == "nora is already deactivated; nothing changed."
    assert errors.already_active("nora").text == "nora is already active; nothing changed."
    assert errors.already_deactivated("nora").http_status == 409


def test_the_last_manager_cannot_be_deactivated_and_the_lockout_is_named():
    """A system nobody can administer is not a state this offers to enter, and the message says
    what would be lost rather than only refusing."""
    err = errors.last_manager("boss")
    assert (err.code, err.http_status) == ("last_manager", 409)
    assert err.text == (
        "boss is the last active manager. Deactivating them would leave nobody who can create an "
        "account, grant a view or reopen a week — a system nobody can administer, and there is no "
        "way back in from outside. Nothing was changed: make or reactivate another manager first."
    )


def test_a_grant_to_yourself_is_refused_because_it_is_already_true():
    err = errors.grant_to_self("nora")
    assert (err.code, err.http_status) == ("grant_to_self", 409)
    assert err.text == (
        "nora can already read nora's own reports — that is not a grant, it is what a report is. "
        "Nothing was changed."
    )


def test_revoking_a_grant_that_is_not_live_says_what_is_true():
    err = errors.no_grant("hoa", "nora")
    assert (err.code, err.http_status) == ("no_grant", 404)
    assert err.text == (
        "hoa has no live grant to read nora's reports. Nothing was changed — the grants page lists "
        "the ones there are to revoke."
    )


# --- keeping a copy ---------------------------------------------------------------------------------


def test_two_backups_in_one_second_are_refused_rather_than_one_overwriting_the_other():
    err = errors.backup_exists("backups/weekly-20260806T101500Z.bundle")
    assert (err.code, err.http_status) == ("backup_exists", 409)
    assert err.text == (
        "backups/weekly-20260806T101500Z.bundle is already there — a backup of this data directory "
        "was taken in the same second. Nothing was written and nothing was overwritten. Take it "
        "again in a moment; the name carries the second it was taken at."
    )
    # It never offers to remove the one that is there. Nothing in a data directory is written over
    # to make room, and the file somebody would restore from is the last place to start.
    for word in ("delete", "remove", "overwrite it", "--force"):
        assert word not in err.text.lower()


# --- the shape of a refusal ------------------------------------------------------------------------


def test_bracketed_is_the_one_line_form_for_the_cli_and_for_mcp():
    err = errors.too_large(9, 5)
    assert err.bracketed == f"[too_large] {err.text}"
    assert str(err) == err.text


# Every factory in errors.py, with arguments that are enough to call it, and the status it
# carries. One table, because three tests below ask three questions about the same list and a
# second copy of it is how a factory ends up with no test of its wording.
FACTORIES: tuple[tuple[str, tuple, int], ...] = (
    ("locked", ("2026-W28", "12 July 2026", True), 423),
    ("revision_mismatch", ("a", "b"), 409),
    ("already_exists", ("nora", "2026-W32", "b"), 409),
    ("create_exists", ("weeks/nora-2026-W32.md", "b"), 409),
    ("if_match_required", (), 428),
    ("not_your_report", ("nora",), 403),
    ("not_utf8", (0,), 422),
    ("too_large", (1, 2), 413),
    ("internal_error", (), 500),
    ("cross_site_login", (), 403),
    ("bad_iso", ("x", "because"), 422),
    ("future_week", ("2026-W40", "Wednesday", "5 August 2026", "2026-W32"), 422),
    ("sample_not_first", ("because",), 409),
    ("tool_failed", ("because",), 500),
    ("no_weeks", ("no week files",), 404),
    ("already_open", ("2026-W32",), 409),
    ("no_reopen", ("nora", "2026-W28"), 404),
    ("unknown_who", ("hoa",), 404),
    ("permission_denied", ("nora", "hoa"), 403),
    ("not_a_manager", ("nora",), 403),
    ("no_file", ("nora", "2026-W30", None, None), 404),
    ("not_authenticated", (), 401),
    ("file_unreadable", ("nora-2026-W27.md", "is not UTF-8 text (byte 7)"), 422),
    ("login_failed", (), 401),
    ("csrf_missing", (), 403),
    ("no_such_token", (7,), 404),
    ("bad_username", ("anna-maria",), 422),
    ("bad_role", ("boss", ("manager", "reporter")), 422),
    ("username_taken", ("nora",), 409),
    ("already_deactivated", ("nora",), 409),
    ("already_active", ("nora",), 409),
    ("last_manager", ("boss",), 409),
    ("grant_to_self", ("nora",), 409),
    ("no_grant", ("hoa", "nora"), 404),
    ("backup_exists", ("backups/weekly-20260806T101500Z.bundle",), 409),
)


def test_too_large_when_the_body_never_said_how_big_it_was():
    """The refusal for a chunked upload, dropped at the limit. It says "more than", because nobody
    here will ever know the total — and a number this server invented would be exactly the habit
    the whole tool exists to refuse. Same code as the other one: it is one refusal."""
    err = errors.too_large(None, 262_144)
    assert (err.code, err.http_status) == ("too_large", 413)
    assert err.text == (
        "The draft is more than 262144 bytes; that is the limit. Nothing was written, and the "
        "rest of it was not read. A week file is normally a few kilobytes — this is probably not "
        "a week file."
    )


def test_cross_site_login():
    """The refusal for a sign-in another site's page submitted.

    It says no password was checked, because that is the fact that matters to somebody who did not
    do it: nothing about their account was tried. And it names the way through — this server's own
    sign-in page — because the person reading it is usually a colleague whose browser did something
    they never asked it to.
    """
    err = errors.cross_site_login()
    assert (err.code, err.http_status) == ("cross_site_login", 403)
    assert err.text == (
        "That sign-in came from another site, so it was refused and no password was checked. Open "
        "this server's own sign-in page and type your name and password there."
    )


def test_internal_error():
    """The one refusal that cannot say what to do next, because nobody knows yet what happened.

    It says the two things that are known instead. What it must never carry is the exception's own
    text: the failures that reach it are OSError and sqlite3.Error, both of which quote absolute
    paths, and on the MCP surface that text used to go straight to any token holder.
    """
    err = errors.internal_error()
    assert (err.code, err.http_status) == ("internal_error", 500)
    assert err.text == (
        "Something in this server failed in a way it does not have a sentence for. Nothing was "
        "written. The detail is in the server's log; ask whoever runs it."
    )
    assert "/" not in err.text, "a path must never reach this sentence"


def test_every_factory_names_its_own_code_and_carries_its_own_status():
    """The code IS the function name, so a code in a log greps straight to the sentence."""
    for name, args, status in FACTORIES:
        err = getattr(errors, name)(*args)
        assert err.code == name, f"{name}() carries the code {err.code!r}"
        assert err.http_status == status, f"{name}() answers {err.http_status}"
        assert isinstance(err, errors.WrError) and err.text.strip() == err.text


def test_no_factory_can_be_added_without_a_test_of_its_words():
    """The guard on this whole file. These sentences are the product: a refusal that reaches
    somebody with wording nobody read is exactly what testing errors.py is for. A new factory
    fails here until it is in the table above AND has a full-string test of its own."""
    found = {
        name for name, fn in vars(errors).items()
        if inspect.isfunction(fn)
        and not name.startswith("_")
        and fn.__module__ == errors.__name__
        # `from __future__ import annotations` makes this the string, not the class.
        and fn.__annotations__.get("return") in ("WrError", errors.WrError)
    }
    assert found == {name for name, _args, _status in FACTORIES}, (
        "a factory in errors.py is missing from the table in this file"
    )

    # And each one is named by a test in this file that asserts a whole string. Read off the
    # source, because "there is a test" is the only thing that can be checked cheaply and a
    # substring test would defeat the purpose of the file.
    source = Path(__file__).read_text(encoding="utf-8")
    for name, _args, _status in FACTORIES:
        assert f"errors.{name}(" in source, f"errors.{name} has no wording test here"


def test_every_message_says_nothing_was_written_where_a_write_was_attempted():
    """The first question after a failed save is whether half of it landed."""
    for err in (
        errors.locked("2026-W28", "12 July 2026", True),
        errors.revision_mismatch("a", "b"),
        errors.already_exists("nora", "2026-W32", "b"),
        errors.not_utf8(0),
        errors.too_large(1, 2),
    ):
        assert "Nothing was written." in err.text, err.code


def test_the_handler_renders_json_at_the_errors_own_status():
    app = FastAPI()
    app.add_exception_handler(errors.WrError, errors.wr_error_handler)

    @app.get("/boom")
    def boom() -> None:
        raise errors.locked("2026-W28", "12 July 2026", file_exists=False)

    @app.get("/who")
    def who() -> None:
        raise errors.not_authenticated()

    # raise_server_exceptions=False so the handler is exercised rather than the exception being
    # re-raised into the test, which is what TestClient does by default.
    client = TestClient(app, raise_server_exceptions=False)

    r = client.get("/boom")
    assert r.status_code == 423
    assert r.json() == {
        "error": "locked",
        "message": errors.locked("2026-W28", "12 July 2026", file_exists=False).text,
        # What the factory knew and the sentence had no room for. A client acts on these; a person
        # reads the message. Neither has to parse the other.
        "detail": {"iso": "2026-W28", "sunday": "12 July 2026", "file_exists": False},
    }
    assert "retry-after" not in {k.lower() for k in r.headers}

    r = client.get("/who")
    assert r.status_code == 401
    # Nothing beside the sentence, so no `detail` at all rather than an empty one.
    assert r.json() == {"error": "not_authenticated", "message": errors.not_authenticated().text}


def test_at_changes_the_status_and_nothing_else():
    """`If-Match` failing is a 412 over HTTP and a 409 to everybody else. One sentence, both."""
    original = errors.revision_mismatch("a1b2c3d", "9f8e7d6")
    moved = original.at(412)
    assert (moved.code, moved.text, moved.extra) == (original.code, original.text, original.extra)
    assert (original.http_status, moved.http_status) == (409, 412)
