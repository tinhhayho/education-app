"""`/search` — one literal substring across the week files somebody may read, as a page.

The service is `services.search_weeks`, which the MCP tool has been calling since P7 and which is
tested against an assistant in test_mcp_tools.py. What this file is about is the page, and four
things decided there:

  * **The line is shown verbatim.** Not stripped, not shortened, not highlighted. A continuation
    line in a week file is two-space indented, and a page that collapsed the indent would be
    quoting somebody's record inaccurately. Escaping is Jinja's job and it is checked here, because
    a week file is prose somebody typed and `<b>` in it is four characters and not markup.
  * **A search sees exactly what its caller may read.** The wrong answer is not a refusal — it is a
    line out of somebody else's report on the page. So the assertion is that the text is nowhere in
    the document, not merely that a status code was 403.
  * **A file that will not decode is NAMED**, in the catalogue's own sentence, rather than skipped.
    A search that quietly ignored one would answer "no" to a question it never asked.
  * **It is a GET and it writes nothing.** The query is in the address bar, so a search is a link
    somebody can send; there is no CSRF token on the form because nothing changes.
"""
from __future__ import annotations

import html
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import errors, services, weekfs

from .conftest import BROWSER, WHO, flat, grant_view, shown

W26, W27 = "2026-W26", "2026-W27"

# A week with the three things a results table can get wrong: two-space indentation on a
# continuation line, characters that are markup in HTML and text in a week file, and a line that is
# only interesting because of where it sits in the file.
AWKWARD = (
    "# nora — 2026-W26\n"
    "\n"
    "## lsio-driver\n"
    "\n"
    "### [T9] the <b>second</b> SPI port & the ring buffer\n"
    "- status: wip\n"
    "- did: three things\n"
    "  - measured the needle against the scope\n"
    "- next: read the erratum\n"
)

LINE_CELL = re.compile(r'<td class="mono line">(.*?)</td>', re.S)


def lines_on(response) -> list[str]:
    """Every matched line the page is showing, as the characters that are in the file."""
    return [html.unescape(cell) for cell in LINE_CELL.findall(response.text)]


def put(data_dir: Path, name: str, content: bytes) -> None:
    weekfs.atomic_write(data_dir, Path("weeks") / name, content)


@pytest.fixture
def awkward(seeded_dir: Path) -> Path:
    put(seeded_dir, f"{WHO}-{W26}.md", AWKWARD.encode("utf-8"))
    return seeded_dir


# --- the door -------------------------------------------------------------------------------------


def test_a_stranger_is_sent_to_sign_in(client: TestClient, seeded_dir):
    response = client.get("/search?q=pinmux", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_it_is_a_get_and_there_is_no_other_way_to_ask(web: TestClient):
    """A POST would give the same answer at an address nobody can send, and asking a browser
    whether to submit the form again on every reload."""
    assert web.post("/search", data={"q": "pinmux"}).status_code == 405
    page = web.get("/search").text
    assert '<form class="row" method="get" action="/search">' in page
    # The only form on this page that posts is Sign out, in the toolbar.
    assert re.findall(r'<form[^>]*method="post"[^>]*action="([^"]*)"', page) == ["/logout"]


# --- an empty box ----------------------------------------------------------------------------------


def test_an_empty_query_renders_the_form_and_searches_nothing(web: TestClient, awkward: Path):
    page = shown(web.get("/search"))
    assert "Nothing has been searched yet" in flat(page)
    # No results table, and no claim about how many lines matched.
    assert '<table class="grid search">' not in page
    assert "matching line" not in page


def test_the_form_comes_back_holding_what_was_typed(web: TestClient, awkward: Path):
    """So that a second search is an edit of the first rather than a retype."""
    page = web.get("/search?q=needle").text
    assert 'value="needle"' in page


# --- what a match looks like -------------------------------------------------------------------------


def test_a_match_is_the_whole_line_with_its_week_its_file_and_its_number(
    web: TestClient, awkward: Path
):
    response = web.get("/search?q=needle")
    page = shown(response)

    assert lines_on(response) == ["  - measured the needle against the scope"]
    assert W26 in page and f"{WHO}-{W26}.md" in page
    # Line 8 of the file, counted from 1 — the same number `week.py --dump` and an editor would use.
    assert AWKWARD.splitlines()[7] == "  - measured the needle against the scope"
    assert "<td class=\"mono nowrap\">8</td>" in response.text


def test_the_indentation_of_a_continuation_line_survives(web: TestClient, awkward: Path):
    """Two spaces are how week.py knows a line belongs to the field above it. A page that stripped
    them would be quoting the file as something the file does not say."""
    (line,) = lines_on(web.get("/search?q=needle"))
    assert line.startswith("  - "), repr(line)
    assert "white-space: pre-wrap" in web.get("/static/wr.css").text


def test_markup_in_a_week_file_is_four_characters_and_not_markup(web: TestClient, awkward: Path):
    """`<b>` in somebody's task title is a thing they typed. It reaches the page as text."""
    response = web.get("/search?q=SPI+port")
    assert lines_on(response) == ["### [T9] the <b>second</b> SPI port & the ring buffer"]
    assert "<b>second</b>" not in response.text
    assert "&lt;b&gt;second&lt;/b&gt;" in response.text and "&amp;" in response.text


def test_a_search_that_matches_nothing_says_so_and_shows_no_table(web: TestClient, awkward: Path):
    response = web.get("/search?q=nothing-in-any-file")
    assert response.status_code == 200
    assert "0 matching lines" in flat(shown(response))
    assert '<table class="grid search">' not in response.text


def test_it_is_a_substring_and_never_a_pattern(web: TestClient, awkward: Path):
    """`p.nmux` is a regular expression that would match, and it is not what was asked for."""
    assert lines_on(web.get("/search?q=pinmux"))
    assert lines_on(web.get("/search?q=p.nmux")) == []


def test_case_is_ignored_and_the_page_says_it_is(web: TestClient, awkward: Path):
    page = flat(shown(web.get("/search?q=NEEDLE")))
    assert lines_on(web.get("/search?q=NEEDLE"))
    assert "case ignored" in page


# --- whose weeks ------------------------------------------------------------------------------------


def test_the_picker_holds_exactly_the_people_this_caller_may_read(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    page = web.get("/search").text
    assert '<option value="nora"' in page
    assert '<option value="hoa"' not in page, "no grant yet"

    grant_view(conn, reporter, colleague, manager)
    page = web.get("/search").text
    assert '<option value="hoa"' in page
    assert '<option value="">everybody you may read</option>' in page


def test_a_reporter_never_sees_a_line_of_a_report_they_may_not_read(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager, seeded_dir: Path
):
    """The wrong answer here is not a refusal. It is hoa's sentence appearing on nora's page."""
    put(seeded_dir, f"hoa-{W26}.md",
        b"# hoa - 2026-W26\n\n## antenna rig\n\n### [H1] the needle in the haystack\n")

    blind = web.get("/search?q=needle")
    assert "haystack" not in blind.text
    assert "hoa" not in flat(shown(blind))

    grant_view(conn, reporter, colleague, manager)
    seeing = web.get("/search?q=needle")
    assert any("haystack" in line for line in lines_on(seeing))


def test_naming_somebody_you_may_not_read_is_the_catalogue_sentence_on_a_page(
    web: TestClient, colleague
):
    """Hand-typed into the address bar, because the select cannot offer it. The service refuses it
    before a file is opened, and the page shows that sentence and no results."""
    response = web.get("/search?q=needle&who=hoa", headers=BROWSER)
    assert response.status_code == 403
    assert errors.permission_denied(WHO, "hoa").text in shown(response)

    unknown = web.get("/search?q=needle&who=nobody", headers=BROWSER)
    assert unknown.status_code == 404
    assert errors.unknown_who("nobody").text in shown(unknown)


def test_one_named_person_narrows_the_search_to_them(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager, seeded_dir: Path
):
    put(seeded_dir, f"hoa-{W26}.md",
        b"# hoa - 2026-W26\n\n## antenna rig\n\n### [H1] the needle in the haystack\n")
    put(seeded_dir, f"{WHO}-{W26}.md", AWKWARD.encode("utf-8"))
    grant_view(conn, reporter, colleague, manager)

    everybody = web.get("/search?q=needle")
    assert len(lines_on(everybody)) == 2

    just_hoa = web.get("/search?q=needle&who=hoa")
    assert [line for line in lines_on(just_hoa) if "haystack" in line] == lines_on(just_hoa)
    assert 'value="hoa" selected' in just_hoa.text


# --- the two things a list of hits has to admit ---------------------------------------------------


def test_hitting_the_cap_is_said_as_a_cap_and_not_as_a_first_page(
    web: TestClient, seeded_dir: Path
):
    """200 hits is a question with the wrong shape rather than page one. There is no page two, so
    the sentence must not read like there is."""
    body = "".join(f"- link: MR !{n} needle\n" for n in range(300))
    put(seeded_dir, f"{WHO}-{W26}.md",
        f"# nora — {W26}\n\n## lsio-driver\n\n### [T9] a task\n{body}".encode("utf-8"))

    response = web.get("/search?q=needle")
    page = flat(shown(response))

    assert len(lines_on(response)) == services.SEARCH_CAP == 200
    assert f"The first {services.SEARCH_CAP} matching lines are listed and the search stopped there" in page
    assert "there are more. This is a cap and not a first page" in page


def test_a_file_that_cannot_be_decoded_is_named_in_the_catalogues_own_words(
    web: TestClient, seeded_ctx, nora, seeded_dir: Path
):
    """Named, never skipped — and in `errors.file_unreadable`'s sentence, which is week.py's
    sentence with the filename in front of it. One wording for the page, the API and the agent."""
    put(seeded_dir, f"{WHO}-{W27}.md", "# nora\n\n## radio\n\n### [T9] caf\xe9 pinmux\n".encode("latin-1"))
    said = services.search_weeks(seeded_ctx, nora, "pinmux")["unsearchable"]
    assert len(said) == 1 and said[0]["filename"] == f"{WHO}-{W27}.md"

    page = flat(shown(web.get("/search?q=pinmux")))
    assert said[0]["error"] in page
    assert said[0]["error"].startswith(f"{WHO}-{W27}.md is not UTF-8 text (byte")
    assert "whether that text is in them is not known" in page


def test_an_ordinary_search_says_nothing_about_files_it_could_read(web: TestClient, awkward: Path):
    assert "Not searched" not in shown(web.get("/search?q=needle"))


# --- the bar around it ------------------------------------------------------------------------------


def test_a_reporter_gets_their_own_toolbar_and_not_a_managers(web: TestClient, awkward: Path):
    page = web.get("/search").text
    assert '<a class="btn" href="/me">My week</a>' in page
    assert 'href="/me/tokens"' in page
    assert '<span class="tag">manager</span>' not in page
    assert 'href="/dashboard"' not in page


def test_a_manager_keeps_the_bar_they_arrived_on_and_the_button_is_lit(boss_web: TestClient):
    page = boss_web.get("/search").text
    assert '<span class="tag">manager</span>' in page
    assert '<a class="btn on" href="/search">Search</a>' in page
    assert 'href="/dashboard"' in page


@pytest.mark.parametrize("url", ["/me", "/manual", "/me/tokens"])
def test_the_reporters_toolbar_has_a_way_in(web: TestClient, url):
    assert '<a class="btn" href="/search">Search</a>' in web.get(url).text


def test_the_toolbar_on_a_colleagues_page_has_it_too(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    """Reading somebody else's report is exactly when "where did they write that" gets asked."""
    grant_view(conn, reporter, colleague, manager)
    assert '<a class="btn" href="/search">Search</a>' in web.get("/u/hoa").text
