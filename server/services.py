"""The seam. Every operation this system performs, as a plain function.

Nothing below imports FastAPI, and that is the point. The JSON API calls these, the web UI calls
these, and the MCP tools call these — so a rule lives in one place and an assistant and a browser
cannot be told two different things about the same week. A route is allowed to translate a refusal
into a status code and nothing else.

Every function takes `(ctx, principal, ...)`. `ctx` is the process's state — the config, the opened
data directory, the database connection, the loaded copy of week.py — built once in app.py.
`principal` is who is asking, already identified. Authorisation is asked HERE and not only in a
dependency, because the MCP transport has no FastAPI dependency to hang it on.

Four things are decided in this file and repeated nowhere.

  * **THE ORDER OF AN ACCEPTED WRITE.** Audit row, bytes, git commit, commit hash back onto the
    audit row, cache rewarm. A write whose commit fails is rolled back to the bytes that were there
    before, and the audit row stays with no hash on it — which is what a row with no hash means.
  * **One week is one file.** `resolve_week_file` is the only thing that answers "where is this
    week", and a save writes the name it returns. A legacy `.txt` week keeps its name for ever.
  * **The server never repairs bytes.** What was uploaded is what is stored, BOM and CRLF and all.
    The decode check is a check; it is not a conversion. Bytes change anyway when a client hands
    back DECODED TEXT — which a browser cannot avoid through a textarea, and which a script that
    read a draft as text does too — so that loss is SAID at both ends, by `read_draft`'s `carries`
    before the edit and by `_bytes_flattened` after the save, and never quietly made up for.
  * **Warnings inform and never block.** `guards` reads a save and says what looks wrong. It cannot
    refuse one. Everything it notices is a judgement only the person doing the work can make, which
    is why it is a sentence and not a validation.
"""
from __future__ import annotations

import datetime
import io
import json
import sqlite3
import threading
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jinja2

from . import aggregate, audit, auth, clock, db, errors, gitstore, weekfs, weekmod
from .auth import Principal
from .config import Config

# One lock for every write into `weeks/` in this process.
#
# Not the same lock as `db.WRITE_LOCK`, and it has a different job: this one covers a
# read-modify-write over the FILES — resolve the current file, compare its revision, write the new
# bytes, commit — which is a sequence that must not interleave with another one for the same week.
# Between the flock on the data directory (one process) and this (one writer in that process),
# every accepted write is serialised against every other. Reads take neither.
DATA_LOCK = threading.RLock()


@dataclass(frozen=True)
class Ctx:
    """Everything a service function needs, and nothing a request-specific thing would put in it.

    Built once in `create_app` and put on `app.state`. Frozen: a service that reassigned the
    database connection halfway through a request is not a thing that should be possible.
    """

    cfg: Config
    boot: weekfs.Bootstrap
    conn: sqlite3.Connection
    week: weekmod.WeekPy

    @property
    def data_dir(self) -> Path:
        return self.boot.data_dir

    @property
    def mod(self) -> Any:
        """The data directory's `week.py` itself, for the vocabulary: `iso_span`, `CLOSED`, `DID`."""
        return self.week.mod


# --- finding things -------------------------------------------------------------------------------


def resolve_week_file(ctx: Ctx, who: str, iso: str) -> Path | None:
    """THE answer to "which file is `who`'s `iso`", or None. Every caller here goes through it.

    A legacy import can leave `.markdown` or `.txt` behind, and one week is one file whatever it is
    called: a save writes the name this returns, so a `.txt` week stays a `.txt` week rather than
    quietly becoming a second file with the same content and a different suffix.
    """
    return weekfs.week_file(ctx.data_dir, who, iso)


def check_iso(ctx: Ctx, iso: str) -> None:
    """Refuse a week that does not exist, in week.py's own words. `2026-W53` exists; `2025-W53`
    does not, and only week.py gets to say which.

    The server's own shape check runs FIRST, and it is not redundant. week.py's regex is anchored
    with `$`, which in Python also matches just before a final newline, so `2026-W32\\n` walks
    through `iso_span` and out the other side as a valid week — and then reaches the code that
    builds a filename out of it. `weekfs.ISO_RE` is anchored with `\\Z`, which means what `$` looks
    like it means. Anything the shape check rejects is refused in week.py's wording anyway, by
    asking week.py about the cleaned-up value, so the sentence a person reads never changes.

    `date.fromisocalendar` raises OverflowError rather than ValueError past the end of the
    calendar, and OverflowError is not a WrError, so a year like 9999 used to leave as a 500. Both
    are caught: what a caller did was write a week that does not exist, whichever exception the
    standard library chose for it.
    """
    if not weekfs.ISO_RE.match(iso or ""):
        # Ask week.py about a value that cannot smuggle anything, so the refusal is still its
        # sentence rather than one this file made up. The caller's value is what is quoted back.
        try:
            ctx.mod.iso_span("bad")
            said = f"{iso!r} is not an ISO week: write it as YYYY-Www, e.g. 2026-W31."
        except ValueError as exc:
            said = str(exc)
        raise errors.bad_iso(iso, said)
    try:
        ctx.mod.iso_span(iso)
    except (ValueError, OverflowError) as exc:
        raise errors.bad_iso(iso, str(exc)) from exc


def revision_of(content: bytes) -> str:
    """The revision of a draft is the SHA-256 of its bytes, and nothing else.

    Not an mtime and not a counter: two people editing the same week have to be able to tell
    "identical to what I read" from "changed underneath me", on any machine, after a restore.
    """
    return weekfs.sha256_bytes(content)


# The two things a week file can carry that survive being stored here and do NOT survive being
# decoded, typed at and handed back. A byte-order mark is not text and a browser never sees one; a
# textarea returns `\n` for every line break whatever went into it. So an editor in a browser
# CANNOT give these back, and no amount of care in this server changes that — which is why they are
# named in two places instead of prevented in none: on the page before the edit (`/me/edit`) and in
# a warning after the save (`_bytes_flattened`). The API door is not affected: it stores the body.
BOM = b"\xef\xbb\xbf"
CRLF = b"\r\n"

# Bare words, the same idiom as an error code in errors.py: what a JSON body carries and what a
# page says are then greppable to each other, and `name_artifacts` is the one place either becomes
# English.
BOM_MARK = "bom"
CRLF_ENDINGS = "crlf"


def byte_artifacts(content: bytes) -> list[str]:
    """Which of the two `content` carries, in a fixed order. Empty for an ordinary week file."""
    marks = []
    if content.startswith(BOM):
        marks.append(BOM_MARK)
    if CRLF in content:
        marks.append(CRLF_ENDINGS)
    return marks


def name_artifacts(marks: Sequence[str]) -> str:
    """`a byte-order mark and CRLF line endings`. One vocabulary for the page and the warning."""
    english = {BOM_MARK: "a byte-order mark", CRLF_ENDINGS: "CRLF line endings"}
    return " and ".join(english[mark] for mark in marks)


def _known_user(ctx: Ctx, who: str) -> sqlite3.Row:
    row = auth.user_by_name(ctx.conn, who)
    if row is None:
        raise errors.unknown_who(who)
    return row


def _may_view(ctx: Ctx, principal: Principal, who: str) -> None:
    if not auth.can_view(ctx.conn, principal, who):
        raise errors.permission_denied(principal.username, who)


def _must_be_self(principal: Principal, who: str) -> None:
    """Law 4 and law 7: nobody writes another person's report, manager included."""
    if principal.username != who:
        raise errors.not_your_report(principal.username)


def _must_be_manager(principal: Principal) -> None:
    """Asked HERE and not only in a FastAPI dependency: the MCP transport has none to hang it on."""
    if not principal.is_manager:
        raise errors.not_a_manager(principal.username)


def _span(ctx: Ctx, who: str) -> tuple[str | None, str | None]:
    """The first and last week `who` has a file for — what `errors.no_file` puts in its sentence."""
    files = weekfs.week_files(ctx.data_dir, who)
    return (files[0][0], files[-1][0]) if files else (None, None)


# Everything git reads as structure inside an author ident, plus the control characters that would
# end the argument or the line. A display name is typed by a manager into a form; the git history
# is this system's tamper-evidence, and a name is not allowed to be part of its grammar.
_IDENT_SPECIALS = str.maketrans({c: None for c in "<>\n\r\0"})


def _author(principal: Principal) -> str:
    """The git author of a commit: the person whose record it is. The committer stays the server.

    The display name is stripped of the characters git parses, and the reason is both halves of
    what an unfiltered one could do. A name holding `<` or `>` makes an ident git refuses outright
    — and since the commit is inside the write's transaction, that account could never save a week
    again, silently, until somebody worked out why. A name holding `<someone@else>` is worse: git
    takes the LAST angle-bracket pair as the email, so the manager who typed it chooses whose
    address appears as the author of somebody else's commits, in the history this system offers as
    proof of who wrote what.

    Stripped rather than refused, because the name has already been accepted and stored: a person
    whose display name will not fit in a git ident must still be able to file their week. What git
    is told is the username, which is `[a-z0-9_]+` and cannot carry any of this.
    """
    shown = (principal.display_name or principal.username).translate(_IDENT_SPECIALS).strip()
    return f"{shown or principal.username} <{principal.username}@weekly.local>"


def _rewarm(ctx: Ctx, who: str) -> None:
    """Rebuild this person's cached page after an accepted write.

    Failures are swallowed on purpose, and this is the one place in this file where that is right.
    The write has already happened and has already been committed — it IS a record. Turning a
    rewarm failure into a 500 would tell the person their save failed when it did not, and the
    cache rebuilds itself on the next read anyway.
    """
    try:
        ctx.week.render_cached(who)
    except Exception:
        pass


# --- reading --------------------------------------------------------------------------------------


def get_me(ctx: Ctx, principal: Principal) -> dict[str, Any]:
    """Who you are, what you may do, and whose weeks you can read.

    A manager sees everybody, because that is what the role is; anybody else sees themselves plus
    whoever a manager has granted them. Deactivated accounts stay in a manager's list — the weeks
    are still there and still readable, and a name that vanished from the list would read as a
    person whose record had gone with them.
    """
    rows = ctx.conn.execute("SELECT * FROM users ORDER BY username").fetchall()
    visible = [
        {
            "username": str(r["username"]),
            "display_name": str(r["display_name"] or ""),
            "role": str(r["role"]),
            "is_active": bool(r["is_active"]),
            "self": str(r["username"]) == principal.username,
        }
        for r in rows
        if auth.can_view(ctx.conn, principal, str(r["username"]))
    ]
    return {
        "username": principal.username,
        "display_name": principal.display_name,
        "name": principal.name,
        "role": principal.role,
        "is_manager": principal.is_manager,
        "via": principal.via,
        "current_week": clock.current_iso(ctx.cfg),
        "timezone": ctx.cfg.timezone,
        "visible": visible,
    }


def list_weeks(ctx: Ctx, principal: Principal, who: str) -> dict[str, Any]:
    """Every week `who` has on record, oldest first, with the state each one is in.

    `notes` and `gaps` are week.py's, through `weekmod.index` — the same sentences the page shows,
    so a client listing weeks and a person reading the report are told the same things about the
    same folder.
    """
    _must_exist_and_be_visible(ctx, principal, who)
    index = ctx.week.index(who)
    weeks = []
    for iso, path in index["found"]:
        content = path.read_bytes()
        weeks.append({
            "iso": iso,
            "filename": path.name,
            "revision": revision_of(content),
            "bytes": len(content),
            "state": clock.week_state(ctx.conn, ctx.cfg, who, iso),
            "error": index["errors"].get(path.name, ""),
        })
    return {
        "who": who,
        "current_week": clock.current_iso(ctx.cfg),
        "weeks": weeks,
        "notes": index["notes"],
        "gaps": index["gaps"],
    }


def read_draft(ctx: Ctx, principal: Principal, who: str, iso: str) -> dict[str, Any]:
    """The bytes of one week, as text, with what a client needs to save it back."""
    _must_exist_and_be_visible(ctx, principal, who)
    check_iso(ctx, iso)
    path = resolve_week_file(ctx, who, iso)
    if path is None:
        first, last = _span(ctx, who)
        raise errors.no_file(who, iso, first, last)
    content = path.read_bytes()
    return {
        "who": who,
        "iso": iso,
        "filename": path.name,
        # Decoded with `utf-8-sig` so a client is not handed a BOM to display; the FILE still has
        # it, and a save writes back whatever the client sends. The server repairs nothing.
        "content": content.decode("utf-8-sig", errors="replace"),
        "revision": revision_of(content),
        "bytes": len(content),
        # What `content` above cannot say, because decoding is where it goes. A client that hands
        # this text back — a textarea does, and so does an assistant that read it — writes a file
        # without these, which is a change to the record even when no word moved. Said BEFORE the
        # edit rather than only warned about after it: see `_bytes_flattened`.
        "carries": byte_artifacts(content),
        "state": clock.week_state(ctx.conn, ctx.cfg, who, iso),
        "locks_at": clock.locks_at(ctx.cfg, iso).isoformat(),
    }


def week_bytes(ctx: Ctx, principal: Principal, who: str, iso: str) -> tuple[str, bytes]:
    """One week's file as (filename, bytes) — byte for byte, BOM and CRLF included.

    `read_draft` decodes for an editor; this does not decode at all. It is the record itself, and
    the whole point of being able to fetch it is that what a page says about a week can be checked
    against the file the page was built from, with nothing in between.
    """
    _must_exist_and_be_visible(ctx, principal, who)
    check_iso(ctx, iso)
    path = resolve_week_file(ctx, who, iso)
    if path is None:
        first, last = _span(ctx, who)
        raise errors.no_file(who, iso, first, last)
    return path.name, path.read_bytes()


def findings(ctx: Ctx, principal: Principal, who: str, iso: str) -> dict[str, Any]:
    """What week.py makes of the SAVED file for this week. Findings, never a verdict."""
    _must_exist_and_be_visible(ctx, principal, who)
    check_iso(ctx, iso)
    path = resolve_week_file(ctx, who, iso)
    if path is None:
        first, last = _span(ctx, who)
        raise errors.no_file(who, iso, first, last)
    result = ctx.week.findings_for_content(who, iso, path.read_bytes())
    return {"who": who, "iso": iso, "filename": path.name, **result}


def report_html(ctx: Ctx, principal: Principal, who: str) -> tuple[bytes, str]:
    """The page, from the cache when `weeks/` has not moved. (bytes, cache key)."""
    _must_exist_and_be_visible(ctx, principal, who)
    try:
        return ctx.week.render_cached(who)
    except weekmod.NoWeeks as exc:
        raise errors.no_weeks(str(exc)) from exc


def email_text(ctx: Ctx, principal: Principal, who: str) -> str:
    """The plain-text block that goes in the email — the whole week with no styling."""
    _must_exist_and_be_visible(ctx, principal, who)
    try:
        return str(ctx.week.render_bundle(who)["plain_text"])
    except weekmod.NoWeeks as exc:
        raise errors.no_weeks(str(exc)) from exc


def report_summary(ctx: Ctx, principal: Principal, who: str) -> dict[str, Any]:
    """The line `python3 week.py <who>` prints, and the block that goes in the email, together.

    One render, not two. `report_html` and `email_text` each ask week.py for the whole bundle and
    throw away most of it; a caller that wants to SAY what the report currently is — an assistant
    reading it back, a page header — wants the summary line and the plain text out of the same
    render, or the two can describe different folders when a save lands between them.

    The four numbers behind the line come out too, because a client that wants to count something
    should read the number rather than parse the sentence.
    """
    _must_exist_and_be_visible(ctx, principal, who)
    try:
        bundle = ctx.week.render_bundle(who)
    except weekmod.NoWeeks as exc:
        raise errors.no_weeks(str(exc)) from exc
    return {
        "who": who,
        "summary_line": str(bundle["summary_line"]),
        "plain_text": str(bundle["plain_text"]),
        "weeks": int(bundle["weeks"]),
        "board": int(bundle["board"]),
        "finished": int(bundle["finished"]),
        "loose": int(bundle["loose"]),
    }


def preview(ctx: Ctx, principal: Principal, who: str, iso: str, content: bytes) -> str:
    """The page as it WOULD be if `content` were saved. Nothing is written.

    **Any state.** Previewing a locked week is reading, not writing: it produces a page and no
    file, and refusing it would mean somebody could not look at what they were about to ask a
    manager to reopen. What is still checked is size and UTF-8, because those are questions about
    whether these bytes can be a week file at all.

    On a week that already has TWO files (a legacy import, and nothing in a data directory is ever
    deleted to make room): `render_preview` substitutes by the CANONICAL name `{who}-{iso}.md`, so
    the file under the other name stays in the sequence and the preview shows the week twice. That
    is not a bug being tolerated — it is exactly what a save would produce, because a save writes
    the canonical name too, and week.py renders a folder in that state as two weeks with one ISO.
    A preview that hid one would be a preview of a folder that does not exist.

    The two sections are told apart by what is in them and not by their names: `cmd_report` puts
    the filename into `Week.title` for a duplicated week, and `build_html` prints `Week.iso`, never
    `Week.title`. Mirrored faithfully in `weekmod._assemble` and stated here because it is the
    first thing somebody looking at that page will wonder about. It is week.py's to change.
    """
    _must_be_self(principal, who)
    check_iso(ctx, iso)
    _check_bytes(ctx, content)
    return ctx.week.render_preview(who, iso, content)


def validate_content(
    ctx: Ctx, principal: Principal, who: str, iso: str, content: bytes
) -> dict[str, Any]:
    """What week.py makes of bytes that are not a file yet. Nothing is written, ever.

    The saved-file question is `findings`; this is the same question about the text in an editor,
    which is the only way to ask it before deciding to save. Same checks as `preview` and for the
    same reason — size and UTF-8 are questions about whether these bytes could be a week file at
    all, and everything past them is week.py's own reading, reported and never repaired.

    Self, like `preview`: this is text somebody is about to put in their own file, and it has no
    meaning as a question about anybody else's.
    """
    _must_be_self(principal, who)
    check_iso(ctx, iso)
    _check_bytes(ctx, content)
    return {"who": who, "iso": iso, **ctx.week.findings_for_content(who, iso, content)}


def manual(ctx: Ctx, principal: Principal, who: str, iso: str | None = None) -> dict[str, Any]:
    """The form's own manual for this person, plus the vocabulary it refers to.

    Every word of the manual is week.py's, formatted for the week this person's next form would
    cover — including the next free id, which is a fact about their weeks and not a constant. The
    status set comes out of `mod.STATUSES` for the same reason: the tool describes its own form,
    and a page that spelled the set out again would be a second copy to keep in step.

    Gated like every other read that names a person, and not merely on the name existing. Both of
    today's callers ask about themselves, so the gate refuses nobody who reaches it now — but what
    comes back includes the next free id, which counts somebody's tasks, and "how much work does
    that person have on their board" is exactly the kind of fact a grant exists to decide about.
    A read that is safe only because of who happens to call it is one refactor from not being.
    """
    _must_exist_and_be_visible(ctx, principal, who)
    iso = iso or clock.current_iso(ctx.cfg)
    check_iso(ctx, iso)
    mod = ctx.mod
    return {
        "who": who,
        "iso": iso,
        "invoke": str(mod.INVOKE),
        "text": ctx.week.manual(who, iso),
        "statuses": [(word, short, long) for word, (short, long) in mod.STATUSES.items()],
        "closed": list(mod.CLOSED),
        "did": str(mod.DID),
        "effort": str(mod.EFFORT),
        "dash": mod.DASHES[0],
    }


# How many matching lines one search will hand back. A cap and not a page: search here is "where
# did I write that", and somebody who gets 200 hits has asked the wrong question rather than
# reached page two. `truncated` says the cap was hit so nobody reads a short list as a whole one.
SEARCH_CAP = 200


def search_weeks(
    ctx: Ctx,
    principal: Principal,
    query: str,
    who: str | None = None,
    case_sensitive: bool = False,
) -> dict[str, Any]:
    """Find a literal string in the week files this person is allowed to read.

    **Literal, never a pattern.** No regular expressions, no globs, no word boundaries: a task id
    is `T7`, a domain is `lsio-driver`, and somebody searching for `MR !214` should not have to
    know what `!` means to a regex engine. The needle is compared with `in` and nothing else.

    Everybody the caller may view, or one named person. Order is by username and then by week, so
    two identical searches list the same hits in the same order.

    A file that will not decode is NOT skipped silently — it comes back in `unsearchable` wearing
    week.py's own sentence about it. A search that quietly ignored a file would answer "no" to a
    question it never asked, which for a search is the one wrong answer.
    """
    if who is not None:
        _must_exist_and_be_visible(ctx, principal, who)
        people = [who]
    else:
        rows = ctx.conn.execute("SELECT username FROM users ORDER BY username").fetchall()
        people = [str(r["username"]) for r in rows if auth.can_view(ctx.conn, principal, str(r["username"]))]

    needle = query if case_sensitive else query.casefold()
    matches: list[dict[str, Any]] = []
    unsearchable: list[dict[str, Any]] = []
    truncated = False
    for person in people:
        for iso, path in weekfs.week_files(ctx.data_dir, person):
            try:
                text = path.read_bytes().decode("utf-8-sig")
            except (OSError, UnicodeDecodeError):
                # week.py's own words for this file, through the parse it would do anyway. It says
                # which byte and what to do about it; a second sentence here would say it worse.
                said = str(ctx.mod.parse_week(path, iso).error)
                unsearchable.append({
                    "who": person,
                    "filename": path.name,
                    "error": errors.file_unreadable(path.name, said).text,
                })
                continue
            for line_no, line in enumerate(text.splitlines(), start=1):
                if needle not in (line if case_sensitive else line.casefold()):
                    continue
                if len(matches) >= SEARCH_CAP:
                    truncated = True
                    break
                matches.append({
                    "who": person,
                    "iso": iso,
                    "filename": path.name,
                    "line_no": line_no,
                    # The line as it stands in the file. Not stripped, not shortened, not
                    # highlighted: what a search shows is what is written there.
                    "line": line,
                })
            if truncated:
                break
        if truncated:
            break

    return {
        "query": query,
        "case_sensitive": bool(case_sensitive),
        "searched": people,
        "matches": matches,
        "truncated": truncated,
        "cap": SEARCH_CAP,
        "unsearchable": unsearchable,
    }


def _must_exist_and_be_visible(ctx: Ctx, principal: Principal, who: str) -> None:
    """Exists, and this caller may read them. TWO refusals, on purpose.

    A security review called this a user-enumeration oracle: `unknown_who` (404) and
    `permission_denied` (403) tell a signed-in employee whether a name has an account here, so the
    roster can be walked. Merging them was tried and reverted, because the expectation the tests
    already pinned is the right one and the finding is a checklist item that does not fit this
    system.

    Two reasons, and the first is the important one. A refusal here is read by a colleague, and the
    two facts have DIFFERENT next steps: "ask your manager for a grant" is useless advice about a
    person who does not exist, and "there is nobody called that" is useless about one who does. The
    whole of `errors.py` exists so that a refusal says what to do next; a merged sentence would be
    wrong half the time, every time, for everybody — to withhold something from an attacker who
    already knows it.

    Because that is the second reason: the roster is not a secret here. This is a team's own server
    on their own network, the names are the people in the room, and what a grant protects is the
    CONTENT of somebody's week, not the fact that they work here. `test_mcp_tools.py` and
    `test_api_surface.py` say so in their names.
    """
    _known_user(ctx, who)
    _may_view(ctx, principal, who)


def _check_bytes(ctx: Ctx, content: bytes) -> None:
    """Size, then UTF-8. In that order, because decoding a 40 MB upload to find out it is a video
    is work nobody asked for.

    The decode is a CHECK. The bytes that get stored are the bytes that arrived — `utf-8-sig`
    accepts a BOM without removing one, and a CRLF file stays a CRLF file. week.py reads both.
    """
    if len(content) > ctx.cfg.max_draft_bytes:
        raise errors.too_large(len(content), ctx.cfg.max_draft_bytes)
    try:
        content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise errors.not_utf8(exc.start) from exc


# --- the lifecycle --------------------------------------------------------------------------------


def _require_writable(ctx: Ctx, who: str, iso: str, *, file_exists: bool) -> str:
    """The state of this week, or the refusal that says why it cannot be written. See clock.py."""
    state = clock.week_state(ctx.conn, ctx.cfg, who, iso)
    if state == clock.FUTURE:
        weekday, date, current = clock.today_words(ctx.cfg)
        raise errors.future_week(iso, weekday, date, current)
    if state == clock.LOCKED:
        raise errors.locked(iso, clock.sunday_of(iso), file_exists=file_exists)
    return state


def create_week(
    ctx: Ctx,
    principal: Principal,
    who: str,
    iso: str | None = None,
    sample: bool = False,
) -> dict[str, Any]:
    """Make this person's file for `iso` by running week.py's own `--new-week`, and record it.

    The form is not built here and never will be. `week.py --new-week` is what knows which tasks
    carry forward, that `did` and `effort` are blanked (law 1), which questions are still open, and
    what the manual on the form says — and it is one file on purpose so that it keeps working when
    somebody copies it onto another machine. A second implementation of the form inside this server
    would be a second answer to every one of those questions.

    What this adds is the two things a subprocess in a shared directory cannot do for itself: it
    runs against a snapshot holding only weeks STRICTLY OLDER than `iso` (see
    `weekfs.staged_new_week` — a backfill must not carry today's board into a past week), and it
    takes the result into `weeks/` under the write lock, refusing if the name was taken meanwhile.
    """
    _must_be_self(principal, who)
    _known_user(ctx, who)
    iso = iso or clock.current_iso(ctx.cfg)
    check_iso(ctx, iso)

    with DATA_LOCK:
        existing = resolve_week_file(ctx, who, iso)
        # The state first, then the file. A week that has ended is refused because it has ended,
        # and that message names the reopen; "there is already a file" would be true as well and
        # would send somebody to an editor they are not going to be allowed to save from.
        state = _require_writable(ctx, who, iso, file_exists=existing is not None)
        if existing is not None:
            # week.py's own refusal, and the subprocess is never run. See errors.create_exists.
            raise errors.create_exists(
                f"weeks/{existing.name}", revision_of(existing.read_bytes())
            )

        content, stdout, stderr, code = weekfs.staged_new_week(ctx.boot, who, iso, sample=sample)
        if code != 0 or content is None:
            said = stderr.strip() or stdout.strip()
            if sample:
                # The only refusal `--new-week <who> <iso> --sample` has left once the file's
                # absence has been established: this person already has weeks, so a FIRST week
                # filled with an example is not what they meant. week.py's sentence names the
                # command that is.
                raise errors.sample_not_first(said)
            raise errors.tool_failed(said)

        carry = _carry_source(ctx, who, iso, sample=sample)
        relpath = Path("weeks") / f"{who}-{iso}.md"
        audit_id = audit.record(
            ctx.conn, principal, principal.via, audit.WEEK_CREATE, subject=f"{who}/{iso}",
            detail={
                "file": relpath.name,
                "bytes": len(content),
                "sha256": revision_of(content)[:12],
                "sample": bool(sample),
                "reopened": state == clock.REOPENED,
                "carry": carry,
            },
        )
        try:
            weekfs.create_exclusive(ctx.data_dir, relpath, content)
        except FileExistsError as exc:
            # Between the check above and here — impossible while one process holds the flock and
            # this thread holds DATA_LOCK, and refused rather than trusted, because the whole
            # value of `create_exclusive` is that it is the check.
            raise errors.create_exists(
                f"weeks/{relpath.name}", revision_of((ctx.data_dir / relpath).read_bytes())
            ) from exc
        try:
            commit = gitstore.commit(
                ctx.data_dir, [relpath], f"week: create {who} {iso}",
                author=_author(principal), body=carry,
            )
        except Exception:
            # A write that did not commit did not happen. The file was not there a moment ago and
            # is not a record until the commit that makes it one; gitstore has already put the
            # index back.
            (ctx.data_dir / relpath).unlink(missing_ok=True)
            raise
        audit.set_git_commit(ctx.conn, audit_id, commit)
        _rewarm(ctx, who)

    return {
        "created": True,
        "who": who,
        "iso": iso,
        "filename": relpath.name,
        # week.py's printed line, exactly as it printed it. It says what was carried and from
        # where, and it is what an operator running the command at a terminal would have read.
        "tool_output": stdout.strip(),
        "carry": carry,
        "revision": revision_of(content),
        "state": clock.week_state(ctx.conn, ctx.cfg, who, iso),
        "content": content.decode("utf-8-sig"),
        "commit": commit[:gitstore.ABBREV],
    }


def _carry_source(ctx: Ctx, who: str, iso: str, *, sample: bool) -> str:
    """One line for the commit body saying where this form's board came from.

    Four cases, and the fourth is the one worth having: a backfill carries from the newest week
    BEFORE the one being written, not from the newest week there is, and the commit says so — so
    that a history read a year later does not look like today's board was filed into last month.
    """
    if sample:
        return "sample first week"
    start = weekfs.iso_start(iso)
    older, newer = [], []
    for file_iso, _path in weekfs.week_files(ctx.data_dir, who):
        try:
            other = weekfs.iso_start(file_iso)
        except ValueError:
            continue
        (older if other < start else newer).append(file_iso)
    if not older:
        return "blank first week"
    if newer:
        return f"backfill, carried from {older[-1]}"
    return f"carry-forward from {older[-1]}"


def put_draft(
    ctx: Ctx,
    principal: Principal,
    who: str,
    iso: str,
    content: bytes,
    if_match: str,
) -> dict[str, Any]:
    """Save a week. The bytes that arrive are the bytes that are stored.

    The order of the checks is the contract, and it is this way round on purpose: a locked week is
    refused before its size is looked at, so somebody who pasted the wrong file into last month's
    report is told the week is closed and not that their paste was too big. Nothing is written
    until every one of them has passed.

    Everything that can go stale is asked INSIDE `DATA_LOCK`. Who is asking cannot change while the
    request runs; whether the week may be written can, and does — see below.
    """
    _must_be_self(principal, who)
    _known_user(ctx, who)
    check_iso(ctx, iso)

    with DATA_LOCK:
        current = resolve_week_file(ctx, who, iso)
        # Under the lock, and that is the whole point of it being here. A save waits behind whoever
        # is already writing — an atomic write, a git commit and a cache rewarm — and in that wait
        # a manager can relock the week, or the week can simply end. Asked before the lock, this
        # was a fact about an instant that had passed by the time any bytes landed, and law 7 would
        # have been enforced against the wrong one: the audit trail would hold a relock row and
        # then a committed write of the week it closed. `create_week` has always asked it here.
        state = _require_writable(ctx, who, iso, file_exists=current is not None)
        # After the state and never before it, which is the order named above.
        _check_bytes(ctx, content)

        before = current.read_bytes() if current is not None else None

        if if_match == NEW:
            if current is not None:
                raise errors.already_exists(who, iso, revision_of(before or b""))
        elif current is None:
            first, last = _span(ctx, who)
            raise errors.no_file(who, iso, first, last)
        elif if_match != revision_of(before or b""):
            raise errors.revision_mismatch(if_match, revision_of(before or b""))

        relpath = Path("weeks") / (current.name if current is not None else f"{who}-{iso}.md")
        unchanged = before == content
        audit_id = audit.record(
            ctx.conn, principal, principal.via, audit.DRAFT_WRITE, subject=f"{who}/{iso}",
            detail={
                "file": relpath.name,
                "bytes": len(content),
                "sha256": revision_of(content)[:12],
                "based_on": if_match,
                "created": current is None,
                "reopened": state == clock.REOPENED,
                # A save of exactly the bytes that are already there. It makes no commit — there is
                # nothing for git to record — so this is what stops the empty `git_commit` on this
                # row from reading as a write that failed.
                "unchanged": unchanged,
            },
        )
        weekfs.atomic_write(ctx.data_dir, relpath, content)
        commit = None
        if not unchanged:
            try:
                commit = gitstore.commit(
                    ctx.data_dir, [relpath], f"week: draft {who} {iso}",
                    author=_author(principal),
                    body=(
                        f"bytes={len(content)} sha256={revision_of(content)[:12]} "
                        f"via={principal.via} reopened={'yes' if state == clock.REOPENED else 'no'}"
                    ),
                )
            except Exception:
                # Put the file back exactly as it was. gitstore has already unstaged; restoring the
                # bytes is the caller's half of the same rollback, and a file that was not there
                # before goes away again rather than being left as a record nothing committed.
                if before is None:
                    (ctx.data_dir / relpath).unlink(missing_ok=True)
                else:
                    weekfs.atomic_write(ctx.data_dir, relpath, before)
                raise
            audit.set_git_commit(ctx.conn, audit_id, commit)
        _rewarm(ctx, who)

    checked = ctx.week.findings_for_content(who, iso, content)
    return {
        "who": who,
        "iso": iso,
        "filename": relpath.name,
        "revision": revision_of(content),
        "bytes": len(content),
        "state": clock.week_state(ctx.conn, ctx.cfg, who, iso),
        "unchanged": unchanged,
        "commit": commit[:gitstore.ABBREV] if commit else None,
        "error": checked["error"],
        "findings": checked["findings"],
        "warnings": guards(ctx, who, iso, _history(ctx, who, iso), before, content),
    }


# `If-Match: new` — "I believe there is no file here". The one value that is not a revision, and it
# has to be sent explicitly: see errors.if_match_required for why neither default is acceptable.
NEW = "new"


def _history(ctx: Ctx, who: str, iso: str) -> list[tuple[str, bytes]]:
    """Every week of `who`'s STRICTLY BEFORE `iso`, oldest first, as (iso, bytes).

    What the guards read. Strictly before, because a warning about a week is about what was already
    true when it was written — a file from a later week is not evidence about this one.
    """
    start = weekfs.iso_start(iso)
    out: list[tuple[str, bytes]] = []
    for file_iso, path in weekfs.week_files(ctx.data_dir, who):
        try:
            older = weekfs.iso_start(file_iso) < start
        except ValueError:
            continue
        if older:
            out.append((file_iso, path.read_bytes()))
    return out


# --- reopening ------------------------------------------------------------------------------------


def reopen(ctx: Ctx, principal: Principal, username: str, iso: str, note: str) -> dict[str, Any]:
    """Law 7's one sanctioned exception, as a row somebody's name is on.

    A manager reopens; the OWNER writes. Nothing here lets a manager put a word in somebody else's
    report, and `put_draft` still refuses anybody but the owner while the week is open.

    Re-reopening a week that is already open is not an error and does not make a second row: the
    partial unique index in db.py says one live reopen per week, and a manager clicking twice meant
    it once.
    """
    _must_be_manager(principal)
    user = _known_user(ctx, username)
    check_iso(ctx, iso)

    state = clock.week_state(ctx.conn, ctx.cfg, username, iso)
    if state == clock.FUTURE:
        weekday, date, current = clock.today_words(ctx.cfg)
        raise errors.future_week(iso, weekday, date, current)
    if state in (clock.OPEN, clock.MISSING_OPEN):
        raise errors.already_open(iso)

    row = _active_reopen(ctx, username, iso)
    if row is not None:
        return _already(row, username, iso)

    try:
        with db.writing(ctx.conn):
            ctx.conn.execute(
                "INSERT INTO reopens(user_id, iso, note, opened_by, opened_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (int(user["id"]), iso, note or "", principal.id, db.utcnow()),
            )
    except sqlite3.IntegrityError:
        # `reopens_live`, the partial unique index, refusing a second live row for this week —
        # which is the index doing its job and not something to report to a manager as a failure.
        # Two clicks arriving together get here; one click arriving twice returns above. Both meant
        # it once, so both are told the same thing, and neither writes a second audit row: the
        # reopen that IS open already has one.
        row = _active_reopen(ctx, username, iso)
        if row is None:
            raise
        return _already(row, username, iso)
    audit.record(
        ctx.conn, principal, principal.via, audit.WEEK_REOPEN, subject=f"{username}/{iso}",
        detail={"note": note or "", "who": username},
    )
    row = _active_reopen(ctx, username, iso)
    assert row is not None  # just inserted, inside this process's write lock
    return {"reopened": True, "already": False, **_reopen_fields(row, username, iso)}


def relock(ctx: Ctx, principal: Principal, username: str, iso: str) -> dict[str, Any]:
    """Close the reopen. The week goes back to being a record; the row stays as the trail.

    The UPDATE is what decides, not the SELECT above it. `closed_at IS NULL` in the WHERE clause is
    the whole difference between two managers relocking together and one of them being told they
    did: without it the second UPDATE overwrites `closed_by` and `closed_at` on a row that was
    already closed, so the trail for law 7's one exception would name the wrong person and the
    wrong minute — and a second audit row would say it happened twice. The refusal is the same
    sentence a second click gets a moment later.
    """
    _must_be_manager(principal)
    _known_user(ctx, username)
    check_iso(ctx, iso)

    row = _active_reopen(ctx, username, iso)
    if row is None:
        raise errors.no_reopen(username, iso)

    with db.writing(ctx.conn):
        closed = ctx.conn.execute(
            "UPDATE reopens SET closed_at = ?, closed_by = ? WHERE id = ? AND closed_at IS NULL",
            (db.utcnow(), principal.id, int(row["id"])),
        ).rowcount
        if not closed:
            raise errors.no_reopen(username, iso)
    audit.record(
        ctx.conn, principal, principal.via, audit.WEEK_RELOCK, subject=f"{username}/{iso}",
        detail={"who": username, "reopen_id": int(row["id"])},
    )
    return {
        "relocked": True,
        "who": username,
        "iso": iso,
        "state": clock.week_state(ctx.conn, ctx.cfg, username, iso),
    }


def _already(row: sqlite3.Row, username: str, iso: str) -> dict[str, Any]:
    """The answer for a reopen that was already open. `already` is what tells the two apart."""
    return {"reopened": True, "already": True, **_reopen_fields(row, username, iso)}


def _active_reopen(ctx: Ctx, username: str, iso: str) -> sqlite3.Row | None:
    return ctx.conn.execute(
        "SELECT r.* FROM reopens r JOIN users u ON u.id = r.user_id "
        "WHERE u.username = ? AND r.iso = ? AND r.closed_at IS NULL",
        (username, iso),
    ).fetchone()


def _reopen_fields(row: sqlite3.Row, username: str, iso: str) -> dict[str, Any]:
    return {
        "who": username,
        "iso": iso,
        "note": str(row["note"]),
        "opened_at": str(row["opened_at"]),
        "state": clock.REOPENED,
    }


# --- taking it away, and the keys to the API --------------------------------------------------------


# The oldest instant a zip can hold. Every member gets it, so the same files produce the same bytes.
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


def history_zip(ctx: Ctx, principal: Principal, who: str) -> tuple[str, bytes]:
    """Every week file `who` has, and the copy of week.py that reads them, as (filename, bytes).

    The point of it is that it RUNS. Unzip it anywhere with Python and `python3 week.py <who>`
    rebuilds the page from the files, with no server, no network and no account — which is the
    thing week.py is one file for. An export of the Markdown alone would be a folder somebody has
    to be told how to read.

    Byte-identical for the same files, on any machine, on any day: every timestamp is pinned to the
    epoch a zip can express and nothing is compressed, so two downloads of an unchanged history
    `cmp` equal. A backup that changed every time it was taken would be a backup nobody can diff.
    """
    _must_exist_and_be_visible(ctx, principal, who)
    files = weekfs.week_files(ctx.data_dir, who)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for _iso, path in files:
            _add(zf, f"{ctx.mod.WEEKDIR}/{path.name}", path.read_bytes())
        _add(zf, weekfs.WEEKPY, (ctx.data_dir / weekfs.WEEKPY).read_bytes())
    data = buf.getvalue()

    audit.record(
        ctx.conn, principal, principal.via, audit.EXPORT, subject=who,
        detail={"files": len(files), "bytes": len(data), "sha256": revision_of(data)[:12]},
    )
    return f"{who}-weekly-history.zip", data


def _add(zf: zipfile.ZipFile, name: str, content: bytes) -> None:
    """One member, with everything that could vary between two runs nailed down."""
    info = zipfile.ZipInfo(name, date_time=ZIP_EPOCH)
    info.compress_type = zipfile.ZIP_STORED
    # 0o644 as a unix mode in the high half, which is where zip keeps it. Left to default it would
    # be whatever the file on this machine happens to have.
    info.external_attr = 0o644 << 16
    info.create_system = 3  # unix, whatever this process is running on
    zf.writestr(info, content)


def list_tokens(ctx: Ctx, principal: Principal) -> list[dict[str, Any]]:
    """This person's API tokens. Never the secrets — those exist for one response and are gone.

    Revoked ones stay in the list. A token that was used for a month and then turned off is part of
    what happened to this account, and a page that hid it would leave the audit rows about it
    pointing at nothing.
    """
    rows = ctx.conn.execute(
        "SELECT * FROM tokens WHERE user_id = ? ORDER BY id DESC", (principal.id,)
    ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "name": str(r["name"] or ""),
            "created_at": str(r["created_at"]),
            "last_used_at": str(r["last_used_at"] or ""),
            "revoked_at": str(r["revoked_at"] or ""),
        }
        for r in rows
    ]


# What a token's name may be. Long enough for "laptop, the assistant on the work machine", short
# enough that a list of them stays a list. It is a label and nothing reads it, so it is trimmed and
# cut rather than refused — a name is not worth failing somebody's request over.
TOKEN_NAME_MAX = 60


def create_token(ctx: Ctx, principal: Principal, name: str) -> dict[str, Any]:
    """Mint one API token for the caller. The secret is in the answer and nowhere else, ever.

    Own account only, and there is no parameter for whose it is: a token is the holder's identity,
    so a manager minting one "for" somebody would be a manager able to write that person's report
    with their name on the commit. Law 4 with a credential attached.
    """
    label = " ".join(str(name or "").split())[:TOKEN_NAME_MAX]
    secret, token_id = auth.create_token(ctx.conn, principal.id, label)
    audit.record(
        ctx.conn, principal, principal.via, audit.TOKEN_CREATE, subject=label,
        detail={"token_id": token_id, "name": label},
    )
    return {"id": token_id, "name": label, "secret": secret}


def revoke_token(ctx: Ctx, principal: Principal, token_id: int) -> dict[str, Any]:
    """Turn one of the caller's own tokens off. The row stays; it is what the audit line names.

    Somebody else's id is refused with the sentence for an id that does not exist, and that is one
    answer on purpose — see `errors.no_such_token`.
    """
    row = ctx.conn.execute(
        "SELECT * FROM tokens WHERE id = ? AND user_id = ?", (token_id, principal.id)
    ).fetchone()
    if row is None:
        raise errors.no_such_token(token_id)
    auth.revoke_token(ctx.conn, token_id)
    audit.record(
        ctx.conn, principal, principal.via, audit.TOKEN_REVOKE, subject=str(row["name"] or ""),
        detail={"token_id": token_id, "name": str(row["name"] or "")},
    )
    return {"revoked": True, "id": token_id, "name": str(row["name"] or "")}


# --- the guards -----------------------------------------------------------------------------------
#
# Five warnings. Four of them are about a law this server is not allowed to enforce by refusing:
# blank is not `-`; a deletion is not a finish; a `did` describes one week; an id is never reused.
# Each of those is a judgement that belongs to the person doing the work — so what the server does
# is SAY what it noticed, in a sentence that names what it would mean if it were deliberate, and
# then save the file.
#
# The fifth is not about a law and not about a judgement: it is about the BYTES, and it is here for
# the one change this server cannot avoid making. A browser hands back decoded text, so a save from
# `/me/edit` of a file that carried a BOM or CRLF writes one that does not. It cannot be prevented
# and it is not repaired — it is said, at the same door as the other four, from the same bytes,
# whichever transport the save came through.
#
# The four laws' texts are asserted whole in test_guards.py and the fifth in
# test_encoding_warning.py. They are the product in the same way the refusals in errors.py are.


def guards(
    ctx: Ctx,
    who: str,
    iso: str,
    history: Sequence[tuple[str, bytes]],
    old: bytes | None,
    new: bytes,
) -> list[str]:
    """What changed in this save that somebody should look at again. Never a refusal.

    Pure: it reads bytes and returns sentences. It writes nothing, reads no clock, and cannot stop
    a save — by the time it is called the file is already on disk and committed.

    `history` is every week strictly older than `iso`, oldest first. The last of them is "the
    previous week" for the repeated-`did` guard; all of them are what the reused-id guard reads.
    """
    mod = ctx.mod
    # First, and before anything is parsed: it is a fact about the bytes and holds whether or not
    # week.py can make a week out of them.
    out: list[str] = _bytes_flattened(old, new)
    fresh = ctx.week.week_from_content(who, iso, new)
    if fresh.error:
        # A file week.py cannot read at all. `put_draft` cannot get here — it checks the decode
        # first and that is the only way `error` gets set — but a caller that did not is not
        # entitled to a crash, and there is nothing to compare: week.py has already said what is
        # wrong with these bytes, in its own words, in the findings.
        return out

    if old is not None:
        was = ctx.week.week_from_content(who, iso, old)
        if not was.error:
            out += _blank_vs_dash(mod, was, fresh)
            out += _left_without_outcome(mod, was, fresh)
    if history:
        prev_iso, prev_bytes = history[-1]
        previous = ctx.week.week_from_content(who, prev_iso, prev_bytes)
        if not previous.error:
            out += _did_repeated(mod, previous, prev_iso, fresh)
    out += _closed_id_reused(ctx, mod, who, history, fresh)
    return out


def _bytes_flattened(old: bytes | None, new: bytes) -> list[str]:
    """The file carried bytes an editor in a browser cannot give back, and this save did not.

    It reads the BYTES and knows nothing about transports, which is the point: the same loss
    reported the same way whether it arrived from `/me/edit`, from `curl`, or from an assistant
    that read the draft, decoded it and saved the text back. A save that KEEPS the marker and the
    endings says nothing, because nothing happened.

    Never on a first save: there were no bytes to lose. Never on a CRLF file rewritten with no line
    breaks at all — `\\n` has to be in the new bytes for their endings to be the thing that changed.
    """
    if old is None:
        return []
    before, after = byte_artifacts(old), byte_artifacts(new)
    lost = []
    if BOM_MARK in before and BOM_MARK not in after:
        lost.append(BOM_MARK)
    if CRLF_ENDINGS in before and CRLF_ENDINGS not in after and b"\n" in new:
        lost.append(CRLF_ENDINGS)
    if not lost:
        return []
    # ONE sentence, for every door. It named a browser as the caller, which was the case it was
    # written for and not the only case it fires in — a script or an assistant that reads a draft,
    # decodes it and sends the text back loses exactly the same bytes, and telling that caller to
    # "save through the API" was telling them to do what they had just done. So the sentence says
    # what happened to the bytes, names the browser as the door that cannot avoid it, and points at
    # the one thing that keeps them. The guard itself is unchanged: it still reads two byte strings
    # and knows nothing about transports.
    return [
        f"The file carried {name_artifacts(lost)}; this save rewrote it as plain UTF-8 with \\n "
        f"endings. Whether a word changed is a different question and not this warning's to "
        f"answer. Those bytes do not survive being decoded and handed back, whichever door the "
        f"save came through: a browser cannot avoid it, and a client that read the draft as text "
        f"and sent the text back has done the same thing. If they matter, edit the file at a "
        f"terminal and send the bytes themselves — what arrives here is what is stored."
    ]


def _names_task(task: Any) -> str:
    """`[T7]`, or the title in quotes when nobody wrote an id.

    week.py already reports a task with no id as one that cannot be matched to itself next week.
    A warning about it still has to be able to say WHICH task, and `[]` is not a name.
    """
    return f"[{task.tid}]" if task.tid else f'"{task.title}"'


def _blank_vs_dash(mod: Any, was: Any, now: Any) -> list[str]:
    """Law 5. Blank means nobody said; `-` means somebody decided not to touch it. Three answers,
    and turning one into another is the edit this tool exists to prevent.

    Every field, not just `did` and `effort`: the same distinction is the reason `about` is on the
    Never list in AGENTS.md, and a rule that held for two field names would stop holding the day
    somebody added a third.
    """
    out = []
    for key in now.order:
        before, after = was.tasks.get(key), now.tasks.get(key)
        if before is None or after is None:
            continue
        for field in sorted(set(before.fields) | set(after.fields)):
            a, b = before.get(field), after.get(field)
            was_blank, is_blank = a == "", b == ""
            was_dash, is_dash = a in mod.DASHES, b in mod.DASHES
            if not ((was_blank and is_dash) or (was_dash and is_blank)):
                continue
            # `"-"` in the sentence whichever of the three dashes was typed: it is the one the
            # manual on the form prints, and the fact being reported is which ANSWER this is.
            frm, to = ("blank", '"-"') if was_blank else ('"-"', "blank")
            out.append(
                f"{field} of {_names_task(after)} changed from {frm} to {to} in this save. Blank "
                f'means nobody said; "-" means deliberately not touched. Only the person doing the '
                f"work chooses — confirm they did."
            )
    return out


def _left_without_outcome(mod: Any, was: Any, now: Any) -> list[str]:
    """Law 4. A task that stops appearing left the board with no outcome recorded, and that is a
    different and worse fact than being finished."""
    out = []
    for key in was.order:
        if key in now.tasks:
            continue
        task = was.tasks[key]
        if task.status in mod.CLOSED:
            continue
        out.append(
            f'"{was.where(key)}" left this draft without an outcome recorded. A task is finished '
            f'by "status: done"; a deleted task is reported as gone, which is a worse fact. If the '
            f"human asked for the deletion, keep it."
        )
    return out


def _did_repeated(mod: Any, previous: Any, prev_iso: str, now: Any) -> list[str]:
    """Law 1, caught in the file rather than on the page. A `did` describes ONE week.

    A `-` two weeks running is not this: it says "I deliberately did not touch it" twice, which is
    a true thing to say twice. Only prose that is identical is a claim that the same work happened
    in both weeks.
    """
    out = []
    for key in now.order:
        task, before = now.tasks[key], previous.tasks.get(key)
        if before is None:
            continue
        did = task.get(mod.DID)
        if not did or did in mod.DASHES:
            continue
        if did != before.get(mod.DID):
            continue
        out.append(
            f"{mod.DID} of {_names_task(task)} is identical to {prev_iso}'s {mod.DID}. A "
            f"{mod.DID} describes one week; the same line two weeks running claims the work "
            f"happened twice, and the page will say so."
        )
    return out


def _closed_id_reused(
    ctx: Ctx, mod: Any, who: str, history: Sequence[tuple[str, bytes]], now: Any
) -> list[str]:
    """An id is never reused. A closed one coming back is either the wrong id on new work, or a
    task being un-finished — and the second one rewrites a week that already said it was done.

    LAST seen, not ever seen: a task that was `done` in W28 and re-opened in W29 by the person who
    owns it is a fact those two files already record, and warning about it again every week
    afterwards would be noise. What this catches is an id that is still closed coming back.
    """
    last_seen: dict[str, tuple[str, str]] = {}
    for week_iso, content in history:
        parsed = ctx.week.week_from_content(who, week_iso, content)
        if parsed.error:
            continue
        for key in parsed.order:
            task = parsed.tasks[key]
            if task.tid:
                last_seen[task.tid] = (week_iso, task.status)
    out = []
    for key in now.order:
        tid = now.tasks[key].tid
        if not tid or tid not in last_seen:
            continue
        week_iso, status = last_seen[tid]
        if status not in mod.CLOSED:
            continue
        out.append(
            f"[{tid}] was closed in {week_iso} ({status}). An id is never reused; new work takes "
            f"the next free id — the form's manual prints it."
        )
    return out


# --- the team, and who administers it -------------------------------------------------------------
#
# Everything below this line is a manager's, and two decisions run through all of it.
#
#   * **THE DASHBOARD REPORTS WHAT IS.** A file exists or it does not; a week has a gap or it does
#     not; an account is deactivated or it is not. There is no "late", no "behind", no threshold and
#     no colour that means somebody is in trouble — the same rule week.py holds itself to on the
#     page (AGENTS.md, law 2 and law 3), applied to the view a manager gets of other people. A
#     number here is a count of files, never a score.
#   * **Deactivated is not missing.** They are two different facts about two different situations —
#     one is a person who has not filed, the other is an account that cannot sign in — and they are
#     kept in two lists so that nothing can quietly average them together. A deactivated person's
#     weeks are still on record, so their row says how many, and their files are NOT strays.
#
# The account operations come in two levels, and that is not layering for its own sake. The CLI has
# no acting user (whoever runs it has the machine) and no opened data directory — the database-only
# commands deliberately take no flock so they can be run against a live server — so it cannot build
# a `Ctx` or a `Principal` at all. The `account_*` functions below take a connection and an actor,
# which is what both callers really have; the manager-gated wrappers add the door check and the
# `Ctx`. One implementation, one wording, one audit row, whichever door it came through.


def submission_board(ctx: Ctx, principal: Principal) -> dict[str, Any]:
    """What the manager's dashboard is: the team, as facts about files.

    One row per ACTIVE account, ordered by username, whatever their role — a manager who files
    reports is on the board like everybody else, because the board is about weeks and not about
    rank. Deactivated accounts are a list of their own (see the note above), open reopens are the
    live exceptions to law 7, and strays are the files in `weeks/` that belong to nobody or that
    week.py cannot read.

    `gaps` is week.py's own sentence for a missing week, through `weekmod.index`, so the dashboard
    and the person's own page say the same thing in the same words about the same hole.
    """
    _must_be_manager(principal)
    current = clock.current_iso(ctx.cfg)
    users = ctx.conn.execute("SELECT * FROM users ORDER BY username").fetchall()
    # One pass of week.py per account, reused twice below: `gaps` for the board and `errors` for
    # the unreadable strays. It is the same work rendering their page does.
    indexes = {str(u["username"]): ctx.week.index(str(u["username"])) for u in users}

    board: list[dict[str, Any]] = []
    deactivated: list[dict[str, Any]] = []
    for user in users:
        who = str(user["username"])
        files = weekfs.week_files(ctx.data_dir, who)
        if not user["is_active"]:
            deactivated.append({
                "who": who,
                "display_name": str(user["display_name"] or ""),
                # The weeks are still there — nothing in a data directory is ever deleted — so the
                # fact worth carrying is how many. It is what says this name is not decoration.
                "weeks_on_record": len(files),
            })
            continue
        board.append({
            "who": who,
            "display_name": str(user["display_name"] or ""),
            "filed": resolve_week_file(ctx, who, current) is not None,
            "last_change": _last_change(ctx, who, files),
            "gaps": list(indexes[who]["gaps"]),
            # A different fact from "has not filed this week", and the only one of the two that is
            # about the account rather than about the week.
            "never_filed": not files,
        })

    return {
        "current_iso": current,
        "board": board,
        "deactivated": deactivated,
        "open_reopens": open_reopens(ctx, principal),
        "strays": _strays(ctx, indexes),
    }


def _last_change(ctx: Ctx, who: str, files: Sequence[tuple[str, Path]]) -> str | None:
    """When this person's record last moved, as ISO 8601 — or None if nothing says.

    The audit table first: it is this server's own record of a create, a save or an import, and it
    is the only one of the two that knows about a write made a minute ago through the API. When
    there is no such row — an imported history, a database restored without one, a file put there
    by an operator — the commit that last touched their newest file answers instead, which is the
    git history doing the job the database cannot.

    None is a real answer and is not zero: there is no row and no commit, so nothing here knows.

    The two sources spell an instant differently — the audit column is UTC with a `Z`, git's author
    date carries the writer's offset — and neither is rewritten into the other. Both are ISO 8601
    instants; converting one would be this server restating somebody else's record.
    """
    row = ctx.conn.execute(
        "SELECT max(at) AS at FROM audit WHERE action IN (?, ?, ?) "
        # GLOB and not LIKE: `_` is a single-character wildcard in LIKE and a legal character in a
        # username, so `a_b` would match `axb/2026-W32` and report another person's write as this
        # person's. GLOB has no such metacharacter, and the username grammar has none of GLOB's.
        "AND (subject = ? OR subject GLOB ?)",
        (audit.WEEK_CREATE, audit.DRAFT_WRITE, audit.IMPORT, who, f"{who}/*"),
    ).fetchone()
    when = None if row is None else row["at"]
    if when:
        return str(when)
    if not files:
        return None
    return gitstore.last_modified(ctx.data_dir, Path("weeks") / files[-1][1].name)


# What a stray is. Two kinds, and they are not the same trouble: one is a file nobody owns, the
# other is a file somebody owns that week.py cannot read. Bare words for the same reason the codes
# in errors.py are bare words — a page and a JSON body are then greppable to each other.
UNOWNED = "unowned"
UNREADABLE = "unreadable"


def _strays(ctx: Ctx, indexes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Files in `weeks/` that no account owns, and files that week.py cannot read.

    Ownership is `weekfs.classify`, the server's own rule, and it is asked of every account there
    is — active or deactivated. A deactivated person's weeks have an owner, so they are not strays;
    that is the whole difference between an account that was turned off and a file nobody can
    account for.

    Unreadability is week.py's, verbatim, out of `weekmod.index` — the same sentence that is on the
    owner's own page. Nothing here re-parses a file by hand or paraphrases what the tool said
    about it.

    Dotfiles are skipped, because week.py's `discover` skips them too: an editor's swap file
    contributes nothing to anybody's page and is not a record of anything.
    """
    out: list[dict[str, Any]] = []
    weeks = ctx.data_dir / "weeks"
    if weeks.is_dir():
        for path in sorted(weeks.iterdir()):
            if not path.is_file() or path.name.startswith("."):
                continue
            parsed = weekfs.classify(path.name)
            owner = parsed[0] if parsed is not None else ""
            if owner and owner in indexes:
                continue
            out.append({
                "file": path.name,
                "kind": UNOWNED,
                "note": (
                    f'the name says it belongs to "{owner}", and there is no account with that '
                    f"username."
                    if owner else
                    "not a week filename. A week file is <who>-YYYY-Www.md, which is where this "
                    "server reads the owner from."
                ),
            })
    for who in sorted(indexes):
        for name, said in sorted(indexes[who]["errors"].items()):
            out.append({"file": name, "kind": UNREADABLE, "note": said})
    out.sort(key=lambda stray: (str(stray["file"]), str(stray["kind"])))
    return out


# --- one week, everybody's, by domain ----------------------------------------------------------------
#
# The model is `aggregate.py` and the law that owns it is at the top of that file: group by the
# heading exactly as it was typed, never by week.py's slug. Nothing below re-decides any of it.
#
# What IS decided here is the cache, and it has one shape worth stating. The cached bytes are the
# BODY of the page — the findings, the domain sections, the lists, the footer — and not the whole
# document, because the manager's toolbar carries two things that belong to the person reading and
# not to the week: their name, and their session's CSRF token. A cache keyed by the week and the
# state of `weeks/` would hand the first manager's token to the second one, whose sign-out would
# then be refused by our own CSRF check. So the body is cached and the bar is drawn around it per
# request; `routes/web.py` is where the two meet. `services` has no session to read a token from
# anyway, which is the same fact said from the other end.

AGGREGATE_TEMPLATE = "_aggregate_body.html"

# Rendered outside any request, so not through `fastapi.templating`: this file imports no web
# framework (see the module docstring) and a page built from a request would be a page that could
# not be built from a cron job or a CLI. Autoescape on — every string in the model came out of
# somebody's week file.
_JINJA = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(Path(__file__).resolve().parent / "templates")),
    autoescape=True,
    keep_trailing_newline=True,
)


def _aggregate_template_digest() -> str:
    """A fingerprint of the body template, for the cache key.

    The cache's contract is "from cache while nothing it says has changed", and the template is
    one of the things the body is made OF: after an upgrade that restyles it, a key without this
    would keep serving the old body until somebody's save happened to move the manifest. Read per
    call — one small file — so a redeploy needs no cache ceremony at all.
    """
    return weekfs.sha256_bytes(
        (Path(__file__).resolve().parent / "templates" / AGGREGATE_TEMPLATE).read_bytes()
    )


def aggregate_model(ctx: Ctx, principal: Principal, iso: str | None = None) -> dict[str, Any]:
    """The aggregate page as data. Manager-gated here, so the API and the page are refused by the
    same call with the same sentence. There is no MCP tool for it: managing the team is a job done
    in the browser, and this is a reading of the whole team's week."""
    _must_be_manager(principal)
    return aggregate.build_model(ctx, iso)


def aggregate_html(ctx: Ctx, principal: Principal, iso: str | None = None) -> bytes:
    """The rendered body of the aggregate page, from cache while nothing it says has changed.

    Keyed by `{week}-{manifest}-{accounts}-{template}` — the week it is about, a hash of every
    byte in `weeks/`, a hash of the accounts, and a fingerprint of the template the body is
    rendered with. The first two halves are needed and each one on its own is a page that lies. The folder decides the tasks and the sentences; the accounts decide who is on "who
    has no file", which of the two not-filed lists they are on, and which rows are marked
    deactivated. Deactivating somebody writes nothing into `weeks/`, so on the manifest alone the
    page kept calling them an active account with no file for this week — while `/api/aggregate`,
    which is not cached, said the true thing.

    Any write by anybody changes the manifest and misses the cache, which is deliberately coarse: a
    page that is wrong about somebody's week for a week is worse than a render that costs
    milliseconds too often.

    Nothing rewarms this. A write invalidates it by changing the key, and the next reader rebuilds
    it — unlike a person's own page, which is rewarmed because they are usually the next reader of
    it. Nobody is waiting on this one at the moment of a save.

    Stale entries for the SAME week are pruned and other weeks are left alone: last week's page is
    still last week's page, and a manager moving between weeks should not re-render each one.
    """
    _must_be_manager(principal)
    target = aggregate.resolve_target(ctx, iso)
    key = (
        f"{weekfs.manifest(ctx.data_dir)[:16]}-{aggregate.accounts_digest(ctx)[:16]}"
        f"-{_aggregate_template_digest()[:8]}"
    )
    rel = Path("cache") / "aggregate" / f"{target}-{key}.html"
    cached = ctx.data_dir / rel
    try:
        return cached.read_bytes()
    except OSError:
        pass

    # `target` and not `iso`: it has been resolved and checked already, and a default view asked
    # for by an empty `iso` would otherwise read the clock a SECOND time here. One tick of a week
    # boundary between the two reads would file a page about next week under this week's key.
    model = aggregate.build_model(ctx, target)
    html = _JINJA.get_template(AGGREGATE_TEMPLATE).render(m=model).encode("utf-8")
    weekfs.atomic_write(ctx.data_dir, rel, html)
    _prune_aggregate(cached, target)
    return html


def _prune_aggregate(keep: Path, target: str) -> None:
    """One cached body per week. An older manifest for this week describes a folder that is gone."""
    for other in keep.parent.iterdir():
        if other.is_file() and other.name != keep.name and other.name.startswith(f"{target}-"):
            other.unlink(missing_ok=True)


def open_reopens(ctx: Ctx, principal: Principal) -> list[dict[str, Any]]:
    """Every live reopen: the exceptions to law 7 that are open right now, oldest first.

    On the dashboard beside a Relock button, because a reopen that nobody closed is a past week
    that is still writable, and the only thing that closes one is somebody deciding to.
    """
    _must_be_manager(principal)
    rows = ctx.conn.execute(
        "SELECT u.username AS who, r.iso AS iso, r.note AS note, o.username AS opened_by, "
        "r.opened_at AS opened_at FROM reopens r "
        "JOIN users u ON u.id = r.user_id JOIN users o ON o.id = r.opened_by "
        "WHERE r.closed_at IS NULL ORDER BY r.opened_at, r.id"
    ).fetchall()
    return [
        {
            "who": str(r["who"]),
            "iso": str(r["iso"]),
            "note": str(r["note"] or ""),
            "opened_by": str(r["opened_by"]),
            "opened_at": str(r["opened_at"]),
        }
        for r in rows
    ]


# --- accounts, at the level both doors share --------------------------------------------------------


def account_create(
    conn: sqlite3.Connection,
    actor: Any,
    via: str,
    username: str,
    role: str = "reporter",
    display_name: str = "",
    password: str = "",
    created_by: int | None = None,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create one account and record it. Returns the row, plus the password ONCE.

    An empty `password` means "generate one", and the generated one is in the answer and nowhere
    else afterwards — the same contract as a minted token, for the same reason: what is stored is a
    scrypt record, and there is nothing to show a second time.

    The name and the role are checked here rather than left to `auth.create_user`'s AuthError,
    because the sentence a person reads for either is in errors.py and this is the one place both
    doors pass through.
    """
    if not auth.USERNAME_RE.match(username or ""):
        raise errors.bad_username(username or "")
    if role not in auth.ROLES:
        raise errors.bad_role(role, auth.ROLES)
    secret = password or auth.new_password()
    generated = not password

    with db.writing(conn):
        try:
            row = auth.create_user(
                conn, username, secret, role=role, display_name=display_name,
                created_by=created_by,
            )
        except sqlite3.IntegrityError as exc:
            raise errors.username_taken(username) from exc
        audit.record(
            conn, actor, via, audit.USER_CREATE, subject=username,
            detail={
                "role": role,
                "display_name": display_name or "",
                # Whether the password in the answer was this server's or the caller's. It is a
                # fact about the account, and the password itself is never in an audit row.
                "generated": generated,
                **(detail or {}),
            },
        )
    return _account(conn, row) | {"password": secret, "generated": generated}


def account_set_active(
    conn: sqlite3.Connection, actor: Any, via: str, username: str, active: bool
) -> dict[str, Any]:
    """Turn an account off or back on. Never a delete: the weeks stay, so the name has to stay.

    The last active manager cannot be turned off — see `errors.last_manager`. Checked inside the
    write transaction, so two managers deactivating each other at the same moment cannot both pass
    a count they read before the other one wrote.

    **Deactivating REVOKES every API token that account holds**, and that is the whole containment
    story on this system. A token used to be merely gated by `is_active`, which reads like
    containment and is not: the rows stayed live, so reactivating the account months later re-armed
    every one of them — including the leaked token that was the reason for turning it off. Revoking
    is permanent, dated, and counted in the audit row, so "deactivate" is now a complete answer to
    "this person's credentials are out there", and reactivating gives back the account without
    giving back the keys. A person who comes back mints a new token, which they can do themselves.

    Sessions are already ended by `auth.set_active`; tokens are the other door.
    """
    with db.writing(conn):
        row = auth.user_by_name(conn, username)
        if row is None:
            raise errors.unknown_who(username)
        if bool(row["is_active"]) == active:
            raise errors.already_active(username) if active else errors.already_deactivated(username)
        if not active and str(row["role"]) == "manager" and _active_managers(conn) <= 1:
            raise errors.last_manager(username)

        auth.set_active(conn, int(row["id"]), active)
        revoked = 0 if active else auth.revoke_all_tokens(conn, int(row["id"]))
        audit.record(
            conn, actor, via,
            audit.USER_REACTIVATE if active else audit.USER_DEACTIVATE,
            subject=username,
            detail={"role": str(row["role"]), "tokens_revoked": revoked},
        )
    fresh = auth.user_by_name(conn, username)
    assert fresh is not None  # just updated, inside this process's write lock
    return _account(conn, fresh)


def account_reset_password(
    conn: sqlite3.Connection, actor: Any, via: str, username: str, password: str = ""
) -> dict[str, Any]:
    """A new password, and every session that account had open is closed. The password ONCE.

    Empty means "generate one", exactly as in `account_create`. Ending the sessions is
    `auth.set_password`'s doing and is not optional: a reset that left the old cookie working is
    not a reset.
    """
    with db.writing(conn):
        row = auth.user_by_name(conn, username)
        if row is None:
            raise errors.unknown_who(username)
        secret = password or auth.new_password()
        generated = not password
        auth.set_password(conn, int(row["id"]), secret)
        audit.record(
            conn, actor, via, audit.PASSWORD_RESET, subject=username,
            detail={"generated": generated},
        )
    return _account(conn, row) | {"password": secret, "generated": generated}


def _active_managers(conn: sqlite3.Connection) -> int:
    return int(
        conn.execute(
            "SELECT count(*) FROM users WHERE role = 'manager' AND is_active = 1"
        ).fetchone()[0]
    )


def _account(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """One users row as everything about it that is not a secret."""
    maker = None if row["created_by"] is None else auth.user_by_id(conn, int(row["created_by"]))
    return {
        "username": str(row["username"]),
        "display_name": str(row["display_name"] or ""),
        "role": str(row["role"]),
        "is_active": bool(row["is_active"]),
        "created_at": str(row["created_at"]),
        # The CLI creates accounts with nobody named, on purpose: whoever ran it had the machine,
        # and a foreign key pointing at whichever manager happened to exist would be a claim
        # nobody made. Empty here is that fact and not a missing lookup.
        "created_by": "" if maker is None else str(maker["username"]),
    }


# --- accounts, as a manager does them ----------------------------------------------------------------


def list_users(ctx: Ctx, principal: Principal) -> list[dict[str, Any]]:
    """Every account, active or not, ordered by username."""
    _must_be_manager(principal)
    rows = ctx.conn.execute("SELECT * FROM users ORDER BY username").fetchall()
    return [_account(ctx.conn, row) for row in rows]


def create_user(
    ctx: Ctx,
    principal: Principal,
    username: str,
    role: str = "reporter",
    display_name: str = "",
    password: str = "",
) -> dict[str, Any]:
    """A manager makes an account. The password is in the answer once and nowhere else."""
    _must_be_manager(principal)
    return account_create(
        ctx.conn, principal, principal.via, username,
        role=role, display_name=display_name, password=password, created_by=principal.id,
    )


def deactivate_user(ctx: Ctx, principal: Principal, username: str) -> dict[str, Any]:
    """Stop an account signing in. Nothing in `weeks/` is touched, now or ever."""
    _must_be_manager(principal)
    return account_set_active(ctx.conn, principal, principal.via, username, False)


def reactivate_user(ctx: Ctx, principal: Principal, username: str) -> dict[str, Any]:
    _must_be_manager(principal)
    return account_set_active(ctx.conn, principal, principal.via, username, True)


def reset_password(
    ctx: Ctx, principal: Principal, username: str, password: str = ""
) -> dict[str, Any]:
    _must_be_manager(principal)
    return account_reset_password(ctx.conn, principal, principal.via, username, password)


# --- who may read whom -------------------------------------------------------------------------------

# One grant, with every id already resolved to the name it stands for. A grants page that joined
# these by hand would be four lookups per row, and a grant read a year later has to still say who
# gave it even if that manager has since been deactivated — which is what the JOIN gives and what
# a list of ids would not.
GRANT_SQL = (
    "SELECT g.id AS id, v.username AS viewer, v.display_name AS viewer_name, "
    "s.username AS subject, s.display_name AS subject_name, b.username AS granted_by, "
    "g.granted_at AS granted_at, g.revoked_at AS revoked_at, r.username AS revoked_by "
    "FROM view_grants g "
    "JOIN users v ON v.id = g.viewer_id "
    "JOIN users s ON s.id = g.subject_id "
    "JOIN users b ON b.id = g.granted_by "
    "LEFT JOIN users r ON r.id = g.revoked_by "
)


def grants_list(
    ctx: Ctx, principal: Principal, include_revoked: bool = False
) -> list[dict[str, Any]]:
    """Every view grant, live and — when asked for — the revoked ones as well.

    A revoked grant is not deleted and is not hidden: it was given and then taken away, both by
    somebody with a name and a date, and a page that showed only the live ones would leave the
    audit rows about the other half pointing at nothing.
    """
    _must_be_manager(principal)
    sql = GRANT_SQL + ("" if include_revoked else "WHERE g.revoked_at IS NULL ")
    sql += "ORDER BY v.username, s.username, g.id"
    return [_grant(row) for row in ctx.conn.execute(sql).fetchall()]


def _grant(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "viewer": str(row["viewer"]),
        "viewer_name": str(row["viewer_name"] or ""),
        "subject": str(row["subject"]),
        "subject_name": str(row["subject_name"] or ""),
        "granted_by": str(row["granted_by"]),
        "granted_at": str(row["granted_at"]),
        "revoked_at": str(row["revoked_at"] or ""),
        "revoked_by": str(row["revoked_by"] or ""),
    }


def _live_grant(ctx: Ctx, viewer: str, subject: str) -> dict[str, Any] | None:
    """The one live grant for this pair, or None. `view_grants_live` is why "the" is a word here."""
    row = ctx.conn.execute(
        GRANT_SQL + "WHERE g.revoked_at IS NULL AND v.username = ? AND s.username = ?",
        (viewer, subject),
    ).fetchone()
    return None if row is None else _grant(row)


def _grant_by_id(ctx: Ctx, grant_id: int) -> dict[str, Any]:
    row = ctx.conn.execute(GRANT_SQL + "WHERE g.id = ?", (grant_id,)).fetchone()
    assert row is not None  # a row this process just wrote, inside its own write lock
    return _grant(row)


def grant_view(ctx: Ctx, principal: Principal, viewer: str, subject: str) -> dict[str, Any]:
    """`viewer` may read `subject`'s weeks, because this manager said so.

    Idempotent: a grant that is already live comes back as it stands, with `already` true. Two
    clicks meant it once, and a second row would make "who granted this" a question with two
    answers.
    """
    _must_be_manager(principal)
    if viewer == subject:
        raise errors.grant_to_self(viewer)
    viewer_row = _known_user(ctx, viewer)
    subject_row = _known_user(ctx, subject)

    with db.writing(ctx.conn):
        live = _live_grant(ctx, viewer, subject)
        if live is not None:
            return live | {"already": True}
        ctx.conn.execute(
            "INSERT INTO view_grants(viewer_id, subject_id, granted_by, granted_at) "
            "VALUES(?, ?, ?, ?)",
            (int(viewer_row["id"]), int(subject_row["id"]), principal.id, db.utcnow()),
        )
        audit.record(
            ctx.conn, principal, principal.via, audit.GRANT_CREATE,
            subject=f"{viewer}->{subject}", detail={"viewer": viewer, "subject": subject},
        )
    fresh = _live_grant(ctx, viewer, subject)
    assert fresh is not None  # just inserted, inside this process's write lock
    return fresh | {"already": False}


def revoke_view(ctx: Ctx, principal: Principal, viewer: str, subject: str) -> dict[str, Any]:
    """Take the grant back. The row stays and gains a revoker: giving and taking away are two facts.

    The UPDATE is what decides, `revoked_at IS NULL` and all — the same reason as in `relock`: two
    managers clicking together must not both write a revoker onto one row, and the second of them
    is told what is true rather than that it worked twice.
    """
    _must_be_manager(principal)
    _known_user(ctx, viewer)
    _known_user(ctx, subject)

    with db.writing(ctx.conn):
        live = _live_grant(ctx, viewer, subject)
        if live is None:
            raise errors.no_grant(viewer, subject)
        closed = ctx.conn.execute(
            "UPDATE view_grants SET revoked_at = ?, revoked_by = ? "
            "WHERE id = ? AND revoked_at IS NULL",
            (db.utcnow(), principal.id, int(live["id"])),
        ).rowcount
        if not closed:
            raise errors.no_grant(viewer, subject)
        audit.record(
            ctx.conn, principal, principal.via, audit.GRANT_REVOKE,
            subject=f"{viewer}->{subject}", detail={"viewer": viewer, "subject": subject},
        )
    return _grant_by_id(ctx, int(live["id"]))


# --- keeping a copy -------------------------------------------------------------------------------
#
# Two files, taken together, that put this instance back on another machine. The git bundle is the
# RECORD — every week file and every commit that ever touched one, restorable with `git clone` and
# nothing else installed. The database copy is the accounts, the tokens, the grants, the reopens and
# the audit table. Neither is much use alone (db.py: the database is not the record, and the record
# has no passwords in it), so one operation makes both, under one stamp, and one line names both.
#
# Two levels, the same shape as the account operations above and for the same reason: the CLI has
# no acting user and no opened data directory, so it cannot build a `Ctx` or a `Principal`.
# `take_backup` takes a connection and a directory, which is what both callers really have;
# `backup` adds the manager gate. One implementation, one audit row, whichever door it came through.
#
# **NO FLOCK, on purpose: this is meant to run while the server is serving.** A nightly timer that
# had to stop the server first would be a timer nobody enables. Neither half needs the lock. `git
# bundle` reads through git's own locking and cannot see half a commit (see gitstore.bundle).
# SQLite's online backup API copies pages under a read snapshot and restarts itself if a writer
# moves the database underneath it, which is what makes it safe in WAL mode — where a plain `cp` is
# not, because it copies the main file without the `-wal` beside it and loses every transaction
# since the last checkpoint. What it does need is a connection of its OWN; see `_copy_database`.
#
# **The stamp is the real clock, and law 10 does not apply to it.** Determinism is about RENDERS:
# the same weeks must produce the same page on any machine on any day. A backup is an OPERATION, and
# two of them taken an hour apart are two events that have to be tellable apart by name on a disk a
# year later. `WEEKLY_FAKE_NOW` is not read here either, for the same reason the audit table's
# timestamps do not read it: a drill must not be able to file a backup under a date it was told.

# One of `weekfs.DIRS`, and one of the paths `gitstore.GITIGNORE` keeps out of the history — a
# backup of the record is not part of the record.
BACKUP_DIR = "backups"

# UTC, to the second, sortable by name, and legal in a filename on every filesystem a data
# directory could land on — which the colons of `2026-08-06T10:15:00Z` are not.
BACKUP_STAMP = "%Y%m%dT%H%M%SZ"


def backup_stamp() -> str:
    """`20260806T101500Z` — the one second both files of one backup are filed under."""
    return datetime.datetime.now(datetime.UTC).strftime(BACKUP_STAMP)


def take_backup(
    conn: sqlite3.Connection,
    data_dir: str | Path,
    actor: Any,
    via: str,
) -> dict[str, Any]:
    """Write both halves of a backup into `backups/`, record it, and say what was written.

    Nothing already in `backups/` is touched. Two backups inside one second would land on one pair
    of names, and the second is refused rather than allowed to write over the first — see
    `errors.backup_exists`.

    The files first and the audit row after them, like `import-weeks`: a process that dies between
    the two leaves a backup nobody logged, which an operator can see in the directory, rather than a
    row claiming a backup that is not there.
    """
    data_dir = Path(data_dir)
    stamp = backup_stamp()
    backups = data_dir / BACKUP_DIR
    backups.mkdir(parents=True, exist_ok=True)

    names = {"bundle": f"weekly-{stamp}.bundle", "db": f"db-{stamp}.sqlite3"}
    for name in names.values():
        if (backups / name).exists():
            raise errors.backup_exists(f"{BACKUP_DIR}/{name}")

    # Read BEFORE the bundle, and that order is the whole of it: a write landing while this runs can
    # only make the bundle NEWER than this hash, never older, so the commit named here is always one
    # the bundle contains. Twelve characters, the length everything else here prints, so an operator
    # can hold this line next to `git log` and next to the audit page.
    head = gitstore.head(data_dir) or ""

    gitstore.bundle(data_dir, backups / names["bundle"])
    _copy_database(data_dir, backups / names["db"])

    made = {
        "stamp": stamp,
        "dir": BACKUP_DIR,
        "bundle": names["bundle"],
        "bundle_bytes": (backups / names["bundle"]).stat().st_size,
        "db": names["db"],
        "db_bytes": (backups / names["db"]).stat().st_size,
        "git_head": head,
    }
    audit.record(
        conn, actor, via, audit.BACKUP, subject=stamp,
        detail={key: made[key] for key in ("bundle", "bundle_bytes", "db", "db_bytes", "git_head")},
    )
    return made


def push_backup(
    conn: sqlite3.Connection,
    data_dir: str | Path,
    remote: str,
    actor: Any,
    via: str,
    ssh_key: str = "",
) -> dict[str, Any]:
    """Mirror the record to `remote` and write it down. The off-machine half of a backup.

    A local backup is two files in `backups/` on the same disk as everything it is a backup of,
    which covers a mistake and covers nothing else. This is the half that survives the machine:
    the data directory is a git repository, so somebody's own private repository — a fork's
    sibling, a server in a cupboard, anything git can push to — is a complete, restorable copy of
    every week ever filed, with the whole history and every author.

    **What leaves the machine is `weeks/` and `week.py`.** The database is not in the repository —
    `.gitignore` has had `db/` in it since the directory was created — so accounts, password
    records, live session ids and the audit table stay here. That is deliberate and it is the
    reason this is safe to point at a hosted repository: what is mirrored is the record people
    write, not the credentials they sign in with. An operator who wants the database off the
    machine too copies `backups/` themselves, where they can see what they are copying.

    The audit row records that a push happened and where to. It does not record a credential,
    because this never has one: the key belongs to the environment the process runs in.
    """
    result = gitstore.push(Path(data_dir), remote, ssh_key=ssh_key)
    audit.record(
        conn, actor, via, audit.BACKUP_PUSH, subject=result["remote"],
        detail={"branch": result["branch"], "git_head": result["head"]},
    )
    return result


def _copy_database(data_dir: Path, out: Path) -> None:
    """SQLite's own online backup, over a connection this operation opened for itself.

    A SECOND connection and never the server's, which is not caution but the same fact db.py's
    `cached_statements=0` is about: the running connection is being stepped by whatever requests are
    in flight, the backup runs with the GIL released, and two threads on one connection is how
    "safe at the C level" turns into a corrupted answer. This one is opened here, read from, and
    closed; nothing is ever written on it.

    `db.open_db` and not `db.connect`: opening a database to copy it must not migrate it. A backup
    is a copy of what is there.
    """
    source = db.open_db(data_dir)
    try:
        target = sqlite3.connect(out)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def backup(ctx: Ctx, principal: Principal) -> dict[str, Any]:
    """A manager takes a backup — the same operation the nightly timer runs, from a button.

    Manager-gated here rather than only at the door, like everything else in this file: the answer
    names every file in the data directory's history, and a copy of the database has every account
    in it.

    **It pushes too, when a remote is configured**, because otherwise a person pressing a button
    labelled Back up would get a copy on the same disk as the thing it is a backup of and no hint
    that the off-machine half did not happen. With no remote configured it does exactly what it
    always did.

    The push failing does NOT fail this call, and that is the difference between here and the CLI.
    At a terminal the exit code is the whole answer, so a timer must go red. Here there is a page
    to say it on: the local backup is a fact that happened and is reported as one, and the push is
    a second fact reported beside it in `push_error`. Raising would tell a manager their backup
    failed when half of it succeeded, and the half that succeeded is the one on this machine.
    """
    _must_be_manager(principal)
    made = take_backup(ctx.conn, ctx.data_dir, principal, principal.via)
    made["remote"] = ctx.cfg.backup_remote
    made["pushed"] = None
    made["push_error"] = ""
    if ctx.cfg.backup_remote:
        try:
            sent = push_backup(
                ctx.conn, ctx.data_dir, ctx.cfg.backup_remote, principal, principal.via,
                ssh_key=ctx.cfg.backup_ssh_key,
            )
            made["pushed"] = sent
        except gitstore.GitError as exc:
            made["push_error"] = str(exc)
    return made


def last_backup(ctx: Ctx, principal: Principal) -> dict[str, Any] | None:
    """The most recent backup this server took, out of the audit table, or None if there is none.

    For the dashboard, so that "when did this last happen" is on the page rather than in a log
    somebody would have to know to read. The audit table is the source because it is the one that
    records the operation; `backups/` is a directory an operator may prune.
    """
    _must_be_manager(principal)
    row = ctx.conn.execute(
        "SELECT at, actor_name, via, subject, detail FROM audit WHERE action = ? "
        "ORDER BY id DESC LIMIT 1",
        (audit.BACKUP,),
    ).fetchone()
    if row is None:
        return None
    out = {"at": str(row["at"]), "actor": str(row["actor_name"]), "via": str(row["via"])}
    try:
        out |= json.loads(str(row["detail"]) or "{}")
    except ValueError:
        pass
    pushed = ctx.conn.execute(
        "SELECT at, subject FROM audit WHERE action = ? ORDER BY id DESC LIMIT 1",
        (audit.BACKUP_PUSH,),
    ).fetchone()
    out["pushed_at"] = str(pushed["at"]) if pushed else ""
    out["pushed_to"] = str(pushed["subject"]) if pushed else ""
    return out


# --- the log of what happened ------------------------------------------------------------------------

# What one page of the audit table holds. Not a preference: a page is meant to be read, and the
# limit is what stops a filter nobody narrowed from being a hundred thousand rows in a browser.
AUDIT_PAGE = 50
AUDIT_PAGE_MAX = 200


def audit_page(
    ctx: Ctx,
    principal: Principal,
    action: str = "",
    actor: str = "",
    subject_contains: str = "",
    limit: int = AUDIT_PAGE,
    before_id: int | None = None,
) -> dict[str, Any]:
    """One page of the audit table, newest first. Read-only, and there is no other kind.

    `before_id` is how the next page is asked for — `id < ?` rather than an offset, because rows
    are only ever appended and an offset would re-read the same row under a different number the
    moment one arrived. `older` in the answer is the id to pass back, or None at the end.

    `actor` is exact and `subject_contains` is a substring, and that asymmetry is deliberate: an
    actor is one name (`boss`, `cli`, `system`), while a subject is `nora/2026-W31` or
    `hoa->nora` and the useful question about it is "everything that mentions nora".
    """
    _must_be_manager(principal)
    limit = max(1, min(int(limit or AUDIT_PAGE), AUDIT_PAGE_MAX))

    where: list[str] = []
    params: list[Any] = []
    if action:
        where.append("action = ?")
        params.append(action)
    if actor:
        where.append("actor_name = ?")
        params.append(actor)
    if subject_contains:
        where.append("instr(subject, ?) > 0")
        params.append(subject_contains)
    # `is not None`, so that a client asking for rows before id 0 is answered honestly with none
    # of them rather than quietly handed the newest page.
    #
    # Clamped to what SQLite can hold, because it comes off a query string. A rowid is a signed
    # 64-bit integer there, and Python's are not bounded at all: `?before=10**30` reached the
    # driver, raised OverflowError — which is not a WrError and so was not turned into a sentence —
    # and the page answered 500. Clamping keeps the meaning ("everything older than that") for
    # every value a real row could have, and gives a number past the end the only honest answer,
    # which is the newest page.
    if before_id is not None:
        where.append("id < ?")
        params.append(max(-(2**63), min(int(before_id), 2**63 - 1)))

    sql = "SELECT * FROM audit"
    if where:
        sql += " WHERE " + " AND ".join(where)
    # One more than asked for, and it is thrown away: it is how this knows whether there IS an
    # older page, without a second COUNT over a table that only grows.
    sql += " ORDER BY id DESC LIMIT ?"
    rows = ctx.conn.execute(sql, (*params, limit + 1)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]

    return {
        "rows": [_audit_row(row) for row in rows],
        "limit": limit,
        "action": action,
        "actor": actor,
        "subject": subject_contains,
        "actions": list(audit.ACTIONS),
        "older": int(rows[-1]["id"]) if more and rows else None,
    }


def _audit_row(row: sqlite3.Row) -> dict[str, Any]:
    try:
        detail = json.loads(str(row["detail"] or "{}"))
    except ValueError:
        # A row nothing here wrote. Shown as the text it is rather than dropped: the audit table is
        # append-only and what is in it is what happened, including something unexpected.
        detail = {"detail": str(row["detail"])}
    commit = str(row["git_commit"] or "")
    return {
        "id": int(row["id"]),
        "at": str(row["at"]),
        "actor": str(row["actor_name"]),
        "via": str(row["via"]),
        "action": str(row["action"]),
        "subject": str(row["subject"] or ""),
        "detail": detail,
        "detail_text": detail_text(detail),
        # The same twelve characters everything else in this system prints, so a hash on this page
        # and a hash in `git log` are the same string.
        "git_commit": commit[:gitstore.ABBREV],
    }


def detail_text(detail: Any) -> str:
    """An audit row's detail as one line: `bytes=1420 file=nora-2026-W32.md unchanged=false`.

    Compact rather than pretty, because it sits in a table cell next to eleven others, and sorted
    so that two rows of the same action read down the column. Booleans are `true`/`false` and not
    yes/no — this is the JSON that is in the row, and it should be greppable against it.
    """
    if not isinstance(detail, dict):
        return json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    parts = []
    for key in sorted(detail):
        value = detail[key]
        if isinstance(value, bool):
            shown = "true" if value else "false"
        elif isinstance(value, (dict, list)):
            shown = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            shown = str(value)
        parts.append(f"{key}={shown}")
    return " ".join(parts)
