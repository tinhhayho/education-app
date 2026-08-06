"""The write path, at the seam: create, save, reopen, relock.

Every accepted write is the same five steps in the same order — audit row, bytes, git commit, the
commit hash back onto the row, cache rewarm — and a write whose commit failed is rolled back. That
sequence is asserted here rather than described, because it is the difference between a record and
a file somebody once had open.

The clock is frozen in every test that touches a lifecycle rule. A test that let the real one
through would pass this week and start failing on a Monday.
"""
from __future__ import annotations

import subprocess

import pytest

from server import audit, clock, errors, gitstore, services, weekfs

from .conftest import WHO, git_subjects, git_tracked

WEDNESDAY_W32 = "2026-08-05T09:00:00"   # inside 2026-W32
MONDAY_W33 = "2026-08-10T09:00:00"      # 2026-W32 has just ended

W32 = "2026-W32"
W33 = "2026-W33"


def audit_rows(conn, action=None):
    sql = "SELECT * FROM audit"
    args: tuple = ()
    if action:
        sql += " WHERE action = ?"
        args = (action,)
    return conn.execute(sql + " ORDER BY id", args).fetchall()


def week_bytes(data_dir, name):
    return (data_dir / "weeks" / name).read_bytes()


def newest_body(data_dir) -> str:
    return subprocess.run(
        ["git", "-C", str(data_dir), "log", "-1", "--format=%B"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def newest_author(data_dir) -> str:
    return subprocess.run(
        ["git", "-C", str(data_dir), "log", "-1", "--format=%an <%ae>|%cn <%ce>"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


# --- create ------------------------------------------------------------------------------------------


def test_create_writes_the_form_commits_it_and_records_it(seeded_ctx, conn, nora, fake_now):
    fake_now(MONDAY_W33)
    result = services.create_week(seeded_ctx, nora, WHO, W33)

    assert result["created"] is True
    assert result["iso"] == W33 and result["filename"] == f"{WHO}-{W33}.md"
    assert result["state"] == clock.OPEN
    assert result["tool_output"] == (
        "wrote weeks/nora-2026-W33.md — carrying 3 tasks forward from 2026-W32, with every `did` "
        "and `effort` blank"
    )
    # Law 1 in the bytes that were actually stored, not in the ones the subprocess printed about.
    stored = week_bytes(seeded_ctx.data_dir, f"{WHO}-{W33}.md")
    assert stored.decode("utf-8") == result["content"]
    assert services.revision_of(stored) == result["revision"]
    for line in result["content"].splitlines():
        if line.startswith(("- did:", "- effort:")):
            assert line in ("- did:", "- effort:"), line

    # …committed, by the person whose record it is, with the server as the committer…
    assert git_subjects(seeded_ctx.data_dir)[0] == f"week: create {WHO} {W33}"
    assert newest_body(seeded_ctx.data_dir).endswith("carry-forward from 2026-W32")
    assert newest_author(seeded_ctx.data_dir) == (
        "Tinh <nora@weekly.local>|weekly-server <server@weekly.local>"
    )
    assert f"weeks/{WHO}-{W33}.md" in git_tracked(seeded_ctx.data_dir)

    # …and written down, with the commit hash on the row.
    row = audit_rows(conn, audit.WEEK_CREATE)[-1]
    assert (row["action"], row["subject"], row["via"]) == (audit.WEEK_CREATE, f"{WHO}/{W33}", "token")
    assert row["actor_name"] == WHO
    assert row["git_commit"] and row["git_commit"].startswith(result["commit"])
    assert '"sample":false' in row["detail"] and '"reopened":false' in row["detail"]


def test_create_rewarms_the_cache_so_the_next_read_is_the_new_page(seeded_ctx, nora, fake_now):
    fake_now(MONDAY_W33)
    services.create_week(seeded_ctx, nora, WHO, W33)
    cached = sorted((seeded_ctx.data_dir / "cache" / "render" / WHO).iterdir())
    assert len(cached) == 1
    assert cached[0].stem == weekfs.manifest(seeded_ctx.data_dir)[:16]
    assert W33 in cached[0].read_text(encoding="utf-8")


def test_create_defaults_to_this_week(seeded_ctx, nora, fake_now):
    fake_now(MONDAY_W33)
    assert services.create_week(seeded_ctx, nora, WHO)["iso"] == W33


def test_create_on_a_week_that_already_has_a_file_is_week_pys_refusal(seeded_ctx, nora, fake_now):
    """And the subprocess is never run: `tmp/` is untouched and no bytes were produced."""
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, W32)
    err = raised.value
    assert (err.code, err.http_status) == ("create_exists", 409)
    assert err.text == (
        f"weeks/{WHO}-{W32}.md already exists. A week that has been written is a record — nothing "
        f"here will overwrite it."
    )
    # The revision of the file that IS there, so a client can go on editing it.
    assert err.extra["revision"] == services.revision_of(
        week_bytes(seeded_ctx.data_dir, f"{WHO}-{W32}.md")
    )
    assert list((seeded_ctx.data_dir / "tmp").iterdir()) == []


def test_create_for_a_future_week_is_refused_before_anything_runs(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, "2026-W40")
    assert raised.value.text == (
        "2026-W40 has not started — today is Wednesday 5 August 2026, week 2026-W32. A report is "
        "written in its own week; a past week needs a manager reopen, a future week needs patience."
    )


def test_create_for_a_past_week_with_no_file_names_the_reopen(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, "2026-W30")
    err = raised.value
    assert err.http_status == 423
    assert err.text.startswith("2026-W30 is locked: the week ended on Sunday 2026-07-26")
    assert err.text.endswith(
        "2026-W30 has no file; once reopened, a create or a Save in the editor can write it late."
    )


def test_create_with_sample_when_there_are_older_weeks_is_week_pys_refusal(seeded_ctx, nora, fake_now):
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, W33, sample=True)
    err = raised.value
    assert (err.code, err.http_status) == ("sample_not_first", 409)
    assert err.text == (
        "--sample writes a FIRST week filled with an example, and nora already has 4. Run "
        "`python3 week.py --new-week nora 2026-W33` to carry the real board forward instead."
    )


def test_create_of_a_bad_week_is_week_pys_own_sentence(seeded_ctx, nora, fake_now):
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, nora, WHO, "2025-W53")
    assert raised.value.code == "bad_iso"
    # Whatever `date.fromisocalendar` says, unimproved. See test_errors.py.
    assert raised.value.text == str(
        pytest.raises(ValueError, seeded_ctx.mod.iso_span, "2025-W53").value
    )


def test_nobody_creates_somebody_elses_week(seeded_ctx, boss, fake_now):
    """A manager included. Law 4 and law 7: a manager reopens a week, never writes one."""
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.create_week(seeded_ctx, boss, WHO, W33)
    assert raised.value.code == "not_your_report"
    assert not (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W33}.md").exists()


def test_a_create_whose_commit_fails_leaves_no_file_behind(seeded_ctx, conn, nora, fake_now,
                                                           monkeypatch):
    """A write that did not commit did not happen. The file goes; the audit row stays with no hash
    on it, which is exactly what a row with no hash means."""
    fake_now(MONDAY_W33)

    def explode(*a, **k):
        raise gitstore.GitError(["git", "commit"], 1, "a hook said no")

    monkeypatch.setattr(services.gitstore, "commit", explode)
    with pytest.raises(gitstore.GitError):
        services.create_week(seeded_ctx, nora, WHO, W33)

    assert not (seeded_ctx.data_dir / "weeks" / f"{WHO}-{W33}.md").exists()
    row = audit_rows(conn, audit.WEEK_CREATE)[-1]
    assert row["git_commit"] is None
    # And the index was put back: nothing staged, nothing pending.
    status = subprocess.run(
        ["git", "-C", str(seeded_ctx.data_dir), "status", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert f"{WHO}-{W33}.md" not in status


def test_a_backfill_into_a_reopened_week_says_so_in_the_commit(seeded_ctx, conn, nora, boss,
                                                               fake_now):
    """The one sanctioned exception to law 7, end to end: a manager opens the hole, the OWNER
    writes, and the history says which week the board came from."""
    fake_now(WEDNESDAY_W32)
    services.reopen(seeded_ctx, boss, WHO, "2026-W30", "the numbers were wrong")

    result = services.create_week(seeded_ctx, nora, WHO, "2026-W30")
    assert result["state"] == clock.REOPENED
    assert result["carry"] == "backfill, carried from 2026-W29"
    assert newest_body(seeded_ctx.data_dir).endswith("backfill, carried from 2026-W29")
    row = audit_rows(conn, audit.WEEK_CREATE)[-1]
    assert '"reopened":true' in row["detail"]
    # And nothing from the weeks AFTER it came along for the ride.
    assert "[T5]" not in result["content"]


# --- save --------------------------------------------------------------------------------------------


def draft_of(ctx, iso=W32) -> bytes:
    return (ctx.data_dir / "weeks" / f"{WHO}-{iso}.md").read_bytes()


def test_a_save_stores_the_exact_bytes_and_commits_them(seeded_ctx, conn, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    new = before.replace(b"- effort: 1\n", b"- effort: 2\n")
    assert new != before

    result = services.put_draft(seeded_ctx, nora, WHO, W32, new, services.revision_of(before))

    assert draft_of(seeded_ctx) == new
    assert result["revision"] == services.revision_of(new)
    assert result["unchanged"] is False and result["state"] == clock.OPEN
    assert git_subjects(seeded_ctx.data_dir)[0] == f"week: draft {WHO} {W32}"
    assert newest_body(seeded_ctx.data_dir).endswith(
        f"bytes={len(new)} sha256={services.revision_of(new)[:12]} via=token reopened=no"
    )
    row = audit_rows(conn, audit.DRAFT_WRITE)[-1]
    assert row["subject"] == f"{WHO}/{W32}" and row["git_commit"]


def test_a_save_keeps_a_bom_and_crlf_exactly_as_they_arrived(seeded_ctx, nora, fake_now):
    """The server never repairs bytes. An editor that re-saved the file did not break it, and
    quietly turning CRLF into LF would mean the history no longer holds what the person wrote."""
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    resaved = b"\xef\xbb\xbf" + before.replace(b"\n", b"\r\n")

    result = services.put_draft(seeded_ctx, nora, WHO, W32, resaved, services.revision_of(before))
    assert draft_of(seeded_ctx) == resaved
    assert result["error"] == ""          # week.py reads it perfectly well
    assert draft_of(seeded_ctx).startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in draft_of(seeded_ctx)


def test_a_stale_revision_is_refused_and_nothing_is_written(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W32, b"# mine\n", "a1b2c3d4")
    err = raised.value
    assert (err.code, err.http_status) == ("revision_mismatch", 409)
    assert err.text == (
        f"Your draft is based on revision a1b2c3d4, but the file is now at revision "
        f"{services.revision_of(before)} — something saved after you read it. Nothing was written. "
        f"Read the draft again, carry your changes into that text, and save with the new revision."
    )
    assert draft_of(seeded_ctx) == before


def test_new_on_a_week_that_already_has_a_file_is_refused(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W32, b"# mine\n", services.NEW)
    assert raised.value.code == "already_exists"
    assert raised.value.extra["revision"] == services.revision_of(draft_of(seeded_ctx))


def test_new_creates_the_file_when_there_is_none(seeded_ctx, conn, nora, fake_now):
    """A save is allowed to be the thing that creates the file — somebody who wrote their week in
    an editor and pasted it in has not done anything wrong."""
    fake_now(MONDAY_W33)
    content = "# nora — 2026-W33\n\n## lsio-driver\n\n### [T9] a new thing\n- status: wip\n".encode()
    result = services.put_draft(seeded_ctx, nora, WHO, W33, content, services.NEW)
    assert result["filename"] == f"{WHO}-{W33}.md"
    assert draft_of(seeded_ctx, W33) == content
    assert audit_rows(conn, audit.DRAFT_WRITE)[-1]["git_commit"]


def test_a_revision_for_a_week_with_no_file_says_there_is_no_file(seeded_ctx, nora, fake_now):
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W33, b"# x\n", "a1b2c3d4")
    assert raised.value.code == "no_file"
    assert raised.value.text == (
        "nora has no file for 2026-W33. Weeks on record: 2026-W28..2026-W32."
    )


def test_saving_a_locked_week_is_refused_with_the_sunday_and_the_reopen(seeded_ctx, nora, fake_now):
    fake_now(MONDAY_W33)
    before = draft_of(seeded_ctx)
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W32, b"# rewritten\n",
                           services.revision_of(before))
    err = raised.value
    assert err.http_status == 423
    assert err.text == (
        "2026-W32 is locked: the week ended on Sunday 2026-08-09 and a past week is a record. "
        "Nothing was written. If this file really must change, ask your manager to reopen 2026-W32 "
        "— a reopen is logged and nothing more."
    )
    assert draft_of(seeded_ctx) == before


def test_a_reopen_lets_the_owner_save_and_a_relock_stops_them_again(seeded_ctx, conn, nora, boss,
                                                                    fake_now):
    fake_now(MONDAY_W33)
    before = draft_of(seeded_ctx)

    services.reopen(seeded_ctx, boss, WHO, W32, "the effort figures were wrong")
    result = services.put_draft(
        seeded_ctx, nora, WHO, W32, before + b"\n> corrected after the fact\n",
        services.revision_of(before),
    )
    assert result["state"] == clock.REOPENED
    assert newest_body(seeded_ctx.data_dir).endswith("reopened=yes")

    services.relock(seeded_ctx, boss, WHO, W32)
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W32, b"# again\n", result["revision"])
    assert raised.value.http_status == 423
    assert [r["action"] for r in audit_rows(conn)][-3:] == [
        audit.WEEK_REOPEN, audit.DRAFT_WRITE, audit.WEEK_RELOCK
    ]


def test_a_manager_may_not_write_a_week_they_reopened(seeded_ctx, boss, reporter, fake_now):
    """A manager reopens; a manager never rewrites somebody's report."""
    fake_now(MONDAY_W33)
    services.reopen(seeded_ctx, boss, WHO, W32, "")
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, boss, WHO, W32, b"# mine now\n", services.NEW)
    assert raised.value.code == "not_your_report"


def test_a_save_of_the_same_bytes_makes_no_commit_and_says_so(seeded_ctx, conn, nora, fake_now):
    """`git commit` refuses an empty change, and it is right to. The save still happened, the row
    still says who did it, and `unchanged` is what stops the missing hash reading as a failure."""
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    subjects = git_subjects(seeded_ctx.data_dir)

    result = services.put_draft(seeded_ctx, nora, WHO, W32, before, services.revision_of(before))
    assert result["unchanged"] is True and result["commit"] is None
    assert git_subjects(seeded_ctx.data_dir) == subjects
    row = audit_rows(conn, audit.DRAFT_WRITE)[-1]
    assert row["git_commit"] is None and '"unchanged":true' in row["detail"]


def test_a_save_whose_commit_fails_puts_the_previous_bytes_back(seeded_ctx, nora, fake_now,
                                                                monkeypatch):
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)

    def explode(*a, **k):
        raise gitstore.GitError(["git", "commit"], 1, "disk full")

    monkeypatch.setattr(services.gitstore, "commit", explode)
    with pytest.raises(gitstore.GitError):
        services.put_draft(seeded_ctx, nora, WHO, W32, b"# rewritten\n",
                           services.revision_of(before))
    assert draft_of(seeded_ctx) == before


def test_an_upload_that_is_not_utf8_is_refused_with_the_offset(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    # An em dash written by an editor that saved in a legacy codepage. week.py refuses to
    # guess which one, and so does this: a silent mis-decode turns a name into mojibake that
    # then reads as a different task for the rest of the history.
    latin1 = b"# nora \x97 2026-W32\n"
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W32, latin1, services.revision_of(before))
    assert raised.value.code == "not_utf8"
    assert raised.value.extra["offset"] == 7
    assert draft_of(seeded_ctx) == before


def test_an_upload_over_the_limit_is_refused_before_it_is_decoded(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    huge = b"x" * (seeded_ctx.cfg.max_draft_bytes + 1)
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W32, huge,
                           services.revision_of(draft_of(seeded_ctx)))
    assert raised.value.code == "too_large"


def test_a_locked_week_is_refused_before_the_size_is_looked_at(seeded_ctx, nora, fake_now):
    """The order of the checks is the contract. Somebody who pasted the wrong file into last
    month's report is told the week is closed, which is the fact they need."""
    fake_now(MONDAY_W33)
    huge = b"x" * (seeded_ctx.cfg.max_draft_bytes + 1)
    with pytest.raises(errors.WrError) as raised:
        services.put_draft(seeded_ctx, nora, WHO, W32, huge, "whatever")
    assert raised.value.code == "locked"


# --- one week is one file ---------------------------------------------------------------------------


def test_a_legacy_txt_week_keeps_its_name_when_it_is_saved(ctx, conn, nora, fake_now):
    """An imported `.txt` week is that week's file. A save writes it, and does not quietly create a
    second file with the same content under the canonical name — that would be two weeks on the
    page where the person has one."""
    fake_now(WEDNESDAY_W32)
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-{W32}.txt", b"# nora\n\n## d\n\n### [T1] a\n")

    result = services.read_draft(ctx, nora, WHO, W32)
    assert result["filename"] == f"{WHO}-{W32}.txt"

    saved = services.put_draft(ctx, nora, WHO, W32, b"# nora\n\n## d\n\n### [T1] b\n",
                               result["revision"])
    assert saved["filename"] == f"{WHO}-{W32}.txt"
    assert sorted(p.name for p in (ctx.data_dir / "weeks").iterdir()) == [f"{WHO}-{W32}.txt"]


def test_two_files_for_one_week_resolve_to_the_canonical_one(ctx, nora, fake_now):
    """Nothing in a data directory is deleted to make room, so a bad import can leave two. The
    canonical name is the one a save writes, and it is the one a preview substitutes — so the two
    agree about which file the person is editing."""
    fake_now(WEDNESDAY_W32)
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-{W32}.txt", b"# old import\n")
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-{W32}.md", b"# the real one\n")

    assert services.read_draft(ctx, nora, WHO, W32)["filename"] == f"{WHO}-{W32}.md"
    assert weekfs.week_file(ctx.data_dir, WHO, W32).name == f"{WHO}-{W32}.md"


# --- reopen and relock ---------------------------------------------------------------------------------


def test_reopen_is_a_managers_job_and_nobody_elses(seeded_ctx, nora, fake_now):
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.reopen(seeded_ctx, nora, WHO, W32, "please")
    assert raised.value.code == "not_a_manager"


def test_reopening_the_current_week_says_it_is_already_open(seeded_ctx, boss, reporter, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.reopen(seeded_ctx, boss, WHO, W32, "")
    assert raised.value.text == (
        '"2026-W32" is the current week — it is already open. Nothing was changed: a reopen is '
        "for a week that has ended."
    )


def test_reopening_a_future_week_is_refused(seeded_ctx, boss, reporter, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.reopen(seeded_ctx, boss, WHO, "2026-W40", "")
    assert raised.value.code == "future_week"


def test_reopening_twice_is_the_same_reopen(seeded_ctx, conn, boss, reporter, fake_now):
    """A manager clicking twice meant it once. One live row per week — the index in db.py says so
    and this says what the caller sees when it does."""
    fake_now(MONDAY_W33)
    first = services.reopen(seeded_ctx, boss, WHO, W32, "the effort figures")
    second = services.reopen(seeded_ctx, boss, WHO, W32, "a different note entirely")
    assert first["already"] is False and second["already"] is True
    assert second["note"] == "the effort figures"       # the first one is the record
    assert len(audit_rows(conn, audit.WEEK_REOPEN)) == 1
    assert conn.execute("SELECT COUNT(*) FROM reopens").fetchone()[0] == 1


def test_relocking_a_week_that_is_not_open_says_so(seeded_ctx, boss, reporter, fake_now):
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.relock(seeded_ctx, boss, WHO, "2026-W28")
    assert raised.value.text == (
        "There is no open reopen for nora 2026-W28. Nothing was changed — that week is locked "
        "already."
    )


def test_a_reopen_for_a_name_that_has_no_account_is_refused(seeded_ctx, boss, fake_now):
    fake_now(MONDAY_W33)
    with pytest.raises(errors.WrError) as raised:
        services.reopen(seeded_ctx, boss, "nobody", W32, "")
    assert raised.value.code == "unknown_who"


# --- reading -------------------------------------------------------------------------------------------


def test_list_weeks_is_oldest_first_with_the_state_of_each(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    listed = services.list_weeks(seeded_ctx, nora, WHO)
    assert [w["iso"] for w in listed["weeks"]] == ["2026-W28", "2026-W29", "2026-W31", "2026-W32"]
    assert [w["state"] for w in listed["weeks"]] == ["locked", "locked", "locked", "open"]
    assert listed["weeks"][-1]["revision"] == services.revision_of(draft_of(seeded_ctx))
    # week.py's own wording for the week nobody reported, not a second version of it.
    assert listed["gaps"] == [
        "no report between `2026-W29` and `2026-W31` — `2026-W30` is missing, so nothing on this "
        "page records what happened in that week."
    ]


def test_reading_a_week_that_was_never_written_names_the_span_on_record(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.read_draft(seeded_ctx, nora, WHO, "2026-W30")
    assert raised.value.text == "nora has no file for 2026-W30. Weeks on record: 2026-W28..2026-W32."


def test_read_draft_says_when_the_week_locks(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    result = services.read_draft(seeded_ctx, nora, WHO, W32)
    assert result["locks_at"] == "2026-08-10T00:00:00+07:00"
    assert result["content"] == draft_of(seeded_ctx).decode("utf-8")


def test_a_colleague_with_no_grant_reads_nothing(seeded_ctx, conn, colleague, nora, fake_now):
    from .conftest import principal_of
    fake_now(WEDNESDAY_W32)
    hoa = principal_of(colleague)
    for call in (
        lambda: services.list_weeks(seeded_ctx, hoa, WHO),
        lambda: services.read_draft(seeded_ctx, hoa, WHO, W32),
        lambda: services.report_html(seeded_ctx, hoa, WHO),
        lambda: services.email_text(seeded_ctx, hoa, WHO),
        lambda: services.findings(seeded_ctx, hoa, WHO, W32),
    ):
        with pytest.raises(errors.WrError) as raised:
            call()
        assert raised.value.code == "permission_denied"


def test_the_report_for_somebody_with_no_weeks_is_week_pys_own_sentence(ctx, conn, colleague):
    from .conftest import principal_of
    hoa = principal_of(colleague)
    with pytest.raises(errors.WrError) as raised:
        services.report_html(ctx, hoa, "hoa")
    assert raised.value.code == "no_weeks"
    assert raised.value.text == (
        "no week files: looked for weeks/hoa-YYYY-Www.md — run: python3 week.py --new-week hoa "
        "--sample"
    )


def test_the_page_out_of_the_cache_is_the_page_week_py_writes(seeded_ctx, nora):
    from .conftest import run_weekpy
    html, key = services.report_html(seeded_ctx, nora, WHO)
    proc = run_weekpy(seeded_ctx.data_dir, WHO)
    assert proc.returncode == 0, proc.stderr
    written = seeded_ctx.data_dir / f"{WHO}-weekly.html"
    try:
        assert written.read_bytes() == html
    finally:
        written.unlink(missing_ok=True)
    assert key == weekfs.manifest(seeded_ctx.data_dir)[:16]


def test_preview_is_reading_and_works_on_a_locked_week(seeded_ctx, nora, fake_now):
    """Previewing what a save WOULD do to a week that has ended produces a page and no file.
    Refusing it would mean nobody could look at what they were about to ask a manager to reopen."""
    fake_now(MONDAY_W33)
    edited = draft_of(seeded_ctx).replace(b"- effort: 1\n", b"- effort: 3\n")
    html = services.preview(seeded_ctx, nora, WHO, W32, edited)
    assert "<html" in html.lower()
    assert draft_of(seeded_ctx) != edited          # nothing was written
    assert list((seeded_ctx.data_dir / "tmp").iterdir()) == []


def test_preview_of_a_duplicated_week_shows_what_a_save_would_produce(ctx, nora, fake_now):
    """The open question from P1, decided and tested.

    Two files claim 2026-W32. A save writes the canonical `.md`, so the preview substitutes THAT
    one and leaves the other in the sequence — and the page shows the week twice, with the
    filenames in the titles, which is week.py's own truthful rendering of a folder in that state.
    A preview that hid one would be a preview of a folder that does not exist.
    """
    fake_now(WEDNESDAY_W32)
    body = "# nora — 2026-W32\n\n## d\n\n### [T1] a\n- status: wip\n- did: x\n"
    edited = body.replace("did: x", "did: PREVIEWED").encode()
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-{W32}.txt", body.encode())
    weekfs.atomic_write(ctx.data_dir, f"weeks/{WHO}-{W32}.md", body.encode())

    previewed = services.preview(ctx, nora, WHO, W32, edited)
    assert "PREVIEWED" in previewed

    # Now actually save it, and render the folder as it then stands. The preview promised this
    # page; the only way to check a promise like that is to keep it.
    services.put_draft(ctx, nora, WHO, W32, edited, services.revision_of(body.encode()))
    assert ctx.week.render_bundle(WHO)["html"] == previewed

    # The save went to the canonical name, the other file kept its name and its bytes, and the
    # week is on the page twice — which is what a folder in this state honestly contains.
    assert (ctx.data_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == edited
    assert (ctx.data_dir / "weeks" / f"{WHO}-{W32}.txt").read_bytes() == body.encode()
    assert len(ctx.week.index(WHO)["found"]) == 2


def test_preview_still_refuses_bytes_that_could_not_be_a_week_file(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.preview(seeded_ctx, nora, WHO, W32, b"# nora \x97 x\n")
    assert raised.value.code == "not_utf8"


# --- the ugly ones -------------------------------------------------------------------------------------


def test_a_bullet_list_inside_did_survives_a_save_intact(seeded_ctx, nora, fake_now):
    """The one rule that lets `did` hold a list: a line indented two spaces continues the field
    above it. A save must not touch the indentation, and week.py must still read one field."""
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    listy = before.replace(
        b"- did: !231 merged Monday; the soak has run four nights clean since\n",
        b"- did: three things happened:\n"
        b"  - !231 merged Monday\n"
        b"  - the soak has run four nights clean\n"
        b"  - the erratum arrived\n",
    )
    assert listy != before

    result = services.put_draft(seeded_ctx, nora, WHO, W32, listy, services.revision_of(before))
    assert draft_of(seeded_ctx) == listy
    assert result["error"] == ""
    week = seeded_ctx.week.week_from_content(WHO, W32, listy)
    assert week.tasks[("t", "T1")].get("did") == (
        "three things happened:\n- !231 merged Monday\n- the soak has run four nights clean\n"
        "- the erratum arrived"
    )


def test_a_field_written_oddly_is_stored_exactly_as_typed(seeded_ctx, nora, fake_now):
    """`Status:` and `- next :` are how people really type. Law 2: nothing is repaired on the way
    in, and week.py decides for itself what it can read."""
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    odd = before.replace(b"- status: done\n", b"- Status:  done\n").replace(
        b"- next:\n", b"- next :\n", 1
    )
    services.put_draft(seeded_ctx, nora, WHO, W32, odd, services.revision_of(before))
    assert draft_of(seeded_ctx) == odd
    assert b"- Status:  done\n" in draft_of(seeded_ctx)


def test_a_duplicate_id_is_saved_and_reported_and_never_repaired(seeded_ctx, nora, fake_now):
    """Two tasks with one id. week.py has a finding for it; this server has no opinion beyond
    passing that finding on, and it certainly does not renumber anybody's board."""
    fake_now(WEDNESDAY_W32)
    before = draft_of(seeded_ctx)
    doubled = before.replace(
        b"### [T5] I2C: move the PMIC bus off the shared segment",
        b"### [T1] I2C: move the PMIC bus off the shared segment",
    )
    result = services.put_draft(seeded_ctx, nora, WHO, W32, doubled, services.revision_of(before))
    assert draft_of(seeded_ctx) == doubled
    assert [f["text"] for f in result["findings"] if f["kind"] == "form"] == [
        "line 34: the id `T1` is used twice on this form (also at line 26). An id has to name one "
        "thing or it names nothing.",
        "line 34: `I2C: move the PMIC bus off the shared segment` repeats a task already on this "
        "form, so only the first one is read. Two tasks need two ids.",
    ]


def test_the_page_after_a_write_is_the_same_bytes_under_another_timezone_and_locale(
    seeded_ctx, nora, fake_now, monkeypatch
):
    """Law 10, over the write path. The render happens on a rewarm, and a rewarm that read the
    clock or the locale would put a different page in the cache depending on where the server is."""
    fake_now(MONDAY_W33)
    services.create_week(seeded_ctx, nora, WHO, W33)
    first = seeded_ctx.week.render_bundle(WHO)["html"]

    for tz, locale in (("UTC", "C"), ("America/New_York", "fr_FR.UTF-8"), ("Pacific/Kiritimati", "de_DE.UTF-8")):
        monkeypatch.setenv("TZ", tz)
        monkeypatch.setenv("LC_ALL", locale)
        assert seeded_ctx.week.render_bundle(WHO)["html"] == first


def test_get_me_lists_who_you_may_read(seeded_ctx, conn, nora, boss, colleague, fake_now):
    from .conftest import grant_view, principal_of
    fake_now(WEDNESDAY_W32)

    assert [u["username"] for u in services.get_me(seeded_ctx, nora)["visible"]] == [WHO]
    assert [u["username"] for u in services.get_me(seeded_ctx, boss)["visible"]] == ["boss", "hoa", WHO]

    hoa = principal_of(colleague)
    grant_view(conn, colleague, conn.execute(
        "SELECT * FROM users WHERE username = ?", (WHO,)).fetchone(),
        conn.execute("SELECT * FROM users WHERE username = 'boss'").fetchone())
    assert [u["username"] for u in services.get_me(seeded_ctx, hoa)["visible"]] == ["hoa", WHO]
    assert services.get_me(seeded_ctx, nora)["current_week"] == W32
