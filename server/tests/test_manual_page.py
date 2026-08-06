"""`/manual` — the form's own manual, formatted for the person reading it.

Everything in the `<pre>` is week.py's text. Not a paraphrase, not an excerpt, not a rewrite that
reads better on a web page: the manual is what is printed at the top of every form this person will
ever be given, and a page that said it differently would be a second answer to what the form means.

One line of it cannot be written down in advance and is the reason this is generated rather than
served as a static document — `The next free id is T6.` is a fact about THIS person's weeks,
counted over every task and every question they have ever had. So it is asked of week.py's own
`_next_id`, on this person's own history, and the tests below compare the page with that
computation rather than with a number typed here.

Around it: the status vocabulary out of `mod.STATUSES` (so the set on the page cannot drift from
the set the tool reads), and the two tables that say `did` and `effort` each have three answers and
that none of them means either of the others. Those two are the laws people break, and the page is
where they are spelled out for somebody who has not read AGENTS.md.
"""
from __future__ import annotations

import html
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from server import auth, services, weekfs

from .conftest import WEDNESDAY_W32, WHO, sign_in_web

W32, W33 = "2026-W32", "2026-W33"


@pytest.fixture
def other_browser(
    client: TestClient, conn: sqlite3.Connection, manager, seeded_dir, fake_now
) -> TestClient:
    """`hai`, with no weeks at all, in a browser of their own.

    A second client and not a second cookie on the first: the two manuals are compared with each
    other in one test, and a shared client would be comparing a page with itself.
    """
    fake_now(WEDNESDAY_W32)
    other = TestClient(client.app)
    sign_in_web(other, conn, auth.create_user(conn, "hai", "hai-password", display_name="Hai"))
    return other


def flat(page: str) -> str:
    """The page un-escaped with every run of whitespace collapsed.

    A sentence in a template is wrapped at eighty columns, so a test that searched the raw source
    for one would be asserting where the line breaks are rather than what the page says.
    """
    return " ".join(html.unescape(page).split())


def manual_block(page: str) -> str:
    """The text inside `<pre class="manual">`, un-escaped: what a reader actually sees."""
    found = re.findall(r'<pre class="manual">(.*?)</pre>', page, re.S)
    assert found, "the manual page has no manual on it"
    return html.unescape(found[0])


def rows_of(page: str, heading: str) -> list[list[str]]:
    """The `<tbody>` rows of the table that follows `heading`, as lists of cell text."""
    after = page.split(heading, 1)
    assert len(after) == 2, heading
    body = re.search(r"<tbody>(.*?)</tbody>", after[1], re.S)
    assert body is not None, heading
    return [
        [html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()
         for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S)
    ]


def next_id_of(ctx, who: str) -> str:
    """week.py's own answer, over this person's own weeks — `_next_id` on `discover`'s sequence.

    Private in week.py and used anyway, which is the same decision `weekmod.manual` makes and for
    the same reason: re-deriving it here would be a second implementation of the one line on this
    page that is a fact rather than a constant, and the two would disagree the first time somebody
    put a `[T12]` in the question ledger.
    """
    mod = ctx.mod
    found, _notes = mod.discover(who)
    return mod._next_id([mod.parse_week(p, i) for i, p in found])


# --- it is week.py's manual, for this person --------------------------------------------------------


def test_the_block_on_the_page_is_the_manual_the_next_form_would_print(
    web: TestClient, boot, seeded_ctx, nora
):
    """Compared with the form week.py itself would write NEXT — 2026-W32 is already on record, so
    the form this person is actually going to be given is 2026-W33's, and the id it prints is
    counted over every week they have, this one included."""
    content, _out, _err, code = weekfs.staged_new_week(boot, WHO, W33)
    assert code == 0 and content is not None
    theirs = "\n".join(
        line for line in content.decode("utf-8").splitlines() if line.startswith(">")
    )

    block = manual_block(web.get("/manual").text)
    assert block == theirs
    # And it is the same text the service hands every other caller.
    assert block == services.manual(seeded_ctx, nora, WHO, W32)["text"]


def test_the_next_free_id_is_week_pys_own_count_over_this_persons_history(
    web: TestClient, ctx
):
    """The one line nobody could write down in advance. T1..T5 are in the four fixture files."""
    computed = next_id_of(ctx, WHO)
    assert computed == "T6"
    assert f"The next free id is {computed}." in manual_block(web.get("/manual").text)


def test_a_new_task_id_moves_the_number_the_page_prints(web: TestClient, ctx):
    """A fact about the weeks, not a constant. Save one with a higher id and the page follows."""
    draft = web.get(f"/api/draft/{WHO}/{W32}").json()
    saved = web.put(
        f"/api/draft/{WHO}/{W32}",
        content=(
            draft["content"] + "\n## later\n\n### [T41] a task with a high id\n- status: next\n"
        ).encode(),
        headers={"If-Match": draft["revision"], "X-WR-CSRF": web.wr_csrf},
    )
    assert saved.status_code == 200
    assert next_id_of(ctx, WHO) == "T42"
    assert "The next free id is T42." in manual_block(web.get("/manual").text)


def test_the_manual_names_the_person_and_the_command_they_would_type(web: TestClient, ctx):
    """`{invoke}` and `{who}` are settled by week.py when it formats the form. On a copy of the
    tool that travels alone, `invoke` is `python3 week.py` — which is what the history download
    contains and what the page tells people to run."""
    page = web.get("/manual").text
    block = manual_block(page)

    assert ctx.mod.INVOKE == "python3 week.py"
    assert f"python3 week.py --new-week {WHO}" in block
    assert f"See the whole history: python3 week.py {WHO}" in block
    # And at the bottom of the page, the three commands for a terminal.
    assert f"python3 week.py --dump weeks/{WHO}-{W32}.md" in flat(page)
    assert 'href="/me/history.zip"' in page


def test_the_manual_reads_before_anybody_has_any_weeks(fresh: TestClient, ctx, boot):
    """The third choice on the first day, and it has to work before anything exists. The id it
    prints is the one the FIRST form — sample or blank — would print, because both count over a
    history of nothing."""
    assert next_id_of(ctx, "moc") == "T1"
    block = manual_block(fresh.get("/manual").text)
    assert "The next free id is T1." in block
    assert "python3 week.py --new-week moc" in block

    for sample in (False, True):
        content, _out, _err, code = weekfs.staged_new_week(boot, "moc", W32, sample=sample)
        assert code == 0 and content is not None
        theirs = "\n".join(
            line for line in content.decode("utf-8").splitlines() if line.startswith(">")
        )
        assert theirs == block, f"sample={sample}"


# --- the vocabulary the manual refers to ------------------------------------------------------------


def test_the_status_table_is_week_pys_closed_set_and_nothing_else(web: TestClient, ctx):
    """Built from `mod.STATUSES`, so the set on the page cannot drift from the set the tool reads.
    Six words, in the tool's own order, with the tool's own two descriptions of each."""
    page = web.get("/manual").text
    rows = rows_of(page, "<h2>The status vocabulary</h2>")

    assert len(rows) == len(ctx.mod.STATUSES) == 6
    for (word, (short, long)), row in zip(ctx.mod.STATUSES.items(), rows):
        assert row[0] == word
        assert row[1] == short
        assert row[2].startswith(long)
        assert row[2].endswith("Closes the task.") == (word in ctx.mod.CLOSED)

    # And the manual's own line about the set says the same six words.
    assert (
        "3. status is one of: " + " ".join(ctx.mod.STATUSES) in manual_block(page)
    )
    assert "Blank means <b>nobody said</b>" in page


def test_did_has_three_answers_and_the_page_says_all_three(web: TestClient, ctx):
    """Law 5. Blank means nobody said, `-` means somebody decided, prose is what happened — and
    the page has to carry all three, because merging two of them is the edit this tool exists to
    prevent and nobody merges what they have been told apart."""
    page = web.get("/manual").text
    rows = rows_of(page, f"<h2><code>{ctx.mod.DID}</code> has three answers</h2>")

    assert [row[0] for row in rows] == ["blank", ctx.mod.DASHES[0], "prose"]
    assert "nothing was written down" in rows[0][1]
    assert "deliberately did not touch it" in rows[1][1]
    assert rows[2][1] == "this is what happened"
    assert f"Blank and <code>{ctx.mod.DASHES[0]}</code> never merge." in page


def test_effort_has_three_answers_and_is_never_invented(web: TestClient, ctx):
    """Law 6. Blank is TBD and counts in no total; a dash is "not tracked that way"; a number is
    days. Nothing is ever estimated from prose, from a status, or from the length of a week."""
    page = web.get("/manual").text
    rows = rows_of(page, f"<h2><code>{ctx.mod.EFFORT}</code> is optional and never invented</h2>")

    assert len(rows) == 3
    assert rows[0][0] == "blank"
    assert "nobody wrote it down" in rows[0][1] and "TBD" in rows[0][1]
    assert rows[1][0] == ctx.mod.DASHES[0]
    assert "not tracked that way" in rows[1][1]
    assert "days" in rows[2][1]
    assert (
        "Nothing is ever estimated from prose, from a status, or from how many days there are in "
        "a week." in flat(page)
    )


def test_the_manual_is_the_same_text_for_everybody_except_the_facts_about_them(
    web: TestClient, other_browser: TestClient
):
    """Two people, one manual, two different next ids and two different names. Nothing else about
    the text is personal, and nothing about it is a paraphrase."""
    mine = manual_block(web.get("/manual").text)
    theirs = manual_block(other_browser.get("/manual").text)
    assert mine != theirs
    assert "The next free id is T6." in mine
    assert "The next free id is T1." in theirs
    assert mine.replace(WHO, "hai").replace("id is T6.", "id is T1.") == theirs
