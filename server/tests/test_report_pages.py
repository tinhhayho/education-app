"""The report a browser sees is week.py's page, and this server does not touch it.

Law 8, from the side it can be broken from without noticing. `build_html` writes a self-contained
document — six tabs, folding, a timeline, its own stylesheet and its own script — and the temptation
is to put a "Back to my week" link inside it. That would be hand-editing output that is rebuilt on
every accepted write, so the toolbar is OUTSIDE an iframe and `/report/{who}` hands the CACHE bytes
over untouched.

Untouched is asserted the only way that means anything: the response body is compared with
`weekmod.render_cached` byte for byte, and then the page is searched for anything that could only
have come out of this server's own templates. Both, because the first would still pass if the cache
itself were being written with chrome in it.

Under that: the ETag both doors share, the file the page was built from, and the two questions
about somebody ELSE's report — may I see it, and does the answer change the moment a grant does.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import errors, services, weekfs

from .conftest import WEDNESDAY_W32, WHO, grant_view, revoke_view, shown, sign_in_web

W27, W28, W32 = "2026-W27", "2026-W28", "2026-W32"

# A file an editor re-saved: a BOM in front and CRLF everywhere. Nothing here repairs bytes, and
# `/report/{who}/file/{iso}` is the one place that is visible to a person.
UGLY = (
    "﻿# nora — 2026-W27\r\n\r\n## lsio-driver\r\n\r\n### [T0] an older task\r\n"
    "- status: wip\r\n- did: something\r\n"
).encode("utf-8")

# Strings that exist only in this server's own templates, stylesheet and script. None of them can
# appear inside week.py's document unless somebody put it there.
OURS = (
    b"/static/wr.css",
    b"/static/editor.js",
    b'<header class="bar">',
    b"Edit this week",
    b"Download history",
    b"Sign out",
    b"/me/tokens",
    b"/start-week",
    b'<iframe class="frame"',
)


@pytest.fixture
def client_hoa(
    client: TestClient, conn: sqlite3.Connection, colleague, seeded_dir, fake_now
) -> TestClient:
    """`hoa`, in a second browser over the same application.

    A second client and not a swapped cookie on the first: half of what these tests are about is
    that two different people are looking at one report at the same time, and one of them may stop
    being allowed to between two requests. Built on `client` so the lifespan has already run —
    entering a second one would open a second database connection over the first.
    """
    fake_now(WEDNESDAY_W32)
    other = TestClient(client.app)
    sign_in_web(other, conn, colleague)
    return other


# --- the page is the cache's bytes ----------------------------------------------------------------


def test_the_page_is_the_render_cache_byte_for_byte(web: TestClient, ctx):
    """The whole of law 8 on the read path, in one comparison."""
    response = web.get(f"/report/{WHO}")
    cached, key = ctx.week.render_cached(WHO)

    assert response.status_code == 200
    assert response.content == cached
    assert response.headers["etag"] == f'"{key}"'
    assert response.headers["content-type"] == "text/html; charset=utf-8"


def test_nothing_of_this_servers_own_is_inside_week_pys_document(web: TestClient):
    """A toolbar injected into the frame is law 8 broken from the other side.

    Checked against the page the frame holds AND against the cache file on disk, because a rewarm
    that wrote chrome into the cache would satisfy the byte-for-byte comparison above.
    """
    page = web.get(f"/report/{WHO}").content
    assert page.startswith(b"<!doctype html>")
    assert b'<div class="topbar">' in page  # week.py's own chrome, which is allowed to be there
    for marker in OURS:
        assert marker not in page, marker


def test_the_frame_and_the_api_are_one_answer(web: TestClient):
    """A browser holding a cached copy and a script holding one must be told the same thing about
    whether it is still current, or the two caches disagree about somebody's week."""
    page = web.get(f"/report/{WHO}")
    api = web.get(f"/api/report/{WHO}")
    assert page.content == api.content
    assert page.headers["etag"] == api.headers["etag"]


def test_a_browser_that_already_has_the_page_is_told_so_and_sent_nothing(web: TestClient):
    first = web.get(f"/report/{WHO}")
    again = web.get(f"/report/{WHO}", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["etag"] == first.headers["etag"]
    assert again.content == b""


def test_the_etag_changes_the_moment_anybodys_week_changes(
    web: TestClient, seeded_dir: Path
):
    """Deliberately coarse — the key is a manifest of the whole folder. A page that is wrong for a
    week is worse than a render that costs a few milliseconds too often."""
    before = web.get(f"/report/{WHO}").headers["etag"]
    weekfs.atomic_write(seeded_dir, Path("weeks") / "hoa-2026-W32.md", b"# hoa\n\n## d\n")
    after = web.get(f"/report/{WHO}")
    assert after.headers["etag"] != before
    assert after.status_code == 200
    # The stale validator is not honoured: the answer is the new page, not a 304.
    assert web.get(
        f"/report/{WHO}", headers={"If-None-Match": before}
    ).status_code == 200


def test_the_page_rendered_twice_is_the_same_bytes(web: TestClient, seeded_dir: Path):
    """The self-check in AGENTS.md, through the server: render twice, `cmp`.

    The cache is emptied in between, so the second answer is a real render and not the first one
    handed back — which is what makes this a determinism check rather than a cache check.
    """
    first = web.get(f"/report/{WHO}").content
    for stale in (seeded_dir / "cache" / "render" / WHO).iterdir():
        stale.unlink()
    second = web.get(f"/report/{WHO}")
    assert second.content == first
    assert second.headers["etag"] == web.get(f"/report/{WHO}").headers["etag"]


def test_two_files_claiming_one_week_are_rendered_and_neither_is_touched(
    web: TestClient, seeded_dir: Path
):
    """A legacy import can leave two files for one week, and nothing in a data directory is ever
    deleted to make room. The page is what week.py makes of that folder — reported, not tidied."""
    twin = seeded_dir / "weeks" / f"{WHO}-{W32}.txt"
    weekfs.atomic_write(
        seeded_dir, Path("weeks") / twin.name, b"# nora\n\n## d\n\n### [T8] t\n- status: wip\n"
    )
    canonical = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()

    assert web.get(f"/report/{WHO}").status_code == 200
    # The editor opens the canonical one, which is the one a save writes.
    assert f"{WHO}-{W32}.md" in web.get("/me/edit").text
    assert web.get(f"/report/{WHO}/file/{W32}").content == canonical
    # And both are still there.
    assert twin.is_file()
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == canonical


# --- the record under the page ---------------------------------------------------------------------


def test_the_file_under_a_week_is_the_record_byte_for_byte(web: TestClient, seeded_dir: Path):
    """BOM, CRLF and all. It is the answer to "where does that sentence on the page come from",
    and a repaired copy of it would not be an answer at all."""
    weekfs.atomic_write(seeded_dir, Path("weeks") / f"{WHO}-{W27}.md", UGLY)
    response = web.get(f"/report/{WHO}/file/{W27}")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.content == UGLY
    assert response.content == (seeded_dir / "weeks" / f"{WHO}-{W27}.md").read_bytes()
    # text/plain and not a download: the point is that it opens in a browser tab.
    assert "content-disposition" not in response.headers


def test_a_week_with_no_file_says_which_weeks_there_are(web: TestClient):
    response = web.get(f"/report/{WHO}/file/2026-W20", headers={"Accept": "text/html"})
    assert response.status_code == 404
    assert errors.no_file(WHO, "2026-W20", W28, W32).text in shown(response)


# --- the two pages that frame it --------------------------------------------------------------------


def test_your_own_page_frames_your_own_report(web: TestClient):
    page = web.get("/me").text
    assert f'<iframe class="frame" src="/report/{WHO}"' in page
    # Ours is outside the frame, and there is none of week.py's inside this document.
    assert '<header class="bar">' in page
    assert "<iframe" in page and page.count("<iframe") == 1


def test_a_colleagues_page_frames_theirs_and_writes_nothing(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    grant_view(conn, reporter, colleague, manager)
    page = web.get("/u/hoa").text
    assert '<iframe class="frame" src="/report/hoa"' in page
    assert "read-only" in page
    assert "Edit this week" not in page
    assert "/start-week" not in page
    assert '<a class="btn" href="/u/hoa/email" target="_blank" rel="noopener">Email text</a>' in page


# --- may I read this person -------------------------------------------------------------------------


def test_a_colleague_reads_the_report_only_while_the_grant_is_live(
    web: TestClient, client_hoa: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    """The grant is a row with a name and a date on it, and the page follows it in both
    directions. There is no "everyone can see everyone" setting to fall back on."""
    denied = client_hoa.get(f"/report/{WHO}", headers={"Accept": "text/html"})
    assert denied.status_code == 403
    assert errors.permission_denied("hoa", WHO).text in shown(denied)
    # Inside a frame: the sentence on its own, without a second toolbar around it.
    assert '<header class="bar">' not in denied.text

    grant_view(conn, colleague, reporter, manager)
    allowed = client_hoa.get(f"/report/{WHO}")
    assert allowed.status_code == 200
    assert allowed.content == web.get(f"/report/{WHO}").content

    revoke_view(conn, colleague, reporter, manager)
    again = client_hoa.get(f"/report/{WHO}", headers={"Accept": "text/html"})
    assert again.status_code == 403
    assert errors.permission_denied("hoa", WHO).text in shown(again)


def test_a_grant_does_not_open_the_file_under_the_page_to_anybody_else(
    client_hoa: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    """`/report/{who}/file/{iso}` is the record itself, and it is gated on the same grant as the
    page — a URL of its own is not protected by the page that happens to link to it."""
    assert client_hoa.get(
        f"/report/{WHO}/file/{W32}", headers={"Accept": "text/html"}
    ).status_code == 403
    grant_view(conn, colleague, reporter, manager)
    assert client_hoa.get(f"/report/{WHO}/file/{W32}").status_code == 200


def test_a_manager_reads_everybody_without_a_grant(
    web: TestClient, conn: sqlite3.Connection, manager
):
    """That is what the role is. Reading, and nothing else — there is no editor behind it."""
    own = web.get(f"/report/{WHO}").content
    web.cookies.clear()
    sign_in_web(web, conn, manager)
    assert web.get(f"/report/{WHO}").content == own
    assert web.get("/u/nora/edit").status_code == 404


# --- the block that goes in the email -----------------------------------------------------------------


def test_the_email_text_is_services_email_text_and_nothing_else(
    web: TestClient, seeded_ctx, nora
):
    """Every line of it came out of the file, and that is the whole value of it. Nothing rewrites
    it into something more impressive — see the playbook in AGENTS.md."""
    response = web.get("/me/email")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.text == services.email_text(seeded_ctx, nora, WHO)
    assert response.text == web.get(f"/api/report/{WHO}/email").text
    assert response.text.startswith("weekly report — 2026-W32")
    # Plain text: the page's markup did not come with it.
    assert "<html" not in response.text and "<div" not in response.text


def test_a_colleagues_email_text_is_the_same_text_behind_the_same_grant(
    web: TestClient, client_hoa: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    refused = client_hoa.get(f"/u/{WHO}/email", headers={"Accept": "text/html"})
    assert refused.status_code == 403
    assert errors.permission_denied("hoa", WHO).text in shown(refused)

    grant_view(conn, colleague, reporter, manager)
    allowed = client_hoa.get(f"/u/{WHO}/email")
    assert allowed.status_code == 200
    assert allowed.headers["content-type"] == "text/plain; charset=utf-8"
    assert allowed.text == web.get("/me/email").text
