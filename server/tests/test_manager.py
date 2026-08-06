"""The manager surface: the board, the accounts, the grants, the audit page.

Three things are settled here and nowhere else.

  * **The dashboard reports what IS.** A file exists or it does not; a week is missing or it is
    not. There is no threshold in this system and this page does not invent one — so the tests
    below assert facts and, in one place, assert that no judgement word is on the page at all.
  * **Deactivated is not missing.** They are two different facts about two different situations and
    they live in two lists. A deactivated person's week files are theirs, not strays, and the count
    of them is on their row: the account was turned off, the record was not.
  * **One implementation, two doors.** Every operation is a `services.py` function; the pages and
    `/api/admin/...` are wrappers over the same call, and the CLI's `add-user` and `deactivate` now
    go through the same one. A refusal is the sentence in errors.py, wherever it is read.

`test_cli.py` covers the terminal end of that last one and does it unchanged, which is the point.
"""
from __future__ import annotations

import re

import pytest

from server import audit, auth, errors, services, weekfs

from .conftest import WEDNESDAY_W32, WHO, principal_of, secret_shown, shown, signed_in

W30, W32 = "2026-W30", "2026-W32"

# `team`, `boss_web` and `boss_api` are in conftest.py: five other modules ask for the same three,
# and a second copy of one here would be a second answer to "who is the manager and what has the
# team filed".


def row_for(board: dict, who: str) -> dict:
    for row in board["board"]:
        if row["who"] == who:
            return row
    raise AssertionError(f"{who} is not on the board: {[r['who'] for r in board['board']]}")


# --- the board ------------------------------------------------------------------------------------


def test_the_board_is_every_active_account_in_order_including_the_manager(team, boss):
    """A manager who files reports is on the board like everybody else: it is about weeks, not
    about rank."""
    board = services.submission_board(team, boss)
    assert [r["who"] for r in board["board"]] == ["boss", "hoa", WHO]
    assert board["current_iso"] == W32


def test_filed_is_whether_the_file_is_there_and_nothing_else(team, boss):
    board = services.submission_board(team, boss)
    assert row_for(board, WHO)["filed"] is True, "nora has weeks/nora-2026-W32.md"
    assert row_for(board, "hoa")["filed"] is False
    assert row_for(board, "boss")["filed"] is False

    # And it follows the file, not a state kept anywhere else.
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W32}.md", b"# hoa\n\n## d\n\n### [H1] a\n")
    assert row_for(services.submission_board(team, boss), "hoa")["filed"] is True


def test_never_filed_is_a_different_fact_from_not_filed_this_week(team, boss):
    """One is an account with nothing on record at all; the other is a week that is still open."""
    board = services.submission_board(team, boss)
    assert row_for(board, "hoa")["never_filed"] is True
    assert row_for(board, WHO)["never_filed"] is False

    # One old file and nothing for this week: filed says no, never_filed says no. Two answers,
    # and neither of them is the other.
    weekfs.atomic_write(team.data_dir, f"weeks/hoa-{W30}.md", b"# hoa\n\n## d\n\n### [H1] a\n")
    hoa = row_for(services.submission_board(team, boss), "hoa")
    assert (hoa["filed"], hoa["never_filed"]) == (False, False)


def test_the_gaps_are_week_pys_own_sentences_word_for_word(team, boss, nora):
    """The same hole, in the same words, on the dashboard and on the person's own page. A second
    wording of a missing week is two tools disagreeing about the same folder."""
    board = services.submission_board(team, boss)
    assert row_for(board, WHO)["gaps"] == services.list_weeks(team, nora, WHO)["gaps"]
    assert row_for(board, WHO)["gaps"] == [
        "no report between `2026-W29` and `2026-W31` — `2026-W30` is missing, so nothing on this "
        "page records what happened in that week."
    ]
    assert row_for(board, "hoa")["gaps"] == []


def test_last_change_is_the_audit_row_when_there_is_one(team, boss, nora):
    before = row_for(services.submission_board(team, boss), WHO)["last_change"]
    services.put_draft(
        team, nora, WHO, W32,
        (team.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() + b"\n",
        services.revision_of((team.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()),
    )
    after = row_for(services.submission_board(team, boss), WHO)["last_change"]

    written = team.conn.execute(
        "SELECT at FROM audit WHERE action = ? ORDER BY id DESC LIMIT 1", (audit.DRAFT_WRITE,)
    ).fetchone()["at"]
    assert after == written
    assert after != before


def test_last_change_falls_back_to_the_commit_that_touched_their_newest_file(team, boss):
    """An imported history has files and no audit rows about writing them. git knows anyway."""
    from server import gitstore

    assert team.conn.execute(
        "SELECT count(*) FROM audit WHERE action IN (?, ?, ?)",
        (audit.WEEK_CREATE, audit.DRAFT_WRITE, audit.IMPORT),
    ).fetchone()[0] == 0
    gitstore.commit(team.data_dir, [f"weeks/{WHO}-{W32}.md"], "week: imported by hand")

    when = row_for(services.submission_board(team, boss), WHO)["last_change"]
    assert when == gitstore.last_modified(team.data_dir, f"weeks/{WHO}-{W32}.md")
    assert when and when.startswith("20")


def test_last_change_is_none_when_nothing_says(team, boss):
    """None is an answer and it is not zero: no row, no commit, so nothing here knows."""
    assert row_for(services.submission_board(team, boss), "hoa")["last_change"] is None


def test_one_persons_writes_are_never_read_as_another_persons(ctx, conn, manager, boss, fake_now):
    """`_` is a legal character in a username and a single-character wildcard in SQL LIKE. If the
    audit query used LIKE, `a_b` would match `axb/2026-W32` and the board would report one
    person's save as the other's."""
    fake_now(WEDNESDAY_W32)
    auth.create_user(conn, "a_b", "x")
    auth.create_user(conn, "axb", "x")
    audit.record(conn, "cli", audit.VIA_CLI, audit.DRAFT_WRITE, subject=f"axb/{W32}")

    board = services.submission_board(ctx, boss)
    assert row_for(board, "axb")["last_change"] is not None
    assert row_for(board, "a_b")["last_change"] is None


# --- deactivated is its own list ------------------------------------------------------------------


def test_a_deactivated_account_leaves_the_board_and_keeps_its_weeks(team, boss):
    """The account was turned off; the record was not. Their weeks are not strays and never
    become somebody's missing report."""
    services.deactivate_user(team, boss, WHO)
    board = services.submission_board(team, boss)

    assert [r["who"] for r in board["board"]] == ["boss", "hoa"]
    assert board["deactivated"] == [
        {"who": WHO, "display_name": "Tinh", "weeks_on_record": 4}
    ]
    assert not [s for s in board["strays"] if s["file"].startswith(f"{WHO}-")], (
        "a deactivated person's files still have an owner"
    )


def test_reactivating_puts_them_back_on_the_board_with_their_weeks(team, boss):
    services.deactivate_user(team, boss, WHO)
    services.reactivate_user(team, boss, WHO)
    board = services.submission_board(team, boss)
    assert board["deactivated"] == []
    assert row_for(board, WHO)["filed"] is True


# --- strays --------------------------------------------------------------------------------------


def test_a_file_whose_name_belongs_to_no_account_is_unowned(team, boss):
    weekfs.atomic_write(team.data_dir, f"weeks/moc-{W32}.md", b"# moc\n")
    (stray,) = [s for s in services.submission_board(team, boss)["strays"] if "moc" in s["file"]]
    assert stray["kind"] == services.UNOWNED
    assert stray["note"] == (
        'the name says it belongs to "moc", and there is no account with that username.'
    )


def test_a_file_that_is_not_a_week_filename_at_all_is_unowned_too(team, boss):
    weekfs.atomic_write(team.data_dir, "weeks/notes.md", b"# notes\n")
    (stray,) = [s for s in services.submission_board(team, boss)["strays"] if s["file"] == "notes.md"]
    assert stray["kind"] == services.UNOWNED
    assert "not a week filename" in stray["note"]


def test_a_file_week_py_cannot_read_is_reported_in_week_pys_own_words(team, boss, nora):
    """Not paraphrased and not repaired. The same sentence is on the owner's own page."""
    weekfs.atomic_write(team.data_dir, f"weeks/{WHO}-2026-W27.md", b"# nora\n\xff\xfe not text\n")
    (stray,) = [s for s in services.submission_board(team, boss)["strays"] if "W27" in s["file"]]

    assert stray["kind"] == services.UNREADABLE
    said = services.list_weeks(team, nora, WHO)
    assert stray["note"] == next(w["error"] for w in said["weeks"] if w["iso"] == "2026-W27")
    assert stray["note"].startswith("is not UTF-8 text")


def test_a_dotfile_is_not_a_stray_because_it_is_not_on_anybodys_page(team, boss):
    """week.py's `discover` skips them, so an editor's swap file contributes nothing to any page
    and is not a record of anything."""
    weekfs.atomic_write(team.data_dir, f"weeks/.{WHO}-{W32}.md.swp", b"junk")
    assert services.submission_board(team, boss)["strays"] == []


def test_a_filename_naming_a_week_that_does_not_exist_has_an_owner_and_is_not_a_stray(team, boss,
                                                                                      nora):
    """`2025-W53` does not exist — 2025 has 52 weeks — while `2026-W53` does. The file still
    belongs to nora by its NAME, which is where this server reads an owner from, so it is neither
    unowned nor unreadable: week.py reports it on nora's own page, in its own words, and this list
    is for the two troubles it cannot.
    """
    weekfs.atomic_write(team.data_dir, f"weeks/{WHO}-2025-W53.md", b"# nora\n")
    weekfs.atomic_write(team.data_dir, f"weeks/{WHO}-2026-W53.md", b"# nora\n\n## d\n\n### [T9] a\n")

    board = services.submission_board(team, boss)
    assert board["strays"] == []
    assert row_for(board, WHO)["never_filed"] is False
    # It is not silently swallowed either: the week that does not exist is one of week.py's notes
    # on the owner's own page, and the week that does exist is a week.
    said = services.list_weeks(team, nora, WHO)
    assert [n for n in said["notes"] if "2025-W53" in n and "is not named for a week that exists" in n]
    assert "2026-W53" in [w["iso"] for w in said["weeks"]]


# --- reopens on the board -------------------------------------------------------------------------


def test_an_open_reopen_is_on_the_board_with_who_opened_it_and_why(team, boss):
    services.reopen(team, boss, WHO, "2026-W29", "the sensor week was mislabelled")
    (row,) = services.submission_board(team, boss)["open_reopens"]
    assert row["who"] == WHO and row["iso"] == "2026-W29"
    assert row["note"] == "the sensor week was mislabelled"
    assert row["opened_by"] == "boss" and row["opened_at"]

    services.relock(team, boss, WHO, "2026-W29")
    assert services.submission_board(team, boss)["open_reopens"] == []


# --- the door -------------------------------------------------------------------------------------


@pytest.mark.parametrize("call", [
    lambda ctx, p: services.submission_board(ctx, p),
    lambda ctx, p: services.list_users(ctx, p),
    lambda ctx, p: services.create_user(ctx, p, "moi"),
    lambda ctx, p: services.deactivate_user(ctx, p, "hoa"),
    lambda ctx, p: services.reactivate_user(ctx, p, "hoa"),
    lambda ctx, p: services.reset_password(ctx, p, "hoa"),
    lambda ctx, p: services.grants_list(ctx, p),
    lambda ctx, p: services.grant_view(ctx, p, "hoa", WHO),
    lambda ctx, p: services.revoke_view(ctx, p, "hoa", WHO),
    lambda ctx, p: services.audit_page(ctx, p),
    lambda ctx, p: services.open_reopens(ctx, p),
])
def test_every_manager_operation_refuses_a_reporter_in_the_seam_itself(team, nora, call):
    """In services.py and not only in a FastAPI dependency: the MCP transport (P7) has none to
    hang one on, and a rule that lived in a route would apply to one of the three doors."""
    with pytest.raises(errors.WrError) as exc:
        call(team, nora)
    assert exc.value.code == "not_a_manager"
    assert exc.value.text == errors.not_a_manager(WHO).text


# --- accounts -------------------------------------------------------------------------------------


def test_creating_an_account_returns_the_password_once_and_stores_a_record_of_it(team, boss, conn):
    made = services.create_user(team, boss, "moi", role="reporter", display_name="Moi")

    assert made["username"] == "moi" and made["role"] == "reporter"
    assert made["is_active"] is True and made["created_by"] == "boss"
    assert made["generated"] is True and len(made["password"]) >= 12

    row = auth.user_by_name(conn, "moi")
    assert row["password_hash"].startswith("scrypt$")
    assert made["password"] not in row["password_hash"]
    assert auth.authenticate(conn, "moi", made["password"]) is not None

    (event,) = conn.execute(
        "SELECT * FROM audit WHERE action = ? AND subject = 'moi'", (audit.USER_CREATE,)
    ).fetchall()
    assert (event["actor_name"], event["via"]) == ("boss", audit.VIA_WEB)
    assert made["password"] not in event["detail"]


def test_an_explicit_password_is_used_and_said_to_be_the_callers(team, boss, conn):
    made = services.create_user(team, boss, "moi", password="chosen-by-hand")
    assert made["password"] == "chosen-by-hand" and made["generated"] is False
    assert auth.authenticate(conn, "moi", "chosen-by-hand") is not None


@pytest.mark.parametrize("name,fragment", [
    ("anna-maria", "a dash would collide"),
    ("Tinh", "lowercase letters"),
    ("a" * 33, "33 characters"),
    ("", "lowercase letters"),
])
def test_a_username_is_refused_in_the_same_words_the_terminal_uses(team, boss, name, fragment):
    with pytest.raises(errors.WrError) as exc:
        services.create_user(team, boss, name)
    assert exc.value.code == "bad_username"
    assert fragment in exc.value.text
    assert exc.value.text == errors.bad_username(name).text


def test_a_taken_username_is_refused_and_nothing_is_created(team, boss, conn):
    before = conn.execute("SELECT count(*) FROM users").fetchone()[0]
    with pytest.raises(errors.WrError) as exc:
        services.create_user(team, boss, WHO)
    assert exc.value.code == "username_taken"
    assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == before


def test_a_role_outside_the_two_is_refused_before_anything_is_written(team, boss, conn):
    with pytest.raises(errors.WrError) as exc:
        services.create_user(team, boss, "moi", role="admin")
    assert exc.value.code == "bad_role"
    assert auth.user_by_name(conn, "moi") is None


def test_deactivating_ends_the_sessions_and_leaves_every_week_where_it_is(team, boss, conn, reporter):
    sid, _csrf = auth.create_session(conn, reporter, "127.0.0.1")
    before = sorted(p.name for p in (team.data_dir / "weeks").iterdir())

    row = services.deactivate_user(team, boss, WHO)
    assert row["is_active"] is False
    assert auth.get_session(conn, sid) is None
    assert sorted(p.name for p in (team.data_dir / "weeks").iterdir()) == before
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ? AND subject = ?", (audit.USER_DEACTIVATE, WHO)
    ).fetchone()[0] == 1


def test_deactivating_twice_says_so_and_changes_nothing(team, boss, conn):
    services.deactivate_user(team, boss, WHO)
    with pytest.raises(errors.WrError) as exc:
        services.deactivate_user(team, boss, WHO)
    assert exc.value.text == f"{WHO} is already deactivated; nothing changed."
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ?", (audit.USER_DEACTIVATE,)
    ).fetchone()[0] == 1, "a refusal writes no audit row"


def test_the_last_active_manager_cannot_be_deactivated(team, boss, conn):
    """A system nobody can administer is a lockout, and there is no way back in from outside:
    `init-admin` refuses an instance that already has accounts."""
    with pytest.raises(errors.WrError) as exc:
        services.deactivate_user(team, boss, "boss")
    assert exc.value.code == "last_manager"
    assert auth.user_by_name(conn, "boss")["is_active"] == 1

    services.create_user(team, boss, "boss2", role="manager")
    assert services.deactivate_user(team, boss, "boss")["is_active"] is False


def test_the_last_manager_rule_counts_active_ones_only(team, boss, conn):
    services.create_user(team, boss, "boss2", role="manager")
    services.deactivate_user(team, boss, "boss2")
    with pytest.raises(errors.WrError) as exc:
        services.deactivate_user(team, boss, "boss")
    assert exc.value.code == "last_manager"


def test_reactivating_an_active_account_says_so(team, boss):
    with pytest.raises(errors.WrError) as exc:
        services.reactivate_user(team, boss, WHO)
    assert exc.value.text == f"{WHO} is already active; nothing changed."


def test_resetting_a_password_returns_it_once_and_closes_every_session(team, boss, conn, reporter):
    sid, _csrf = auth.create_session(conn, reporter, "127.0.0.1")
    done = services.reset_password(team, boss, WHO)

    assert done["generated"] is True
    assert auth.authenticate(conn, WHO, done["password"]) is not None
    assert auth.authenticate(conn, WHO, "nora-password") is None
    assert auth.get_session(conn, sid) is None
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ? AND subject = ?", (audit.PASSWORD_RESET, WHO)
    ).fetchone()[0] == 1


def test_an_operation_on_a_name_with_no_account_is_the_404_and_not_a_crash(team, boss):
    for call in (services.deactivate_user, services.reactivate_user, services.reset_password):
        with pytest.raises(errors.WrError) as exc:
            call(team, boss, "nobody")
        assert exc.value.code == "unknown_who"


def test_list_users_holds_everybody_active_or_not(team, boss):
    services.deactivate_user(team, boss, "hoa")
    listed = services.list_users(team, boss)
    assert [u["username"] for u in listed] == ["boss", "hoa", WHO]
    assert [u["is_active"] for u in listed] == [True, False, True]
    assert all("password" not in u for u in listed)


# --- grants ---------------------------------------------------------------------------------------


def test_a_grant_is_one_row_one_direction_and_it_opens_the_door(team, boss, conn, colleague):
    hoa = principal_of(colleague, audit.VIA_TOKEN)
    with pytest.raises(errors.WrError):
        services.list_weeks(team, hoa, WHO)

    given = services.grant_view(team, boss, "hoa", WHO)
    assert (given["viewer"], given["subject"], given["granted_by"]) == ("hoa", WHO, "boss")
    assert given["already"] is False and given["revoked_at"] == ""
    assert services.list_weeks(team, hoa, WHO)["who"] == WHO

    # One direction: nora still cannot read hoa.
    nora = principal_of(auth.user_by_name(conn, WHO), audit.VIA_TOKEN)
    with pytest.raises(errors.WrError):
        services.list_weeks(team, nora, "hoa")


def test_granting_the_same_view_twice_is_the_same_grant(team, boss, conn):
    first = services.grant_view(team, boss, "hoa", WHO)
    again = services.grant_view(team, boss, "hoa", WHO)
    assert again["already"] is True and again["id"] == first["id"]
    assert conn.execute("SELECT count(*) FROM view_grants").fetchone()[0] == 1
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ?", (audit.GRANT_CREATE,)
    ).fetchone()[0] == 1, "the second click meant what the first one meant"


def test_a_grant_to_yourself_is_refused_because_it_is_already_true(team, boss, conn):
    with pytest.raises(errors.WrError) as exc:
        services.grant_view(team, boss, WHO, WHO)
    assert exc.value.code == "grant_to_self"
    assert conn.execute("SELECT count(*) FROM view_grants").fetchone()[0] == 0


def test_a_grant_naming_somebody_with_no_account_is_refused(team, boss):
    for viewer, subject in (("nobody", WHO), ("hoa", "nobody")):
        with pytest.raises(errors.WrError) as exc:
            services.grant_view(team, boss, viewer, subject)
        assert exc.value.code == "unknown_who"


def test_revoking_shuts_the_door_and_keeps_the_row(team, boss, conn, colleague):
    hoa = principal_of(colleague, audit.VIA_TOKEN)
    services.grant_view(team, boss, "hoa", WHO)
    gone = services.revoke_view(team, boss, "hoa", WHO)

    assert gone["revoked_at"] and gone["revoked_by"] == "boss"
    with pytest.raises(errors.WrError):
        services.list_weeks(team, hoa, WHO)
    assert conn.execute("SELECT count(*) FROM view_grants").fetchone()[0] == 1

    assert services.grants_list(team, boss) == []
    assert [g["id"] for g in services.grants_list(team, boss, include_revoked=True)] == [gone["id"]]


def test_revoking_a_grant_that_is_not_live_says_what_is_true(team, boss):
    with pytest.raises(errors.WrError) as exc:
        services.revoke_view(team, boss, "hoa", WHO)
    assert exc.value.code == "no_grant"

    services.grant_view(team, boss, "hoa", WHO)
    services.revoke_view(team, boss, "hoa", WHO)
    with pytest.raises(errors.WrError) as exc:
        services.revoke_view(team, boss, "hoa", WHO)
    assert exc.value.code == "no_grant"


def test_a_grant_can_be_given_again_after_it_was_taken_away(team, boss, conn):
    """Both rows stay. The partial unique index is what lets them: one live grant per pair, and a
    history of the ones that are not."""
    services.grant_view(team, boss, "hoa", WHO)
    services.revoke_view(team, boss, "hoa", WHO)
    services.grant_view(team, boss, "hoa", WHO)

    rows = services.grants_list(team, boss, include_revoked=True)
    assert len(rows) == 2
    assert len([g for g in rows if not g["revoked_at"]]) == 1


# --- the audit page ---------------------------------------------------------------------------------


def test_the_audit_page_is_newest_first_and_filters_on_three_things(team, boss):
    services.create_user(team, boss, "moi")
    services.grant_view(team, boss, "hoa", WHO)

    page = services.audit_page(team, boss)
    assert [r["action"] for r in page["rows"][:2]] == [audit.GRANT_CREATE, audit.USER_CREATE]
    assert page["rows"][0]["actor"] == "boss" and page["rows"][0]["via"] == audit.VIA_WEB

    assert [r["action"] for r in
            services.audit_page(team, boss, action=audit.USER_CREATE)["rows"]] == [
        audit.USER_CREATE
    ]
    assert services.audit_page(team, boss, actor="nobody")["rows"] == []
    assert [r["subject"] for r in services.audit_page(team, boss, subject_contains="hoa")["rows"]] \
        == [f"hoa->{WHO}"]


def test_the_detail_is_the_json_that_is_in_the_row_and_a_line_a_person_can_read(team, boss):
    services.create_user(team, boss, "moi", display_name="Moi")
    (row,) = services.audit_page(team, boss, action=audit.USER_CREATE)["rows"]

    assert row["detail"] == {"role": "reporter", "display_name": "Moi", "generated": True}
    assert row["detail_text"] == "display_name=Moi generated=true role=reporter"


def test_a_write_carries_the_commit_it_made_shortened_the_way_git_prints_it(team, boss, nora):
    path = team.data_dir / "weeks" / f"{WHO}-{W32}.md"
    services.put_draft(
        team, nora, WHO, W32, path.read_bytes() + b"\n", services.revision_of(path.read_bytes())
    )
    (row,) = services.audit_page(team, boss, action=audit.DRAFT_WRITE)["rows"]
    full = team.conn.execute(
        "SELECT git_commit FROM audit WHERE id = ?", (row["id"],)
    ).fetchone()[0]
    assert len(row["git_commit"]) == 12 and full.startswith(row["git_commit"])


def test_older_pages_are_asked_for_by_id_and_the_end_says_so(team, boss):
    for name in ("a1", "a2", "a3", "a4"):
        services.create_user(team, boss, name)

    first = services.audit_page(team, boss, action=audit.USER_CREATE, limit=2)
    assert [r["subject"] for r in first["rows"]] == ["a4", "a3"]
    assert first["older"] == first["rows"][-1]["id"]

    second = services.audit_page(
        team, boss, action=audit.USER_CREATE, limit=2, before_id=first["older"]
    )
    assert [r["subject"] for r in second["rows"]] == ["a2", "a1"]
    assert second["older"] is None, "there is nothing older under this filter"


def test_a_limit_outside_the_range_is_brought_into_it_rather_than_refused(team, boss):
    assert services.audit_page(team, boss, limit=100000)["limit"] == services.AUDIT_PAGE_MAX
    assert services.audit_page(team, boss, limit=0)["limit"] == services.AUDIT_PAGE
    assert services.audit_page(team, boss, limit=-4)["limit"] == 1


# --- the pages ------------------------------------------------------------------------------------


def test_the_dashboard_says_yes_and_no_in_words_and_shows_the_gap_sentence(boss_web):
    page = shown(boss_web.get("/dashboard"))
    assert "2026-W32 filed" in page
    assert ">yes<" in page and ">no<" in page
    assert "no weeks on record" in page, "hoa has never filed"
    assert "1 missing week" in page and "`2026-W30` is missing" in page


def test_the_dashboard_carries_the_reopen_and_relock_forms(boss_web, conn):
    made = boss_web.post(
        "/admin/reopen",
        data={"csrf": boss_web.wr_csrf, "username": WHO, "iso": "2026-W29", "note": "mislabelled"},
        follow_redirects=False,
    )
    assert made.status_code == 303 and made.headers["location"] == "/dashboard"

    page = shown(boss_web.get("/dashboard"))
    assert "2026-W29" in page and "mislabelled" in page and "Relock" in page

    back = boss_web.post(
        "/admin/relock", data={"csrf": boss_web.wr_csrf, "username": WHO, "iso": "2026-W29"},
        follow_redirects=False,
    )
    assert back.status_code == 303
    assert conn.execute(
        "SELECT count(*) FROM reopens WHERE closed_at IS NOT NULL"
    ).fetchone()[0] == 1


def test_a_refused_reopen_puts_the_sentence_on_the_page_it_happened_on(boss_web):
    """Not a page of its own: the manager is one keystroke from trying another week, and a
    full-page error would have taken away the board they were reading."""
    response = boss_web.post(
        "/admin/reopen", data={"csrf": boss_web.wr_csrf, "username": WHO, "iso": W32, "note": ""},
    )
    assert response.status_code == 409
    page = shown(response)
    assert errors.already_open(W32).text in page
    assert "The team" in page, "the board is still there"


def test_creating_an_account_from_the_form_shows_the_password_once(boss_web, conn):
    response = boss_web.post(
        "/admin/users",
        data={"csrf": boss_web.wr_csrf, "username": "moi", "display_name": "Moi", "role": "reporter"},
    )
    assert response.status_code == 200
    page = shown(response)
    assert "Copy it now — it is not stored" in page
    assert auth.user_by_name(conn, "moi") is not None

    assert auth.authenticate(conn, "moi", secret_shown(page)) is not None
    # And it is gone: the page drawn again has no secret on it.
    assert "Copy it now" not in shown(boss_web.get("/admin/users"))


def test_a_refused_create_flashes_the_exact_sentence_and_keeps_the_list(boss_web):
    response = boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "anna-maria"}
    )
    assert response.status_code == 422
    page = shown(response)
    assert errors.bad_username("anna-maria").text in page
    assert "Add an account" in page


def test_the_users_page_deactivates_reactivates_and_resets(boss_web, conn):
    off = boss_web.post(
        f"/admin/users/{WHO}/deactivate", data={"csrf": boss_web.wr_csrf}, follow_redirects=False
    )
    assert off.status_code == 303 and off.headers["location"] == "/admin/users"
    assert auth.user_by_name(conn, WHO)["is_active"] == 0
    assert "deactivated" in shown(boss_web.get("/admin/users"))

    on = boss_web.post(
        f"/admin/users/{WHO}/reactivate", data={"csrf": boss_web.wr_csrf}, follow_redirects=False
    )
    assert on.status_code == 303
    assert auth.user_by_name(conn, WHO)["is_active"] == 1

    reset = boss_web.post(f"/admin/users/{WHO}/reset-password", data={"csrf": boss_web.wr_csrf})
    assert reset.status_code == 200
    assert auth.authenticate(conn, WHO, secret_shown(shown(reset))) is not None


def test_the_last_manager_refusal_lands_on_the_users_page(boss_web):
    response = boss_web.post("/admin/users/boss/deactivate", data={"csrf": boss_web.wr_csrf})
    assert response.status_code == 409
    assert errors.last_manager("boss").text in shown(response)


def test_the_grants_page_gives_revokes_and_keeps_the_history(boss_web, conn):
    given = boss_web.post(
        "/admin/grants", data={"csrf": boss_web.wr_csrf, "viewer": "hoa", "subject": WHO},
        follow_redirects=False,
    )
    assert given.status_code == 303 and given.headers["location"] == "/admin/grants"
    page = shown(boss_web.get("/admin/grants"))
    assert "hoa" in page and "Revoke" in page

    taken = boss_web.post(
        "/admin/grants/revoke", data={"csrf": boss_web.wr_csrf, "viewer": "hoa", "subject": WHO},
        follow_redirects=False,
    )
    assert taken.status_code == 303
    page = shown(boss_web.get("/admin/grants"))
    assert "1 revoked grant" in page
    assert "No grants." in page


def test_the_grants_page_refuses_a_grant_to_yourself_in_the_catalogue_words(boss_web):
    response = boss_web.post(
        "/admin/grants", data={"csrf": boss_web.wr_csrf, "viewer": WHO, "subject": WHO}
    )
    assert response.status_code == 409
    assert errors.grant_to_self(WHO).text in shown(response)


def test_the_audit_page_filters_and_carries_the_filter_into_the_older_link(boss_web):
    """A link that dropped the filter would take somebody from "everything about hoa" to
    "everything anybody did, from row 400", which reads as the filter silently breaking."""
    for name in ("a1", "a2", "a3"):
        boss_web.post("/admin/users", data={"csrf": boss_web.wr_csrf, "username": name})

    # `>a3<` and not `a3`: the CSRF token on the page is 64 hex characters and contains all of
    # these by chance about half the time. What is being asked is what is in a table cell.
    page = shown(boss_web.get("/audit", params={"action": audit.USER_CREATE, "limit": 2}))
    assert ">a3<" in page and ">a2<" in page and ">a1<" not in page

    (link,) = re.findall(r'href="([^"]+)">Older rows</a>', page)
    assert link.startswith(f"/audit?action={audit.USER_CREATE}&limit=2&before=")

    older = shown(boss_web.get(link))
    assert ">a1<" in older and ">a3<" not in older
    assert "there is nothing older" in older


def test_the_audit_page_says_when_there_is_nothing_older(boss_web):
    assert "there is nothing older" in shown(boss_web.get("/audit"))


@pytest.mark.parametrize("url", ["/dashboard", "/admin/users", "/admin/grants", "/audit"])
def test_a_reporter_is_refused_every_manager_page_with_the_catalogue_sentence(web, url):
    response = web.get(url)
    assert response.status_code == 403
    assert errors.not_a_manager(WHO).text in shown(response)


@pytest.mark.parametrize("url", ["/dashboard", "/admin/users", "/admin/grants", "/audit"])
def test_a_stranger_is_sent_to_sign_in_rather_than_told_the_page_exists(client, seeded_dir, url):
    response = client.get(url, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize("url,body", [
    ("/admin/users", {"username": "moi"}),
    (f"/admin/users/{WHO}/deactivate", {}),
    ("/admin/grants", {"viewer": "hoa", "subject": WHO}),
    ("/admin/reopen", {"username": WHO, "iso": "2026-W29", "note": ""}),
])
def test_every_manager_form_needs_this_sessions_csrf_token(boss_web, conn, url, body):
    response = boss_web.post(url, data=body)
    assert response.status_code == 403
    assert response.json()["error"] == "csrf_missing"
    assert auth.user_by_name(conn, "moi") is None


def test_a_reporters_post_to_a_manager_form_is_refused_even_with_their_own_token(web, conn):
    response = web.post(
        "/admin/users", data={"csrf": web.wr_csrf, "username": "moi", "role": "manager"}
    )
    assert response.status_code == 403
    assert errors.not_a_manager(WHO).text in shown(response)
    assert auth.user_by_name(conn, "moi") is None


# --- the same operations as JSON --------------------------------------------------------------------


def test_the_json_dashboard_is_the_same_answer_as_the_page_is_built_from(boss_api, ctx, boss):
    body = boss_api.get("/api/admin/dashboard").json()
    assert body == services.submission_board(ctx, boss)
    assert [r["who"] for r in body["board"]] == ["boss", "hoa", WHO]


def test_a_bearer_manager_administers_without_a_csrf_token(boss_api, conn):
    """A token only travels when the caller put it there; a cookie travels by itself. That is the
    whole of the CSRF rule and it is decided in one place."""
    made = boss_api.post("/api/admin/users", json={"username": "moi", "display_name": "Moi"})
    assert made.status_code == 201
    assert auth.authenticate(conn, "moi", made.json()["password"]) is not None

    assert boss_api.post(
        "/api/admin/grants", json={"viewer": "moi", "subject": WHO}
    ).status_code == 201
    assert boss_api.post(
        "/api/admin/grants/revoke", json={"viewer": "moi", "subject": WHO}
    ).json()["revoked_by"] == "boss"
    assert boss_api.post(f"/api/admin/users/moi/deactivate").json()["is_active"] is False
    assert boss_api.post(f"/api/admin/users/moi/reactivate").json()["is_active"] is True
    assert boss_api.post(f"/api/admin/users/moi/reset-password").json()["generated"] is True


def test_a_json_refusal_is_the_same_sentence_at_the_status_the_factory_carries(boss_api):
    response = boss_api.post("/api/admin/users", json={"username": "anna-maria"})
    assert response.status_code == 422
    assert response.json() == {
        "error": "bad_username",
        "message": errors.bad_username("anna-maria").text,
        "detail": {"username": "anna-maria"},
    }


def test_the_json_audit_page_takes_the_same_filters(boss_api):
    boss_api.post("/api/admin/users", json={"username": "moi"})
    body = boss_api.get("/api/admin/audit", params={"action": audit.USER_CREATE}).json()
    assert [r["subject"] for r in body["rows"]] == ["moi"]
    assert body["actions"] == list(audit.ACTIONS)


def test_a_reporters_token_is_refused_every_admin_endpoint(client, conn, reporter, seeded_dir):
    api = signed_in(client, conn, reporter)
    for method, url, body in (
        # Not under /api/admin/ — it is a reading of the team's week and not an administrative act
        # — and gated exactly the same, in `services.aggregate_model`.
        ("GET", "/api/aggregate", None),
        ("GET", "/api/admin/dashboard", None),
        ("GET", "/api/admin/users", None),
        ("POST", "/api/admin/users", {"username": "moi"}),
        ("POST", f"/api/admin/users/{WHO}/deactivate", None),
        ("POST", f"/api/admin/users/{WHO}/reactivate", None),
        ("POST", f"/api/admin/users/{WHO}/reset-password", None),
        ("GET", "/api/admin/grants", None),
        ("POST", "/api/admin/grants", {"viewer": "hoa", "subject": WHO}),
        ("POST", "/api/admin/grants/revoke", {"viewer": "hoa", "subject": WHO}),
        ("GET", "/api/admin/audit", None),
    ):
        response = api.request(method, url, json=body)
        assert response.status_code == 403, url
        assert response.json()["error"] == "not_a_manager", url


# --- the CLI and the pages are one implementation ------------------------------------------------


def test_the_cli_and_the_manager_write_the_same_kind_of_row(ctx, conn, manager, boss):
    """`add-user` at a terminal and Create on the page are the same function. What differs is the
    actor and the door — `cli` with no user id, or a name with one — and that is the honest record
    of who did it."""
    services.account_create(conn, "cli", audit.VIA_CLI, "from_cli", role="reporter")
    services.create_user(ctx, boss, "from_web")

    rows = {
        r["subject"]: r for r in
        conn.execute("SELECT * FROM audit WHERE action = ?", (audit.USER_CREATE,)).fetchall()
    }
    assert (rows["from_cli"]["actor_name"], rows["from_cli"]["via"]) == ("cli", audit.VIA_CLI)
    assert rows["from_cli"]["actor_id"] is None
    assert (rows["from_web"]["actor_name"], rows["from_web"]["via"]) == ("boss", audit.VIA_WEB)
    assert rows["from_web"]["actor_id"] == int(manager["id"])

    assert auth.user_by_name(conn, "from_cli")["created_by"] is None
    assert auth.user_by_name(conn, "from_web")["created_by"] == int(manager["id"])


def test_the_last_manager_rule_holds_at_the_terminal_too(conn, manager):
    """It has to: the CLI is where somebody would try it, and a lockout made from a terminal is
    just as locked out."""
    with pytest.raises(errors.WrError) as exc:
        services.account_set_active(conn, "cli", audit.VIA_CLI, "boss", False)
    assert exc.value.code == "last_manager"
    assert auth.user_by_name(conn, "boss")["is_active"] == 1
