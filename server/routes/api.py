"""The JSON API. Thin on purpose: every rule in it lives in `services.py`.

A route here does four things and nothing else — identify the caller, take the request apart, call
one service function, and put the answer back together as HTTP. There is no week logic below,
because the web UI (P4) and the MCP tools (P7) call the same service functions and a rule that
lived in a route would apply to one of the three.

Two HTTP-only decisions are made here, and only because they are about HTTP:

  * **`If-Match` is required on a save**, and its absence is a 428 rather than a guess. Neither
    default is acceptable: "overwrite" loses somebody's text and "new" fails on every real save.
  * **A stale revision answers 412 here and 409 everywhere else.** Same sentence, same code in the
    body; `If-Match` failing is what 412 means, and a caller that never sent a precondition (the
    CLI, an MCP tool) would find it meaningless. `WrError.at` is the one line that does it.

Bodies that are a week file are read as RAW BYTES. Not a form field, not a JSON string: the server
stores what was uploaded, byte for byte, and a framework that decoded and re-encoded it on the way
in would have repaired a BOM before anything here could refuse to.

**Every write here is CSRF-checked**, by the route-level `WRITES` dependency and not by anything
inside a handler. The browser calls these endpoints — the editor saves with `fetch`, the Preview
button is a real form — so "the JSON API" and "the web UI" are not two doors with two rules. A
bearer caller is exempt inside `auth.require_csrf`, which is the one place that decision is made.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .. import auth, errors, services
from ..auth import Principal
from .common import ctx_of, report_response, unquote

router = APIRouter(prefix="/api", tags=["api"])

# On every route that changes something. See auth.require_csrf: it exempts bearer callers, so the
# CLI and the MCP tools are untouched and a browser cannot be made to write by another site's page.
WRITES = [Depends(auth.require_csrf)]


class CreateWeek(BaseModel):
    """`{"sample": true}` asks week.py for a FIRST week filled with an example."""

    sample: bool = False


class ReopenIn(BaseModel):
    username: str
    iso: str
    # A reopen is a hole in law 7 and the note is what makes it accountable. Empty is allowed —
    # refusing a manager over a text field would only teach them to type a full stop — but it is
    # asked for, it is stored, and it is in the audit row.
    note: str = Field(default="")


class RelockIn(BaseModel):
    username: str
    iso: str


class CreateUser(BaseModel):
    """A new account. An empty `password` means "generate one" — it comes back once, in the answer,
    and there is nowhere to ask for it a second time."""

    username: str
    role: str = Field(default="reporter")
    display_name: str = Field(default="")
    password: str = Field(default="")


class NewPassword(BaseModel):
    password: str = Field(default="")


class GrantIn(BaseModel):
    """`viewer` may read `subject`'s weeks. One direction, and never the other by implication."""

    viewer: str
    subject: str


# --- who am I ---------------------------------------------------------------------------------------


@router.get("/me", summary="Who you are, and whose weeks you can read")
def me(request: Request, principal: Principal = Depends(auth.current_principal)) -> dict[str, Any]:
    return services.get_me(ctx_of(request), principal)


# --- the weeks on record ------------------------------------------------------------------------------


@router.get("/weeks/{who}", summary="Every week this person has a file for")
def list_weeks(
    who: str, request: Request, principal: Principal = Depends(auth.current_principal)
) -> dict[str, Any]:
    return services.list_weeks(ctx_of(request), principal, who)


@router.post(
    "/weeks/{who}/{iso}", status_code=201, dependencies=WRITES, summary="Create this week's form"
)
def create_week(
    who: str,
    iso: str,
    request: Request,
    response: Response,
    body: CreateWeek | None = None,
    principal: Principal = Depends(auth.require_self),
) -> dict[str, Any]:
    """201 and the file's content. `week.py --new-week` is what actually writes the form.

    `body` is optional so that a bare POST means "the ordinary carry-forward" — the common case
    should not require a JSON document saying `{}`.
    """
    result = services.create_week(
        ctx_of(request), principal, who, iso, sample=bool(body and body.sample)
    )
    response.headers["ETag"] = f'"{result["revision"]}"'
    return result


# --- one week's text ------------------------------------------------------------------------------


@router.get("/draft/{who}/{iso}", summary="Read one week")
def get_draft(
    who: str,
    iso: str,
    request: Request,
    response: Response,
    principal: Principal = Depends(auth.current_principal),
) -> dict[str, Any]:
    result = services.read_draft(ctx_of(request), principal, who, iso)
    # The revision, as an ETag, so a client can hand it straight back as If-Match. It is the
    # SHA-256 of the file's bytes either way — the header is a second spelling of the field, not a
    # second source of truth.
    response.headers["ETag"] = f'"{result["revision"]}"'
    return result


@router.put("/draft/{who}/{iso}", dependencies=WRITES, summary="Save one week")
async def put_draft(
    who: str,
    iso: str,
    request: Request,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    principal: Principal = Depends(auth.require_self),
) -> dict[str, Any]:
    """The raw body is the file. What arrives is what is stored.

    `run_in_threadpool` because everything under this call is blocking — the write lock, git, a
    render — and it must not run on the event loop. FastAPI does that by itself for a `def`
    endpoint; this one has to be `async` to read the body as bytes, so it does it by hand.
    """
    if if_match is None:
        raise errors.if_match_required()
    content = await _capped_body(request)
    try:
        result = await run_in_threadpool(
            services.put_draft,
            ctx_of(request), principal, who, iso, content, unquote(if_match),
        )
    except errors.WrError as exc:
        # See the module docstring: over HTTP a failed precondition is a 412. The sentence and the
        # code are untouched.
        if exc.code == "revision_mismatch":
            raise exc.at(412) from exc
        raise
    response.headers["ETag"] = f'"{result["revision"]}"'
    return result


@router.post(
    "/preview/{who}/{iso}", response_class=Response, dependencies=WRITES,
    summary="The page this save would make",
)
async def preview(
    who: str, iso: str, request: Request, principal: Principal = Depends(auth.require_self)
) -> Response:
    content = await _draft_bytes(request)
    html = await run_in_threadpool(services.preview, ctx_of(request), principal, who, iso, content)
    return Response(content=html, media_type="text/html; charset=utf-8")


@router.post(
    "/validate/{who}/{iso}", dependencies=WRITES,
    summary="What week.py makes of a draft that has not been saved",
)
async def validate(
    who: str, iso: str, request: Request, principal: Principal = Depends(auth.require_self)
) -> dict[str, Any]:
    """Findings for the text in an editor. Nothing is written and nothing is stored.

    The editor's Validate button. `findings` below answers the same question about the SAVED file,
    which is not the question somebody typing has — and the only other way to ask it would be to
    save first and read the answer afterwards, which is a record made in order to check it.
    """
    content = await _draft_bytes(request)
    return await run_in_threadpool(
        services.validate_content, ctx_of(request), principal, who, iso, content
    )


@router.get("/findings/{who}/{iso}", summary="What week.py makes of the saved file")
def findings(
    who: str, iso: str, request: Request, principal: Principal = Depends(auth.current_principal)
) -> dict[str, Any]:
    return services.findings(ctx_of(request), principal, who, iso)


async def _capped_body(request: Request) -> bytes:
    """The request body, refused BEFORE it is in memory if it is bigger than a week may be.

    `await request.body()` reads the whole thing into a list and joins it, with no ceiling
    anywhere. The size limit lives in `services._check_bytes`, which cannot run until the bytes
    are already resident — so the check that exists to stop a 2 GB draft could only report one
    after paying for it, in a server that is one process by design and holds everybody's flock.

    Two gates, because there are two kinds of request. Anything a real client sends declares its
    `Content-Length`, and that is refused on the header alone, before a byte is read — which is
    also why the sentence keeps its exact figure. A chunked body declares nothing, so it is read
    in pieces and dropped the moment the total passes the limit.

    `services._check_bytes` still runs afterwards and is still the authority. This is the ceiling;
    that is the rule.
    """
    limit = ctx_of(request).cfg.max_draft_bytes
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            size = int(declared)
        except ValueError:
            size = -1
        if size > limit:
            raise errors.too_large(size, limit)

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise errors.too_large(None, limit)
        chunks.append(chunk)
    return b"".join(chunks)


async def _draft_bytes(request: Request) -> bytes:
    """The draft in this request: the raw body, or the `content` field if the body is a form.

    Two shapes because there are two callers and both of them are the browser. `fetch` sends the
    textarea as the body and that is what a save must be — byte for byte, BOM and all. The Preview
    button is a real `<form target=_blank>`, because opening a full page in a new tab is what a
    form does and building it in a script is not, and a form can only send fields.

    What a form sends is NOT byte-for-byte what the editor holds: HTML form submission normalises
    every line break to CRLF. That is acceptable here and nowhere else — a preview writes nothing,
    week.py reads CRLF, and the save path never goes through a form.
    """
    kind, _, _ = (request.headers.get("content-type") or "").partition(";")
    if kind.strip().lower() in auth.FORM_TYPES:
        form = await request.form()
        return str(form.get("content") or "").encode("utf-8")
    return await _capped_body(request)


# --- the page --------------------------------------------------------------------------------------


@router.get("/report/{who}", response_class=Response, summary="The rendered page")
def report(
    who: str,
    request: Request,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    principal: Principal = Depends(auth.current_principal),
) -> Response:
    """The same bytes `python3 week.py <who>` writes, out of the cache.

    `common.report_response` is the whole of it, and the web UI's `/report/{who}` calls the same
    function: the page in an iframe and the page an API client downloads are one answer with one
    ETag, or the two caches disagree about whether somebody's week has changed.
    """
    return report_response(ctx_of(request), principal, who, if_none_match)


@router.get("/report/{who}/email", response_class=Response, summary="The plain-text block to send")
def report_email(
    who: str, request: Request, principal: Principal = Depends(auth.current_principal)
) -> Response:
    """The whole week with no styling. Every line of it came out of the file, and that is the
    value of it — see the playbook in AGENTS.md. Nothing rewrites it into something better."""
    text = services.email_text(ctx_of(request), principal, who)
    return Response(content=text, media_type="text/plain; charset=utf-8")


# --- a manager's two buttons -----------------------------------------------------------------------


@router.post("/admin/reopen", dependencies=WRITES, summary="Open a past week for its owner to write")
def reopen(
    body: ReopenIn, request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    return services.reopen(ctx_of(request), principal, body.username, body.iso, body.note)


@router.post("/admin/relock", dependencies=WRITES, summary="Close a reopen; the week is a record again")
def relock(
    body: RelockIn, request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    return services.relock(ctx_of(request), principal, body.username, body.iso)


# --- the manager surface, as JSON --------------------------------------------------------------------
#
# The same service calls the pages in web.py make, through the same two gates — a manager, and a
# CSRF token on anything that changes something and arrived on a cookie. Here so that everything a
# manager can do in a browser can also be done by a script and (in P7) by an assistant, without a
# second implementation of any of it: what the page renders, this returns.


@router.get("/admin/dashboard", summary="The team, as facts about files")
def dashboard(
    request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    return services.submission_board(ctx_of(request), principal)


@router.get("/aggregate", summary="One week, everybody's, grouped by domain heading")
def aggregate(
    request: Request, week: str = "", principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    """The model the page is rendered from, as it is rendered — same call, same facts.

    Grouped by the heading EXACTLY as it was typed. Two spellings that differ only in case or
    spacing are two groups and a finding in `near_duplicates`; nothing here merges them. There is
    no effort total across people anywhere in this document, and no score of any kind.
    """
    return services.aggregate_model(ctx_of(request), principal, week.strip() or None)


@router.get("/admin/users", summary="Every account, active or not")
def list_users(
    request: Request, principal: Principal = Depends(auth.require_manager)
) -> list[dict[str, Any]]:
    return services.list_users(ctx_of(request), principal)


@router.post("/admin/users", status_code=201, dependencies=WRITES, summary="Create an account")
def create_user(
    body: CreateUser, request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    """201 and the account, with `password` in it ONCE. Nothing here can be asked for it again."""
    return services.create_user(
        ctx_of(request), principal, body.username,
        role=body.role, display_name=body.display_name, password=body.password,
    )


@router.post("/admin/users/{who}/deactivate", dependencies=WRITES, summary="Stop an account signing in")
def deactivate_user(
    who: str, request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    return services.deactivate_user(ctx_of(request), principal, who)


@router.post("/admin/users/{who}/reactivate", dependencies=WRITES, summary="Let it sign in again")
def reactivate_user(
    who: str, request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    return services.reactivate_user(ctx_of(request), principal, who)


@router.post(
    "/admin/users/{who}/reset-password", dependencies=WRITES,
    summary="A new password, and every session that account had open is closed",
)
def reset_password(
    who: str,
    request: Request,
    body: NewPassword | None = None,
    principal: Principal = Depends(auth.require_manager),
) -> dict[str, Any]:
    return services.reset_password(
        ctx_of(request), principal, who, password=(body.password if body else "")
    )


@router.get("/admin/grants", summary="Who may read whom")
def grants(
    request: Request,
    include_revoked: bool = False,
    principal: Principal = Depends(auth.require_manager),
) -> list[dict[str, Any]]:
    return services.grants_list(ctx_of(request), principal, include_revoked=include_revoked)


@router.post("/admin/grants", status_code=201, dependencies=WRITES, summary="Grant one view")
def grant(
    body: GrantIn, request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    """201 whether or not the grant was already live — see `services.grant_view`: a second click
    means what the first one meant, and `already` in the body is what tells them apart."""
    return services.grant_view(ctx_of(request), principal, body.viewer, body.subject)


@router.post("/admin/grants/revoke", dependencies=WRITES, summary="Take one view back")
def revoke_grant(
    body: GrantIn, request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    return services.revoke_view(ctx_of(request), principal, body.viewer, body.subject)


@router.post(
    "/admin/backup", dependencies=WRITES,
    summary="Write a git bundle of the history and a copy of the database into backups/",
)
def backup(
    request: Request, principal: Principal = Depends(auth.require_manager)
) -> dict[str, Any]:
    """The same operation `python -m server.cli backup` runs, through the same function.

    A POST because it produces two files and an audit row. It takes no lock and stops nothing: the
    server goes on serving while it runs, which is the whole reason the nightly timer can exist —
    see `services.take_backup` for why both halves are safe to take under load.
    """
    return services.backup(ctx_of(request), principal)


@router.get("/admin/audit", summary="What this server did, newest first")
def audit_page(
    request: Request,
    action: str = "",
    actor: str = "",
    subject: str = "",
    limit: int = services.AUDIT_PAGE,
    before: int | None = None,
    principal: Principal = Depends(auth.require_manager),
) -> dict[str, Any]:
    """Read-only, and there is no other kind: the table is append-only in the database itself."""
    return services.audit_page(
        ctx_of(request), principal,
        action=action, actor=actor, subject_contains=subject, limit=limit, before_id=before,
    )
