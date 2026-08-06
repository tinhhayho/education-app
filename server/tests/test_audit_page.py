"""The audit page: what this server did, and the one page that can only be read.

There are two audit trails in this system and this is one of them — `git log` in the data directory
is the record of what the FILES say, and this table is the record of what the SERVER did. They meet
at the commit column, and both of those facts are asserted below.

What this module is for:

  * **Every admin mutation is findable here.** Not "audit rows exist" — each of the eight things a
    manager can do is performed through its own form and then looked up by its own action, with the
    actor, the door and the subject on the row. A button that quietly wrote nothing down would fail
    exactly one of these and name itself.
  * **The filters narrow, and they narrow the way they are documented to.** `actor` is exact and
    `subject` is a substring, because an actor is one name and a subject is `nora/2026-W31` or
    `hoa->nora` and the useful question about it is "everything that mentions nora".
  * **The page never mutates anything.** There is no POST to it, the table is append-only in SQLite
    itself, and reading it a dozen times adds no row — so it has no CSRF surface at all, which is
    why it is the one manager page with no token in it.
  * **A refusal leaves no trace here**, because nothing happened. The audit table is what happened,
    not what was attempted — with the one deliberate exception of a failed sign-in, which is an
    attempt worth recording and is recorded as one.
"""
from __future__ import annotations

import html
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from server import audit, db, services

from .conftest import WHO, flat, shown, web_client

W29, W32 = "2026-W29", "2026-W32"

CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
ROW_RE = re.compile(r"<tr>(.*?)</tr>", re.S)

# The seven columns of the audit table, in the order the page draws them.
AT, ACTOR, VIA, ACTION, SUBJECT, DETAIL, COMMIT = range(7)


def rows_on(response) -> list[tuple[str, ...]]:
    """The audit table's DATA rows, one tuple of seven cells each, as a reader sees them.

    Read off the rendered page and not out of the JSON, because this module is about the page: a
    filter that worked in the service and dropped its rows in the template would pass every test
    that asked the service.

    Seven cells exactly, which is what drops the one row that is not a row — the `colspan` cell
    saying nothing matched. That sentence is an assertion of its own (see `says_nothing_matched`)
    and counting it as data would make every "this filter found none" test pass on a table with one
    thing in it.
    """
    body = response.text.split("<tbody>")[1].split("</tbody>")[0]
    cells = [
        tuple(html.unescape(cell).strip() for cell in CELL_RE.findall(tr))
        for tr in ROW_RE.findall(body)
    ]
    return [row for row in cells if len(row) == 7]


def says_nothing_matched(response) -> bool:
    return "Nothing matches that filter." in shown(response)


def actions_on(response) -> list[str]:
    return [row[ACTION] for row in rows_on(response)]


@pytest.fixture
def everything(boss_web: TestClient, app, conn: sqlite3.Connection, reporter) -> TestClient:
    """The manager, having done every one of the eight things a manager can do, through the forms.

    One fixture rather than eight lines in each test, because what most of these tests want is a
    table with something of every kind in it — and because doing them through the forms is what
    makes "every mutation is on this page" a claim about the buttons rather than about services.py.
    """
    csrf = boss_web.wr_csrf
    boss_web.post("/admin/users", data={"csrf": csrf, "username": "moi", "display_name": "Moi"})
    boss_web.post("/admin/users/moi/deactivate", data={"csrf": csrf})
    boss_web.post("/admin/users/moi/reactivate", data={"csrf": csrf})
    boss_web.post("/admin/users/moi/reset-password", data={"csrf": csrf})
    boss_web.post("/admin/grants", data={"csrf": csrf, "viewer": "hoa", "subject": WHO})
    boss_web.post("/admin/grants/revoke", data={"csrf": csrf, "viewer": "hoa", "subject": WHO})
    boss_web.post("/admin/reopen", data={"csrf": csrf, "username": WHO, "iso": W29, "note": "why"})
    boss_web.post("/admin/relock", data={"csrf": csrf, "username": WHO, "iso": W29})
    return boss_web


# --- every mutation is findable ------------------------------------------------------------------


MUTATIONS = [
    (audit.USER_CREATE, "moi"),
    (audit.USER_DEACTIVATE, "moi"),
    (audit.USER_REACTIVATE, "moi"),
    (audit.PASSWORD_RESET, "moi"),
    (audit.GRANT_CREATE, f"hoa->{WHO}"),
    (audit.GRANT_REVOKE, f"hoa->{WHO}"),
    (audit.WEEK_REOPEN, f"{WHO}/{W29}"),
    (audit.WEEK_RELOCK, f"{WHO}/{W29}"),
]


@pytest.mark.parametrize("action,subject", MUTATIONS)
def test_every_admin_mutation_is_on_this_page_with_who_did_it(everything, action, subject):
    """One row, this manager, through the browser door, about this subject. A mutation missing
    from here is a change to somebody's team that nothing recorded."""
    (row,) = rows_on(everything.get("/audit", params={"action": action}))
    assert row[ACTION] == action
    assert row[SUBJECT] == subject
    assert (row[ACTOR], row[VIA]) == ("boss", audit.VIA_WEB)
    assert row[AT].endswith("Z"), "the instant, as the column holds it"


def test_the_whole_page_reads_newest_first(everything):
    """A log is read from the top. The order is by id and not by the clock, so two things that
    happened inside one second are still in the order they happened."""
    seen = actions_on(everything.get("/audit"))
    assert seen[:8] == [action for action, _ in reversed(MUTATIONS)]
    assert seen[-1] in (audit.WEEKPY_SYNC, audit.SERVER_START), (
        "the oldest rows are this process opening the data directory"
    )

    ids = [row["id"] for row in everything.get("/api/admin/audit").json()["rows"]]
    assert ids == sorted(ids, reverse=True)


def test_a_reporters_own_write_is_here_too_and_carries_its_commit(
    boss_web: TestClient, app, conn: sqlite3.Connection, reporter, data_dir
):
    """The two trails meet at this column: a row that changed a file carries the hash of the commit
    that changed it, in the same twelve characters `git log --oneline` prints."""
    theirs = web_client(app, conn, reporter)
    path = data_dir / "weeks" / f"{WHO}-{W32}.md"
    was = path.read_bytes()
    saved = theirs.put(
        f"/api/draft/{WHO}/{W32}", content=was + b"\n",
        headers={"If-Match": f'"{services.revision_of(was)}"', "X-WR-CSRF": theirs.wr_csrf},
    )
    assert saved.status_code == 200

    (row,) = rows_on(boss_web.get("/audit", params={"action": audit.DRAFT_WRITE}))
    assert (row[ACTOR], row[VIA], row[SUBJECT]) == (WHO, audit.VIA_WEB, f"{WHO}/{W32}")
    assert len(row[COMMIT]) == 12
    full = conn.execute(
        "SELECT git_commit FROM audit WHERE action = ?", (audit.DRAFT_WRITE,)
    ).fetchone()[0]
    assert full.startswith(row[COMMIT])


def test_a_row_that_changed_no_file_has_an_empty_commit_column(everything):
    """Empty is the honest answer and not a missing lookup: creating an account changes no file, so
    there is no commit for it to point at."""
    (row,) = rows_on(everything.get("/audit", params={"action": audit.USER_CREATE}))
    assert row[COMMIT] == ""


def test_a_failed_sign_in_is_recorded_and_the_password_never_is(
    boss_web: TestClient, app, conn: sqlite3.Connection
):
    """The one attempt that is worth a row. What is recorded is the name that was typed and the
    address it came from — never the password, which is the whole reason the row is safe to keep."""
    TestClient(app).post("/login", data={"username": WHO, "password": "hunter2"})

    (row,) = rows_on(boss_web.get("/audit", params={"action": audit.LOGIN_FAILED}))
    assert (row[ACTOR], row[SUBJECT], row[VIA]) == (WHO, WHO, audit.VIA_WEB)
    assert row[DETAIL].startswith("ip=")
    assert "hunter2" not in boss_web.get("/audit").text


def test_something_that_was_refused_leaves_no_row_at_all(boss_web: TestClient):
    """The table is what happened. A create that was refused did not happen, so there is nothing
    for it to say — and a manager reading the page is not shown a change that was not made."""
    boss_web.post("/admin/users", data={"csrf": boss_web.wr_csrf, "username": "moi"})
    boss_web.post("/admin/users", data={"csrf": boss_web.wr_csrf, "username": "moi"})
    boss_web.post("/admin/users", data={"csrf": boss_web.wr_csrf, "username": "anna-maria"})

    rows = rows_on(boss_web.get("/audit", params={"action": audit.USER_CREATE}))
    assert [row[SUBJECT] for row in rows] == ["moi"]


# --- the filters -------------------------------------------------------------------------------------


def test_the_action_filter_narrows_to_one_kind(everything):
    assert actions_on(everything.get("/audit", params={"action": audit.GRANT_CREATE})) == [
        audit.GRANT_CREATE
    ]
    assert len(actions_on(everything.get("/audit"))) > 8, "and no filter narrows nothing"


def test_the_actor_filter_is_exact_and_not_a_prefix(everything, conn: sqlite3.Connection):
    """An actor is one name — `boss`, `cli`, `system` — so a partial one matches nobody rather than
    quietly showing everybody whose name starts the same way."""
    audit.record(conn, "cli", audit.VIA_CLI, audit.IMPORT, subject="hoa")

    mine = rows_on(everything.get("/audit", params={"actor": "boss"}))
    assert mine and all(row[ACTOR] == "boss" for row in mine)

    for near_miss in ("bos", "bossy", "BOSS", " boss"):
        response = everything.get("/audit", params={"actor": near_miss})
        assert rows_on(response) == [], near_miss
        assert says_nothing_matched(response)

    (cli_row,) = rows_on(everything.get("/audit", params={"actor": "cli"}))
    assert (cli_row[ACTION], cli_row[VIA]) == (audit.IMPORT, audit.VIA_CLI)


def test_the_subject_filter_is_a_substring_because_a_subject_is_a_compound(everything):
    """`nora/2026-W29` and `hoa->nora` both mention nora, and "everything about nora" is the
    question somebody actually has."""
    about_tinh = rows_on(everything.get("/audit", params={"subject": WHO}))
    # Every row mentions the name — that IS the contract — and the two shapes a subject comes in
    # are both found by the one query. Not an exact set: `weekpy_sync` records the path of the
    # data directory's copy of week.py, and a path can contain a person's name too. A substring
    # filter is honest about that rather than clever about it.
    assert all(WHO in row[SUBJECT] for row in about_tinh)
    assert {f"{WHO}/{W29}", f"hoa->{WHO}"} <= {row[SUBJECT] for row in about_tinh}

    pairs = rows_on(everything.get("/audit", params={"subject": "hoa->"}))
    assert {row[SUBJECT] for row in pairs} == {f"hoa->{WHO}"}
    assert {row[ACTION] for row in pairs} == {audit.GRANT_CREATE, audit.GRANT_REVOKE}

    none = everything.get("/audit", params={"subject": "nobody-at-all"})
    assert rows_on(none) == [] and says_nothing_matched(none)


def test_the_filters_combine_rather_than_replace_each_other(everything):
    both = rows_on(
        everything.get("/audit", params={"action": audit.GRANT_CREATE, "subject": WHO})
    )
    assert [row[ACTION] for row in both] == [audit.GRANT_CREATE]
    neither = everything.get("/audit", params={"action": audit.GRANT_CREATE, "actor": "cli"})
    assert rows_on(neither) == [] and says_nothing_matched(neither)


def test_an_empty_result_says_so_rather_than_drawing_an_empty_table(everything):
    page = shown(everything.get("/audit", params={"actor": "nobody"}))
    assert "Nothing matches that filter." in page


def test_the_form_comes_back_holding_what_was_typed_into_it(everything):
    """A filter box that emptied itself on every search would make paging through a log unusable,
    and the Older link would then be carrying a filter nothing on the page still shows."""
    page = everything.get(
        "/audit", params={"action": audit.GRANT_CREATE, "actor": "boss", "subject": "hoa"}
    ).text
    assert f'<option value="{audit.GRANT_CREATE}" selected>' in page
    assert 'name="actor" size="12" value="boss"' in page
    assert 'name="subject" size="16" value="hoa"' in page


# --- how much of it, and how to see more ----------------------------------------------------------------


def test_the_limit_is_how_many_rows_are_drawn(everything):
    assert len(rows_on(everything.get("/audit", params={"limit": 3}))) == 3
    assert len(rows_on(everything.get("/audit", params={"limit": 1}))) == 1


def test_a_limit_outside_the_range_is_brought_into_it_rather_than_refused(everything):
    """A page is meant to be read, and the ceiling is what stops a filter nobody narrowed from
    being a hundred thousand rows in a browser."""
    assert f'name="limit" size="4" value="{services.AUDIT_PAGE_MAX}"' in (
        everything.get("/audit", params={"limit": 100000}).text
    )
    assert f'name="limit" size="4" value="{services.AUDIT_PAGE}"' in (
        everything.get("/audit", params={"limit": 0}).text
    )


def test_older_rows_are_asked_for_by_id_and_the_end_of_the_log_says_so(everything):
    """`before=<id>` and not an offset: rows are only ever appended, and an offset would re-read
    one row under a different number the moment another arrived."""
    first = everything.get("/audit", params={"limit": 3})
    assert "Older rows" in shown(first)

    (link,) = re.findall(r'href="([^"]+)">Older rows</a>', shown(first))
    assert link.startswith("/audit?limit=3&before=")

    second = everything.get(link)
    assert len(rows_on(second)) == 3
    assert actions_on(second) == [a for a, _ in reversed(MUTATIONS)][3:6]

    ids_first = [r["id"] for r in everything.get(
        "/api/admin/audit", params={"limit": 3}).json()["rows"]]
    ids_second = [r["id"] for r in everything.get(
        "/api/admin/audit", params={"limit": 3, "before": ids_first[-1]}).json()["rows"]]
    assert max(ids_second) < min(ids_first), "older, and no row is on both pages"

    everything_at_once = everything.get("/audit", params={"limit": 200})
    assert "there is nothing older" in flat(shown(everything_at_once))
    assert "Older rows" not in shown(everything_at_once)


def test_the_older_link_carries_the_filter_it_was_made_under(everything):
    """A link that dropped the filter would take somebody from "everything about hoa" to
    "everything anybody did, from row 400", which reads as the filter silently breaking."""
    page = shown(everything.get("/audit", params={"subject": "moi", "limit": 2}))
    (link,) = re.findall(r'href="([^"]+)">Older rows</a>', page)
    assert link.startswith("/audit?subject=moi&limit=2&before=")

    older = everything.get(link)
    assert {row[SUBJECT] for row in rows_on(older)} == {"moi"}


def test_a_before_id_older_than_everything_is_answered_honestly(everything):
    """Asking for rows before id 0 is answered with none of them, rather than quietly handed the
    newest page — which is what an `if before_id:` instead of `is not None` would do."""
    response = everything.get("/audit", params={"before": 0})
    assert rows_on(response) == []
    assert says_nothing_matched(response)


# --- read-only, by the shape of the thing it reads --------------------------------------------------------


def test_there_is_no_way_to_post_to_this_page(everything):
    response = everything.post("/audit", data={"csrf": everything.wr_csrf})
    assert response.status_code == 405


def test_the_only_form_on_the_page_that_writes_is_the_toolbars_sign_out(everything):
    """Which is why this is the one manager page with no CSRF token of its own in it: the filter is
    a GET form, and a GET form changes nothing."""
    page = everything.get("/audit").text
    posts = re.findall(r'<form[^>]*method="post"[^>]*action="([^"]*)"', page)
    assert posts == ["/logout"]
    assert 'method="get" action="/audit"' in page


def test_reading_the_page_writes_nothing_into_the_table_it_is_reading(
    everything, conn: sqlite3.Connection
):
    before = conn.execute("SELECT count(*) FROM audit").fetchone()[0]
    for _ in range(5):
        everything.get("/audit")
        everything.get("/audit", params={"action": audit.USER_CREATE})
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == before


# --- the detail column ------------------------------------------------------------------------------------


def test_the_detail_is_the_row_s_own_json_compacted_into_one_line(
    everything, conn: sqlite3.Connection
):
    """Compact rather than pretty, because it sits in a table cell next to six others, and sorted
    so that two rows of the same action read down the column."""
    (created,) = rows_on(everything.get("/audit", params={"action": audit.USER_CREATE}))
    assert created[DETAIL] == "display_name=Moi generated=true role=reporter"

    stored = conn.execute(
        "SELECT detail FROM audit WHERE action = ? AND subject = 'moi'", (audit.USER_CREATE,)
    ).fetchone()[0]
    assert stored == '{"display_name":"Moi","generated":true,"role":"reporter"}'


def test_a_boolean_reads_as_the_json_it_is_and_not_as_yes_or_no(everything):
    """It should be greppable against the column it came out of."""
    (reopened,) = rows_on(everything.get("/audit", params={"action": audit.WEEK_REOPEN}))
    assert reopened[DETAIL] == f"note=why who={WHO}"

    (relocked,) = rows_on(everything.get("/audit", params={"action": audit.WEEK_RELOCK}))
    assert relocked[DETAIL].startswith("reopen_id=")
    assert relocked[DETAIL].endswith(f"who={WHO}")


def test_a_detail_nothing_here_wrote_is_shown_as_the_text_it_is(
    everything, conn: sqlite3.Connection
):
    """The table is append-only and what is in it is what happened, including something unexpected.
    A row whose detail is not JSON is rendered, not dropped."""
    with db.writing(conn):
        conn.execute(
            "INSERT INTO audit(at, actor_name, via, action, subject, detail) "
            "VALUES('2026-08-05T00:00:00Z', 'somebody', 'system', 'server_start', 'x', 'not json')"
        )
    # By actor, because this process's own start-up row is a `server_start` too — and it is a
    # perfectly ordinary one, which is the point: the odd row is the one below.
    (row,) = rows_on(everything.get("/audit", params={"actor": "somebody"}))
    assert (row[ACTION], row[DETAIL]) == (audit.SERVER_START, "detail=not json")


# --- one implementation, two doors ---------------------------------------------------------------------------


def test_the_page_and_the_api_answer_the_same_question(everything, ctx, boss):
    """The page is `services.audit_page` rendered; the JSON is the same call returned. What is
    compared here is the rows, because the JSON carries `actions` and `older` that the page spends
    on a select box and a link."""
    body = everything.get("/api/admin/audit", params={"action": audit.GRANT_CREATE}).json()
    assert [r["action"] for r in body["rows"]] == [audit.GRANT_CREATE]
    assert body["actions"] == list(audit.ACTIONS)
    assert body["limit"] == services.AUDIT_PAGE

    page = rows_on(everything.get("/audit", params={"action": audit.GRANT_CREATE}))
    assert [row[SUBJECT] for row in page] == [r["subject"] for r in body["rows"]]
    assert [row[DETAIL] for row in page] == [r["detail_text"] for r in body["rows"]]
