"""The one change to somebody's bytes this server cannot avoid making, said at both ends.

A week file that an editor on another machine re-saved carries a byte-order mark, or CRLF line
endings, or both. This server stores them and hands them back untouched — every other module here
is about that — but a BROWSER cannot give them back. A textarea is handed decoded text and returns
`\\n` for every line break, so a Save from `/me/edit` writes a file that has lost them, even when
not one word moved.

That cannot be prevented and it must not be repaired, so it is SAID, twice:

  * on the edit page, BEFORE the edit, in one line under the one that says when the week locks;
  * in the save's own warning, AFTER it, out of `services.guards` beside the other four.

The warning reads BYTES and knows nothing about transports, which is the whole point of it living
in the guards: the same loss is reported the same way whether the save arrived from the editor,
from `curl`, or from an assistant that read the draft and saved the text back. A save that KEEPS
the marker and the endings says nothing, because nothing happened to them.

Both sentences are asserted whole, for the same reason the other four are: they are the product.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import services, weekfs

from .conftest import WHO, shown, signed_in, textarea_of

WEDNESDAY_W32 = "2026-08-05T09:00:00"
W32 = "2026-W32"

# The two sentences, whole. Nothing below builds either of them out of parts: a test that assembled
# the text the way the code does would pass on the day the code assembles the wrong thing.
LOST_BOM = (
    "The file carried a byte-order mark; this save rewrote it as plain UTF-8 with \\n endings. "
    "Whether a word changed is a different question and not this warning's to answer. Those bytes "
    "do not survive being decoded and handed back, whichever door the save came through: a browser "
    "cannot avoid it, and a client that read the draft as text and sent the text back has done the "
    "same thing. If they matter, edit the file at a terminal and send the bytes themselves — what "
    "arrives here is what is stored."
)
LOST_CRLF = LOST_BOM.replace("carried a byte-order mark", "carried CRLF line endings")
LOST_BOTH = LOST_BOM.replace(
    "carried a byte-order mark", "carried a byte-order mark and CRLF line endings"
)

NOTICE_BOTH = (
    "This file carries a byte-order mark and CRLF line endings. The box below is decoded text, so "
    "a Save from this page rewrites the file as plain UTF-8 with \\n endings; the API stores what "
    "it is sent byte for byte."
)
NOTICE_BOM = NOTICE_BOTH.replace("a byte-order mark and CRLF line endings", "a byte-order mark")
NOTICE_CRLF = NOTICE_BOTH.replace("a byte-order mark and CRLF line endings", "CRLF line endings")

# A whole week, small on purpose, on an id and a `did` that appear in none of this repository's four
# fixture files — so the only thing any guard can have to say about a save of it is the bytes.
PLAIN = (
    "# nora — 2026-W32\n"
    "\n"
    "## lsio-driver\n"
    "\n"
    "### [T9] the ring buffer on the second SPI port\n"
    "- status: wip\n"
    "- did: measured it against the scope on Tuesday\n"
    "- next: read the erratum\n"
    "- blocked:\n"
    "- effort:\n"
    "- link:\n"
)
BOM_ONLY = services.BOM + PLAIN.encode("utf-8")
CRLF_ONLY = PLAIN.replace("\n", "\r\n").encode("utf-8")
BOTH = services.BOM + PLAIN.replace("\n", "\r\n").encode("utf-8")


@pytest.fixture
def api(client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir, fake_now) -> TestClient:
    """`nora` with a bearer token — the door that stores bytes exactly, on the seeded directory."""
    fake_now(WEDNESDAY_W32)
    return signed_in(client, conn, reporter)


def week_path(data_dir: Path) -> Path:
    return data_dir / "weeks" / f"{WHO}-{W32}.md"


def put_on_disk(data_dir: Path, content: bytes) -> bytes:
    """A file that is simply already there, the way an import or another machine would leave it."""
    weekfs.atomic_write(data_dir, Path("weeks") / f"{WHO}-{W32}.md", content)
    return content


def save(client: TestClient, before: bytes, content: bytes, csrf: str = "") -> dict:
    """Save `content` over `before` and return the JSON body. The write really happens."""
    headers = {"If-Match": services.revision_of(before)}
    if csrf:
        headers["X-WR-CSRF"] = csrf
    response = client.put(f"/api/draft/{WHO}/{W32}", content=content, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# --- what the save says --------------------------------------------------------------------------


def test_a_bom_that_this_save_dropped_is_said_in_full(api: TestClient, seeded_dir: Path):
    before = put_on_disk(seeded_dir, BOM_ONLY)
    body = save(api, before, PLAIN.encode("utf-8"))

    assert body["warnings"] == [LOST_BOM]
    assert week_path(seeded_dir).read_bytes() == PLAIN.encode("utf-8")


def test_crlf_endings_this_save_flattened_are_said_in_full(api: TestClient, seeded_dir: Path):
    before = put_on_disk(seeded_dir, CRLF_ONLY)
    body = save(api, before, PLAIN.encode("utf-8"))

    assert body["warnings"] == [LOST_CRLF]
    assert b"\r\n" not in week_path(seeded_dir).read_bytes()


def test_a_file_that_lost_both_is_one_warning_naming_both(api: TestClient, seeded_dir: Path):
    """One sentence and not two. Two would read as two things having gone wrong with the file."""
    before = put_on_disk(seeded_dir, BOTH)
    body = save(api, before, PLAIN.encode("utf-8"))

    assert body["warnings"] == [LOST_BOTH]


def test_the_warning_is_about_the_bytes_and_not_about_the_transport(api: TestClient,
                                                                    seeded_dir: Path):
    """The API door is not the one that flattens files — and it is not exempt.

    A script, or an assistant, that reads a draft and saves the decoded text back does exactly what
    a browser does, and the person whose record it is has the same right to be told. The guard sees
    two byte strings; nothing in it knows which door they came through.
    """
    before = put_on_disk(seeded_dir, BOTH)
    read = api.get(f"/api/draft/{WHO}/{W32}")
    assert read.json()["carries"] == ["bom", "crlf"]

    # What a client that decoded it and handed the text back sends. No BOM: `content` is decoded
    # with `utf-8-sig`. CRLF survives a decode, so this one has to flatten it the way a textarea
    # would — which is the case a careless client falls into and a careful one does not.
    body = save(api, before, read.json()["content"].replace("\r\n", "\n").encode("utf-8"))
    assert body["warnings"] == [LOST_BOTH]


def test_a_save_that_keeps_the_bom_and_the_endings_says_nothing(api: TestClient, seeded_dir: Path):
    """The API stores what it is sent. A caller that sent the bytes back is warned about nothing —
    a warning here would fire on every save of every file an editor ever re-saved."""
    before = put_on_disk(seeded_dir, BOTH)
    kept = services.BOM + PLAIN.replace(
        "- next: read the erratum", "- next: read the erratum and the scope trace"
    ).replace("\n", "\r\n").encode("utf-8")

    body = save(api, before, kept)

    assert body["warnings"] == []
    stored = week_path(seeded_dir).read_bytes()
    assert stored == kept and stored.startswith(services.BOM) and b"\r\n" in stored


def test_an_ordinary_file_saved_over_says_nothing(api: TestClient, seeded_dir: Path):
    """The false-positive check. A file that never carried either cannot lose either."""
    before = put_on_disk(seeded_dir, PLAIN.encode("utf-8"))
    body = save(api, before, PLAIN.replace("Tuesday", "Wednesday").encode("utf-8"))

    assert body["warnings"] == []


def test_a_first_save_says_nothing(api: TestClient, seeded_dir: Path):
    """There were no bytes to lose. `If-Match: new` on a week with no file at all."""
    week_path(seeded_dir).unlink()
    response = api.put(f"/api/draft/{WHO}/{W32}", content=PLAIN.encode("utf-8"),
                       headers={"If-Match": services.NEW})

    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == []


def test_a_crlf_file_rewritten_with_no_line_breaks_at_all_is_not_this_warning(
    api: TestClient, seeded_dir: Path
):
    """Somebody pasted one line over their week. Its endings were not flattened — it has none.

    The file is still saved, and what IS said about it is the thing that actually happened: a task
    left the board with no outcome recorded. What must not be said beside that is that something
    flattened the line endings, because the week was replaced and there are no line endings to
    have flattened. The whole list is asserted, so a second sentence appearing here fails.
    """
    before = put_on_disk(seeded_dir, CRLF_ONLY)
    body = save(api, before, b"one line, no newline at the end")

    assert body["warnings"] == [
        '"[T9] the ring buffer on the second SPI port" left this draft without an outcome '
        'recorded. A task is finished by "status: done"; a deleted task is reported as gone, which '
        "is a worse fact. If the human asked for the deletion, keep it."
    ]
    assert week_path(seeded_dir).read_bytes() == b"one line, no newline at the end"


def test_the_warning_does_not_block_the_save_and_does_not_touch_the_bytes(
    api: TestClient, seeded_dir: Path, conn: sqlite3.Connection
):
    """A warning informs. The bytes that were sent are on disk, the commit is made, and the answer
    is 200 — the same contract the other four guards have."""
    before = put_on_disk(seeded_dir, BOTH)
    body = save(api, before, PLAIN.encode("utf-8"))

    assert body["warnings"] == [LOST_BOTH]
    assert body["unchanged"] is False
    assert body["commit"]
    assert week_path(seeded_dir).read_bytes() == PLAIN.encode("utf-8")
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = 'draft_write'"
    ).fetchone()[0] == 1


# --- what the page says, before anybody presses anything ------------------------------------------


def test_the_edit_page_says_what_the_file_carries_and_disables_nothing(
    web: TestClient, seeded_dir: Path
):
    put_on_disk(seeded_dir, BOTH)
    response = web.get("/me/edit")
    page = shown(response)

    assert response.status_code == 200
    assert NOTICE_BOTH in page
    # Under the line that says when the week locks, and not instead of it.
    assert "This week locks Sunday 2026-08-09" in page
    assert page.index("This week locks") < page.index("This file carries")
    # Nothing is refused and nothing is turned off: this week is writable and Save works.
    assert not re.search(r'<textarea id="content"[^>]*readonly', response.text)
    assert not re.search(r'<button id="save"[^>]*disabled', response.text)
    assert not re.search(r'<button id="validate"[^>]*disabled', response.text)


def test_the_page_names_only_what_the_file_actually_carries(web: TestClient, seeded_dir: Path):
    put_on_disk(seeded_dir, BOM_ONLY)
    assert NOTICE_BOM in shown(web.get("/me/edit"))

    put_on_disk(seeded_dir, CRLF_ONLY)
    assert NOTICE_CRLF in shown(web.get("/me/edit"))


def test_an_ordinary_file_gets_no_notice(web: TestClient, seeded_dir: Path):
    put_on_disk(seeded_dir, PLAIN.encode("utf-8"))
    page = shown(web.get("/me/edit"))

    assert "This file carries" not in page
    assert "byte-order mark" not in page
    # The line that IS on every edit page is still there.
    assert "This week locks Sunday 2026-08-09" in page


def test_a_page_that_cannot_save_does_not_say_what_a_save_would_do(web: TestClient,
                                                                   seeded_dir: Path):
    """A locked week, and a file week.py cannot read. Both open read-only, and on both the banner
    has already said that nothing will be written from this page.

    "Nothing here will save over it" and "a Save from this page rewrites the file" on one screen is
    the page contradicting itself, and the fact is not lost — it is on the page again the moment
    there is a Save to warn about, which the reopen below is.
    """
    weekfs.atomic_write(seeded_dir, Path("weeks") / f"{WHO}-2026-W28.md", BOTH)
    locked = shown(web.get("/me/edit?iso=2026-W28"))
    assert "the week ended on Sunday" in locked
    assert "This file carries" not in locked

    put_on_disk(seeded_dir, services.BOM + b"# nora \xff\xfe 2026-W32\r\n\r\n## d\r\n")
    broken = shown(web.get("/me/edit"))
    assert "Nothing here will save over it" in broken
    assert "This file carries" not in broken


def test_a_reopened_week_gets_the_line_back_because_it_gets_a_save_back(
    web: TestClient, seeded_ctx, boss, seeded_dir: Path
):
    """Law 7's one sanctioned exception, and the reason the line is tied to Save and not to state:
    a reopened past week is written by its owner, from this page, with a browser."""
    weekfs.atomic_write(seeded_dir, Path("weeks") / f"{WHO}-2026-W28.md", BOTH)
    services.reopen(seeded_ctx, boss, WHO, "2026-W28", "the DMA line was wrong")

    response = web.get("/me/edit?iso=2026-W28")
    assert NOTICE_BOTH in shown(response)
    assert not re.search(r'<button id="save"[^>]*disabled', response.text)


def test_the_page_and_the_warning_name_the_same_two_things(web: TestClient, seeded_dir: Path):
    """One vocabulary. If the page said "BOM" and the warning said "byte-order mark", the person
    reading both would have to work out that they are one fact."""
    named = services.name_artifacts(["bom", "crlf"])
    assert named in NOTICE_BOTH and named in LOST_BOTH

    put_on_disk(seeded_dir, BOTH)
    assert named in shown(web.get("/me/edit"))


# --- the whole way round, as a person would do it --------------------------------------------------


def test_a_save_from_the_browser_really_does_this_and_says_so(
    web: TestClient, seeded_dir: Path
):
    """The finding itself, end to end: the page, the box, the Save the editor's script makes.

    What comes back out of a textarea is the decoded text with every line break as `\\n` — the BOM
    is gone because `read_draft` decodes with `utf-8-sig`, and the CRLF is gone because that is
    what a browser hands a script. So this is the whole loss, and every step of it is the browser's
    rather than this server's.

    The last two assertions are why the warning is worded the way it is: week.py normalises both on
    the way in, so the PAGE is byte for byte the same page it was — nothing anybody reads changed —
    and the RECORD is not the file it was. That is a fact about somebody's bytes, and it is theirs
    to be told about rather than the server's to decide is unimportant.
    """
    ugly = put_on_disk(seeded_dir, BOTH)
    page_before = web.get(f"/report/{WHO}").content

    editing = web.get("/me/edit").text
    assert NOTICE_BOTH in shown(web.get("/me/edit"))
    box = textarea_of(editing)
    assert not box.startswith("﻿") and "\r\n" in box
    revision = re.search(r'id="revision" value="([0-9a-f]{64})"', editing)
    assert revision is not None and revision.group(1) == services.revision_of(ugly)

    # A browser normalises a textarea's value to `\n`; nothing in editor.js touches the text.
    sent = box.replace("\r\n", "\n").encode("utf-8")
    body = save(web, ugly, sent, csrf=web.wr_csrf)

    assert body["warnings"] == [LOST_BOTH]
    stored = week_path(seeded_dir).read_bytes()
    assert stored == sent
    assert not stored.startswith(services.BOM) and b"\r\n" not in stored
    assert stored != ugly

    assert stored.decode("utf-8") == ugly.decode("utf-8-sig").replace("\r\n", "\n")
    assert web.get(f"/report/{WHO}").content == page_before
