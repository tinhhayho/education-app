"""The pages a person signs into: sign in, look at your report, write this week, take it away.

Four decisions shape everything in this file, and none of them can be re-derived by reading it
quickly.

  * **The report on these pages is week.py's page, framed and not rebuilt.** `/report/{who}` hands
    over the cached bytes untouched and `/me` puts them in a full-height iframe. The six tabs, the
    folding and the timeline already live inside that document; a toolbar injected into it would be
    hand-editing the output, which is law 8 wearing a different hat. So the toolbar is OUTSIDE the
    frame, and the two never share a stylesheet.
  * **Every rule is `services.py`'s.** A handler here identifies the caller, reads a form, calls one
    service function and picks a template. There is no week logic below this line, because the JSON
    API and the MCP tools call the same functions and a rule that lived in a page would apply to
    one of the three.
  * **Every write from a browser carries the session's CSRF token** — `auth.require_csrf`, wired on
    as `WRITES`, the same dependency the JSON API uses. A cookie is ambient authority and a form
    field is not.
  * **A refusal is the sentence from `errors.py`, on a page.** `wr_error_handler` below renders it
    into HTML for a caller that asked for HTML, and hands everything else to the JSON handler
    unchanged. One wording, two spellings, and `/api` is always the JSON one.

There is no autosave anywhere, on purpose, and the reason is written twice: here and in editor.js.
An accidental save of half-typed text is not a lost keystroke, it is a RECORD — a file in `weeks/`,
a git commit with somebody's name on it and an audit row — and the person whose name is on it did
not ask for it.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlsplit

import anyio
from fastapi import APIRouter, Depends, Form, Header, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from .. import audit, auth, clock, errors, services
from ..auth import Principal
from .common import ctx_of, report_response

router = APIRouter(tags=["web"], include_in_schema=False)

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))

# 303 and not 302 after a POST: it is the status that says "your write happened, now GET this
# instead", so a reload of the page you land on does not re-submit the form.
SEE_OTHER = 303

# On every route that changes something. See auth.require_csrf.
WRITES = [Depends(auth.require_csrf)]

# What `POST /start-week` puts in the URL when week.py refused to overwrite an existing week. The
# CODE travels, never the sentence: the edit page rebuilds the text from `errors.create_exists`
# once it has read the file, so the wording stays in one place and out of the address bar.
FLASH_EXISTS = "exists"

# How much of a submitted username survives into the audit table and back onto the page. Twice the
# 32 characters a real username can be, so a genuine typo is recorded whole. See `login`.
MAX_LOGIN_NAME = 64


# --- signing in ------------------------------------------------------------------------------------


@router.get("/login")
def login_form(request: Request) -> Response:
    p = auth.optional_principal(request)
    if p is not None:
        return RedirectResponse("/", status_code=SEE_OTHER)
    return _page(request, "login.html", {"username": "", "refusal": ""})


def _refuse_cross_site(request: Request) -> None:
    """Refuse a sign-in that another site's page submitted.

    Every other write on this server carries the session's CSRF token. This one cannot: a token
    belongs to a session, and the whole point of this request is that there is not one yet. So the
    check here is the header a browser attaches by itself.

    **A missing `Origin` is allowed, and that is not a hole.** Browsers send it on every POST —
    that has been true across all of them for years — so a request without one did not come from a
    page, and CSRF is an attack that needs a page. `curl`, the test suite and a provisioning script
    have no origin to state and are not what this is defending against.

    Compared against `Host`, which is the address the request was actually sent to, so it needs no
    configuration and stays right when the server is reached by IP on one machine and by name on
    another. Behind a reverse proxy that rewrites Host, the proxy is also the thing that would have
    to be forwarding a hostile Origin, and it is the proxy's job to be honest about both.
    """
    origin = request.headers.get("origin")
    if not origin:
        return
    host = (request.headers.get("host") or "").strip().lower()
    # `urlsplit` rather than string surgery: `Origin: null` (a sandboxed frame) has no netloc at
    # all and must not compare equal to anything.
    where = urlsplit(origin).netloc.strip().lower()
    if not where or not host or where != host:
        raise errors.cross_site_login()


@router.post("/login")
async def login(
    request: Request, username: str = Form(default=""), password: str = Form(default="")
) -> Response:
    """Check the password, open a session, set the cookie.

    No CSRF token on this one and there cannot be one: there is no session yet to have a token
    from.

    **`async def`, and the second below is awaited rather than slept.** This used to be a sync
    handler, which put the whole of it — including that second — on anyio's worker threadpool.
    That pool has 40 tokens and EVERY other route in this server draws on the same one, either by
    being sync itself or by handing off with `run_in_threadpool`. So forty concurrent wrong
    passwords, which anybody who can reach the port can send without an account, held all forty
    tokens for a second at a time and queued every other request in the process behind them —
    `/healthz` included, and it is what the container's healthcheck reads. An await holds no
    thread, so the delay now costs the attacker a second and costs the server a coroutine.

    The two things that genuinely need a thread — scrypt, and the database writes, which take a
    lock — are handed to one explicitly, and only for as long as they run.
    """
    _refuse_cross_site(request)
    ctx = ctx_of(request)
    # Capped before it is used for anything. Whatever arrives in this field is written to the
    # audit table, which is append-only by trigger, and echoed back into the form on the refusal
    # page. Uncapped, one unauthenticated request could put a megabyte of somebody's choosing into
    # a table nothing can prune and get it reflected back. A username is at most 32 characters
    # (weekfs.WHO_RE); anything longer than this cap is already not one, and what is recorded is
    # "somebody tried this", for which the first 64 characters are as good as a million.
    name = (username or "").strip()[:MAX_LOGIN_NAME]
    ip = request.client.host if request.client else ""

    row = await run_in_threadpool(auth.authenticate, ctx.conn, name, password)
    if row is None:
        # The name as a string, because there is no user id: this may be a name that does not
        # exist. `audit.record` takes a bare name for exactly this case.
        await run_in_threadpool(
            audit.record,
            ctx.conn, name or "?", audit.VIA_WEB, audit.LOGIN_FAILED, subject=name,
            detail={"ip": ip},
        )
        # A second, deliberately. It is not a rate limiter and does not pretend to be one; it is
        # what stops a form from being usable as a fast oracle by anybody who can reach the LAN.
        await anyio.sleep(1)
        return _page(
            request, "login.html",
            {"username": name, "refusal": errors.login_failed().text},
            status_code=errors.login_failed().http_status,
        )

    sid, _csrf = await run_in_threadpool(
        auth.create_session, ctx.conn, row, ip, ctx.cfg.session_ttl_hours
    )
    audit.record(
        ctx.conn, row, audit.VIA_WEB, audit.LOGIN, subject=str(row["username"]), detail={"ip": ip}
    )
    response = RedirectResponse("/", status_code=SEE_OTHER)
    response.set_cookie(
        auth.SESSION_COOKIE, sid,
        max_age=ctx.cfg.session_ttl_hours * 3600,
        httponly=True,      # a script cannot read it, so an XSS cannot walk off with the session
        samesite="lax",     # it does not travel on a cross-site POST at all; CSRF is the second lock
        path="/",
        # NO Secure flag, and this is a decision rather than an oversight. This server is meant to
        # be run on a team's own network over plain HTTP — that is what the runbook describes and
        # what the deployment templates do. A Secure cookie is never sent over http://, so setting
        # it here would mean nobody could sign in at all. Behind a TLS terminator, turn it on.
        secure=False,
    )
    return response


@router.post("/logout", dependencies=WRITES)
def logout(
    request: Request, principal: Principal = Depends(auth.current_principal)
) -> Response:
    ctx = ctx_of(request)
    session = getattr(request.state, "session", None)
    if session is not None:
        auth.end_session(ctx.conn, str(session["id"]))
    audit.record(ctx.conn, principal, principal.via, audit.LOGOUT, subject=principal.username)
    response = RedirectResponse("/login", status_code=SEE_OTHER)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


@router.get("/")
def home(request: Request) -> Response:
    """Where a signed-in person lands: a manager on the team, everybody else on their own week."""
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    return RedirectResponse("/dashboard" if p.is_manager else "/me", status_code=SEE_OTHER)


# --- the manager's pages -----------------------------------------------------------------------------
#
# Four pages, and every one of them is `services.py` rendered. What is decided HERE is only what a
# browser needs and a JSON client does not: which template, where a form goes back to, and what a
# refusal looks like when the person is standing in front of the thing they just tried to change.
#
# That last one is the only real difference from the API. A refusal on an admin form is rendered
# BACK ONTO THE PAGE, at the refusal's own status, with the sentence from errors.py at the top —
# rather than as a page of its own with nothing on it. A manager who was told "that name is taken"
# is one keystroke from trying another, and a full-page error would have taken away the list they
# were reading and the form they had half filled in. The sentence is not edited, shortened or
# explained; only its surroundings differ.
#
# Anonymous is redirected to /login like every other page here. A reporter is REFUSED — with
# `errors.not_a_manager`, from the service itself, so the same call refuses them over the API and
# in an MCP tool — and never redirected somewhere friendlier: being sent to your own week when you
# asked for the team page would leave somebody wondering whether they misread the address.


@router.get("/dashboard")
def dashboard(request: Request) -> Response:
    """The team, as facts about files: who has filed this week, the gaps, the reopens, the strays.

    Nothing on it is a verdict. There is no "late", no threshold and no colour that means somebody
    is in trouble — the tool does not judge a week and neither does the page about it.
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    return _dashboard(request, p)


@router.post("/admin/reopen", dependencies=WRITES)
def reopen(
    request: Request,
    username: str = Form(default=""),
    iso: str = Form(default=""),
    note: str = Form(default=""),
    principal: Principal = Depends(auth.require_manager),
) -> Response:
    """Law 7's one sanctioned exception, from the dashboard. A manager reopens; the OWNER writes."""
    try:
        services.reopen(ctx_of(request), principal, username.strip(), iso.strip(), note.strip())
    except errors.WrError as exc:
        return _dashboard(request, principal, refusal=exc.text, status_code=exc.http_status)
    return RedirectResponse("/dashboard", status_code=SEE_OTHER)


@router.post("/admin/backup", dependencies=WRITES)
def take_backup(
    request: Request, principal: Principal = Depends(auth.require_manager)
) -> Response:
    """The nightly timer's operation, from a button, for the manager standing in front of it.

    A backup is the one piece of operations a team without a sysadmin still has to do, and telling
    them to open a terminal is how it stops being done. The button runs exactly what the timer
    runs, through the same function, and says what happened on the page it came from.

    `run_in_threadpool` because all of it blocks — a bundle, a database copy, and a git push over
    the network — and this handler must not sit on the event loop for the length of a push.
    """
    ctx = ctx_of(request)
    try:
        made = services.backup(ctx, principal)
    except errors.WrError as exc:
        return _dashboard(request, principal, refusal=exc.text, status_code=exc.http_status)
    return _dashboard(request, principal, backup=made)


@router.post("/admin/relock", dependencies=WRITES)
def relock(
    request: Request,
    username: str = Form(default=""),
    iso: str = Form(default=""),
    principal: Principal = Depends(auth.require_manager),
) -> Response:
    try:
        services.relock(ctx_of(request), principal, username.strip(), iso.strip())
    except errors.WrError as exc:
        return _dashboard(request, principal, refusal=exc.text, status_code=exc.http_status)
    return RedirectResponse("/dashboard", status_code=SEE_OTHER)


def _dashboard(
    request: Request,
    principal: Principal,
    refusal: str = "",
    status_code: int = 200,
    backup: dict[str, Any] | None = None,
) -> Response:
    ctx = ctx_of(request)
    me = services.get_me(ctx, principal)
    return _page(request, "dashboard.html", _base(request, me) | {
        "here": "dashboard",
        "board": services.submission_board(ctx, principal),
        "people": [p for p in me["visible"] if p["is_active"]],
        "refusal": refusal,
        # What a backup this request just took did, or None on an ordinary page load. Kept apart
        # from `last_backup` below: one is "this is what just happened, at your request" and the
        # other is "this is when it last happened", and a page that showed one as the other would
        # be telling a manager their button worked when it was yesterday's timer.
        "backup": backup,
        "last_backup": services.last_backup(ctx, principal),
        "backup_remote": ctx.cfg.backup_remote,
    }, status_code=status_code)


# --- one week, everybody's ---------------------------------------------------------------------------


@router.get("/aggregate")
def aggregate_page(request: Request, week: str = "") -> Response:
    """The team's week, grouped by the domain heading exactly as it was typed.

    Two halves, and the seam is deliberate: `services.aggregate_html` returns the body out of a
    cache keyed by the week and by `weeks/`, and this renders the manager's bar around it. The bar
    carries the reader's name and their session's CSRF token, which is precisely what must never
    end up in a cache two managers share.

    `week` is empty for the default view — the newest week that has started. A week that does not
    exist is refused in week.py's own words; a week nobody filed is not refused at all, because
    "nobody filed 2026-W30" is a real answer and one of the more useful ones.
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    sections = services.aggregate_html(ctx, p, week.strip() or None).decode("utf-8")
    return _page(request, "aggregate.html", _base(request, services.get_me(ctx, p)) | {
        "here": "aggregate",
        "sections": sections,
    })


# --- accounts ------------------------------------------------------------------------------------------


@router.get("/admin/users")
def users_page(request: Request) -> Response:
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    return _users(request, p)


@router.post("/admin/users", dependencies=WRITES)
def create_user(
    request: Request,
    username: str = Form(default=""),
    display_name: str = Form(default=""),
    role: str = Form(default="reporter"),
    password: str = Form(default=""),
    principal: Principal = Depends(auth.require_manager),
) -> Response:
    """Make an account and show its password ONCE, on this response and nowhere else.

    No redirect afterwards, and that is the whole reason this renders: a 303 would drop the
    password, and keeping it somewhere to survive one would mean storing it.
    """
    try:
        made = services.create_user(
            ctx_of(request), principal, username.strip(),
            role=role, display_name=display_name.strip(), password=password.strip(),
        )
    except errors.WrError as exc:
        return _users(request, principal, refusal=exc.text, status_code=exc.http_status)
    return _users(request, principal, secret=str(made["password"]), secret_for=str(made["username"]))


@router.post("/admin/users/{who}/deactivate", dependencies=WRITES)
def deactivate_user(
    request: Request, who: str, principal: Principal = Depends(auth.require_manager)
) -> Response:
    try:
        services.deactivate_user(ctx_of(request), principal, who)
    except errors.WrError as exc:
        return _users(request, principal, refusal=exc.text, status_code=exc.http_status)
    return RedirectResponse("/admin/users", status_code=SEE_OTHER)


@router.post("/admin/users/{who}/reactivate", dependencies=WRITES)
def reactivate_user(
    request: Request, who: str, principal: Principal = Depends(auth.require_manager)
) -> Response:
    try:
        services.reactivate_user(ctx_of(request), principal, who)
    except errors.WrError as exc:
        return _users(request, principal, refusal=exc.text, status_code=exc.http_status)
    return RedirectResponse("/admin/users", status_code=SEE_OTHER)


@router.post("/admin/users/{who}/reset-password", dependencies=WRITES)
def reset_password(
    request: Request, who: str, principal: Principal = Depends(auth.require_manager)
) -> Response:
    """The same once-and-never-again as the tokens page, for the same reason: what is stored is a
    scrypt record, and there is nothing to show a second time."""
    try:
        done = services.reset_password(ctx_of(request), principal, who)
    except errors.WrError as exc:
        return _users(request, principal, refusal=exc.text, status_code=exc.http_status)
    return _users(request, principal, secret=str(done["password"]), secret_for=who)


def _users(
    request: Request,
    principal: Principal,
    refusal: str = "",
    secret: str = "",
    secret_for: str = "",
    status_code: int = 200,
) -> Response:
    ctx = ctx_of(request)
    return _page(request, "users.html", _base(request, services.get_me(ctx, principal)) | {
        "here": "users",
        "users": services.list_users(ctx, principal),
        "roles": list(auth.ROLES),
        "refusal": refusal,
        "secret": secret,
        "secret_for": secret_for,
    }, status_code=status_code)


# --- who may read whom -----------------------------------------------------------------------------------


@router.get("/admin/grants")
def grants_page(request: Request) -> Response:
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    return _grants(request, p)


@router.post("/admin/grants", dependencies=WRITES)
def grant(
    request: Request,
    viewer: str = Form(default=""),
    subject: str = Form(default=""),
    principal: Principal = Depends(auth.require_manager),
) -> Response:
    try:
        services.grant_view(ctx_of(request), principal, viewer.strip(), subject.strip())
    except errors.WrError as exc:
        return _grants(request, principal, refusal=exc.text, status_code=exc.http_status)
    return RedirectResponse("/admin/grants", status_code=SEE_OTHER)


@router.post("/admin/grants/revoke", dependencies=WRITES)
def revoke_grant(
    request: Request,
    viewer: str = Form(default=""),
    subject: str = Form(default=""),
    principal: Principal = Depends(auth.require_manager),
) -> Response:
    try:
        services.revoke_view(ctx_of(request), principal, viewer.strip(), subject.strip())
    except errors.WrError as exc:
        return _grants(request, principal, refusal=exc.text, status_code=exc.http_status)
    return RedirectResponse("/admin/grants", status_code=SEE_OTHER)


def _grants(
    request: Request, principal: Principal, refusal: str = "", status_code: int = 200
) -> Response:
    ctx = ctx_of(request)
    me = services.get_me(ctx, principal)
    return _page(request, "grants.html", _base(request, me) | {
        "here": "grants",
        # Everything, live and revoked, in one call: the page shows the live ones as a table and
        # keeps the rest in a details element, because a grant that was taken away is part of what
        # happened and the audit rows about it have to keep pointing at something.
        "grants": services.grants_list(ctx, principal, include_revoked=True),
        "people": [p for p in me["visible"] if p["is_active"]],
        "refusal": refusal,
    }, status_code=status_code)


# --- what this server did -------------------------------------------------------------------------------


@router.get("/audit")
def audit_page(
    request: Request,
    action: str = "",
    actor: str = "",
    subject: str = "",
    limit: int = services.AUDIT_PAGE,
    before: int | None = None,
) -> Response:
    """The audit table, filtered, newest first. Read-only — the table is append-only in SQLite
    itself, and there is nothing on this page that could change a row if it wanted to."""
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    page = services.audit_page(
        ctx, p, action=action, actor=actor, subject_contains=subject, limit=limit, before_id=before,
    )
    return _page(request, "audit.html", _base(request, services.get_me(ctx, p)) | {
        "here": "audit",
        "page": page,
        "query": _audit_query(page),
    })


def _audit_query(page: dict[str, Any]) -> str:
    """The current filter as a query string, for the "older" link to carry with it.

    Built here rather than in the template: a link that dropped the filter would take somebody from
    "everything hoa did" to "everything anybody did, from row 400", which looks like the filter
    silently stopped working.
    """
    parts = [
        f"{key}={quote_plus(str(page[key]))}"
        for key in ("action", "actor", "subject")
        if page[key]
    ]
    parts.append(f"limit={int(page['limit'])}")
    return "&".join(parts)


# --- your own week ----------------------------------------------------------------------------------


# The rail never shows more slots than this. Enough to see the shape of a quarter at a glance;
# the count of what came before is said in words beside it, never silently dropped.
RAIL_SLOTS = 14


def _rail(
    weeks: list[dict[str, Any]], current: str, *, own: bool, who: str = ""
) -> dict[str, Any] | None:
    """A person's record as a strip of week slots, from their first file to the current week.

    Presentation only — every fact in it is already on the page in words. A week with no file is
    an empty slot, because a gap is a fact this tool names, not something a strip closes up. The
    slots between two files come from the standard library's own ISO-week calendar
    (`date.fromisocalendar`, which knows a 53-week year), never from guessing; anything this
    cannot parse simply means no rail.
    """
    def monday(iso: str) -> date:
        return date.fromisocalendar(int(iso[:4]), int(iso[6:8]), 1)

    try:
        filed = {str(w["iso"]) for w in weeks}
        if not filed:
            return None
        start = min(monday(iso) for iso in filed)
        end = max(monday(current), *(monday(iso) for iso in filed))
    except (KeyError, TypeError, ValueError):
        return None

    total = (end - start).days // 7 + 1
    earlier = max(0, total - RAIL_SLOTS)
    day = start + timedelta(days=7 * earlier)

    slots: list[dict[str, Any]] = []
    prev_year: int | None = None
    while day <= end:
        year, week, _ = day.isocalendar()
        iso = f"{year}-W{week:02d}"
        has, now = iso in filed, iso == current
        cls = ("" if has else " gap") + (" now" if now else "")
        # The first chip and the first of each new year carry the year; the rest say W-only,
        # because fourteen repetitions of the same year is noise wearing a number.
        label = iso if prev_year != year else f"W{week:02d}"
        prev_year = year

        href: str | None = None
        blank = False
        if has:
            title = f"{iso} — open it in the editor" if own else f"{iso} — the file itself"
            href = f"/me/edit?iso={iso}" if own else f"/report/{who}/file/{iso}"
            blank = not own
        elif now:
            title = f"{iso} — this week, nothing filed yet"
            href = f"/me/edit?iso={iso}" if own else None
        else:
            title = f"{iso} — no file on record"
        slots.append({
            "iso": iso, "label": label, "cls": cls, "href": href, "blank": blank, "title": title,
        })
        day += timedelta(days=7)
    return {"slots": slots, "earlier": earlier}


@router.get("/me")
def my_page(request: Request) -> Response:
    """The toolbar and the report, or — for somebody with no weeks at all — the three choices.

    Onboarding is not a nicety. A person with no files has nothing to render, and week.py's own
    refusal ("no week files: looked for weeks/<who>-YYYY-Www.md — run: python3 week.py --new-week
    <who> --sample") names a command they do not have a terminal for.
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    me = services.get_me(ctx, p)
    listing = services.list_weeks(ctx, p, p.username)
    if not listing["weeks"]:
        return _page(request, "onboarding.html", _base(request, me))
    current = str(me["current_week"])
    return _page(request, "shell.html", _base(request, me) | {
        "here": "me",
        "who": p.username,
        "title": me["name"],
        "own": True,
        "current": current,
        "has_current": any(w["iso"] == current for w in listing["weeks"]),
        "weeks": listing["weeks"],
        "rail": _rail(listing["weeks"], current, own=True),
    })


@router.get("/u/{who}")
def colleague_page(request: Request, who: str) -> Response:
    """Somebody else's report, read-only. The same shell, without the buttons that write."""
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    if who == p.username:
        return RedirectResponse("/me", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    me = services.get_me(ctx, p)
    # The view gate, asked here so the shell is not drawn around a report this person may not read.
    # `/report/{who}` inside the frame asks it again — it is a URL of its own and is not protected
    # by the page that happens to embed it. The listing it returns is the rail's material too.
    listing = services.list_weeks(ctx, p, who)
    return _page(request, "shell.html", _base(request, me) | {
        "who": who,
        "title": _display_name(me, who),
        "own": False,
        "current": me["current_week"],
        "has_current": False,
        "weeks": listing["weeks"],
        "rail": _rail(listing["weeks"], str(me["current_week"]), own=False, who=who),
        # The way back for whoever is reading: a manager came from the team, everybody else from
        # their own week. Computed from the role, never from a Referer header — a bookmark has none.
        "back": (
            {"href": "/dashboard", "label": "Dashboard"} if p.is_manager
            else {"href": "/me", "label": "My week"}
        ),
    })


@router.get("/u")
def pick_colleague(request: Request, who: str = "") -> Response:
    """Where the colleague picker submits to. A GET form, so no script has to move the page."""
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    target = (who or "").strip()
    if not target or target == p.username:
        return RedirectResponse("/me", status_code=SEE_OTHER)
    return RedirectResponse(f"/u/{target}", status_code=SEE_OTHER)


# --- the report itself ------------------------------------------------------------------------------


@router.get("/report/{who}")
def report(
    request: Request,
    who: str,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
) -> Response:
    """week.py's page, byte for byte, out of the cache. What the iframe on /me and /u/{who} shows.

    The same function `/api/report/{who}` calls, with the same ETag, because they are the same
    page: a browser holding a cached copy and a script holding one must be told the same thing
    about whether it is still current.
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    try:
        return report_response(ctx_of(request), p, who, if_none_match)
    except errors.WrError as exc:
        # Inside a frame, and the frame is why this one is caught here rather than left to
        # `wr_error_handler`: a whole page with its own toolbar rendered inside somebody's toolbar
        # is two of everything. The sentence on its own is what belongs in a hole in a page.
        return _page(
            request, "message.html",
            {"me": None, "csrf": "", "bare": True, "code": exc.code, "sentence": exc.text},
            status_code=exc.http_status,
        )


@router.get("/report/{who}/file/{iso}")
def week_file(request: Request, who: str, iso: str) -> Response:
    """One week's file, exactly as it is on disk. BOM, CRLF and all.

    text/plain and not a download: the point of it is that anybody reading the page can see the
    RECORD the page was built from, in a browser tab, without a tool. It is the answer to "where
    does that sentence on the page come from".
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    _name, content = services.week_bytes(ctx_of(request), p, who, iso)
    return Response(content=content, media_type="text/plain; charset=utf-8")


@router.get("/me/email")
def my_email(request: Request) -> Response:
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    return _email(request, p, p.username)


@router.get("/u/{who}/email")
def colleague_email(request: Request, who: str) -> Response:
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    return _email(request, p, who)


def _email(request: Request, principal: Principal, who: str) -> Response:
    """The plain-text block that goes in the email. Never rewritten into something better — every
    line of it came out of the file, and that is the whole value of it. See AGENTS.md."""
    text = services.email_text(ctx_of(request), principal, who)
    return Response(content=text, media_type="text/plain; charset=utf-8")


@router.get("/me/history.zip")
def my_history(request: Request) -> Response:
    """Your weeks and the tool that reads them, as one file you can keep."""
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    name, data = services.history_zip(ctx_of(request), p, p.username)
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# --- writing this week -------------------------------------------------------------------------------


@router.post("/start-week", dependencies=WRITES)
def start_week(
    request: Request,
    sample: str = Form(default=""),
    iso: str = Form(default=""),
    principal: Principal = Depends(auth.current_principal),
) -> Response:
    """Make this week's form with week.py's own `--new-week`, then open the editor on it.

    `iso` is normally empty and means the current week. It is a field at all for the one case that
    is not: a week a manager has reopened, which `errors.locked` itself promises can be written
    late. Everything about whether that is allowed is decided in `services.create_week`.

    A week that already exists is not a failure to report as one: that file IS this week's draft
    (the playbook in AGENTS.md says so in as many words), so it opens the editor on it and carries
    week.py's refusal along as a sentence at the top.
    """
    ctx = ctx_of(request)
    target = iso.strip() or clock.current_iso(ctx.cfg)
    try:
        services.create_week(ctx, principal, principal.username, target, sample=bool(sample))
    except errors.WrError as exc:
        if exc.code != "create_exists":
            raise
        return RedirectResponse(
            f"/me/edit?iso={target}&flash={FLASH_EXISTS}", status_code=SEE_OTHER
        )
    return RedirectResponse(f"/me/edit?iso={target}", status_code=SEE_OTHER)


@router.get("/me/edit")
def edit(request: Request, iso: str = "", flash: str = "") -> Response:
    """The week file in a textarea, and nothing between the person and their own text.

    Monospace, `wrap="off"`, spellcheck off: this is a file with a grammar, not prose. What is in
    the box is the RAW text of the file — Jinja escapes it on the way out and the browser hands it
    back as it was — because the four line shapes week.py reads are the thing being edited, and an
    editor that showed a rendering of them would be a second grammar to learn.

    A locked week still opens. Reading is allowed, Preview is allowed, and the two buttons that
    write are disabled with `errors.locked`'s own sentence above them, which names the reopen.
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    me = services.get_me(ctx, p)
    target = iso.strip() or str(me["current_week"])
    rail = _rail(
        services.list_weeks(ctx, p, p.username)["weeks"], str(me["current_week"]), own=True
    )

    try:
        draft = services.read_draft(ctx, p, p.username, target)
    except errors.WrError as exc:
        if exc.code != "no_file":
            raise
        return _page(request, "edit.html", _base(request, me) | {
            "here": "me",
            "rail": rail,
            "who": p.username,
            "iso": target,
            "draft": None,
            "missing": exc.text,
            "state": clock.week_state(ctx.conn, ctx.cfg, p.username, target),
            "banner": "",
            "note": "",
            "bytes_note": "",
            "readonly": True,
        })

    state = str(draft["state"])
    locked = state == clock.LOCKED
    banner = ""
    if locked:
        banner = errors.locked(target, clock.sunday_of(target), file_exists=True).text
    elif flash == FLASH_EXISTS:
        banner = errors.create_exists(
            f"weeks/{draft['filename']}", str(draft["revision"])
        ).text

    # What week.py makes of the file AS IT IS ON DISK. Empty for every ordinary week; when it is
    # not, the box is NOT the file. `read_draft` decodes with errors="replace" so that a client is
    # handed text rather than an exception, and saving that text back would write U+FFFD over bytes
    # nobody can get again — a repair, made by this server, to somebody's record. So the box is
    # read-only and the sentence is week.py's own, which says where to fix it instead.
    unreadable = str(services.findings(ctx, p, p.username, target)["error"])
    readonly = locked or bool(unreadable)

    return _page(request, "edit.html", _base(request, me) | {
        "here": "me",
        "rail": rail,
        "who": p.username,
        "iso": target,
        "draft": draft,
        "missing": "",
        "state": state,
        "banner": banner,
        "unreadable": (
            errors.file_unreadable(str(draft["filename"]), unreadable).text if unreadable else ""
        ),
        "note": _when_it_locks(ctx, target, state),
        # Only on a page that can save, because it is a sentence about what a Save does here. On a
        # locked week and on a file week.py cannot read, the banner above has already said that
        # nothing will be written from this page — "Nothing here will save over it" and "a Save
        # from this page rewrites the file" on one screen is the page talking to itself. Reopen
        # the week and the line is there, because then the Save is.
        "bytes_note": "" if readonly else _what_the_file_carries(list(draft["carries"])),
        "readonly": readonly,
    })


def _when_it_locks(ctx: services.Ctx, iso: str, state: str) -> str:
    """The one line above the box that says how long this week can be written for.

    Not a refusal and not from errors.py: nothing is being refused. It is the fact that decides
    whether somebody finishes their report today or on Monday, and law 7 is the reason it is worth
    a line of its own.
    """
    if state == clock.REOPENED:
        return (
            f"{iso} was reopened by a manager. It ended on Sunday {clock.sunday_of(iso)} — saving "
            f"writes a past week, and the write is recorded with your name on it."
        )
    return f"This week locks Sunday {clock.sunday_of(iso)} 24:00 ({ctx.cfg.timezone})."


def _what_the_file_carries(marks: list[str]) -> str:
    """The line under it, for a file an editor on another machine re-saved. Empty for most weeks.

    Also not a refusal, and nothing is disabled BY it: the week is writable, Save works, and the
    box holds the same text it would hold anyway. What it says is the one change this page cannot
    avoid making, said BEFORE somebody makes it rather than only in the warning afterwards — a
    browser hands back decoded text, and a byte-order mark and a CRLF do not survive being decoded,
    typed at and posted.

    `services.name_artifacts` and not a second spelling of "BOM": the sentence the save answers
    with is built from the same vocabulary, so the page and the warning name the same two things.
    """
    if not marks:
        return ""
    return (
        f"This file carries {services.name_artifacts(marks)}. The box below is decoded text, so a "
        f"Save from this page rewrites the file as plain UTF-8 with \\n endings; the API stores "
        f"what it is sent byte for byte."
    )


# --- where did I write that -----------------------------------------------------------------------


@router.get("/search")
def search(request: Request, q: str = "", who: str = "") -> Response:
    """A literal substring across the week files this person may read. GET, and it writes nothing.

    A GET with the query in the address bar, so a search is a link somebody can send: a form that
    POSTed would give the same answer at a URL nobody can share, and reloading it would ask a
    browser whether to submit again. There is no CSRF token on it and there must not be, because
    nothing here changes anything.

    **The query travels verbatim.** `services.search_weeks` compares with `in` and nothing else, so
    a leading space, a trailing one and `MR !214` are all part of what was asked for. Stripping it
    here would search for something the person did not type. The one value that means "do not
    search" is the empty string — an unfilled form, which renders as an unfilled form.

    `who` is different and IS stripped: it is a username picked from a select, not a needle. Empty
    means everybody this person may read. A name typed by hand that they may not read is refused by
    the service, in the catalogue's own words, before a single file is opened.
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    me = services.get_me(ctx, p)
    target = who.strip()
    return _page(request, "search.html", _base(request, me) | {
        "here": "search",
        "q": q,
        "who": target,
        # None and not an empty result: "nobody has asked anything yet" and "nothing matched" are
        # two different pages, and a template that had to tell them apart from an empty list would
        # be guessing.
        "result": services.search_weeks(ctx, p, q, who=target or None) if q else None,
    })


# --- the manual, and the keys ------------------------------------------------------------------------


@router.get("/manual")
def manual(request: Request) -> Response:
    """The form's manual, as week.py would print it on THIS person's next form.

    Formatted by week.py itself, including the next free id — which is a fact about this person's
    weeks and the one line of the manual nobody could write down in advance.
    """
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    me = services.get_me(ctx, p)
    return _page(request, "manual.html", _base(request, me) | {
        "manual": services.manual(ctx, p, p.username, str(me["current_week"])),
    })


@router.get("/me/tokens")
def tokens_page(request: Request) -> Response:
    p = auth.optional_principal(request)
    if p is None:
        return RedirectResponse("/login", status_code=SEE_OTHER)
    ctx = ctx_of(request)
    return _tokens(request, services.get_me(ctx, p), services.list_tokens(ctx, p), "")


@router.post("/me/tokens", dependencies=WRITES)
def create_token(
    request: Request,
    name: str = Form(default=""),
    principal: Principal = Depends(auth.current_principal),
) -> Response:
    """Mint one, and show the secret ONCE — this response is the only place it will ever exist.

    No redirect afterwards, which is the whole reason this route renders instead of bouncing: a
    redirect would drop the secret, and storing it somewhere to survive one would mean storing it.
    """
    ctx = ctx_of(request)
    made = services.create_token(ctx, principal, name)
    return _tokens(
        request, services.get_me(ctx, principal), services.list_tokens(ctx, principal),
        str(made["secret"]),
    )


@router.post("/me/tokens/{token_id}/revoke", dependencies=WRITES)
def revoke_token(
    request: Request, token_id: int, principal: Principal = Depends(auth.current_principal)
) -> Response:
    services.revoke_token(ctx_of(request), principal, token_id)
    return RedirectResponse("/me/tokens", status_code=SEE_OTHER)


def _tokens(request: Request, me: dict[str, Any], rows: list[dict[str, Any]], secret: str) -> Response:
    return _page(request, "tokens.html", _base(request, me) | {"tokens": rows, "secret": secret})


# --- how a refusal reaches a browser -----------------------------------------------------------------


async def wr_error_handler(request: Request, exc: Exception) -> Response:
    """A refusal on a page is a sentence on a page; a refusal to a program is JSON.

    Content negotiation and nothing cleverer: a caller that said it accepts HTML gets the sentence
    in a document it can read, everybody else gets `errors.wr_error_handler` untouched. `/api` is
    always JSON whatever it accepts — the API's contract is that every answer is JSON, and a client
    that sent a browser's Accept header by accident must not get a different shape of answer.

    The sentence is the same one either way, at the same status. This function chooses a wrapper.
    """
    assert isinstance(exc, errors.WrError)
    accept = request.headers.get("accept") or ""
    if request.url.path.startswith("/api") or "text/html" not in accept:
        return await errors.wr_error_handler(request, exc)
    p = auth.optional_principal(request)
    me = None
    try:
        me = None if p is None else services.get_me(ctx_of(request), p)
    except Exception:
        # A refusal page that failed to draw its own toolbar still has to say what was refused.
        me = None
    return _page(
        request, "message.html",
        {"me": me, "csrf": _csrf(request), "code": exc.code, "sentence": exc.text},
        status_code=exc.http_status,
    )


# --- the small print ----------------------------------------------------------------------------------


def _page(
    request: Request, name: str, context: dict[str, Any], status_code: int = 200
) -> Response:
    return TEMPLATES.TemplateResponse(request, name, context, status_code=status_code)


def _base(request: Request, me: dict[str, Any]) -> dict[str, Any]:
    """What every signed-in page needs: who is looking, and the token their forms must carry."""
    return {"me": me, "csrf": _csrf(request)}


def _csrf(request: Request) -> str:
    """This session's CSRF token, or empty for a caller with no session (a bearer hitting a page).

    Empty is safe: `auth.require_csrf` exempts bearer callers, and a form rendered with an empty
    token cannot be submitted by a browser that has no session either.
    """
    session = getattr(request.state, "session", None)
    return "" if session is None else str(session["csrf"] or "")


def _display_name(me: dict[str, Any], who: str) -> str:
    """A colleague's display name out of the list we are already allowed to see, else the username."""
    for person in me["visible"]:
        if person["username"] == who:
            return str(person["display_name"] or person["username"])
    return who
