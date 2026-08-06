"""The CSRF rule, asked of every write this server has.

One question, and it is not "is there a credential". A session cookie is ambient authority: the
browser attaches it to any request another site can cause it to make, including a form POST from a
page nobody here wrote. A bearer token is not — it only travels when the caller put it there. So
the rule is about the DOOR the principal came through, and the tests below are the shape of that:

  * a browser write with no token, or the wrong one, is refused with one sentence;
  * the same write with the token, in the header or in the form field, goes through;
  * a bearer write is never asked for a token at all, on any route;
  * and the list of routes this holds for is read off the application, so a write added later
    without the dependency fails here the day it appears.
"""
from __future__ import annotations

import re
import sqlite3

from fastapi.testclient import TestClient
from starlette.routing import Route

from server import auth, errors, services, weekfs
from server.routes import web as webroutes

from .conftest import WEDNESDAY_W32, WHO, shown, sign_in_web, signed_in

W28, W32 = "2026-W28", "2026-W32"

CSRF_TEXT = (
    "This request needs the session's CSRF token. Forms send it as a hidden field; scripts send "
    "the X-WR-CSRF header. Reload the page and try again."
)


def api_writes(app) -> list[tuple[str, str]]:
    """Every state-changing route under /api, read off the application's own schema.

    Not a list typed out here: the point of this file is that a write cannot be added without an
    answer to "what stops another site's page from making it", so it has to see routes nobody
    remembered to add to a list.
    """
    calls = []
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/api"):
            continue
        url = path.replace("{who}", WHO).replace("{iso}", W32)
        for method in operations:
            if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
                calls.append((method.upper(), url))
    return sorted(calls)


def web_writes(app) -> list[tuple[str, dict]]:
    """Every POST one of OUR PAGES makes, read off the application rather than typed out here.

    The web router is `include_in_schema=False`, so it is not in the OpenAPI document the helper
    above reads — which is why this one walks the routes instead. It has to be read off the app for
    the same reason: a page write added later must be covered by this file the day it appears, and
    a hand-written list is a list somebody forgets. This test used to name four of them by hand
    while its docstring said "every POST the pages themselves make".

    `/login` is the one exclusion and it is deliberate: there is no session yet, so there is no
    token to carry. What guards it is the `Origin` check — see `_refuse_cross_site` in web.py and
    the tests beside it in test_web_auth.py.
    """
    out = []
    for route in walk(app.routes):
        if not isinstance(route, Route) or "POST" not in (route.methods or set()):
            continue
        if getattr(route.endpoint, "__module__", "") != webroutes.__name__:
            continue
        if route.path == "/login":
            continue
        url = (route.path.replace("{who}", WHO).replace("{iso}", W32)
                         .replace("{token_id}", "1"))
        out.append(url)
    return [(url, {}) for url in sorted(set(out))]


def walk(routes):
    """Every leaf route, descending into the routers an app includes."""
    for route in routes:
        holder = getattr(route, "original_router", None) or route
        nested = getattr(holder, "routes", None)
        if nested:
            yield from walk(nested)
        else:
            yield route

# `web` — nora with a session cookie and no bearer header — is the conftest fixture.


# --- the rule ----------------------------------------------------------------------------------


def test_every_api_write_refuses_a_browser_that_sent_no_token(web: TestClient):
    calls = api_writes(web.app)
    # Thirteen: create a week, save a draft, preview, validate, reopen, relock — and the seven a
    # manager makes (create an account, deactivate, reactivate, reset a password, grant a view,
    # revoke one, take a backup). If this changes, a write was added, and the line below is the
    # reminder to check it carries the dependency.
    assert len(calls) == 13, calls
    for method, url in calls:
        response = web.request(method, url)
        assert response.status_code == 403, (method, url, response.text)
        assert response.json() == {"error": "csrf_missing", "message": CSRF_TEXT}, url


def test_a_wrong_token_is_the_same_refusal_as_no_token(web: TestClient):
    """No oracle. Telling "you sent nothing" apart from "you sent the wrong one" tells whoever is
    probing which half of the attack is working."""
    blank = web.post(f"/api/validate/{WHO}/{W32}", content=b"# x\n")
    wrong = web.post(
        f"/api/validate/{WHO}/{W32}", content=b"# x\n", headers={"X-WR-CSRF": "0" * 64}
    )
    assert blank.status_code == wrong.status_code == 403
    assert blank.json() == wrong.json() == {"error": "csrf_missing", "message": CSRF_TEXT}
    assert errors.csrf_missing().text == CSRF_TEXT


def test_another_sessions_token_is_not_this_sessions_token(
    web: TestClient, conn: sqlite3.Connection, manager
):
    """The token is per SESSION, not per server and not per user. A token from somebody else's
    live session is a token, and it is not this one."""
    _sid, other = auth.create_session(conn, manager, "127.0.0.1")
    response = web.post(
        f"/api/validate/{WHO}/{W32}", content=b"# x\n", headers={"X-WR-CSRF": other}
    )
    assert response.status_code == 403
    assert response.json()["error"] == "csrf_missing"


def test_the_header_lets_a_browser_write(web: TestClient):
    response = web.post(
        f"/api/validate/{WHO}/{W32}", content=b"# x\n", headers={"X-WR-CSRF": web.wr_csrf}
    )
    assert response.status_code == 200
    assert response.json()["who"] == WHO


def test_the_form_field_lets_a_browser_write(web: TestClient):
    """The Preview button is a real form and a form cannot set a header. Same token, other place."""
    response = web.post(
        f"/api/preview/{WHO}/{W32}",
        data={"csrf": web.wr_csrf, "content": "# nora\n\n## d\n\n### [T1] t\n- status: wip\n"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "<!doctype html>" in response.text[:40].lower()


def test_a_form_post_does_not_eat_the_body_a_handler_still_needs(web: TestClient):
    """The check reads the form to find the field, and the handler reads it again for the content.

    Worth its own test: Starlette's form parser consumes the request stream, so a check that
    parsed it carelessly would leave the handler with nothing to preview — and the failure would
    be a 500 on a route that was working a moment before.
    """
    response = web.post(
        f"/api/preview/{WHO}/{W32}",
        data={"csrf": web.wr_csrf, "content": "# nora\n\n## made-up\n\n### [T9] a task\n- status: wip\n"},
    )
    assert response.status_code == 200
    assert "made-up" in response.text and "a task" in response.text


def test_a_raw_body_still_arrives_byte_for_byte_when_the_header_was_used(
    web: TestClient, seeded_ctx: services.Ctx, nora
):
    """The other half of the same worry, on the route where it matters most: a save.

    The bytes that are stored are the bytes that were sent — the CSRF check must not have decoded
    or re-encoded anything on the way past. A BOM is the test for that, because it is exactly what
    a helpful framework removes.
    """
    content = "﻿# nora — 2026-W32\r\n\r\n## d\r\n\r\n### [T1] t\r\n- status: wip\r\n".encode()
    draft = web.get(f"/api/draft/{WHO}/{W32}").json()
    response = web.put(
        f"/api/draft/{WHO}/{W32}", content=content,
        headers={"If-Match": draft["revision"], "X-WR-CSRF": web.wr_csrf},
    )
    assert response.status_code == 200
    path = seeded_ctx.data_dir / "weeks" / f"{WHO}-{W32}.md"
    assert path.read_bytes() == content


def test_a_bearer_token_is_never_asked_for_a_csrf_token(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir, fake_now
):
    """The CLI, an MCP tool and every script: no ambient authority, so nothing to protect against.

    Every write, not one of them — this is the regression that would break the whole API if the
    dependency were ever written as "always require it".
    """
    fake_now(WEDNESDAY_W32)
    signed_in(client, conn, reporter)
    for method, url in api_writes(client.app):
        response = client.request(method, url)
        assert response.status_code != 403 or response.json()["error"] != "csrf_missing", url


def test_a_get_is_never_refused_for_a_missing_token(web: TestClient):
    """Reading changes nothing, and a page that could not be read without a token would be a page
    nobody could link to."""
    for url in (f"/api/draft/{WHO}/{W32}", f"/api/report/{WHO}", "/api/me", "/me", "/manual"):
        assert web.get(url).status_code == 200, url


def test_the_web_forms_are_closed_too(web: TestClient):
    """Not only /api. EVERY POST the pages themselves make carries the token — enumerated.

    A manager's writes are in here as well as a reporter's. `web` is a reporter, so several of
    these would be refused for the wrong reason if the token check were not first; that it always
    answers `csrf_missing` and never `not_a_manager` is itself the assertion that the CSRF
    dependency runs before the handler does anything.
    """
    calls = web_writes(web.app)
    assert len(calls) >= 10, f"only {len(calls)} page writes found; the walk is not finding them"
    for url, body in calls:
        response = web.post(url, data=body)
        assert response.status_code == 403, url
        assert response.json() == {"error": "csrf_missing", "message": CSRF_TEXT}, url


def test_every_page_with_a_form_on_it_carries_a_usable_token(
    web: TestClient, conn: sqlite3.Connection, manager
):
    """The other half of the rule, and the half that breaks quietly.

    A page that renders its forms without the token does not look broken — it looks fine until
    somebody presses the button, and then the answer is a 403 about a security measure they did
    nothing wrong to trigger. Every page is fetched, its token is read out of the HTML, and it is
    used, so a page that forgot to pass one fails here.

    Twice, because there are two kinds of page and they are drawn from different templates: the
    reporter's own, and the four a manager gets. Every one of them has at least a Sign out form on
    it, so "no token anywhere in the HTML" is the same bug on either.
    """
    for url in ("/me", "/me/edit", "/me/tokens", "/manual"):
        _carries_a_usable_token(web, web.wr_csrf, url)

    web.cookies.clear()
    boss_csrf = sign_in_web(web, conn, manager)
    for url in ("/dashboard", "/admin/users", "/admin/grants", "/audit"):
        _carries_a_usable_token(web, boss_csrf, url)


def _carries_a_usable_token(client: TestClient, csrf: str, url: str) -> None:
    page = client.get(url)
    assert page.status_code == 200, url
    found = re.findall(r'name="csrf" value="([0-9a-f]{64})"', page.text)
    assert found, f"{url} draws a form with no CSRF token in it"
    assert set(found) == {csrf}, url
    # And it is the token that actually opens the door. `/api/validate` for everybody: it is a
    # write by the CSRF rule (it is a POST) and it writes nothing at all, so the same call can be
    # made as anybody without leaving a mark.
    assert client.post(
        f"/api/validate/{client.get('/api/me').json()['username']}/{W32}",
        content=b"# x\n", headers={"X-WR-CSRF": found[0]},
    ).status_code == 200, url


def test_signing_in_needs_no_token_because_there_is_no_session_yet(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir
):
    """The one POST with no CSRF check, and it cannot have one: a token belongs to a session, and
    the request that creates the session is this one."""
    response = client.post(
        "/login", data={"username": WHO, "password": "nora-password"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert auth.SESSION_COOKIE in response.cookies


# --- the two writes that matter most, in full --------------------------------------------------
#
# `start-week` creates a file and `PUT /api/draft` writes one. Everything above establishes the
# rule over the whole surface; these two spell it out on the routes where breaking it would mean a
# hostile page could put a record in somebody's `weeks/` folder.


def test_creating_a_week_without_the_token_is_refused_in_both_spellings(
    web: TestClient, seeded_dir
):
    """The same sentence to a script and to a browser, and no week either way.

    The session is live and carries a token — `web.wr_csrf` is it — so what is being refused here
    is the request, not the sign-in.
    """
    (seeded_dir / "weeks" / f"{WHO}-{W32}.md").unlink()

    as_json = web.post("/start-week", data={})
    assert as_json.status_code == 403
    assert as_json.json() == {"error": "csrf_missing", "message": CSRF_TEXT}

    as_page = web.post("/start-week", data={}, headers={"Accept": "text/html"})
    assert as_page.status_code == 403
    assert as_page.headers["content-type"].startswith("text/html")
    assert CSRF_TEXT in shown(as_page)

    assert not (seeded_dir / "weeks" / f"{WHO}-{W32}.md").exists()


def test_a_wrong_token_on_a_save_says_exactly_what_no_token_says(
    web: TestClient, seeded_dir
):
    """No oracle on the route that writes, and nothing written by either attempt."""
    before = weekfs.manifest(seeded_dir)
    draft = web.get(f"/api/draft/{WHO}/{W32}").json()

    blank = web.put(
        f"/api/draft/{WHO}/{W32}", content=b"# overwritten\n",
        headers={"If-Match": draft["revision"]},
    )
    wrong = web.put(
        f"/api/draft/{WHO}/{W32}", content=b"# overwritten\n",
        headers={"If-Match": draft["revision"], "X-WR-CSRF": "0" * 64},
    )
    assert blank.status_code == wrong.status_code == 403
    assert blank.json() == wrong.json() == {"error": "csrf_missing", "message": CSRF_TEXT}
    assert weekfs.manifest(seeded_dir) == before


def test_the_form_field_creates_the_week_the_header_could_not_have(
    web: TestClient, seeded_dir, conn: sqlite3.Connection
):
    """A form cannot set a header, so the hidden field is the only token `/start-week` can carry."""
    (seeded_dir / "weeks" / f"{WHO}-{W32}.md").unlink()
    response = web.post(
        "/start-week", data={"csrf": web.wr_csrf}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/me/edit?iso={W32}"
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").is_file()


def test_a_multipart_form_carries_the_token_too(web: TestClient, seeded_dir):
    """The other content type a browser form can have. It is in `auth.FORM_TYPES`, so a form that
    ever gains a file field keeps working — and the check reads the field rather than assuming the
    body is urlencoded."""
    (seeded_dir / "weeks" / f"{WHO}-{W32}.md").unlink()
    response = web.post(
        "/start-week",
        data={"csrf": web.wr_csrf},
        files={"unused": ("note.txt", b"a field that makes this multipart")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/me/edit?iso={W32}"
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").is_file()


def test_a_bearer_save_carries_no_token_and_still_lands(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir, fake_now
):
    """The exemption, on the write it matters for: 200 and the bytes on disk, no CSRF anywhere.

    `!= csrf_missing` above proves the dependency lets a bearer through; this proves what is behind
    it still works, which is the thing the CLI and every MCP tool depend on.
    """
    fake_now(WEDNESDAY_W32)
    signed_in(client, conn, reporter)
    draft = client.get(f"/api/draft/{WHO}/{W32}").json()
    content = (draft["content"] + "> a line added over the API\n").encode()

    response = client.put(
        f"/api/draft/{WHO}/{W32}", content=content, headers={"If-Match": draft["revision"]}
    )
    assert response.status_code == 200, response.text
    assert auth.CSRF_HEADER not in response.request.headers
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == content


def test_one_persons_two_sessions_do_not_share_a_token(
    web: TestClient, conn: sqlite3.Connection, reporter
):
    """Per SESSION, not per user. Signing in on a second machine does not hand the first machine's
    page a token that still opens the door — the sessions are two credentials and so are their
    tokens."""
    _sid, second = auth.create_session(conn, reporter, "127.0.0.1")
    assert second != web.wr_csrf

    response = web.post(
        f"/api/validate/{WHO}/{W32}", content=b"# x\n", headers={"X-WR-CSRF": second}
    )
    assert response.status_code == 403
    assert response.json() == {"error": "csrf_missing", "message": CSRF_TEXT}
    # And this session's own token still works, so the refusal above was about the token and not
    # about the session having gone stale.
    assert web.post(
        f"/api/validate/{WHO}/{W28}", content=b"# x\n", headers={"X-WR-CSRF": web.wr_csrf}
    ).status_code == 200
