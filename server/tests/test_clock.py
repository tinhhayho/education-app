"""The lifecycle: what week it is, when this one ends, and which of the five states a week is in.

Everything here is decided in the team's timezone and nothing here is decided by the machine's.
The tests run under `Asia/Ho_Chi_Minh` (see conftest) and the process itself is left in whatever
zone it started in, so a function that reached for `datetime.now()` without a zone would fail here
rather than on somebody's laptop in another country.
"""
from __future__ import annotations

import datetime
import os

import pytest

from server import clock, weekfs
from server.config import Config

from .conftest import TIMEZONE, WHO

# Wednesday of 2026-W32, which is the week this repository's newest fixture file is for.
WEDNESDAY_W32 = "2026-08-05T09:00:00"
# Monday of 2026-W33, 09:00 — the instant 2026-W32 has just stopped being writable.
MONDAY_W33 = "2026-08-10T09:00:00"


# --- ordering weeks -------------------------------------------------------------------------------


def test_iso_start_is_week_pys_iso_span_and_stays_it(week):
    """The one computation this server mirrors instead of importing, checked against the original.

    Every week of three years, plus both halves of the pair that catches a server inventing a rule:
    `2025-W53` does not exist and `2026-W53` does. If `iso_start` and `iso_span` ever disagree, a
    week is ordered wrongly and a save lands in the wrong place — so they are compared here rather
    than trusted to stay the same by looking similar.
    """
    checked = 0
    for year in (2025, 2026, 2027):
        for number in range(1, 54):
            iso = f"{year}-W{number:02d}"
            try:
                monday, sunday = week.mod.iso_span(iso)
            except ValueError:
                with pytest.raises(ValueError):
                    weekfs.iso_start(iso)
                continue
            assert weekfs.iso_start(iso) == monday, iso
            assert clock.sunday_of(iso) == sunday.isoformat(), iso
            checked += 1
    assert checked > 150

    assert weekfs.iso_start("2026-W53") == datetime.date(2026, 12, 28)
    with pytest.raises(ValueError):
        weekfs.iso_start("2025-W53")


@pytest.mark.parametrize("iso,monday", [
    ("2015-W53", datetime.date(2015, 12, 28)),
    ("2020-W53", datetime.date(2020, 12, 28)),
    ("2026-W53", datetime.date(2026, 12, 28)),
    ("2032-W53", datetime.date(2032, 12, 27)),
])
def test_the_53rd_week_exists_in_the_years_that_have_one(week, iso, monday):
    """A 53rd week is not an edge case to be defended against — it is a week people worked.

    Some years have one and most do not, and which is which is `date.fromisocalendar`'s answer
    through week.py, never a rule of this server's. The pair that matters is right below: 2026 has
    a 53rd week and 2025 does not, and they are one year apart.
    """
    assert week.mod.iso_span(iso)[0] == monday
    assert weekfs.iso_start(iso) == monday
    assert clock.iso_of(monday) == iso


@pytest.mark.parametrize("iso", ["2021-W53", "2025-W53", "2027-W53", "2026-W54", "2026-W00"])
def test_a_week_that_does_not_exist_is_refused_by_both_and_by_the_same_answer(week, iso):
    with pytest.raises(ValueError):
        week.mod.iso_span(iso)
    with pytest.raises(ValueError):
        weekfs.iso_start(iso)


def test_weeks_are_ordered_by_date_and_never_by_string(week):
    """`2026-W9` is not a week this system will order — and `W09` against `W10` is the reason the
    comparison is a date. week.py refuses the unpadded spelling, so nothing downstream ever sees a
    string whose sort order is a surprise."""
    assert weekfs.iso_start("2026-W09") < weekfs.iso_start("2026-W10")
    with pytest.raises(ValueError):
        week.mod.iso_span("2026-W9")
    with pytest.raises(ValueError):
        weekfs.iso_start("2026-W9")


# --- now ------------------------------------------------------------------------------------------


def test_fake_now_without_an_offset_is_read_in_the_teams_timezone(cfg, fake_now):
    """A naive `$WEEKLY_FAKE_NOW` is local to the team, not to UTC.

    09:00 in Ho Chi Minh City is 02:00 UTC. Read as UTC, a Monday 07:00 submission would be filed
    into the previous week — which is exactly the mistake the timezone setting exists to prevent,
    and the drill that would have caught it must not be the thing that introduces it.
    """
    fake_now(MONDAY_W33)
    when = clock.now(cfg)
    assert str(when.tzinfo) == TIMEZONE
    assert when.isoformat() == "2026-08-10T09:00:00+07:00"
    assert when.astimezone(datetime.UTC).isoformat() == "2026-08-10T02:00:00+00:00"
    assert clock.current_iso(cfg) == "2026-W33"


def test_fake_now_with_an_offset_is_converted_into_it(cfg, fake_now):
    fake_now("2026-08-10T02:00:00+00:00")
    assert clock.now(cfg).isoformat() == "2026-08-10T09:00:00+07:00"
    assert clock.current_iso(cfg) == "2026-W33"


def test_an_unreadable_fake_now_is_loud(cfg, fake_now):
    """A drill against a clock the server could not read is a drill that proves nothing."""
    fake_now("next tuesday")
    with pytest.raises(clock.FakeNowError):
        clock.now(cfg)


def test_with_no_fake_now_the_clock_is_the_real_one_in_the_teams_zone(cfg, monkeypatch):
    monkeypatch.delenv(clock.FAKE_NOW_ENV, raising=False)
    assert str(clock.now(cfg).tzinfo) == TIMEZONE
    assert clock.current_iso(cfg) == clock.iso_of(clock.now(cfg).date())


def test_the_current_week_does_not_depend_on_the_machines_timezone(scratch, fake_now, monkeypatch):
    """Midnight in Ho Chi Minh City on the Monday is still the previous Sunday in UTC.

    Two Configs over the same instant, and they are in different ISO weeks — which is the whole
    reason `[time] timezone` exists and is not read from the environment of whoever started the
    process.
    """
    fake_now("2026-08-10T00:30:00+07:00")
    here = Config(data_dir=scratch / "d", timezone=TIMEZONE)
    utc = Config(data_dir=scratch / "d", timezone="UTC")
    assert clock.current_iso(here) == "2026-W33"
    assert clock.current_iso(utc) == "2026-W32"


def test_sunday_evening_in_utc_is_already_monday_here_and_a_different_week(scratch, fake_now):
    """The same instant, the two zones the team could plausibly be run in, and the week is not the
    same week — which is what somebody submitting on Sunday evening would be deciding.

    17:30 UTC on Sunday 9 August is 00:30 on Monday 10 August in Ho Chi Minh City. Under this
    server's timezone that submission belongs to the week that has just started, and a save into
    the week that just ended is refused as locked. Under UTC it is the other way round. There is no
    third answer available, which is why the zone is a setting and not a guess.
    """
    fake_now("2026-08-09T17:30:00+00:00")
    here = Config(data_dir=scratch / "d", timezone=TIMEZONE)
    utc = Config(data_dir=scratch / "d", timezone="UTC")

    assert clock.now(here).isoformat() == "2026-08-10T00:30:00+07:00"
    assert clock.now(utc).isoformat() == "2026-08-09T17:30:00+00:00"
    assert clock.current_iso(here) == "2026-W33"
    assert clock.current_iso(utc) == "2026-W32"
    assert clock.today_words(here) == ("Monday", "10 August 2026", "2026-W33")
    assert clock.today_words(utc) == ("Sunday", "9 August 2026", "2026-W32")


# --- the boundaries a message prints ------------------------------------------------------------------


def test_locks_at_is_monday_midnight_of_the_following_week(cfg):
    """The end of a week is the instant after the last one in it, not a date. A countdown needs it."""
    assert clock.locks_at(cfg, "2026-W32").isoformat() == "2026-08-10T00:00:00+07:00"
    # Across a year boundary, and across the 53-week year that exists.
    assert clock.locks_at(cfg, "2026-W53").isoformat() == "2027-01-04T00:00:00+07:00"


def test_locks_at_is_a_monday_at_midnight_for_every_week_of_three_years(cfg, week):
    """Not two dates that happen to agree in August. Every week week.py will accept, checked
    against the Sunday it prints: the instant is the Monday after it, at 00:00, in the team's
    zone."""
    checked = 0
    for year in (2025, 2026, 2027):
        for number in range(1, 54):
            iso = f"{year}-W{number:02d}"
            try:
                _monday, sunday = week.mod.iso_span(iso)
            except ValueError:
                continue
            locks = clock.locks_at(cfg, iso)
            assert (locks.hour, locks.minute, locks.second) == (0, 0, 0), iso
            assert clock.weekday_of(locks.date()) == "Monday", iso
            assert locks.date() == sunday + datetime.timedelta(days=1), iso
            assert str(locks.tzinfo) == TIMEZONE, iso
            checked += 1
    assert checked > 150


def test_the_instant_locks_at_names_is_the_instant_the_state_changes(ctx, conn, fake_now):
    """The two are computed in different functions and a client counts down to one of them, so a
    second of disagreement would be a Save button that stops working before the clock says so."""
    weekfs.atomic_write(ctx.data_dir, "weeks/nora-2026-W32.md", b"# nora\n")
    locks = clock.locks_at(ctx.cfg, "2026-W32")

    fake_now((locks - datetime.timedelta(seconds=1)).isoformat())
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W32") == clock.OPEN

    fake_now(locks.isoformat())
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W32") == clock.LOCKED


def test_sunday_of_is_the_last_day_written_the_way_week_py_writes_dates(cfg):
    assert clock.sunday_of("2026-W32") == "2026-08-09"
    assert clock.sunday_of("2026-W53") == "2027-01-03"


def test_the_words_in_a_message_are_english_whatever_the_locale_is(cfg, fake_now, monkeypatch):
    """Law 11. `%A` and `%B` answer in `LC_TIME`; these come from a table and cannot.

    The locale is set for real, not mocked, because the failure this is about is a server started
    by systemd on a machine configured in another language.
    """
    fake_now(WEDNESDAY_W32)
    for value in ("fr_FR.UTF-8", "de_DE.UTF-8", "C"):
        monkeypatch.setenv("LC_ALL", value)
        monkeypatch.setenv("LC_TIME", value)
        assert clock.today_words(cfg) == ("Wednesday", "5 August 2026", "2026-W32")


def test_in_words_never_pads_the_day(cfg):
    assert clock.in_words(datetime.date(2026, 8, 5)) == "5 August 2026"
    assert clock.in_words(datetime.date(2026, 12, 31)) == "31 December 2026"
    assert clock.weekday_of(datetime.date(2026, 8, 9)) == "Sunday"


# --- the five states ------------------------------------------------------------------------------


def test_every_state_is_reachable_and_they_are_the_only_five(ctx, conn, reporter, fake_now):
    """The whole predicate, on one directory, in one test — because the states are only meaningful
    against each other and a table of five one-line tests would not show that."""
    fake_now(WEDNESDAY_W32)
    cfg, data_dir = ctx.cfg, ctx.data_dir

    assert clock.week_state(conn, cfg, WHO, "2026-W40") == clock.FUTURE
    assert clock.week_state(conn, cfg, WHO, "2026-W32") == clock.MISSING_OPEN
    assert clock.week_state(conn, cfg, WHO, "2026-W28") == clock.LOCKED

    weekfs.atomic_write(data_dir, "weeks/nora-2026-W32.md", b"# nora\n")
    assert clock.week_state(conn, cfg, WHO, "2026-W32") == clock.OPEN

    from server import db
    with db.writing(conn):
        conn.execute(
            "INSERT INTO reopens(user_id, iso, note, opened_by, opened_at) VALUES(?,?,?,?,?)",
            (int(reporter["id"]), "2026-W28", "the numbers were wrong", int(reporter["id"]),
             db.utcnow()),
        )
    assert clock.week_state(conn, cfg, WHO, "2026-W28") == clock.REOPENED
    # A reopen is about one person's week and says nothing about anybody else's.
    assert clock.week_state(conn, cfg, "hoa", "2026-W28") == clock.LOCKED

    assert set(clock.STATES) == {"future", "missing-open", "open", "locked", "reopened"}


def test_the_state_of_a_week_is_this_truth_table_and_nothing_else(ctx, conn, reporter, fake_now):
    """Three inputs — is the week past, current or future; is there a file; is there a live reopen
    — and five answers. Written out in full, including the two rows nobody expects to meet.

    A file for a week that has not started does not make it the current week, and a past week with
    a reopen is writable whether or not anybody ever wrote it. Both of those are asserted here
    because both are reachable: the first by a hand-placed file, the second by a manager opening a
    week somebody was on leave for.
    """
    fake_now(WEDNESDAY_W32)
    cfg, data_dir = ctx.cfg, ctx.data_dir

    def state(iso: str) -> str:
        return clock.week_state(conn, cfg, WHO, iso)

    def reopen(iso: str) -> None:
        from server import db
        with db.writing(conn):
            conn.execute(
                "INSERT INTO reopens(user_id, iso, note, opened_by, opened_at) VALUES(?,?,?,?,?)",
                (int(reporter["id"]), iso, "", int(reporter["id"]), db.utcnow()),
            )

    seen = set()

    # future — with a file and without one
    seen.add(state("2026-W40"))
    assert state("2026-W40") == clock.FUTURE
    weekfs.atomic_write(data_dir, "weeks/nora-2026-W41.md", b"# nora\n")
    assert state("2026-W41") == clock.FUTURE

    # the current week — before there is a file, and after
    assert state("2026-W32") == clock.MISSING_OPEN
    seen.add(clock.MISSING_OPEN)
    weekfs.atomic_write(data_dir, "weeks/nora-2026-W32.md", b"# nora\n")
    assert state("2026-W32") == clock.OPEN
    seen.add(clock.OPEN)

    # a week that has ended — with a file and without one
    assert state("2026-W28") == clock.LOCKED
    weekfs.atomic_write(data_dir, "weeks/nora-2026-W29.md", b"# nora\n")
    assert state("2026-W29") == clock.LOCKED
    seen.add(clock.LOCKED)

    # …and the same two weeks once a manager has opened them
    reopen("2026-W28")
    reopen("2026-W29")
    assert state("2026-W28") == clock.REOPENED    # never written, and now writable
    assert state("2026-W29") == clock.REOPENED
    seen.add(clock.REOPENED)

    # closing the reopen puts it back
    from server import db
    with db.writing(conn):
        conn.execute("UPDATE reopens SET closed_at = ? WHERE iso = '2026-W28'", (db.utcnow(),))
    assert state("2026-W28") == clock.LOCKED
    assert state("2026-W29") == clock.REOPENED    # one reopen is about one week

    assert seen == set(clock.STATES)
    assert set(clock.WRITABLE) == {clock.MISSING_OPEN, clock.OPEN, clock.REOPENED}


def test_a_reopened_week_with_no_file_is_still_reopened(ctx, conn, reporter, fake_now):
    """Which is what makes the last sentence of `errors.locked` true: once reopened, a week nobody
    ever wrote can be written late."""
    fake_now(WEDNESDAY_W32)
    from server import db
    with db.writing(conn):
        conn.execute(
            "INSERT INTO reopens(user_id, iso, note, opened_by, opened_at) VALUES(?,?,?,?,?)",
            (int(reporter["id"]), "2026-W30", "", int(reporter["id"]), db.utcnow()),
        )
    assert weekfs.week_file(ctx.data_dir, WHO, "2026-W30") is None
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W30") == clock.REOPENED
    assert clock.REOPENED in clock.WRITABLE


def test_a_closed_reopen_locks_the_week_again(ctx, conn, reporter, fake_now):
    fake_now(WEDNESDAY_W32)
    from server import db
    with db.writing(conn):
        conn.execute(
            "INSERT INTO reopens(user_id, iso, note, opened_by, opened_at) VALUES(?,?,?,?,?)",
            (int(reporter["id"]), "2026-W29", "", int(reporter["id"]), db.utcnow()),
        )
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W29") == clock.REOPENED
    with db.writing(conn):
        conn.execute("UPDATE reopens SET closed_at = ? WHERE iso = '2026-W29'", (db.utcnow(),))
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W29") == clock.LOCKED


def test_the_week_turns_over_at_monday_midnight_and_not_before(ctx, conn, fake_now):
    """The one minute either side of the boundary. Sunday 23:59 is still this week."""
    weekfs.atomic_write(ctx.data_dir, "weeks/nora-2026-W32.md", b"# nora\n")

    fake_now("2026-08-09T23:59:59")
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W32") == clock.OPEN

    fake_now("2026-08-10T00:00:00")
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W32") == clock.LOCKED
    assert clock.week_state(conn, ctx.cfg, WHO, "2026-W33") == clock.MISSING_OPEN


def test_the_render_never_reads_the_clock(week, seeded_dir, fake_now):
    """Law 10, checked rather than asserted in a docstring: the same files, two different days,
    the same bytes. If a render ever consulted `clock`, this is where it would show."""
    fake_now("2026-08-05T09:00:00")
    first = week.render_bundle(WHO)
    fake_now("2031-02-17T23:30:00")
    second = week.render_bundle(WHO)
    assert first == second
    assert clock.FAKE_NOW_ENV in os.environ  # the freeze really was in effect for both
