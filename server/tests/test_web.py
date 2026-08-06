"""The reporter's pages end to end: what is on them, and what each button actually does.

The walk through the whole surface — sign in, look at the report, write this week, take it away,
sign out — with one or two assertions at each stop. It is the file that fails when a page stops
existing or a button stops being wired to anything.

The four areas it passes through each have a module of their own, where the same ground is covered
in depth and the ugly cases live:

    test_web_auth.py         the cookie, the second a wrong password costs, who is turned away
    test_editor_page.py      the box holds the FILE, and nothing in the file can get out of it
    test_report_pages.py     the framed page is week.py's bytes, and who is allowed to read them
    test_zip.py              the export: this person's weeks, the tool, and the same bytes twice
    test_onboarding.py       the first day, and pressing Start on a week that already exists
    test_manual_page.py      week.py's manual, formatted for the person reading it
    test_csrf.py             what makes a write from a browser different from a write from a script

Three things are still asserted HERE and nowhere else: that a name or a week out of a URL never
becomes a path, that a file which will not decode is not offered back for saving, and that a
refusal reaches a browser as a sentence and a script as JSON.
"""
from __future__ import annotations

import html
import io
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import auth, errors, services, weekfs

from .conftest import (
    WEDNESDAY_W32, WHO, clean_env, grant_view, repo_week_files, run_weekpy, shown, sign_in_web,
    textarea_of,
)

W27, W28, W32 = "2026-W27", "2026-W28", "2026-W32"

# A file an editor re-saved: a BOM in front and CRLF everywhere. The server never repairs bytes,
# and `/report/{who}/file/{iso}` is where that is visible.
UGLY = (
    "﻿# nora — 2026-W27\r\n\r\n## lsio-driver\r\n\r\n### [T0] an older task\r\n"
    "- status: wip\r\n- did: something\r\n"
).encode("utf-8")


# `web` and `fresh` are in conftest.py, with `shown` and `textarea_of`: five test modules read a
# page the same way, and a second copy of either would be a second answer to what it means.


# --- signing in ---------------------------------------------------------------------------------


def test_a_wrong_password_says_one_thing_and_writes_an_audit_row(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir
):
    response = client.post("/login", data={"username": WHO, "password": "not it"})
    assert response.status_code == 401
    assert errors.login_failed().text in shown(response)
    assert auth.SESSION_COOKIE not in response.cookies

    row = conn.execute(
        "SELECT * FROM audit WHERE action = 'login_failed' ORDER BY id DESC"
    ).fetchone()
    assert (row["actor_name"], row["via"], row["subject"]) == (WHO, "web", WHO)
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0


def test_a_name_that_does_not_exist_is_the_same_answer(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir
):
    """The login form is not a way to find out who has an account here."""
    missing = client.post("/login", data={"username": "nobody", "password": "not it"})
    wrong = client.post("/login", data={"username": WHO, "password": "not it"})
    assert missing.status_code == wrong.status_code == 401
    assert errors.login_failed().text in shown(missing)


def test_signing_in_sets_a_cookie_that_a_script_cannot_read_and_http_can_carry(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir
):
    """HttpOnly and SameSite=Lax, and deliberately NOT Secure: this server is meant to run on a
    team's own network over plain HTTP, where a Secure cookie is never sent at all."""
    response = client.post(
        "/login", data={"username": WHO, "password": "nora-password"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{auth.SESSION_COOKIE}=")
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=604800" in cookie  # the seven-day default, in seconds
    assert "Secure" not in cookie

    row = conn.execute("SELECT * FROM audit WHERE action = 'login'").fetchone()
    assert (row["actor_name"], row["via"]) == (WHO, "web")
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1


def test_signing_out_ends_the_session_and_says_so_in_the_audit(
    web: TestClient, conn: sqlite3.Connection
):
    response = web.post("/logout", data={"csrf": web.wr_csrf}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM audit WHERE action = 'logout'").fetchone()[0] == 1
    assert web.get("/me", follow_redirects=False).headers["location"] == "/login"


def test_a_page_asks_you_to_sign_in_instead_of_answering_401_json(client: TestClient, seeded_dir):
    """A browser that is not signed in gets the sign-in page, not a JSON body it cannot use."""
    for url in ("/", "/me", "/me/edit", "/manual", "/me/tokens", "/report/nora"):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 303, url
        assert response.headers["location"] == "/login", url


def test_the_front_door_sends_each_role_where_their_work_is(
    web: TestClient, client: TestClient, conn: sqlite3.Connection, manager
):
    assert web.get("/", follow_redirects=False).headers["location"] == "/me"
    web.cookies.clear()
    sign_in_web(web, conn, manager)
    assert web.get("/", follow_redirects=False).headers["location"] == "/dashboard"


def test_the_manager_lands_on_the_team_and_a_reporter_is_refused_it(
    web: TestClient, conn: sqlite3.Connection, manager, fake_now
):
    """The page a manager's own sign-in redirects to, and the door it closes on everybody else."""
    fake_now(WEDNESDAY_W32)
    refused = web.get("/dashboard")
    assert refused.status_code == 403
    assert errors.not_a_manager(WHO).text in shown(refused)

    web.cookies.clear()
    sign_in_web(web, conn, manager)
    page = shown(web.get("/dashboard"))
    assert "The team" in page
    # The board is about files, not about people being good or bad at filing them.
    for judgement in ("late", "overdue", "behind", "on time"):
        assert judgement not in page.lower(), judgement


# --- your own page ------------------------------------------------------------------------------


def test_me_frames_the_report_and_puts_the_toolbar_outside_it(web: TestClient):
    page = web.get("/me").text
    assert '<iframe class="frame" src="/report/nora"' in page
    for label in ("Edit this week", "Email text", "Download history", "Manual", "Sign out"):
        assert label in page, label
    # The current week already has a file in the fixtures, so there is nothing to start.
    assert "Start this week" not in page
    # Nothing of ours is inside week.py's document.
    assert "<style>" not in page


def test_start_this_week_appears_only_when_the_current_week_has_no_file(
    web: TestClient, seeded_dir: Path
):
    (seeded_dir / "weeks" / f"{WHO}-{W32}.md").unlink()
    page = web.get("/me").text
    assert "Start this week" in page
    assert '<form class="inline" method="post" action="/start-week">' in page


def test_the_colleague_picker_lists_who_you_may_read(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    assert "Hoa" not in web.get("/me").text  # no grant yet: not on the list
    grant_view(conn, reporter, colleague, manager)
    page = web.get("/me").text
    assert '<form class="inline pick" method="get" action="/u">' in page
    assert ">Hoa</option>" in page
    assert "Tinh (you)</option>" in page


def test_a_colleagues_page_is_read_only(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    grant_view(conn, reporter, colleague, manager)
    page = web.get("/u/hoa").text
    assert '<iframe class="frame" src="/report/hoa"' in page
    assert "read-only" in page
    assert "Edit this week" not in page
    assert "/start-week" not in page
    assert '<a class="btn" href="/u/hoa/email" target="_blank" rel="noopener">Email text</a>' in page


def test_reading_a_colleague_without_a_grant_is_the_refusal_in_words(
    web: TestClient, colleague
):
    response = web.get("/u/hoa", headers={"Accept": "text/html"})
    assert response.status_code == 403
    assert errors.permission_denied(WHO, "hoa").text in shown(response)


def test_your_own_name_in_the_picker_goes_home(web: TestClient):
    assert web.get(f"/u/{WHO}", follow_redirects=False).headers["location"] == "/me"
    assert web.get(f"/u?who={WHO}", follow_redirects=False).headers["location"] == "/me"
    assert web.get("/u?who=hoa", follow_redirects=False).headers["location"] == "/u/hoa"


# --- the report, and the file under it -----------------------------------------------------------


def test_the_framed_page_is_the_same_bytes_the_api_hands_out(web: TestClient):
    page = web.get(f"/report/{WHO}")
    api = web.get(f"/api/report/{WHO}")
    assert page.status_code == 200
    assert page.content == api.content
    assert page.headers["etag"] == api.headers["etag"]
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    # week.py's own page, whole and unedited.
    assert page.content.startswith(b"<!doctype html>")
    assert b"wr.css" not in page.content
    assert b"<div class=\"topbar\">" in page.content


def test_a_browser_that_already_has_the_page_is_told_so(web: TestClient):
    first = web.get(f"/report/{WHO}")
    again = web.get(f"/report/{WHO}", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["etag"] == first.headers["etag"]
    assert again.content == b""


def test_the_file_under_a_week_is_handed_over_byte_for_byte(web: TestClient, seeded_dir: Path):
    """BOM, CRLF and all. The record, not a rendering of it — and not repaired on the way out."""
    weekfs.atomic_write(seeded_dir, Path("weeks") / f"{WHO}-{W27}.md", UGLY)
    response = web.get(f"/report/{WHO}/file/{W27}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.content == UGLY


def test_a_week_with_no_file_says_which_weeks_there_are(web: TestClient):
    response = web.get(f"/report/{WHO}/file/2026-W20", headers={"Accept": "text/html"})
    assert response.status_code == 404
    assert errors.no_file(WHO, "2026-W20", W28, W32).text in shown(response)


def test_a_name_or_a_week_out_of_a_url_never_becomes_a_path(web: TestClient, seeded_dir: Path):
    """Both halves of a filename arrive from a URL. Neither reaches the filesystem unchecked.

    A username has to be an account before anything is read, and an ISO week has to be one week.py
    itself recognises — so `..` in either is a 404 or a 422 about a name, and never a file outside
    `weeks/`.
    """
    # Percent-encoded, because a client normalises a literal `..` out of a URL before it is sent
    # and the server would never see the thing being tested.
    for who in ("%2e%2e", "%2e%2e%2fetc", "TINH", "nora%00"):
        response = web.get(f"/report/{who}", headers={"Accept": "text/html"})
        assert response.status_code in (404, 422), (who, response.status_code)
    for iso in ("%2e%2e", "%2e%2e%2f%2e%2e%2fweek.py", "2026-W32%2f%2e%2e%2fweek.py"):
        response = web.get(f"/report/{WHO}/file/{iso}", headers={"Accept": "text/html"})
        assert response.status_code in (404, 422), (iso, response.status_code)
        assert "week.py resolves" not in response.text


def test_the_email_text_is_the_same_text_the_api_gives(web: TestClient):
    page = web.get("/me/email")
    api = web.get(f"/api/report/{WHO}/email")
    assert page.status_code == 200
    assert page.headers["content-type"] == "text/plain; charset=utf-8"
    assert page.text == api.text
    assert page.text.startswith("weekly report — 2026-W32")


# --- the editor ----------------------------------------------------------------------------------


def test_the_editor_holds_the_file_and_the_revision_it_was_read_at(
    web: TestClient, seeded_dir: Path
):
    page = web.get("/me/edit").text
    on_disk = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    assert textarea_of(page) == on_disk.decode("utf-8")
    assert f'value="{weekfs.sha256_bytes(on_disk)}"' in page
    assert 'spellcheck="false"' in page and 'wrap="off"' in page
    # The Preview button is a real form, aimed at the endpoint that renders a draft.
    assert f'action="/api/preview/{WHO}/{W32}"' in page
    assert 'target="_blank"' in page


def test_the_editor_says_when_the_week_locks(web: TestClient, ctx):
    page = web.get("/me/edit").text
    assert "This week locks Sunday 2026-08-09 24:00 (Asia/Ho_Chi_Minh)." in page


def test_a_past_week_opens_read_only_with_the_sentence_that_names_the_reopen(web: TestClient):
    page = web.get(f"/me/edit?iso={W28}").text
    assert errors.locked(W28, "2026-07-12", file_exists=True).text in html.unescape(page)
    assert re.search(r'<textarea id="content"[^>]*readonly', page)
    assert re.search(r'<button id="save"[^>]*disabled', page)
    assert re.search(r'<button id="validate"[^>]*disabled', page)
    # Preview is reading, and reading a locked week is allowed.
    assert '<button class="btn" type="submit">Preview</button>' in page


def test_a_reopened_week_opens_for_writing_and_says_it_is_a_past_week(
    web: TestClient, seeded_ctx, boss, conn: sqlite3.Connection, seeded_dir: Path
):
    """Law 7's one sanctioned exception, seen from the editor: a manager reopens, the OWNER writes.

    The note is not `errors.locked`'s sentence and must not be — nothing is being refused. What it
    says instead is the fact that makes the save different from every other one: this week ended,
    and the write goes into the record with a name on it.
    """
    services.reopen(seeded_ctx, boss, WHO, W28, "the DMA line was wrong")

    page = web.get(f"/me/edit?iso={W28}")
    assert page.status_code == 200
    assert errors.locked(W28, "2026-07-12", file_exists=True).text not in shown(page)
    assert "2026-W28 was reopened by a manager." in page.text
    assert "the write is recorded with your name on it." in page.text
    assert not re.search(r'<textarea id="content"[^>]*readonly', page.text)
    assert not re.search(r'<button id="save"[^>]*disabled', page.text)

    # And the save the editor makes actually lands.
    draft = web.get(f"/api/draft/{WHO}/{W28}").json()
    saved = web.put(
        f"/api/draft/{WHO}/{W28}",
        content=(draft["content"] + "\n> a line added after the reopen\n").encode(),
        headers={"If-Match": draft["revision"], "X-WR-CSRF": web.wr_csrf},
    )
    assert saved.status_code == 200
    assert saved.json()["state"] == "reopened"
    assert b"after the reopen" in (seeded_dir / "weeks" / f"{WHO}-{W28}.md").read_bytes()


def test_a_week_with_no_file_offers_to_start_it(web: TestClient):
    page = web.get("/me/edit?iso=2026-W20").text
    assert errors.no_file(WHO, "2026-W20", W28, W32).text in html.unescape(page)
    assert '<input type="hidden" name="iso" value="2026-W20">' in page
    assert "Start 2026-W20" in page
    assert "<textarea" not in page


def test_a_week_that_does_not_exist_is_refused_and_2026_w53_is_not(web: TestClient, ctx):
    """The pair that catches an off-by-one calendar: 2025 has 52 ISO weeks and 2026 has 53.

    Which is which is week.py's to say and never this server's, so the refusal is its ValueError
    carried through by `errors.bad_iso` — and the week that DOES exist opens like any other.
    """
    refused = web.get("/me/edit?iso=2025-W53", headers={"Accept": "text/html"})
    assert refused.status_code == 422
    with pytest.raises(ValueError) as raised:
        ctx.mod.iso_span("2025-W53")
    assert errors.bad_iso("2025-W53", str(raised.value)).text in shown(refused)

    real = web.get("/me/edit?iso=2026-W53")
    assert real.status_code == 200
    assert "Start 2026-W53" in real.text


def test_starting_a_week_that_is_already_there_opens_it_and_says_why(
    fresh: TestClient, conn: sqlite3.Connection
):
    """That file IS this week's draft — the playbook in AGENTS.md says so in as many words."""
    made = fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)
    assert made.headers["location"] == f"/me/edit?iso={W32}"

    again = fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)
    assert again.headers["location"] == f"/me/edit?iso={W32}&flash=exists"
    page = fresh.get(again.headers["location"]).text
    revision = fresh.get(f"/api/draft/moc/{W32}").json()["revision"]
    assert errors.create_exists(f"weeks/moc-{W32}.md", revision).text in html.unescape(page)


def test_the_editor_is_not_on_a_page_for_somebody_else(web: TestClient, colleague):
    """There is no route to it and there never will be: nobody writes another person's report."""
    assert web.get("/u/hoa/edit").status_code == 404


def test_a_file_that_will_not_decode_is_not_offered_back_for_saving(
    web: TestClient, seeded_dir: Path, ctx
):
    """The ugly case that would otherwise let this server repair somebody's record.

    `read_draft` decodes with errors="replace" so a client is handed text and not an exception. If
    the editor let that text be saved, the U+FFFD would go into the file over bytes nobody can get
    back — and the revision check would not stop it, because the file has not changed.
    """
    path = seeded_dir / "weeks" / f"{WHO}-{W27}.md"
    path.write_bytes(b"# nora \xff\xfe 2026-W27\n\n## d\n\n### [T0] t\n- status: wip\n")
    page = web.get(f"/me/edit?iso={W27}")
    assert page.status_code == 200

    said = ctx.mod.parse_week(path, W27).error
    assert errors.file_unreadable(f"{WHO}-{W27}.md", said).text in shown(page)
    assert re.search(r'<textarea id="content"[^>]*readonly', page.text)
    assert re.search(r'<button id="save"[^>]*disabled', page.text)
    # And the file is exactly as it was: nothing about looking at it changed a byte.
    assert path.read_bytes() == b"# nora \xff\xfe 2026-W27\n\n## d\n\n### [T0] t\n- status: wip\n"


def test_a_week_nobody_filled_in_opens_and_says_what_week_py_makes_of_it(
    web: TestClient, seeded_dir: Path
):
    """The blank form is not an error and never becomes one. It opens, and Validate reports it."""
    blank = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    page = web.get("/me/edit").text
    assert textarea_of(page) == blank.decode("utf-8")

    empty = "> a form nobody filled in\n\n# nora — 2026-W32\n\n## domain-1\n\n## questions\n"
    answer = web.post(
        f"/api/validate/{WHO}/{W32}", content=empty.encode(), headers={"X-WR-CSRF": web.wr_csrf}
    )
    assert answer.status_code == 200
    kinds = {f["kind"] for f in answer.json()["findings"]}
    assert "form" in kinds
    assert answer.json()["error"] == ""
    # Nothing was written by looking.
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == blank


def test_validating_a_draft_writes_nothing_at_all(
    web: TestClient, seeded_dir: Path, conn: sqlite3.Connection
):
    before = weekfs.manifest(seeded_dir)
    rows = conn.execute("SELECT count(*) FROM audit").fetchone()[0]
    web.post(
        f"/api/validate/{WHO}/{W32}", content=b"# whatever\n", headers={"X-WR-CSRF": web.wr_csrf}
    )
    assert weekfs.manifest(seeded_dir) == before
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == rows


# --- the first day --------------------------------------------------------------------------------


def test_somebody_with_no_weeks_gets_three_choices_and_no_report(fresh: TestClient):
    page = fresh.get("/me").text
    assert "<iframe" not in page
    assert page.count('<section class="choice">') == 3
    assert 'name="sample" value="1"' in page
    assert '<a class="btn" href="/manual">Read the form manual</a>' in page
    assert "Nothing on record yet" in page


def test_the_filled_example_is_offered_in_week_pys_own_words(fresh: TestClient, data_dir: Path):
    """The phrase on the page is quoted from the tool, so this checks the tool still says it."""
    phrase = "filled with an illustrative example — overwrite every line of it"
    assert phrase in fresh.get("/me").text

    proc = run_weekpy(data_dir, "--new-week", "sam", "--sample")
    assert proc.returncode == 0, proc.stderr
    assert phrase in proc.stdout


def test_the_filled_example_creates_the_week_and_opens_the_editor(
    fresh: TestClient, seeded_dir: Path
):
    response = fresh.post(
        "/start-week", data={"csrf": fresh.wr_csrf, "sample": "1"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/me/edit?iso={W32}"
    written = (seeded_dir / "weeks" / f"moc-{W32}.md").read_bytes()
    assert b"[T1] SPI driver: DMA descriptor path" in written
    assert textarea_of(fresh.get(f"/me/edit?iso={W32}").text) == written.decode("utf-8")


def test_starting_empty_writes_the_blank_form(fresh: TestClient, seeded_dir: Path):
    fresh.post("/start-week", data={"csrf": fresh.wr_csrf}, follow_redirects=False)
    written = (seeded_dir / "weeks" / f"moc-{W32}.md").read_text(encoding="utf-8")
    assert "## domain-1" in written and "## domain-2" in written
    assert "SPI driver" not in written


# --- the manual ------------------------------------------------------------------------------------


def test_the_manual_is_week_pys_own_manual_for_this_person(web: TestClient, boot):
    """Not a copy of it. The page is compared with the form week.py itself would write NEXT.

    Next, and that word is the whole test: 2026-W32 is on record already, so the form this person
    will actually be given is 2026-W33's — and the id it prints is counted over every week they
    have, this one included. Staging 2026-W32 instead would compute it over the weeks BEFORE it and
    hand somebody an id that is already in their own current file.
    """
    content, _out, _err, code = weekfs.staged_new_week(boot, WHO, "2026-W33")
    assert code == 0 and content is not None
    theirs = "\n".join(
        line for line in content.decode("utf-8").splitlines() if line.startswith(">")
    )
    assert theirs in shown(web.get("/manual"))
    # The one line of it nobody could write down in advance: T1..T5 are in the four files.
    assert "The next free id is T6." in theirs


def test_the_manual_reads_for_somebody_who_has_no_weeks_at_all(fresh: TestClient):
    """The third choice on the first day, and it has to work before anything exists."""
    page = fresh.get("/manual")
    assert page.status_code == 200
    assert "The next free id is T1." in shown(page)
    assert "python3 week.py --new-week moc" in shown(page)


def test_a_report_that_cannot_be_rendered_says_so_inside_the_frame(
    web: TestClient, seeded_dir: Path
):
    """Every file this person has, unreadable. week.py's own refusal, and no page around it."""
    for path in (seeded_dir / "weeks").glob(f"{WHO}-*.md"):
        path.write_bytes(b"\xff\xfe not text at all\n")
    response = web.get(f"/report/{WHO}")
    assert response.status_code == 404
    assert "could be read" in shown(response)
    # Bare: this is rendered inside somebody's toolbar, so it does not bring a second one.
    assert "<header class=\"bar\">" not in response.text
    # And /me still draws, because the weeks are there — it is the render that failed.
    assert web.get("/me").status_code == 200


def test_the_manual_carries_the_status_set_out_of_week_py(web: TestClient, ctx):
    page = web.get("/manual").text
    for word, (short, long) in ctx.mod.STATUSES.items():
        assert f"<code>{word}</code>" in page, word
        assert html.escape(long) in page, word
    assert "Closes the task." in page
    assert "Blank and <code>-</code> never merge." in page
    assert "the page shows <b>TBD</b>" in page


# --- tokens -----------------------------------------------------------------------------------------


def test_a_token_is_shown_once_and_works(web: TestClient, conn: sqlite3.Connection):
    page = web.post("/me/tokens", data={"csrf": web.wr_csrf, "name": "laptop"})
    assert page.status_code == 200
    assert "Copy it now — it is not stored" in page.text
    secret = re.search(r'<pre class="manual" id="secret">(wr_[0-9a-f]+)</pre>', page.text)
    assert secret is not None, "the secret is not on the page"

    fresh_client = TestClient(web.app)
    answer = fresh_client.get("/api/me", headers={"Authorization": f"Bearer {secret.group(1)}"})
    assert answer.status_code == 200
    assert answer.json()["username"] == WHO
    assert answer.json()["via"] == "token"

    # Stored as a digest and nothing else: the secret is not in the database.
    stored = conn.execute("SELECT * FROM tokens").fetchone()
    assert secret.group(1) not in dict(stored).values()
    assert stored["token_hash"] == auth.token_digest(secret.group(1))
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = 'token_create'"
    ).fetchone()[0] == 1


def test_revoking_a_token_turns_it_off_and_leaves_the_row(
    web: TestClient, conn: sqlite3.Connection
):
    page = web.post("/me/tokens", data={"csrf": web.wr_csrf, "name": "laptop"}).text
    secret = re.search(r'id="secret">(wr_[0-9a-f]+)</pre>', page).group(1)
    token_id = int(conn.execute("SELECT id FROM tokens").fetchone()["id"])

    response = web.post(
        f"/me/tokens/{token_id}/revoke", data={"csrf": web.wr_csrf}, follow_redirects=False
    )
    assert response.headers["location"] == "/me/tokens"
    assert TestClient(web.app).get(
        "/api/me", headers={"Authorization": f"Bearer {secret}"}
    ).status_code == 401
    assert conn.execute("SELECT count(*) FROM tokens").fetchone()[0] == 1
    assert "revoked" in web.get("/me/tokens").text
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = 'token_revoke'"
    ).fetchone()[0] == 1


def test_nobody_revokes_somebody_elses_token(
    web: TestClient, conn: sqlite3.Connection, colleague
):
    _secret, other = auth.create_token(conn, int(colleague["id"]), "hoa's laptop")
    response = web.post(
        f"/me/tokens/{other}/revoke", data={"csrf": web.wr_csrf}, headers={"Accept": "text/html"}
    )
    assert response.status_code == 404
    assert errors.no_such_token(other).text in shown(response)
    assert conn.execute("SELECT revoked_at FROM tokens WHERE id = ?", (other,)).fetchone()[0] is None


# --- taking it away ----------------------------------------------------------------------------------


def test_the_history_download_is_the_files_and_the_tool(
    web: TestClient, conn: sqlite3.Connection, seeded_dir: Path
):
    response = web.get("/me/history.zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == 'attachment; filename="nora-weekly-history.zip"'

    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        names = zf.namelist()
        assert names == [f"weeks/{p.name}" for p in repo_week_files()] + ["week.py"]
        for src in repo_week_files():
            assert zf.read(f"weeks/{src.name}") == src.read_bytes()
        assert zf.read("week.py") == (seeded_dir / "week.py").read_bytes()

    row = conn.execute("SELECT * FROM audit WHERE action = 'export'").fetchone()
    assert (row["actor_name"], row["subject"]) == (WHO, WHO)


def test_two_downloads_of_the_same_history_are_the_same_bytes(web: TestClient):
    """A backup that changed every time it was taken would be a backup nobody can diff."""
    first = web.get("/me/history.zip").content
    second = web.get("/me/history.zip").content
    assert first == second


def test_the_history_download_runs_on_its_own(web: TestClient, scratch: Path):
    """The whole promise of week.py being one file: unzip it anywhere and the page rebuilds."""
    out = scratch / "unzipped"
    with zipfile.ZipFile(io.BytesIO(web.get("/me/history.zip").content)) as zf:
        zf.extractall(out)
    proc = subprocess.run(
        [sys.executable, "week.py", WHO], cwd=out, capture_output=True, text=True,
        timeout=120, env=clean_env(),
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith(f"wrote {WHO}-weekly.html — 4 weeks ({W28} -> {W32})")
    assert (out / f"{WHO}-weekly.html").is_file()
    shutil.rmtree(out, ignore_errors=True)


# --- refusals on a page ---------------------------------------------------------------------------


def test_a_refusal_reaches_a_browser_as_a_sentence_and_a_script_as_json(web: TestClient):
    """One wording, two wrappers. `/api` is JSON whatever the caller says it accepts."""
    as_page = web.get("/u/nobody", headers={"Accept": "text/html"})
    as_json = web.get("/api/weeks/nobody", headers={"Accept": "text/html"})
    assert as_page.status_code == as_json.status_code == 404
    assert as_page.headers["content-type"].startswith("text/html")
    assert as_json.headers["content-type"].startswith("application/json")
    assert errors.unknown_who("nobody").text in shown(as_page)
    assert as_json.json()["message"] == errors.unknown_who("nobody").text
