"""Grants, from the manager's form, asked at the door they open.

A grant is a row in a table and that is the least interesting thing about it. What it IS, is a
colleague being able to read somebody's weeks — so every test here checks the grant by having that
colleague go and read them, before and after, through the URL they would actually use.

Four things this module is for, and none of them can be seen from the row.

  * **It opens exactly one door, in one direction.** hoa reading nora is not nora reading hoa, and
    the second is still refused while the first works.
  * **It is a right to READ.** There is no grant in this system that lets one person write another's
    file — law 4 — so a colleague with a live grant is still refused a save, in the words that say
    a manager may reopen a week and never rewrite it.
  * **Two clicks meant it once.** The grant is idempotent, and the audit table gets one row per
    actual change and not one per click, because "who granted this" has to have one answer.
  * **Giving and taking away are two facts.** The revoked row stays, with both names and both dates
    on it, and the page shows it — a page that hid the second half would leave the audit rows about
    it pointing at nothing.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from server import audit, errors, services

from .conftest import BROWSER, WHO, flat, refusal_on, shown, web_client

W32 = "2026-W32"
PAIR = f"hoa->{WHO}"


@pytest.fixture
def hoa_web(app, conn: sqlite3.Connection, colleague, boss_web) -> TestClient:
    """The colleague, in their own browser, over the same application.

    A client of its own and deliberately not the manager's with a swapped cookie: the whole of what
    a grant is about is that two different people are on the two ends of it, and `boss_web` is the
    shared `client` fixture — a second cookie set on it would BE the manager's browser. `boss_web`
    is depended on so the manager exists and the clock is frozen before this one signs in.
    """
    return web_client(app, conn, colleague)


@pytest.fixture
def tinh_web(app, conn: sqlite3.Connection, reporter, boss_web) -> TestClient:
    """The person the grants in this module are ABOUT, in a third browser of their own."""
    return web_client(app, conn, reporter)


def give(boss_web: TestClient, viewer: str = "hoa", subject: str = WHO):
    return boss_web.post(
        "/admin/grants", data={"csrf": boss_web.wr_csrf, "viewer": viewer, "subject": subject},
        follow_redirects=False,
    )


def take_back(boss_web: TestClient, viewer: str = "hoa", subject: str = WHO):
    return boss_web.post(
        "/admin/grants/revoke",
        data={"csrf": boss_web.wr_csrf, "viewer": viewer, "subject": subject},
        follow_redirects=False,
    )


def visible_to(client: TestClient) -> list[str]:
    return [p["username"] for p in client.get("/api/me").json()["visible"]]


# --- the door it opens ------------------------------------------------------------------------------


def test_a_grant_from_the_form_opens_the_colleagues_door(boss_web, hoa_web, seeded_dir):
    """Asked at the URL: the report is refused, the manager grants, the report arrives. Nothing
    here reads the table to decide whether it worked."""
    before = hoa_web.get(f"/report/{WHO}")
    assert before.status_code == 403
    assert refusal_on(before) == errors.permission_denied("hoa", WHO).text
    assert visible_to(hoa_web) == ["hoa"]

    given = give(boss_web)
    assert given.status_code == 303 and given.headers["location"] == "/admin/grants"

    after = hoa_web.get(f"/report/{WHO}")
    assert after.status_code == 200
    assert after.text.startswith("<!doctype html>"), "week.py's own page, framed and not rebuilt"
    assert visible_to(hoa_web) == ["hoa", WHO]
    assert hoa_web.get(f"/u/{WHO}").status_code == 200


def test_revoking_shuts_it_again_and_the_row_stays_as_the_record_of_both(
    boss_web, hoa_web, conn: sqlite3.Connection, seeded_dir
):
    give(boss_web)
    assert hoa_web.get(f"/report/{WHO}").status_code == 200

    taken = take_back(boss_web)
    assert taken.status_code == 303

    shut = hoa_web.get(f"/report/{WHO}")
    assert shut.status_code == 403
    assert refusal_on(shut) == errors.permission_denied("hoa", WHO).text
    assert visible_to(hoa_web) == ["hoa"]
    assert hoa_web.get(f"/u/{WHO}", headers=BROWSER).status_code == 403

    assert conn.execute("SELECT count(*) FROM view_grants").fetchone()[0] == 1
    row = conn.execute("SELECT * FROM view_grants").fetchone()
    assert row["revoked_at"] and row["revoked_by"], "the row gains a revoker, it does not go"


def test_a_grant_is_one_direction_and_says_nothing_about_the_other(boss_web, hoa_web, tinh_web):
    """hoa may read nora; nora may not read hoa. Being read by somebody is not being allowed to
    read them, and there is no setting anywhere that makes the second follow from the first."""
    give(boss_web)
    assert hoa_web.get(f"/report/{WHO}").status_code == 200

    theirs = tinh_web.get("/report/hoa")
    assert theirs.status_code == 403
    assert refusal_on(theirs) == errors.permission_denied(WHO, "hoa").text
    assert visible_to(tinh_web) == [WHO]


def test_a_grant_is_a_right_to_read_and_never_a_right_to_write(
    boss_web, hoa_web, conn: sqlite3.Connection, seeded_dir, data_dir
):
    """Law 4. There is no grant anywhere in this system that lets one person write another's file,
    and a manager cannot give one because there is nothing to give."""
    give(boss_web)
    path = data_dir / "weeks" / f"{WHO}-{W32}.md"
    was = path.read_bytes()

    refused = hoa_web.put(
        f"/api/draft/{WHO}/{W32}",
        content=was + b"\n- hoa was here\n",
        headers={"If-Match": f'"{services.revision_of(was)}"', "X-WR-CSRF": hoa_web.wr_csrf},
    )
    assert refused.status_code == 403
    assert refused.json() == {
        "error": "not_your_report",
        "message": errors.not_your_report("hoa").text,
        "detail": {"actor": "hoa"},
    }
    assert path.read_bytes() == was


def test_a_grant_does_not_make_a_colleague_a_manager(boss_web, hoa_web):
    """Reading one person's weeks is not administering the team. The grants page itself stays shut
    to the person the grant was for."""
    give(boss_web)
    response = hoa_web.get("/admin/grants", headers=BROWSER)
    assert response.status_code == 403
    assert refusal_on(response) == errors.not_a_manager("hoa").text


# --- what the form refuses ----------------------------------------------------------------------------


def test_a_grant_to_yourself_is_refused_because_it_is_already_true(
    boss_web, conn: sqlite3.Connection
):
    response = boss_web.post(
        "/admin/grants", data={"csrf": boss_web.wr_csrf, "viewer": WHO, "subject": WHO}
    )
    assert response.status_code == 409
    assert refusal_on(response) == errors.grant_to_self(WHO).text
    assert "Give one" in shown(response), "the form the manager was filling in is still there"
    assert conn.execute("SELECT count(*) FROM view_grants").fetchone()[0] == 0


@pytest.mark.parametrize("viewer,subject", [("nobody", WHO), ("hoa", "nobody")])
def test_a_grant_naming_a_username_with_no_account_is_refused(
    boss_web, conn: sqlite3.Connection, viewer, subject
):
    """Either end of it. A grant is between two accounts and a name that is not one is not half of
    a grant."""
    response = boss_web.post(
        "/admin/grants", data={"csrf": boss_web.wr_csrf, "viewer": viewer, "subject": subject}
    )
    assert response.status_code == 404
    assert refusal_on(response) == errors.unknown_who("nobody").text
    assert conn.execute("SELECT count(*) FROM view_grants").fetchone()[0] == 0


def test_revoking_a_grant_that_is_not_live_says_what_is_true(boss_web, conn: sqlite3.Connection):
    """Two clicks on one Revoke button end here, and so does a guess at a pair that never had one."""
    first = take_back(boss_web)
    assert first.status_code == 404
    assert refusal_on(first) == errors.no_grant("hoa", WHO).text

    give(boss_web)
    assert take_back(boss_web).status_code == 303
    second = take_back(boss_web)
    assert second.status_code == 404
    assert refusal_on(second) == errors.no_grant("hoa", WHO).text
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ?", (audit.GRANT_REVOKE,)
    ).fetchone()[0] == 1, "one row per actual change, not one per click"


# --- clicking twice ---------------------------------------------------------------------------------


def test_granting_the_same_view_twice_is_the_same_grant(boss_web, conn: sqlite3.Connection):
    """A second row would make "who granted this" a question with two answers."""
    assert give(boss_web).status_code == 303
    assert give(boss_web).status_code == 303

    rows = conn.execute("SELECT * FROM view_grants").fetchall()
    assert len(rows) == 1 and rows[0]["revoked_at"] is None
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ?", (audit.GRANT_CREATE,)
    ).fetchone()[0] == 1

    page = shown(boss_web.get("/admin/grants"))
    assert page.count('action="/admin/grants/revoke"') == 1, "listed once, not twice"


def test_the_api_says_which_of_the_two_clicks_actually_changed_something(boss_api: TestClient):
    """201 either way — a second click means what the first one meant — and `already` is what tells
    a script the two apart without parsing English."""
    first = boss_api.post("/api/admin/grants", json={"viewer": "hoa", "subject": WHO})
    again = boss_api.post("/api/admin/grants", json={"viewer": "hoa", "subject": WHO})

    assert (first.status_code, again.status_code) == (201, 201)
    assert first.json()["already"] is False
    assert again.json()["already"] is True
    assert again.json()["id"] == first.json()["id"]


def test_a_grant_given_again_after_a_revoke_is_a_second_row_and_both_are_kept(
    boss_web, conn: sqlite3.Connection
):
    """The partial unique index is what lets both live: one live grant per pair, and a history of
    the ones that are not."""
    give(boss_web)
    take_back(boss_web)
    give(boss_web)

    rows = conn.execute("SELECT * FROM view_grants ORDER BY id").fetchall()
    assert len(rows) == 2
    assert [r["revoked_at"] is None for r in rows] == [False, True], "the old one keeps its revoker"

    page = shown(boss_web.get("/admin/grants"))
    assert page.count('action="/admin/grants/revoke"') == 1, "one live grant to take back"
    assert "1 revoked grant" in page


# --- the page ------------------------------------------------------------------------------------------


def test_the_live_table_names_both_people_and_who_decided(boss_web):
    give(boss_web)
    page = shown(boss_web.get("/admin/grants"))

    assert "Hoa" in page and "Tinh" in page, "the display names, which is what a manager reads"
    assert ">hoa<" in page and f">{WHO}<" in page, "and the usernames, which is what the files use"
    assert "<td>boss</td>" in page, "a grant says who gave it, for as long as the row exists"
    assert "Revoke" in page


def test_a_revoked_grant_is_folded_away_and_still_shows_both_halves(boss_web):
    give(boss_web)
    take_back(boss_web)
    page = shown(boss_web.get("/admin/grants"))

    assert "1 revoked grant" in page
    assert "No grants. Everybody reads their own weeks and nobody else's." in page
    assert "revoked by" in page and "granted by" in page
    assert page.count("<td>boss</td>") == 2, (
        "the same manager gave it and took it back, and both halves say so"
    )


def test_two_revoked_grants_are_counted_in_the_plural(boss_web):
    give(boss_web)
    take_back(boss_web)
    give(boss_web, "hoa", "boss")
    take_back(boss_web, "hoa", "boss")
    assert "2 revoked grants" in shown(boss_web.get("/admin/grants"))


def test_the_form_offers_active_people_and_a_deactivated_grant_stays_in_the_table(
    boss_web, conn: sqlite3.Connection
):
    """Deactivated is a different fact from missing, here too: hoa stops being somebody a manager
    can pick, and the grant hoa already has is still a row that was given by somebody with a name."""
    give(boss_web)
    boss_web.post("/admin/users/hoa/deactivate", data={"csrf": boss_web.wr_csrf})
    page = shown(boss_web.get("/admin/grants"))

    assert '<option value="hoa">' not in page
    assert '<option value="boss">' in page and f'<option value="{WHO}">' in page
    assert ">hoa<" in page, "the grant that was given is still on the page"


def test_the_page_says_what_a_grant_is_not(boss_web):
    """Your own report and a manager's reach are not grants and are not in this table. Saying so on
    the page is what stops somebody adding rows for them."""
    page = flat(shown(boss_web.get("/admin/grants")))
    assert (
        "Your own report is always yours, and a manager reads everybody — neither of those is a "
        "grant and neither is in this table."
    ) in page
    assert (
        "One direction. To let two people read each other, give two grants — that way each of them "
        "is a decision somebody made, and either can be taken back on its own."
    ) in page


# --- the trail ------------------------------------------------------------------------------------------


def test_both_halves_are_audited_with_the_pair_as_the_subject(
    boss_web, conn: sqlite3.Connection, manager
):
    """`hoa->nora` and not two columns: a subject is one string here, and "everything about this
    pair" is then one query and one filter box on the audit page."""
    give(boss_web)
    take_back(boss_web)

    rows = conn.execute(
        "SELECT * FROM audit WHERE action IN (?, ?) ORDER BY id", (audit.GRANT_CREATE, audit.GRANT_REVOKE)
    ).fetchall()
    assert [r["action"] for r in rows] == [audit.GRANT_CREATE, audit.GRANT_REVOKE]
    for row in rows:
        assert row["subject"] == PAIR
        assert (row["actor_name"], row["via"]) == ("boss", audit.VIA_WEB)
        assert int(row["actor_id"]) == int(manager["id"])
        assert row["detail"] == f'{{"subject":"{WHO}","viewer":"hoa"}}'


def test_the_json_list_holds_the_live_ones_and_the_history_when_asked(boss_api: TestClient):
    boss_api.post("/api/admin/grants", json={"viewer": "hoa", "subject": WHO})
    boss_api.post("/api/admin/grants/revoke", json={"viewer": "hoa", "subject": WHO})
    boss_api.post("/api/admin/grants", json={"viewer": "hoa", "subject": WHO})

    live = boss_api.get("/api/admin/grants").json()
    everything = boss_api.get("/api/admin/grants", params={"include_revoked": True}).json()

    assert len(live) == 1 and live[0]["revoked_at"] == ""
    assert len(everything) == 2
    assert set(live[0]) == {
        "id", "viewer", "viewer_name", "subject", "subject_name", "granted_by", "granted_at",
        "revoked_at", "revoked_by",
    }, "`already` belongs to the answer to a grant, not to a listing of them"
    gone = next(g for g in everything if g["revoked_at"])
    assert (gone["granted_by"], gone["revoked_by"]) == ("boss", "boss")
