"""What time it is here, and the five states a week can be in.

**Renders never read the clock.** That is law 10 — the same week files must produce the same bytes
on any machine on any day — and it is why this module exists as its own file rather than as a
helper inside the renderer. Nothing under `weekmod` imports it. The clock is consulted for exactly
one class of question: may this week be written now, and if not, why not.

The five states, and nothing else is a state:

    future        the week has not started. Nobody worked it, so nobody reports it.
    missing-open  it is the current week and there is no file yet. A create writes it.
    open          it is the current week and the file is there. A save writes it.
    locked        the week has ended. Law 7: a past week is a record.
    reopened      it has ended, and a manager opened it — the one sanctioned exception to law 7.

Two rules hold in every comparison below.

  * **Weeks are compared as dates, never as strings.** `iso_span` gives the Monday and that is what
    is ordered. The strings happen to sort correctly while they are zero-padded, which is exactly
    the kind of accident that stops being true the first time something hands us `2026-W9`.
  * **Every name a message prints is English, from the tables below, and never from `strftime`.**
    `%A` and `%B` answer in the machine's `LC_TIME`, so a server started under a French locale
    would tell somebody their week ended on `dimanche`. Law 11.
"""
from __future__ import annotations

import datetime
import os
import sqlite3
from zoneinfo import ZoneInfo

from . import weekfs
from .config import Config

# For tests and for drills, and for nothing else.
#
# An ISO 8601 instant that this process reads as "now": `2026-08-10T09:00:00`, or with an offset.
# A naive string is interpreted IN cfg.timezone, because that is the zone every lifecycle decision
# is made in and reading it as UTC would put a Monday morning in the previous week. It is read on
# every call rather than cached, so a test can move time forward between two requests to a live
# server.
#
# It is deliberately not a config-file setting: freezing time is something you do to a test or to a
# rehearsal, and a data directory that has been served by a process with a fake clock has weeks
# filed under the wrong dates for ever.
#
# It moves THIS clock and no other. `db.utcnow`, which stamps every audit row and every session, is
# the real one — a drill must not be able to write a false time into the record of what happened.
FAKE_NOW_ENV = "WEEKLY_FAKE_NOW"

FUTURE = "future"
MISSING_OPEN = "missing-open"
OPEN = "open"
LOCKED = "locked"
REOPENED = "reopened"
STATES = (FUTURE, MISSING_OPEN, OPEN, LOCKED, REOPENED)

# The three a write is allowed through. `missing-open` is here because creating this week's file is
# a write and it happens before there is a file; `reopened` is here because a manager said so.
WRITABLE = (MISSING_OPEN, OPEN, REOPENED)

WEEKDAYS = (
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
)
MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


class FakeNowError(RuntimeError):
    """`$WEEKLY_FAKE_NOW` is set to something that is not an instant. Loud on purpose: a drill
    running against a clock the server could not read is a drill that proves nothing."""


# --- now -----------------------------------------------------------------------------------------


def tz(cfg: Config) -> ZoneInfo:
    """The zone the team works in. Loadable — `config.load_config` refused to start otherwise."""
    return ZoneInfo(cfg.timezone)


def now(cfg: Config) -> datetime.datetime:
    """The current instant, in `cfg.timezone`. Honours `$WEEKLY_FAKE_NOW` — see FAKE_NOW_ENV."""
    zone = tz(cfg)
    fake = os.environ.get(FAKE_NOW_ENV)
    if not fake:
        return datetime.datetime.now(zone)
    try:
        when = datetime.datetime.fromisoformat(fake.strip())
    except ValueError as exc:
        raise FakeNowError(
            f"${FAKE_NOW_ENV} is {fake!r}, which is not an ISO 8601 instant — write it as "
            f"2026-08-10T09:00:00, with or without an offset."
        ) from exc
    # Naive means "in the team's zone", not "in UTC". See FAKE_NOW_ENV.
    return when.replace(tzinfo=zone) if when.tzinfo is None else when.astimezone(zone)


def today(cfg: Config) -> datetime.date:
    return now(cfg).date()


def current_iso(cfg: Config) -> str:
    """The ISO week it is now, here. `2026-W32`."""
    return iso_of(today(cfg))


def iso_of(day: datetime.date) -> str:
    """A date -> the ISO week it falls in. week.py's `_iso_of`, and it must stay the same."""
    year, week, _weekday = day.isocalendar()
    return f"{year}-W{week:02d}"


# --- one week's boundaries ------------------------------------------------------------------------


def locks_at(cfg: Config, iso: str) -> datetime.datetime:
    """The instant `iso` stops being writable: Monday 00:00 of the FOLLOWING week, in cfg's zone.

    The end of a week is not "Sunday", it is the moment after the last one in it, and a client
    counting down to it needs that instant and not a date. ValueError for a week that does not
    exist — the caller has already asked week.py, whose sentence is the one people read.
    """
    monday_after = weekfs.iso_start(iso) + datetime.timedelta(days=7)
    return datetime.datetime.combine(monday_after, datetime.time(0, 0), tzinfo=tz(cfg))


def sunday_of(iso: str) -> str:
    """The last day of `iso`, as `2026-08-09`. What `errors.locked` prints.

    ISO and not prose, because week.py writes every date on the form and on the page that way and
    a second spelling of the same date is one more thing for somebody to reconcile by eye.
    """
    return (weekfs.iso_start(iso) + datetime.timedelta(days=6)).isoformat()


def in_words(day: datetime.date) -> str:
    """`2026-08-05` -> `5 August 2026`. English, from MONTHS, never from `strftime`."""
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"


def weekday_of(day: datetime.date) -> str:
    """`2026-08-05` -> `Wednesday`. English, from WEEKDAYS, never from `strftime`."""
    return WEEKDAYS[day.weekday()]


def today_words(cfg: Config) -> tuple[str, str, str]:
    """(`Wednesday`, `5 August 2026`, `2026-W32`) — the three things `errors.future_week` says."""
    day = today(cfg)
    return weekday_of(day), in_words(day), iso_of(day)


# --- the state of a week --------------------------------------------------------------------------


def week_state(conn: sqlite3.Connection, cfg: Config, who: str, iso: str) -> str:
    """One of STATES for `who`'s `iso`, right now.

    The whole lifecycle is this function and there is no second opinion anywhere: a route that
    decided for itself whether a week was locked would be the place law 7 quietly stopped applying.

    A past week with an open reopen row is `reopened` whether or not it has a file — a week that
    was never written can be written late once a manager has said so, which is the sentence
    `errors.locked` ends on.
    """
    current = current_iso(cfg)
    start, current_start = weekfs.iso_start(iso), weekfs.iso_start(current)
    if start > current_start:
        return FUTURE
    if start == current_start:
        return OPEN if weekfs.week_file(cfg.data_dir, who, iso) is not None else MISSING_OPEN
    return REOPENED if is_reopened(conn, who, iso) else LOCKED


def is_reopened(conn: sqlite3.Connection, who: str, iso: str) -> bool:
    """Is there a reopen row for this person and this week that nobody has closed?

    Joined to `users` by name rather than taking an id, so a caller that only has the username out
    of a path cannot pass the wrong person's id by mistake. The partial unique index in db.py is
    what makes "an" active row the same thing as "the" active row.
    """
    row = conn.execute(
        "SELECT 1 FROM reopens r JOIN users u ON u.id = r.user_id "
        "WHERE u.username = ? AND r.iso = ? AND r.closed_at IS NULL LIMIT 1",
        (who, iso),
    ).fetchone()
    return row is not None
