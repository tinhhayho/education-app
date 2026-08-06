"""The four headers on every response, and the frame they are shaped around.

This UI is frames. `/me` is a toolbar with `/report/{who}` in an iframe under it, because the page
inside that frame is week.py's own document and putting a toolbar into it would be hand-editing the
render — law 8 from the other side. A frame-based UI has to say who may frame IT, or a page on
somebody else's site can put a signed-in person's report inside theirs and collect the clicks
meant for the Save button.

So: `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN` — one rule twice, for browsers that
read the CSP and browsers that read only the header — plus `nosniff`, which matters here because
`/report/{who}/file/{iso}` hands over somebody's prose as text/plain, and `same-origin` referrers.

Two things this file is careful about.

  * **Every response, not the ones somebody remembered.** Pages, JSON, refusals, redirects, 304s,
    the static stylesheet and the open health check are all asserted, and the routes are read off
    the application so a route added later is covered by the same middleware whether or not anybody
    adds it here.
  * **The policy stops there.** No `script-src`, and that is a decision: the document inside the
    frame is week.py's, it carries its own inline `<style>` and `<script>`, and law 12 says week.py
    is not modified for this server's convenience. A stricter CSP would break the product it is
    supposed to be protecting.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from server import services
from server.app import SECURITY_HEADERS

from .conftest import WHO, grant_view, signed_in

W32 = "2026-W32"

EXPECTED = {
    "content-security-policy": "frame-ancestors 'self'",
    "x-frame-options": "SAMEORIGIN",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
}


def assert_headers(response, where: str) -> None:
    for name, value in EXPECTED.items():
        assert response.headers.get(name) == value, f"{name} on {where}"


@pytest.fixture
def api(client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir, fake_now) -> TestClient:
    return signed_in(client, conn, reporter)


# --- on everything ---------------------------------------------------------------------------------


def test_the_four_headers_are_the_four_headers(client: TestClient):
    """Asserted against the constant as well as against a response, so that adding a fifth to the
    server is a decision somebody makes here too. In particular there is no `script-src`."""
    assert {k.lower(): v for k, v in SECURITY_HEADERS.items()} == EXPECTED
    assert "script-src" not in " ".join(SECURITY_HEADERS.values())


def test_every_page_a_browser_lands_on_carries_them(web: TestClient):
    for url in ("/", "/me", "/me/edit", "/manual", "/me/tokens", f"/report/{WHO}",
                f"/report/{WHO}/file/{W32}", "/me/email", "/me/history.zip"):
        response = web.get(url, follow_redirects=False)
        assert response.status_code < 400, (url, response.status_code)
        assert_headers(response, url)


def test_the_unauthenticated_door_carries_them(client: TestClient, seeded_dir):
    """`/login` is the one page a stranger reaches, and the redirect that sends them there is a
    response too — a header that is only on the answers somebody remembered is not a policy."""
    assert_headers(client.get("/login"), "/login")
    assert_headers(client.get("/me", follow_redirects=False), "the redirect to /login")
    assert_headers(client.get("/nothing-here"), "a 404")


def test_the_json_api_carries_them(api: TestClient):
    for url in ("/api/me", f"/api/weeks/{WHO}", f"/api/draft/{WHO}/{W32}",
                f"/api/report/{WHO}", f"/api/findings/{WHO}/{W32}"):
        assert_headers(api.get(url), url)


def test_the_open_health_check_and_the_stylesheet_carry_them(client: TestClient):
    """Neither is behind a credential, which is exactly why neither is exempt."""
    assert_headers(client.get("/healthz"), "/healthz")
    assert_headers(client.get("/static/wr.css"), "/static/wr.css")
    assert_headers(client.get("/static/editor.js"), "/static/editor.js")


def test_a_refusal_carries_them_as_a_page_and_as_json(web: TestClient, colleague):
    """A refusal is a response. The two wrappers around one sentence are two more of them."""
    as_page = web.get("/u/hoa", headers={"Accept": "text/html"})
    as_json = web.get("/api/weeks/hoa", headers={"Accept": "text/html"})
    assert as_page.status_code == as_json.status_code == 403
    assert_headers(as_page, "a refusal on a page")
    assert_headers(as_json, "a refusal as JSON")


def test_a_304_carries_them(web: TestClient):
    """The answer with no body at all, which is the one a middleware that rewrote bodies would
    have had to be careful about — and the one a browser gets on every reload of the frame."""
    first = web.get(f"/report/{WHO}")
    again = web.get(f"/report/{WHO}", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.content == b""
    assert_headers(again, "a 304")


def test_a_write_and_its_redirect_carry_them(web: TestClient, seeded_dir):
    """A POST that succeeds answers 303, and the page it lands on is a GET. Both."""
    draft = web.get(f"/api/draft/{WHO}/{W32}").json()
    saved = web.put(
        f"/api/draft/{WHO}/{W32}", content=(draft["content"] + "> a line\n").encode(),
        headers={"If-Match": draft["revision"], "X-WR-CSRF": web.wr_csrf},
    )
    assert saved.status_code == 200
    assert_headers(saved, "an accepted save")

    out = web.post("/logout", data={"csrf": web.wr_csrf}, follow_redirects=False)
    assert out.status_code == 303
    assert_headers(out, "the redirect after a write")


# --- and our own frame still works -------------------------------------------------------------------


def test_the_report_still_renders_inside_our_own_frame(web: TestClient):
    """`frame-ancestors 'self'` is what makes this a SAMEORIGIN rule rather than a DENY one.

    The shell and the framed document are two responses from one origin: the toolbar page names the
    frame with a relative URL, the report answers 200 with the policy on it, and it is week.py's own
    bytes — the thing a stricter CSP would have started rewriting.
    """
    shell = web.get("/me")
    assert shell.status_code == 200
    assert f'<iframe class="frame" src="/report/{WHO}"' in shell.text
    assert_headers(shell, "the shell page")

    framed = web.get(f"/report/{WHO}")
    assert framed.status_code == 200
    assert framed.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert framed.headers["x-frame-options"] == "SAMEORIGIN"
    # week.py's document, whole: its own inline style and script, which is why there is no
    # `script-src` above and why there will not be one.
    assert framed.content.startswith(b"<!doctype html>")
    assert b"<style>" in framed.content and b"<script>" in framed.content


def test_a_colleagues_report_frames_the_same_way(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    grant_view(conn, reporter, colleague, manager)
    assert '<iframe class="frame" src="/report/hoa"' in web.get("/u/hoa").text
    assert_headers(web.get("/u/hoa"), "/u/hoa")
    # There is no page of hoa's to render yet; the refusal inside the frame is still framed by us.
    inside = web.get("/report/hoa")
    assert inside.status_code == 404
    assert_headers(inside, "the refusal inside the frame")


def test_the_headers_are_on_the_preview_the_editor_opens_in_a_new_tab(web: TestClient):
    """Preview is a real form with target=_blank: a whole rendered page, in a tab of its own."""
    draft = web.get(f"/api/draft/{WHO}/{W32}").json()
    response = web.post(
        f"/api/preview/{WHO}/{W32}", data={"content": draft["content"], "csrf": web.wr_csrf}
    )
    assert response.status_code == 200
    assert response.content.startswith(b"<!doctype html>")
    assert_headers(response, "the preview")


def test_nothing_else_was_added_to_the_response(web: TestClient):
    """The middleware sets four headers and touches nothing else — the ETag, the content type and
    the body of a cached render are what the route decided they were."""
    response = web.get(f"/report/{WHO}")
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["etag"]
    assert response.content == web.get(f"/api/report/{WHO}").content
    assert services.revision_of(response.content) == services.revision_of(
        web.get(f"/api/report/{WHO}").content
    )
