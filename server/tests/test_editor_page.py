"""The edit page: the box holds the FILE, and nothing the file contains can get out of it.

The whole page is one idea — there is nothing between the person and their own text. No rendering
of the grammar, no field editors, no autocomplete on a status, because the four line shapes week.py
reads are the thing being edited and a second grammar on top of them is a second thing to learn.

Which makes the escaping the load-bearing part, and it is asserted here with a parser rather than
with a substring search. A week file is somebody's prose; prose contains angle brackets; and a
`did` line holding `</textarea>` that broke out of the box would put the rest of the file into the
document as markup — the page would still look fine, and the text below the break would silently
stop being what gets saved. So the page is parsed, the box's text is compared with the file byte
for byte, and the tags around it are counted.

The rest is the three states a week can be in when it is opened: writable, locked (read-only, with
the sentence that names the reopen), and not written yet (the offer to start it).
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from fastapi.testclient import TestClient

from server import clock, errors, weekfs

from .conftest import TIMEZONE, WHO, shown, textarea_of

W28, W32 = "2026-W28", "2026-W32"

# A `did` line that is also an attempt to close the box it is inside, followed by markup that would
# run if it ever reached the document as anything but text.
BREAKOUT = '</textarea><script>alert("broken out")</script><textarea>'


class Page(HTMLParser):
    """A very small DOM reader: the tags, and the text inside the editor's box.

    `convert_charrefs=True`, so `&lt;/textarea&gt;` arrives at `handle_data` as the four characters
    a browser would put in the box — which is the thing being checked. It is a charref and can
    never be a tag, and that is exactly why escaping is the defence.
    """

    def __init__(self, html_text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.starts: list[tuple[str, dict[str, str]]] = []
        self.ends: list[str] = []
        self._box: list[str] = []
        self._depth = 0
        self.feed(html_text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.starts.append((tag, {k: (v or "") for k, v in attrs}))
        if tag == "textarea":
            self._depth += 1

    def handle_endtag(self, tag):
        self.ends.append(tag)
        if tag == "textarea":
            self._depth -= 1

    def handle_data(self, data):
        if self._depth:
            self._box.append(data)

    @property
    def box(self) -> str:
        """What a browser would put in the textarea: the data, minus the one newline the parser
        eats right after the opening tag (which is why edit.html puts one there)."""
        text = "".join(self._box)
        return text[1:] if text.startswith("\n") else text

    def tag(self, kind: str, **attrs: str) -> list[dict[str, str]]:
        """Every `<kind ...>` whose attributes include the ones given. `kind`, not `name`: `name`
        is an HTML attribute and would collide with the keywords this is filtered by."""
        return [
            found for tag, found in self.starts
            if tag == kind and all(found.get(k) == v for k, v in attrs.items())
        ]


def week_path(data_dir: Path, iso: str) -> Path:
    return data_dir / "weeks" / f"{WHO}-{iso}.md"


# --- the box is the file ------------------------------------------------------------------------


def test_the_box_holds_the_file_and_the_revision_it_was_read_at(web: TestClient, seeded_dir: Path):
    """The text a browser would hand back, compared with the bytes on disk. Not a substring."""
    on_disk = week_path(seeded_dir, W32).read_bytes()
    page = Page(web.get("/me/edit").text)

    assert page.box == on_disk.decode("utf-8")
    assert page.tag("input", id="revision") == [
        {"type": "hidden", "name": "revision", "id": "revision",
         "value": weekfs.sha256_bytes(on_disk)}
    ]
    # The same revision the API would hand a script, because they are the same file.
    assert web.get(f"/api/draft/{WHO}/{W32}").json()["revision"] == weekfs.sha256_bytes(on_disk)


def test_the_box_is_a_file_and_not_prose(web: TestClient):
    """Monospace is a stylesheet's business; these three are the page's, and they are what stops a
    browser from correcting somebody's status word or re-wrapping a field."""
    box = Page(web.get("/me/edit").text).tag("textarea", id="content")
    assert len(box) == 1
    assert box[0]["spellcheck"] == "false"
    assert box[0]["wrap"] == "off"
    assert "readonly" not in box[0]


def test_a_did_line_that_closes_the_textarea_cannot_break_out_of_it(
    web: TestClient, seeded_dir: Path
):
    """The ugly case that would be invisible: the page still looks right and the file is not what
    is in the box any more.

    Written through the real save path, so what is being read back is a record — the same bytes
    week.py will parse and the same bytes the next save is diffed against.
    """
    draft = web.get(f"/api/draft/{WHO}/{W32}").json()
    content = (
        draft["content"]
        + f"\n## breakout\n\n### [T9] a task whose did is markup\n"
        f"- status: wip\n- did: {BREAKOUT}\n"
    ).encode("utf-8")
    saved = web.put(
        f"/api/draft/{WHO}/{W32}", content=content,
        headers={"If-Match": draft["revision"], "X-WR-CSRF": web.wr_csrf},
    )
    assert saved.status_code == 200, saved.text
    assert week_path(seeded_dir, W32).read_bytes() == content

    raw = web.get("/me/edit").text
    page = Page(raw)

    # One box, opened once and closed once. Two ends is what a break-out looks like.
    assert [t for t, _ in page.starts].count("textarea") == 1
    assert page.ends.count("textarea") == 1
    # The whole file is in it, the dangerous line included, as TEXT.
    assert page.box == content.decode("utf-8")
    assert BREAKOUT in page.box
    # And nothing of it reached the document as markup: the page's only script is the editor's.
    assert [attrs for tag, attrs in page.starts if tag == "script"] == [
        {"src": "/static/editor.js", "defer": ""}
    ]
    assert "<script>" not in raw
    assert BREAKOUT not in raw  # it is only ever there escaped
    # The page below the box is intact — the buttons and the toolbar are still real elements.
    assert page.tag("button", id="save") and page.tag("button", id="validate")
    assert page.tag("header", **{"class": "bar"})


def test_a_file_an_editor_re_saved_opens_without_being_repaired(
    web: TestClient, seeded_dir: Path
):
    """The BOM-and-CRLF case, and what each half of the page does with it.

    The FILE is untouched: this server never repairs bytes, and `/report/{who}/file/{iso}` still
    hands the BOM over. The BOX is a decode — `utf-8-sig`, so the marker is not shown to somebody
    as a stray character at the start of their first line — and the CRLF is left exactly as it is,
    because a line ending is text and the BOM is not. The REVISION is the sha of the bytes on disk
    and not of the decode, so a save is still checked against the file that is really there.
    """
    ugly = (
        "﻿# nora — 2026-W32\r\n\r\n## lsio-driver\r\n\r\n### [T1] a task\r\n"
        "- status: wip\r\n- did: something\r\n"
    ).encode("utf-8")
    weekfs.atomic_write(seeded_dir, Path("weeks") / f"{WHO}-{W32}.md", ugly)

    page = Page(web.get("/me/edit").text)
    assert page.box == ugly.decode("utf-8-sig")
    assert not page.box.startswith("﻿")
    assert "\r\n" in page.box
    assert page.tag("input", id="revision")[0]["value"] == weekfs.sha256_bytes(ugly)

    assert week_path(seeded_dir, W32).read_bytes() == ugly
    assert web.get(f"/report/{WHO}/file/{W32}").content == ugly


def test_a_legacy_suffix_keeps_its_name_through_the_editor_and_the_save(
    web: TestClient, seeded_dir: Path
):
    """One week is one file, whatever it is called. A `.txt` week imported years ago opens, saves
    back into itself, and never quietly becomes a second file with the same content."""
    original = week_path(seeded_dir, W32).read_bytes()
    week_path(seeded_dir, W32).rename(seeded_dir / "weeks" / f"{WHO}-{W32}.txt")

    page = web.get("/me/edit")
    assert page.status_code == 200
    assert f"{WHO}-{W32}.txt" in page.text
    assert Page(page.text).box == original.decode("utf-8")

    draft = web.get(f"/api/draft/{WHO}/{W32}").json()
    saved = web.put(
        f"/api/draft/{WHO}/{W32}", content=(draft["content"] + "> a line\n").encode(),
        headers={"If-Match": draft["revision"], "X-WR-CSRF": web.wr_csrf},
    )
    assert saved.status_code == 200
    assert saved.json()["filename"] == f"{WHO}-{W32}.txt"
    assert not week_path(seeded_dir, W32).exists()
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.txt").read_bytes().endswith(b"> a line\n")


def test_a_week_week_py_has_findings_about_still_opens_for_writing(
    web: TestClient, seeded_dir: Path
):
    """A duplicate id and a task with no id are findings, not refusals. The editor is where they
    get fixed, so it must be the last page to refuse to draw."""
    messy = (
        b"# nora\n\n## d\n\n### [T1] one\n- status: wip\n\n### [T1] the same id again\n"
        b"- status: wip\n\n### a task nobody gave an id\n- status: nearly\n"
    )
    weekfs.atomic_write(seeded_dir, Path("weeks") / f"{WHO}-{W32}.md", messy)

    page = web.get("/me/edit")
    assert page.status_code == 200
    box = Page(page.text)
    assert box.box == messy.decode("utf-8")
    assert "readonly" not in box.tag("textarea", id="content")[0]
    assert "disabled" not in box.tag("button", id="save")[0]
    # And the page around it still draws.
    assert web.get(f"/report/{WHO}").status_code == 200
    assert web.get("/manual").status_code == 200


def test_the_file_the_editor_shows_is_the_one_the_link_beside_it_serves(
    web: TestClient, seeded_dir: Path
):
    """`The file itself` opens the record. It has to be the same thing the box is holding."""
    page = web.get("/me/edit").text
    assert f'href="/report/{WHO}/file/{W32}"' in page
    served = web.get(f"/report/{WHO}/file/{W32}")
    assert served.content == week_path(seeded_dir, W32).read_bytes()
    assert textarea_of(page) == served.text


# --- what the page says about the week -----------------------------------------------------------


def test_the_line_above_the_box_says_when_this_week_locks(web: TestClient, cfg):
    """Not a refusal and not from errors.py — nothing is being refused. It is the fact that decides
    whether somebody finishes their report today or on Monday."""
    page = web.get("/me/edit").text
    assert cfg.timezone == TIMEZONE
    assert (
        f"This week locks Sunday {clock.sunday_of(W32)} 24:00 ({TIMEZONE})." in page
    )
    assert clock.sunday_of(W32) == "2026-08-09"


def test_a_locked_week_opens_read_only_and_can_still_be_previewed(web: TestClient):
    """Reading a past week is allowed and previewing it is reading. Only the two that write go."""
    response = web.get(f"/me/edit?iso={W28}")
    page = Page(response.text)

    assert errors.locked(W28, clock.sunday_of(W28), file_exists=True).text in shown(response)
    assert "readonly" in page.tag("textarea", id="content")[0]
    assert "disabled" in page.tag("button", id="save")[0]
    assert "disabled" in page.tag("button", id="validate")[0]

    preview = [a for t, a in page.starts if t == "button" and a.get("type") == "submit"]
    assert any("disabled" not in a for a in preview), "Preview was disabled on a locked week"
    assert page.tag("form", id="editor")[0]["action"] == f"/api/preview/{WHO}/{W28}"


def test_a_week_with_no_file_offers_to_start_it_instead_of_an_empty_box(web: TestClient):
    """An empty textarea would be a draft of a week that does not exist, and saving it would make
    one. The offer runs week.py's own `--new-week` instead."""
    response = web.get("/me/edit?iso=2026-W20")
    raw = response.text
    page = Page(raw)

    assert errors.no_file(WHO, "2026-W20", W28, W32).text in shown(response)
    assert "<textarea" not in raw
    # `type="hidden"` in the filter: the week-picker at the top of the page has a visible input of
    # the same name, and it is the hidden one that decides which week gets created.
    assert page.tag("input", name="iso", type="hidden") == [
        {"type": "hidden", "name": "iso", "value": "2026-W20"}
    ]
    assert page.tag("form", action="/start-week")
    assert "Start 2026-W20" in raw


def test_the_editor_never_saves_by_itself(web: TestClient):
    """There is no autosave and there never will be: a save writes a file in weeks/, a git commit
    with somebody's name on it and an audit row. Half-typed text saved by a timer is a RECORD of a
    week nobody finished writing, made by a program, on somebody else's behalf.

    Asserted against the script the page actually serves, because that is where a timer would go.
    """
    script = web.get("/static/editor.js")
    assert script.status_code == 200
    body = re.sub(r"/\*.*?\*/", "", script.text, flags=re.S)
    for timer in ("setInterval", "setTimeout", "requestIdleCallback"):
        assert timer not in body, timer
    # Save is a button a human presses, and leaving with unsaved text asks first.
    assert "beforeunload" in body
    assert 'getElementById("save").addEventListener("click"' in body
