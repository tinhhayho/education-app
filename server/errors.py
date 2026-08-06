"""Every refusal this server makes, in the words it makes it in. One file, one wording, one voice.

This is the single source of user-facing failure text. The web UI shows it, the JSON API returns
it, the MCP tools hand it to an assistant, and the CLI prints it. A refusal that is worded
twice gets worded differently the second time, and then the page and the assistant disagree about
what just happened to somebody's week.

Three rules hold for every message here.

  * **Say what was NOT written.** "Nothing was written" is in almost all of them on purpose. The
    first question anybody has when a save fails is whether half of it landed.
  * **Say what to do next, and name who can do it.** A locked week names the manager reopen; a
    stale revision names re-reading the draft. A refusal with no next step is just a wall.
  * **Never propose the repair this tool is not allowed to make.** Nothing here offers to merge a
    draft, to guess a status, or to overwrite a record. The laws in AGENTS.md are the reason the
    operation failed; the message is not the place to hint around them.

`bad_iso`, `sample_not_first`, `tool_failed`, `no_weeks` and `create_exists` carry week.py's own
text through. week.py already has words for those, an operator has read them before at a terminal,
and a second paraphrase of the same fact is how two tools start telling one person two stories.
`create_exists` is the only one that is not word for word, and what it drops is named in it.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


class WrError(Exception):
    """A refusal with a code, an HTTP status and the text a human reads.

    The code is a bare word — `locked`, `too_large` — and it is the same word as the factory
    function below that raises it, so a code seen in a log or a JSON body can be grepped straight
    to the sentence it stands for.
    """

    def __init__(self, code: str, http_status: int, text: str, **extra: Any) -> None:
        super().__init__(text)
        self.code = code
        self.http_status = http_status
        self.text = text
        # Whatever the factory knew and the message did not have room for: the week, the revision,
        # the byte offset. It goes in the audit detail and in the JSON body's `detail`, never in
        # the sentence — a program that has to act on the answer should not be parsing English out
        # of it, and a person should not be reading a revision hash out of a paragraph.
        self.extra = extra

    def at(self, http_status: int) -> "WrError":
        """The same refusal at a different status. The TEXT never changes.

        One transport needs this. `revision_mismatch` is a 409 to anybody who asked "did my save
        land" — the CLI, an MCP tool — and a 412 to a caller that sent `If-Match`, because that is
        what a precondition failing means over HTTP. Two statuses, one sentence: the person is told
        the same thing whichever door they came through.
        """
        return WrError(self.code, http_status, self.text, **self.extra)

    @property
    def bracketed(self) -> str:
        """`[locked] 2026-W28 is locked: …` — the one-line form, for the CLI and for MCP.

        A tool result an assistant reads has no HTTP status and no JSON envelope around it, so the
        code has to travel inside the string or it does not travel at all.
        """
        return f"[{self.code}] {self.text}"

    def __str__(self) -> str:
        return self.text


# --- writing a week -----------------------------------------------------------------------------


def locked(iso: str, sunday: str, file_exists: bool) -> WrError:
    """A past week. Law 7, said to the person who just tried to change one.

    `file_exists` changes the ending and not the verdict: a week with no file is still locked, and
    the extra sentence exists because "there is nothing there, why can I not write it" is the
    obvious next thought and the answer is a reopen either way.
    """
    text = (
        f"{iso} is locked: the week ended on Sunday {sunday} and a past week is a record. "
        f"Nothing was written. If this file really must change, ask your manager to reopen {iso} "
        f"— a reopen is logged and nothing more."
    )
    if not file_exists:
        text += (
            f" {iso} has no file; once reopened, a create or a Save in the editor can write it "
            f"late."
        )
    return WrError("locked", 423, text, iso=iso, sunday=sunday, file_exists=file_exists)


def revision_mismatch(a: str, b: str) -> WrError:
    """Somebody else saved between the read and the write. Never merged, never "last one wins"."""
    return WrError(
        "revision_mismatch", 409,
        f"Your draft is based on revision {a}, but the file is now at revision {b} — something "
        f"saved after you read it. Nothing was written. Read the draft again, carry your changes "
        f"into that text, and save with the new revision.",
        based_on=a, current=b,
    )


def already_exists(who: str, iso: str, b: str) -> WrError:
    return WrError(
        "already_exists", 409,
        f'A file for {who} {iso} already exists (revision {b}). "new" only creates a missing '
        f'file. Nothing was written. Read the draft and save against its revision.',
        who=who, iso=iso, revision=b,
    )


def create_exists(relpath: str, revision: str) -> WrError:
    """week.py's own refusal to overwrite a week, carried through — minus its last sentence.

    `cmd_new_week` ends on "Delete it yourself if it really is a mistake", which is true at a
    terminal and false here: this server has no deletion, by design, and offering one in an error
    message would be the third rule of this file broken in the one place law 7 is being enforced.
    So the sentence stops where the server's powers stop.

    The subprocess is never even run. There is nothing to gain from making week.py print this and
    a great deal to lose from a create that got as far as producing a file.
    """
    return WrError(
        "create_exists", 409,
        f"{relpath} already exists. A week that has been written is a record — nothing here will "
        f"overwrite it.",
        relpath=relpath, revision=revision,
    )


def if_match_required() -> WrError:
    """No `If-Match` header at all. 428, which is the status that exists for exactly this.

    Not defaulted to "overwrite whatever is there" and not defaulted to "new". Both are a guess
    about which of two files the person meant to write, and one of them loses somebody's text.
    """
    return WrError(
        "if_match_required", 428,
        'Save with an If-Match header: the revision you read, or "new" for a first file. Without '
        "it a save can overwrite somebody's newer text.",
    )


def not_your_report(actor: str) -> WrError:
    """Law 4 and law 7 together: a manager reopens a week, a manager never rewrites one."""
    return WrError(
        "not_your_report", 403,
        f"Reports are personal: {actor} can only write {actor}'s file. Nobody edits another "
        f"person's report — a manager can reopen a week, not rewrite it.",
        actor=actor,
    )


# --- what arrived --------------------------------------------------------------------------------


def not_utf8(offset: int) -> WrError:
    """The offset, because "not UTF-8" alone sends somebody scrolling through a file by eye."""
    return WrError(
        "not_utf8", 422,
        f"The upload is not UTF-8 text (first undecodable byte at offset {offset}). Nothing was "
        f"written. Save the file as UTF-8 and try again.",
        offset=offset,
    )


def too_large(n: int | None, limit: int) -> WrError:
    """Too big to be a week. `n` is None when the total is genuinely not known.

    A request that declared its `Content-Length` is refused on the header, so the exact figure is
    in hand and is quoted. A chunked one declares nothing and is dropped the moment it goes past
    the limit, so its total is a number nobody here will ever know — and that case says "more
    than" rather than naming one. Inventing the figure would be this server writing down something
    it did not measure, which is the one habit the whole tool exists to refuse.

    One factory and one code either way, because it is one refusal: a client matching on
    `too_large` must not have to know how the body was framed.
    """
    if n is None:
        return WrError(
            "too_large", 413,
            f"The draft is more than {limit} bytes; that is the limit. Nothing was written, and "
            f"the rest of it was not read. A week file is normally a few kilobytes — this is "
            f"probably not a week file.",
            limit=limit,
        )
    return WrError(
        "too_large", 413,
        f"The draft is {n} bytes; the limit is {limit} bytes. Nothing was written. A week file is "
        f"normally a few kilobytes — this is probably not a week file.",
        size=n, limit=limit,
    )


def bad_iso(iso: str, reason: str) -> WrError:
    """week.py's own sentence, carried through untouched.

    `reason` is the str() of the ValueError `iso_span` raised. It is the text and the whole text:
    week.py already explains what an ISO week looks like, in words an operator has seen at a
    terminal, and rephrasing it here would give the same fact two spellings.
    """
    return WrError("bad_iso", 422, reason, iso=iso)


def future_week(iso: str, weekday: str, date: str, cur: str) -> WrError:
    """Law 1 in advance: a week reported before it happened is a week nobody worked."""
    return WrError(
        "future_week", 422,
        f"{iso} has not started — today is {weekday} {date}, week {cur}. A report is written in "
        f"its own week; a past week needs a manager reopen, a future week needs patience.",
        iso=iso, today=date, current=cur,
    )


def sample_not_first(stderr_text: str) -> WrError:
    """week.py's refusal, verbatim. It names the command that does what was actually wanted."""
    return WrError("sample_not_first", 409, stderr_text)


def tool_failed(stderr_text: str) -> WrError:
    """`week.py --new-week` exited non-zero for a reason this server did not anticipate.

    A 500, because if the server had understood the refusal it would have made it itself, with its
    own sentence, before running anything. What it can do is not swallow the tool's words: a blank
    500 tells an operator nothing, and week.py's stderr tells them everything.
    """
    said = " ".join(str(stderr_text).split())
    return WrError(
        "tool_failed", 500,
        said or "week.py refused to write the form and said nothing about why. Nothing was written.",
    )


def file_unreadable(name: str, said: str) -> WrError:
    """A file already in `weeks/` that week.py cannot read, and what that means for the editor.

    The first half is week.py's, word for word, with the filename in front of it exactly as its own
    page prints the pair — "is not UTF-8 text (byte 12) — open it and save it as UTF-8, or if it is
    not a report at all, move it out of weeks/". It already names the two ways out.

    The second half is this server's and has to be said here rather than nowhere: the editor shows
    a LOSSY decode of a file like this, because a client is handed text and not an exception, and a
    save of what is in that box would write U+FFFD over bytes nobody can get back. That would be a
    repair, performed by this server, on somebody's record. So the box is read-only and this
    sentence is why.
    """
    said = str(said).strip()
    if said and said[-1] not in ".!?":
        said += "."
    return WrError(
        "file_unreadable", 422,
        f"{name} {said} Nothing here will save over it: what the editor shows is what could be "
        f"decoded, not what is in the file.",
        name=name,
    )


def no_weeks(text: str) -> WrError:
    """There is no page to hand out: week.py's two refusals from `cmd_report`, carried through.

    "no week files … run: python3 week.py --new-week nora --sample" and "none of the N file(s) for
    nora could be read". Both name the command that fixes them, both are what an operator sees at a
    terminal, and 404 is the honest status — the report does not exist yet.
    """
    return WrError("no_weeks", 404, text)


# --- who is asking, and about whom -----------------------------------------------------------------


def unknown_who(who: str) -> WrError:
    return WrError(
        "unknown_who", 404,
        f'No user named "{who}". Users are created by the manager in the web UI.',
        who=who,
    )


def permission_denied(actor: str, who: str) -> WrError:
    return WrError(
        "permission_denied", 403,
        f"You are signed in as {actor}. {actor} has no grant to read {who}'s reports. Grants are "
        f"given by the manager in the web UI.",
        actor=actor, who=who,
    )


def not_a_manager(actor: str) -> WrError:
    """The door `require_manager` closes.

    Not `permission_denied`: that one is about one named person's reports and reads as nonsense
    when the thing behind the door is the user list. This says which jobs are a manager's, so
    somebody who expected to be one knows exactly what to ask for.
    """
    return WrError(
        "not_a_manager", 403,
        f"You are signed in as {actor}, who is not a manager. Creating users, granting access and "
        f"reopening a week are a manager's job.",
        actor=actor,
    )


def no_file(who: str, iso: str, first: str | None, last: str | None) -> WrError:
    """Asked for a week that was never written. The span is the useful half of the answer."""
    if first and last:
        text = f"{who} has no file for {iso}. Weeks on record: {first}..{last}."
    else:
        text = f"{who} has no weeks on record yet."
    return WrError("no_file", 404, text, who=who, iso=iso, first=first, last=last)


# --- reopening, and putting it back ---------------------------------------------------------------


def already_open(iso: str) -> WrError:
    """A manager tried to reopen the week everybody is currently in. There is nothing to reopen."""
    return WrError(
        "already_open", 409,
        f'"{iso}" is the current week — it is already open. Nothing was changed: a reopen is for '
        f"a week that has ended.",
        iso=iso,
    )


def no_reopen(who: str, iso: str) -> WrError:
    """Relocking a week that is not open. Says what is true rather than pretending it worked."""
    return WrError(
        "no_reopen", 404,
        f"There is no open reopen for {who} {iso}. Nothing was changed — that week is locked "
        f"already.",
        who=who, iso=iso,
    )


# --- accounts ---------------------------------------------------------------------------------------
#
# These five are said at a terminal and in a browser, and they were the CLI's own sentences first —
# `cli.valid_username` and `cli.create` are where they were written. They moved here word for word
# when the manager's Users page arrived, because a manager clicking Create and an operator running
# `add-user` are doing the same thing and must be told the same thing when it will not work. The
# CLI prints them through `die`, which puts `weekly-report: ` in front; the page shows them as they
# stand.


def bad_username(name: str) -> WrError:
    """Two sentences and not one, because a name that is 33 lowercase letters would otherwise be
    refused with "lowercase letters, digits and underscore only" and send somebody hunting for a
    dash that is not there. Both open the same way, so either is found by the same grep.

    The grammar itself is `auth.USERNAME_RE`, and the reason for it is the dash: it separates the
    two halves of `<who>-<ISO week>.md`. Imported here rather than duplicated — but the sentence
    stays plain English, because the person reading it is not looking at a regular expression.
    """
    from .auth import USERNAME_CHARS_RE, USERNAME_MAX  # local: auth imports this module

    name = name or ""
    if USERNAME_CHARS_RE.match(name) and len(name) > USERNAME_MAX:
        return WrError(
            "bad_username", 422,
            f'"{name}" is not a usable username: it is {len(name)} characters and the limit is '
            f"{USERNAME_MAX}.",
            username=name,
        )
    return WrError(
        "bad_username", 422,
        f'"{name}" is not a usable username: lowercase letters, digits and underscore only '
        f"(a dash would collide with the week-file naming).",
        username=name,
    )


def bad_role(role: str, allowed: Sequence[str]) -> WrError:
    """A role outside the two. The database's own CHECK refuses it as well; this is the sentence."""
    return WrError(
        "bad_role", 422,
        f'"{role}" is not a role here: an account is one of {", ".join(allowed)}. Nothing was '
        f"created.",
        role=role,
    )


def username_taken(name: str) -> WrError:
    return WrError(
        "username_taken", 409,
        f'"{name}" is taken. Usernames are permanent here because they are in the filenames under '
        f"weeks/ — pick another, or use `reset-password` if this is the same person.",
        username=name,
    )


def already_deactivated(name: str) -> WrError:
    return WrError(
        "already_deactivated", 409, f"{name} is already deactivated; nothing changed.", who=name
    )


def already_active(name: str) -> WrError:
    return WrError("already_active", 409, f"{name} is already active; nothing changed.", who=name)


def last_manager(name: str) -> WrError:
    """The lockout, named. A system nobody can administer is not a state this offers to enter.

    Everything a manager does — creating an account, granting a view, reopening a week — needs a
    manager, and there is no back door: `init-admin` refuses an instance that already has accounts.
    So the last one cannot be turned off from inside, and the way out is to make another first.
    """
    return WrError(
        "last_manager", 409,
        f"{name} is the last active manager. Deactivating them would leave nobody who can create "
        f"an account, grant a view or reopen a week — a system nobody can administer, and there is "
        f"no way back in from outside. Nothing was changed: make or reactivate another manager "
        f"first.",
        who=name,
    )


# --- keeping a copy -----------------------------------------------------------------------------------


def backup_exists(relpath: str) -> WrError:
    """Two backups inside one second. The stamp IS the second, so the names collide.

    Refused rather than overwritten, and that is the same rule as everywhere else here: nothing in
    a data directory is written over to make room, least of all the copy somebody would restore
    from. Waiting a second is the whole of the fix, which is why the message says so.
    """
    return WrError(
        "backup_exists", 409,
        f"{relpath} is already there — a backup of this data directory was taken in the same "
        f"second. Nothing was written and nothing was overwritten. Take it again in a moment; the "
        f"name carries the second it was taken at.",
        relpath=relpath,
    )


# --- who may read whom ------------------------------------------------------------------------------


def grant_to_self(name: str) -> WrError:
    """A grant from somebody to themselves. Not an error of typing so much as a fact already true."""
    return WrError(
        "grant_to_self", 409,
        f"{name} can already read {name}'s own reports — that is not a grant, it is what a report "
        f"is. Nothing was changed.",
        who=name,
    )


def no_grant(viewer: str, subject: str) -> WrError:
    """Revoking a grant that is not live. Two clicks on one button end here, and so does a guess."""
    return WrError(
        "no_grant", 404,
        f"{viewer} has no live grant to read {subject}'s reports. Nothing was changed — the grants "
        f"page lists the ones there are to revoke.",
        viewer=viewer, subject=subject,
    )


def not_authenticated() -> WrError:
    """Both doors named, because the caller may be a browser or may be an assistant."""
    return WrError(
        "not_authenticated", 401,
        "Sign in first. Web: /login. API and MCP: send Authorization: Bearer <token> — tokens "
        "are created on your /me page.",
    )


def login_failed() -> WrError:
    """One answer for a wrong name, a wrong password, and an account that has been turned off.

    Three different facts and one sentence, on purpose: a login form that told them apart is a way
    to find out who has an account here. `auth.authenticate` already spends the same 30 ms on all
    three, and this is the other half of the same decision.
    """
    return WrError(
        "login_failed", 401,
        "That username and password do not match an active account. Nobody was signed in. No "
        "such name, the wrong password and a deactivated account are deliberately one answer "
        "here — ask your manager to set a new password.",
    )


def cross_site_login() -> WrError:
    """A sign-in that another site's page submitted. Refused before the password is looked at.

    `POST /login` is the one write with no CSRF token on it and there cannot be one: a token
    belongs to a session and there is no session until this form succeeds. That left login CSRF
    open — a hostile page auto-submits the ATTACKER's credentials, the victim's browser quietly
    swaps sessions, and the week they type next is written into the attacker's file under the
    attacker's name. The `Origin` header is what closes it: a browser sends it on every POST, and
    on a cross-site one it names the other site.
    """
    return WrError(
        "cross_site_login", 403,
        "That sign-in came from another site, so it was refused and no password was checked. Open "
        "this server's own sign-in page and type your name and password there.",
    )


def internal_error() -> WrError:
    """Something broke that is not one of the refusals above, said without saying what.

    The catalogue exists because a person deserves a sentence that tells them what to do next.
    This one cannot do that — nobody knows yet what happened — so it says the two things that ARE
    known and useful: nothing was written, and the operator has the detail.

    What it deliberately does not carry is the exception's own text. The failures that reach here
    are OSError and sqlite3.Error, and both quote absolute paths; on the MCP surface that text went
    straight to whoever held a token, which handed them the layout of the machine for the price of
    one malformed call. The real error is logged where the operator can read it.
    """
    return WrError(
        "internal_error", 500,
        "Something in this server failed in a way it does not have a sentence for. Nothing was "
        "written. The detail is in the server's log; ask whoever runs it.",
    )


def csrf_missing() -> WrError:
    """A browser write that did not carry the session's CSRF token — absent, or not the right one.

    ONE sentence for both, and that is the point of a single factory: telling "you sent nothing"
    apart from "you sent the wrong one" tells whoever is probing which half of the attack is
    working. A session cookie travels by itself on every request a page can cause; this token does
    not, which is the whole of the defence.
    """
    return WrError(
        "csrf_missing", 403,
        "This request needs the session's CSRF token. Forms send it as a hidden field; scripts "
        "send the X-WR-CSRF header. Reload the page and try again.",
    )


def no_such_token(token_id: int) -> WrError:
    """Revoking a token that is not there, or is not yours. One answer for both.

    Somebody else's token id is not a thing this server will confirm the existence of: the page
    lists your own and nothing else, so "there is no such token on your account" is true either
    way and says nothing about anybody else's.
    """
    return WrError(
        "no_such_token", 404,
        f"There is no token {token_id} on your account. Nothing was revoked — the tokens page "
        f"lists the ones you can revoke.",
        token_id=token_id,
    )


# --- how it leaves the server ----------------------------------------------------------------------


async def wr_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render a WrError as `{"error": code, "message": text}` at its own status.

    `detail` is added when the factory carried anything alongside the sentence — the revision that
    is actually current, the byte offset, the week. A client that has just been told its save was
    based on an old revision should be able to pick the new one out of a field instead of a regular
    expression over English, and the MCP tools have the same need. The sentence is
    unchanged by its presence: it is the whole message either way, and `detail` never carries
    anything that is not already in it or beside it.

    No Retry-After on the 423: the week is not locked for a while, it is locked because it ended,
    and a header telling a client when to try again would be a lie with a number in it.

    Registered in app.py. Typed `Exception` because that is the signature Starlette's handler
    registry asks for; nothing else is ever routed here.
    """
    assert isinstance(exc, WrError)
    body: dict[str, Any] = {"error": exc.code, "message": exc.text}
    if exc.extra:
        body["detail"] = exc.extra
    return JSONResponse(status_code=exc.http_status, content=body)
