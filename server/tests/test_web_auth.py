"""The door: the cookie it hands out, the second it costs to get it wrong, and who is turned away.

Four things are settled here and nowhere else.

  * **The cookie is HttpOnly, SameSite=Lax and deliberately NOT Secure.** The first two are the
    defence; the third is a decision about where this server runs (a team's own network, over plain
    HTTP) and would silently stop anybody signing in if it were flipped by accident.
  * **A wrong password costs a second and says one thing.** Not a rate limiter and never claimed to
    be one — what it stops is the form being usable as a fast oracle by anybody who can reach the
    LAN. The audit row is written before the sleep, so the attempt is recorded whether or not the
    caller waits for the answer.
  * **A page asks a stranger to sign in; a write tells a program it is not signed in.** Both are
    consistent across the whole surface, and the surface is read off the application rather than
    typed out here — a page added later without a principal check fails these the day it appears.
  * **Signing out ends the session for the cookie that was in the browser**, not merely for the
    request that asked. The row goes, and the same cookie replayed afterwards is nobody.
"""
from __future__ import annotations

import inspect
import re
import sqlite3
import time
from html.parser import HTMLParser

import anyio
import httpx
from fastapi.testclient import TestClient
from starlette.routing import Route

from server import audit, auth, db, errors
from server.routes import web as webroutes

from .conftest import WEDNESDAY_W32, WHO, shown, sign_in_web

W32 = "2026-W32"


def cookie_parts(header: str) -> dict[str, str]:
    """`Set-Cookie` as a dict. A flag with no value maps to "" so `in` is the whole question."""
    out: dict[str, str] = {}
    for part in header.split(";"):
        name, _, value = part.strip().partition("=")
        out[name.lower()] = value
    return out


def walk(routes):
    """Every leaf route under `routes`, descending into the routers an app includes.

    `app.routes` holds a wrapper per included router rather than the routes themselves, so a
    one-level loop over it sees no page at all — and a test that read one would quietly assert
    nothing about an empty list.
    """
    for route in routes:
        # An included router is a wrapper holding the router it was built from; a Mount holds an
        # app that may or may not have routes of its own. Either way, what is wanted is the leaves.
        holder = getattr(route, "original_router", None) or route
        nested = getattr(holder, "routes", None)
        if nested:
            yield from walk(nested)
        else:
            yield route


def page_routes(app) -> list[str]:
    """Every GET a browser can ask for that is one of OUR pages, read off the application.

    Off the app and not off the OpenAPI schema, because the web router is
    `include_in_schema=False` — these pages are for people, not for a generated client. Filtered by
    the module the endpoint lives in, so `/static`, `/healthz` and the JSON API are out by
    construction and a page added to web.py later is in without anybody remembering to add it.
    """
    out = []
    for route in walk(app.routes):
        if not isinstance(route, Route) or "GET" not in (route.methods or set()):
            continue
        if getattr(route.endpoint, "__module__", "") != webroutes.__name__:
            continue
        out.append(route.path.replace("{who}", WHO).replace("{iso}", W32))
    return sorted(set(out))


# --- the cookie ---------------------------------------------------------------------------------


def test_the_session_cookie_is_httponly_lax_and_not_secure(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir
):
    """A script cannot read it, a cross-site POST does not carry it, and plain HTTP does.

    `Secure` is absent on purpose and the comment in web.py says so: this server is meant to run on
    a team's own network over http://, where a Secure cookie is never sent at all and nobody could
    sign in. Behind a TLS terminator it goes on — and this test is what makes that a decision
    somebody has to make rather than a default nobody noticed.
    """
    response = client.post(
        "/login", data={"username": WHO, "password": "nora-password"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    parts = cookie_parts(response.headers["set-cookie"])
    assert "httponly" in parts
    assert parts["samesite"].lower() == "lax"
    assert parts["path"] == "/"
    assert parts["max-age"] == str(168 * 3600)  # the seven-day default, in seconds
    assert "secure" not in parts

    # The value is a session that exists, and it is the one this login opened.
    sid = parts[auth.SESSION_COOKIE]
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    assert row is not None
    assert int(row["user_id"]) == int(reporter["id"])
    # And its CSRF token is a second secret, not the session id under another name.
    assert str(row["csrf"]) != sid


def test_the_cookie_alone_is_enough_to_read_a_page(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir, fake_now
):
    """No Authorization header anywhere: the browser door is the cookie and nothing else."""
    fake_now(WEDNESDAY_W32)
    client.post("/login", data={"username": WHO, "password": "nora-password"})
    assert "authorization" not in {k.lower() for k in client.headers}
    assert client.get("/me").status_code == 200
    assert client.get("/api/me").json()["via"] == "web"


# --- getting it wrong ---------------------------------------------------------------------------


def test_a_wrong_password_costs_a_second_says_one_line_and_is_recorded(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir
):
    """One English sentence, one audit row, one second — and no session.

    The second is the whole of the rate limiting there is, and it is deliberately not called one.
    It is what stops this form being a fast oracle for whether a name exists here.
    """
    started = time.monotonic()
    response = client.post("/login", data={"username": WHO, "password": "not it"})
    elapsed = time.monotonic() - started

    assert response.status_code == 401
    assert elapsed >= 1.0, f"the refusal came back in {elapsed:.3f}s"

    # ONE alert on the page, and it is errors.py's sentence whole. Not a second line underneath it
    # explaining which half was wrong — that sentence exists precisely so there is no second line.
    alerts = re.findall(r'<p class="bad" role="alert">(.*?)</p>', shown(response), re.S)
    assert alerts == [errors.login_failed().text]

    row = conn.execute(
        "SELECT * FROM audit WHERE action = ? ORDER BY id DESC", (audit.LOGIN_FAILED,)
    ).fetchone()
    assert (row["actor_name"], row["via"], row["subject"]) == (WHO, "web", WHO)
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    assert auth.SESSION_COOKIE not in response.cookies


def test_the_form_comes_back_with_the_name_but_never_the_password(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir
):
    """Typing the name again is a chore; a password echoed into HTML is a password in a cache."""
    response = client.post("/login", data={"username": WHO, "password": "hunter2"})
    assert f'value="{WHO}"' in response.text
    assert "hunter2" not in response.text


# --- signing out --------------------------------------------------------------------------------


def test_signing_out_ends_the_session_for_the_cookie_that_was_in_the_browser(
    web: TestClient, conn: sqlite3.Connection
):
    """Not just for this request. The row goes, so the same cookie replayed later is nobody."""
    sid = web.cookies.get(auth.SESSION_COOKIE)
    assert sid

    response = web.post("/logout", data={"csrf": web.wr_csrf}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert cookie_parts(response.headers["set-cookie"])[auth.SESSION_COOKIE] in ("", '""')

    assert conn.execute("SELECT count(*) FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == 0
    # The cookie put back by hand — which is exactly what a stolen one is — no longer signs in.
    web.cookies.set(auth.SESSION_COOKIE, sid)
    assert web.get("/me", follow_redirects=False).headers["location"] == "/login"


def test_an_expired_session_is_a_stranger_and_the_row_is_swept(
    web: TestClient, conn: sqlite3.Connection
):
    """A cookie outliving its row is the ordinary case a week from now, and it must read as
    signed out rather than as an error somebody has to interpret."""
    sid = web.cookies.get(auth.SESSION_COOKIE)
    with db.writing(conn):
        conn.execute(
            "UPDATE sessions SET expires_at = ? WHERE id = ?", ("2020-01-01T00:00:00Z", sid)
        )

    assert web.get("/me", follow_redirects=False).headers["location"] == "/login"
    assert conn.execute("SELECT count(*) FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == 0


def test_a_deactivated_account_cannot_go_on_using_a_live_cookie(
    web: TestClient, conn: sqlite3.Connection, reporter
):
    """"Cannot sign in any more" that left a cookie working for another six days is not what
    anybody who clicked it meant."""
    auth.set_active(conn, int(reporter["id"]), False)
    assert web.get("/me", follow_redirects=False).headers["location"] == "/login"
    assert web.post(
        "/login", data={"username": WHO, "password": "nora-password"}
    ).status_code == 401


# --- where each role lands ----------------------------------------------------------------------


def test_the_front_door_sends_each_role_where_their_work_is(
    web: TestClient, conn: sqlite3.Connection, manager
):
    assert web.get("/", follow_redirects=False).headers["location"] == "/me"

    web.cookies.clear()
    sign_in_web(web, conn, manager)
    assert web.get("/", follow_redirects=False).headers["location"] == "/dashboard"


def test_a_manager_lands_on_a_page_and_not_on_a_404(
    web: TestClient, conn: sqlite3.Connection, manager
):
    """The page a manager's own sign-in redirects to. A 404 there reads as a broken install, and
    the first thing anybody does about that is start looking for what they configured wrong."""
    web.cookies.clear()
    sign_in_web(web, conn, manager)
    response = web.get("/dashboard")
    assert response.status_code == 200
    # It is a real page of ours: the toolbar, and the way back to their own week.
    assert '<header class="bar">' in response.text
    assert '<a class="btn" href="/me">My report</a>' in response.text


# --- who is turned away -------------------------------------------------------------------------


def test_every_page_asks_a_stranger_to_sign_in_rather_than_answering_json(
    client: TestClient, seeded_dir
):
    """Every page of ours, read off the application. A browser that is not signed in is sent to
    the form; it is never handed a JSON body it cannot use.

    `/login` is the one exception and it is the page being redirected TO.
    """
    pages = page_routes(client.app)
    # /login, /, /dashboard, /manual, /me, /me/edit, /me/email, /me/history.zip, /me/tokens,
    # /report/{who}, /report/{who}/file/{iso}, /search, /u, /u/{who}, /u/{who}/email — and the
    # manager's four: /admin/users, /admin/grants, /audit, /aggregate.
    assert len(pages) == 19, pages
    assert "/me" in pages and "/me/history.zip" in pages and f"/report/{WHO}" in pages
    # A manager's page is still a page: a stranger is sent to sign in, not refused as a non-manager,
    # because nobody has said yet who they are.
    assert "/aggregate" in pages

    for url in pages:
        response = client.get(url, follow_redirects=False)
        if url == "/login":
            assert response.status_code == 200, url
            continue
        assert response.status_code == 303, (url, response.status_code)
        assert response.headers["location"] == "/login", url
        assert not response.content, url


def test_every_me_page_is_closed_to_a_stranger_including_the_ones_that_are_not_html(
    client: TestClient, seeded_dir
):
    """The zip and the email text are downloads, not pages, and are asked the same question."""
    for url in ("/me", "/me/edit", "/me/tokens", "/me/email", "/me/history.zip"):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 303, url
        assert response.headers["location"] == "/login", url


def test_a_write_by_a_stranger_is_told_it_is_not_signed_in(client: TestClient, seeded_dir):
    """A POST is not a page and does not get a redirect: there is nothing to come back to, and a
    303 to a form would look to a script like the write succeeded.

    401, and the sentence names both doors — the caller might be a browser with an expired cookie
    or a script whose token was revoked, and neither knows about the other.
    """
    for url, body in (
        ("/logout", {}),
        ("/start-week", {}),
        ("/me/tokens", {"name": "x"}),
        ("/me/tokens/1/revoke", {}),
    ):
        response = client.post(url, data=body)
        assert response.status_code == 401, url
        assert response.json() == {
            "error": "not_authenticated", "message": errors.not_authenticated().text
        }, url


def test_the_sign_in_page_sends_a_signed_in_person_home_instead_of_asking_again(web: TestClient):
    assert web.get("/login", follow_redirects=False).headers["location"] == "/"


# --- what a name is allowed to do -------------------------------------------------------------------


def test_a_name_typed_at_the_form_cannot_get_out_of_the_attribute_it_is_echoed_into(
    client: TestClient, reporter, seeded_dir
):
    """The username comes back so nobody has to type it twice, and it is a string somebody chose.

    Asserted through a parser, because the substring test is the trap here: un-escaping the page
    and then searching it for `onfocus=` finds the string that was typed whether or not it ever
    became an attribute. What matters is what a browser makes of the tag, so the tag is parsed and
    its attributes are counted.
    """
    typed = '" autofocus onfocus="alert(1)'
    response = client.post("/login", data={"username": typed, "password": "x"})

    fields = [attrs for tag, attrs in _inputs(response.text) if attrs.get("id") == "username"]
    assert len(fields) == 1
    assert fields[0]["value"] == typed   # the whole hostile string, as one value
    assert "onfocus" not in fields[0]


def _inputs(page: str) -> list[tuple[str, dict[str, str]]]:
    """Every start tag on a page, with its attributes as a browser would read them."""
    found: list[tuple[str, dict[str, str]]] = []

    class Reader(HTMLParser):
        def handle_starttag(self, tag, attrs):
            found.append((tag, {k: (v or "") for k, v in attrs}))

    reader = Reader(convert_charrefs=True)
    reader.feed(page)
    reader.close()
    return found


def test_a_display_name_is_text_on_every_page_that_shows_it(
    client: TestClient, conn: sqlite3.Connection, seeded_dir, fake_now
):
    """A display name is typed by a manager at the CLI and lands in the toolbar of every page."""
    fake_now(WEDNESDAY_W32)
    user = auth.create_user(
        conn, "evil", "evil-password", display_name='<script>alert(1)</script>'
    )
    sign_in_web(client, conn, user)
    for url in ("/me", "/manual", "/me/tokens"):
        page = client.get(url)
        assert page.status_code == 200, url
        assert "<script>alert(1)</script>" not in page.text, url
        assert "&lt;script&gt;" in page.text, url


def test_the_colleague_picker_cannot_be_made_to_write_a_header(web: TestClient):
    """`/u?who=` puts what it was given into a Location. A name with a newline in it would be two
    headers if it travelled unencoded, and the second one would be somebody else's."""
    response = web.get("/u?who=x%0d%0aX-Evil:%20yes", follow_redirects=False)
    assert response.status_code == 303
    assert "x-evil" not in {k.lower() for k in response.headers}
    assert "\r" not in response.headers["location"]
    assert "\n" not in response.headers["location"]
    # And it stays on this origin: a name is a path segment, never a host.
    assert response.headers["location"].startswith("/u/")
    assert not response.headers["location"].startswith("//")


# --- the second it costs must cost the SERVER nothing -----------------------------------------------


def test_wrong_passwords_in_flight_do_not_queue_every_other_request(app, cfg):
    """The deliberate second on a failed login must not hold a worker thread while it passes.

    This is the shape of the bug it exists to prevent. Every other route in this server runs on
    anyio's default threadpool — sync handlers directly, async ones by handing off — and that pool
    has 40 tokens. When `login` was a sync `def`, its `time.sleep(1)` held one of them for the
    whole second, so forty concurrent wrong passwords, which need no account and no cookie, queued
    every request in the process behind them. `/healthz` is the one that shows it: the container's
    healthcheck reads it, and a server that answers nothing looks dead rather than busy.

    Measured with the limiter turned down to 2 instead of the deployed 40, so three attackers
    saturate it and the test costs one second rather than forty. The constant is the only thing
    scaled; the arithmetic from 2 to 40 is arithmetic.
    """
    async def scenario() -> tuple[float, int]:
        limiter = anyio.to_thread.current_default_thread_limiter()
        was = limiter.total_tokens
        limiter.total_tokens = 2
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                async with app.router.lifespan_context(app):
                    async def wrong() -> None:
                        await c.post("/login", data={"username": "nobody", "password": "no"})

                    async with anyio.create_task_group() as tg:
                        for _ in range(3):
                            tg.start_soon(wrong)
                        # Long enough that all three are certainly inside their second.
                        await anyio.sleep(0.25)
                        start = time.perf_counter()
                        health = await c.get("/healthz")
                        return time.perf_counter() - start, health.status_code
        finally:
            limiter.total_tokens = was

    elapsed, status = anyio.run(scenario)
    assert status == 200
    # It costs milliseconds when the pool is free. Half a second is far below the ~0.9s this
    # measured before the fix and far above anything a healthy answer takes.
    assert elapsed < 0.5, f"/healthz queued for {elapsed:.3f}s behind three wrong passwords"


def test_the_login_handler_is_the_kind_that_holds_no_thread():
    """The property above, asserted structurally as well, because the timing test can only fail
    once the damage is already possible and this one fails the moment somebody writes `def`."""
    assert inspect.iscoroutinefunction(webroutes.login), (
        "POST /login must be async: a sync handler puts its deliberate second on a worker thread, "
        "and every route in this server draws on the same pool of forty"
    )


# --- a sign-in another site submitted ---------------------------------------------------------------


def test_a_sign_in_posted_by_another_site_is_refused_before_the_password_is_looked_at(
    client: TestClient, conn: sqlite3.Connection, reporter
):
    """Login CSRF, and it is not the harmless kind.

    A hostile page auto-submits the ATTACKER's credentials to this server. The victim's browser
    quietly swaps sessions, and the week they write next goes into the attacker's file under the
    attacker's name — the report is stolen at the moment it is typed. `POST /login` is the one
    write that cannot carry a CSRF token, because a token belongs to a session and there is not one
    yet, so the defence is the `Origin` header a browser attaches by itself.
    """
    response = client.post(
        "/login",
        data={"username": WHO, "password": "nora-password"},
        headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403
    assert errors.cross_site_login().text in shown(response)
    assert auth.SESSION_COOKIE not in response.cookies
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    # And the password was never checked: no login row of any kind was written.
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action IN ('login', 'login_failed')"
    ).fetchone()[0] == 0


def test_the_servers_own_sign_in_page_still_works(client: TestClient, conn: sqlite3.Connection, reporter):
    """The same header, saying this origin. This is the ordinary browser case and it must pass."""
    response = client.post(
        "/login",
        data={"username": WHO, "password": "nora-password"},
        headers={"Origin": "http://testserver", "Host": "testserver"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1


def test_a_request_with_no_origin_at_all_is_allowed(client: TestClient, reporter):
    """Not a hole. Browsers send `Origin` on every POST, so a request without one did not come from
    a page — and CSRF is an attack that needs a page. curl, a provisioning script and this test
    suite have no origin to state."""
    assert client.post(
        "/login", data={"username": WHO, "password": "nora-password"}, follow_redirects=False
    ).status_code == 303


def test_an_origin_of_null_is_not_treated_as_matching(client: TestClient, conn, reporter):
    """A sandboxed iframe sends `Origin: null`. It has no netloc, and nothing must compare equal to
    it — least of all an empty Host."""
    response = client.post(
        "/login",
        data={"username": WHO, "password": "nora-password"},
        headers={"Origin": "null"},
    )
    assert response.status_code == 403
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
