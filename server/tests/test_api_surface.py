"""The surface: who may call what, and what an answer looks like when they may.

Three things are checked here and nowhere else.

  * **Every route under /api is closed.** Not a list somebody remembered to keep up to date — the
    routes are read off the application, so a route added in a later phase without a credential
    check fails this file the day it appears.
  * **Reading somebody else's weeks needs a grant**, and the grant is a row a manager wrote. Self
    always, manager always, everybody else only by decision — and a revoked grant is a closed door
    again.
  * **The page and the email are the same page and the same email week.py produces**, with an ETag
    that is the whole folder, because a page that is wrong for a week is worse than a render that
    costs a few milliseconds too often.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import errors, services, weekfs

from .conftest import (WHO, grant_view, other_client, revoke_view, signed_in)

WEDNESDAY_W32 = "2026-08-05T09:00:00"
W32, W33 = "2026-W32", "2026-W33"

NOT_AUTHENTICATED = (
    "Sign in first. Web: /login. API and MCP: send Authorization: Bearer <token> — tokens are "
    "created on your /me page."
)


@pytest.fixture
def api(client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir) -> TestClient:
    return signed_in(client, conn, reporter)


def api_calls(app: FastAPI) -> list[tuple[str, str]]:
    """Every route the API exposes, as (method, url), with the path parameters filled in.

    Read out of the application's own OpenAPI schema rather than typed out here: this is the check
    that a route cannot be added without an answer to "who may call it", so it has to see routes
    nobody remembered to add to a list. The schema is used and not `app.routes` because an included
    router is not flattened into that list and a walk of it would be this FastAPI version's
    internals.
    """
    calls = []
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/api"):
            continue
        url = path.replace("{who}", WHO).replace("{iso}", W32)
        for method in operations:
            calls.append((method.upper(), url))
    return sorted(calls)


def user_row(conn, name: str):
    return conn.execute("SELECT * FROM users WHERE username = ?", (name,)).fetchone()


# --- the door ---------------------------------------------------------------------------------------


def test_every_api_route_refuses_a_caller_with_no_credential(client: TestClient, seeded_dir):
    calls = api_calls(client.app)
    # The twenty-four endpoints of the JSON API — twelve for a person's own weeks (eleven from P3
    # and `POST /api/validate/{who}/{iso}`, which the editor's Validate button asks), eleven under
    # `/api/admin/` that mirror the manager's pages and the backup the CLI also takes, and
    # `GET /api/aggregate`. If this number changes, the list above changed and the line below is the
    # reminder to look at what was added.
    assert len(calls) == 24, calls
    # Thirteen of them are a manager's: reopen and relock from P3, the ten that mirror the pages,
    # and `POST /api/admin/backup`.
    assert len([c for c in calls if c[1].startswith("/api/admin/")]) == 13, calls
    # And one more that is a manager's without living under that prefix, because it is a reading of
    # the whole team's week rather than an administrative act. It is gated in `services` like every
    # other one, and `test_manager.py` follows it through with a reporter's token.
    assert ("GET", "/api/aggregate") in calls, calls

    for method, url in calls:
        response = client.request(method, url)
        assert response.status_code == 401, (method, url)
        assert response.json() == {"error": "not_authenticated", "message": NOT_AUTHENTICATED}, url


def test_a_bad_token_is_the_same_refusal_as_no_token(client: TestClient, seeded_dir):
    """No enumeration: "that is not a token", "that token was revoked" and "no such user" are one
    answer, and it is the one that names both doors."""
    for header in ("Bearer wr_0000000000000000", "Bearer nonsense", "Basic dGluaDpwdw=="):
        response = client.get("/api/me", headers={"Authorization": header})
        assert response.status_code == 401
        assert response.json()["message"] == NOT_AUTHENTICATED


def test_healthz_is_the_one_thing_that_answers_without_signing_in(client: TestClient, seeded_dir):
    """A monitor cannot hold a credential. Everything it is told is about the process, never about
    anybody's week."""
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.text
    assert WHO not in body and W32 not in body


def test_me_says_who_you_are_and_which_door_you_came_through(api, fake_now):
    fake_now(WEDNESDAY_W32)
    body = api.get("/api/me").json()
    assert body["username"] == WHO and body["role"] == "reporter"
    assert body["via"] == "token" and body["is_manager"] is False
    assert body["current_week"] == W32 and body["timezone"] == "Asia/Ho_Chi_Minh"
    assert [u["username"] for u in body["visible"]] == [WHO]


# --- writing is personal ------------------------------------------------------------------------------


@pytest.mark.parametrize("method,url,kwargs", [
    ("PUT", f"/api/draft/hoa/{W32}", {"headers": {"If-Match": "new"}, "content": b"# not mine\n"}),
    ("POST", f"/api/weeks/hoa/{W33}", {}),
    ("POST", f"/api/preview/hoa/{W32}", {"content": b"# not mine\n"}),
])
def test_nobody_writes_or_previews_another_persons_report(api, conn, colleague, fake_now,
                                                          method, url, kwargs):
    """Law 4 and law 7 together, on every route that takes bytes for a named person. A manager can
    reopen a week; nobody rewrites one."""
    fake_now(WEDNESDAY_W32)
    response = api.request(method, url, **kwargs)

    assert response.status_code == 403
    assert response.json() == {
        "error": "not_your_report",
        "message": errors.not_your_report(WHO).text,
        "detail": {"actor": WHO},
    }
    assert not (api.app.state.cfg.data_dir / "weeks" / f"hoa-{W32}.md").exists()


def test_a_reporter_is_refused_both_of_the_managers_buttons(api, fake_now):
    fake_now(WEDNESDAY_W32)
    for url in ("/api/admin/reopen", "/api/admin/relock"):
        response = api.post(url, json={"username": WHO, "iso": "2026-W28", "note": ""})
        assert response.status_code == 403
        assert response.json()["error"] == "not_a_manager"


# --- reading needs a grant ------------------------------------------------------------------------------


def test_a_colleague_reads_nothing_until_a_manager_says_so_and_nothing_again_afterwards(
    client: TestClient, app: FastAPI, conn: sqlite3.Connection, colleague, manager, reporter,
    seeded_dir, fake_now,
):
    """The whole of `can_view`, in the order it happens in real life: no grant, a grant, a revoke.

    Four routes, because they all read the same person's weeks and a check that lived in one of
    them would leave the other three open.
    """
    fake_now(WEDNESDAY_W32)
    hoa = other_client(app, conn, colleague)
    urls = [
        f"/api/weeks/{WHO}", f"/api/draft/{WHO}/{W32}", f"/api/report/{WHO}",
        f"/api/findings/{WHO}/{W32}",
    ]

    for url in urls:
        response = hoa.get(url)
        assert response.status_code == 403, url
        assert response.json() == {
            "error": "permission_denied",
            "message": (
                f"You are signed in as hoa. hoa has no grant to read {WHO}'s reports. Grants are "
                f"given by the manager in the web UI."
            ),
            "detail": {"actor": "hoa", "who": WHO},
        }

    grant_view(conn, colleague, user_row(conn, WHO), user_row(conn, "boss"))
    for url in urls:
        assert hoa.get(url).status_code == 200, url
    assert hoa.get(f"/api/draft/{WHO}/{W32}").json()["content"].startswith(">")

    revoke_view(conn, colleague, user_row(conn, WHO), user_row(conn, "boss"))
    for url in urls:
        assert hoa.get(url).status_code == 403, url


def test_a_grant_is_to_read_and_never_to_write(client: TestClient, app: FastAPI, conn, colleague,
                                               reporter, seeded_dir, fake_now):
    """Somebody who may read your week still may not save it. There is no grant that changes that
    — the only door into a file is being its owner."""
    fake_now(WEDNESDAY_W32)
    hoa = other_client(app, conn, colleague)
    grant_view(conn, colleague, user_row(conn, WHO), user_row(conn, "boss"))
    read = hoa.get(f"/api/draft/{WHO}/{W32}")
    assert read.status_code == 200

    response = hoa.put(f"/api/draft/{WHO}/{W32}", content=b"# hoa was here\n",
                       headers={"If-Match": read.json()["revision"]})
    assert response.status_code == 403
    assert response.json()["error"] == "not_your_report"


def test_a_manager_reads_everybody_without_a_grant(client: TestClient, app: FastAPI, conn, manager,
                                                   reporter, colleague, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    boss = other_client(app, conn, manager)
    assert boss.get(f"/api/weeks/{WHO}").status_code == 200
    assert boss.get(f"/api/report/{WHO}").status_code == 200
    assert [u["username"] for u in boss.get("/api/me").json()["visible"]] == ["boss", "hoa", WHO]


def test_asking_about_a_name_that_has_no_account_is_a_404(api, fake_now):
    fake_now(WEDNESDAY_W32)
    response = api.get("/api/weeks/nobody")
    assert response.status_code == 404
    assert response.json() == {
        "error": "unknown_who",
        "message": 'No user named "nobody". Users are created by the manager in the web UI.',
        "detail": {"who": "nobody"},
    }


# --- the page ---------------------------------------------------------------------------------------------


def test_the_report_is_the_page_week_py_writes_with_the_folder_as_its_etag(api, week, seeded_dir):
    response = api.get(f"/api/report/{WHO}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["ETag"] == f'"{weekfs.manifest(seeded_dir)[:16]}"'
    assert response.content == week.render_bundle(WHO)["html"].encode("utf-8")


@pytest.mark.parametrize("spelling", ['"{}"', "{}", 'W/"{}"'])
def test_an_unchanged_folder_answers_304_however_the_validator_is_spelled(api, seeded_dir,
                                                                          spelling):
    """Browsers quote it, `curl --etag-compare` quotes it, a person at a terminal does not, and a
    proxy may weaken it. All four mean the same revision of the same folder."""
    first = api.get(f"/api/report/{WHO}")
    key = first.headers["ETag"].strip('"')

    again = api.get(f"/api/report/{WHO}", headers={"If-None-Match": spelling.format(key)})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["ETag"] == first.headers["ETag"]


def test_anybodys_file_changing_changes_the_validator(api, conn, colleague, seeded_dir, fake_now):
    """The key is a manifest of the whole `weeks/` folder and that is deliberately coarse: a page
    that is wrong for a week is worse than a render that costs a few milliseconds too often."""
    fake_now(WEDNESDAY_W32)
    first = api.get(f"/api/report/{WHO}")

    # Not nora's file, and not through the API: a colleague's week landing in the folder.
    weekfs.atomic_write(seeded_dir, "weeks/hoa-2026-W31.md",
                        b"# hoa - 2026-W31\n\n## sensors\n\n### [H1] hers\n- status: wip\n")

    again = api.get(f"/api/report/{WHO}", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 200
    assert again.headers["ETag"] != first.headers["ETag"]
    assert again.headers["ETag"] == f'"{weekfs.manifest(seeded_dir)[:16]}"'


def test_a_save_makes_the_next_read_a_fresh_page(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    first = api.get(f"/api/report/{WHO}")
    before = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()

    api.put(f"/api/draft/{WHO}/{W32}", content=before.replace(b"read the schematic", b"RE-READ IT"),
            headers={"If-Match": services.revision_of(before)})

    again = api.get(f"/api/report/{WHO}", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 200
    assert "RE-READ IT" in again.text


def test_the_email_block_is_plain_text_and_is_week_pys_own(api, week):
    """The whole week with no styling. Every line of it came out of the file, and that is the value
    of it — see the playbook in AGENTS.md. Nothing rewrites it into something better."""
    response = api.get(f"/api/report/{WHO}/email")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.text == week.render_bundle(WHO)["plain_text"]
    assert response.text.startswith(f"weekly report — {W32}")
    assert "<div" not in response.text and "<html" not in response.text


def test_a_report_for_somebody_with_no_weeks_is_week_pys_own_sentence(client, app, conn, colleague,
                                                                      manager, reporter,
                                                                      seeded_dir):
    hoa = other_client(app, conn, colleague)
    response = hoa.get("/api/report/hoa")
    assert response.status_code == 404
    assert response.json() == {
        "error": "no_weeks",
        "message": (
            "no week files: looked for weeks/hoa-YYYY-Www.md — run: python3 week.py --new-week hoa "
            "--sample"
        ),
    }


# --- the shape of an answer ---------------------------------------------------------------------------------


def test_a_draft_carries_its_revision_as_an_etag_and_a_field(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    on_disk = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    response = api.get(f"/api/draft/{WHO}/{W32}")
    body = response.json()

    assert body["revision"] == services.revision_of(on_disk)
    assert response.headers["ETag"] == f'"{body["revision"]}"'
    assert body["filename"] == f"{WHO}-{W32}.md"
    assert body["bytes"] == len(on_disk)
    assert body["state"] == "open"
    assert body["locks_at"] == "2026-08-10T00:00:00+07:00"


def test_the_week_list_is_oldest_first_with_the_state_of_each_and_week_pys_own_gap(api, fake_now):
    fake_now(WEDNESDAY_W32)
    body = api.get(f"/api/weeks/{WHO}").json()

    assert [w["iso"] for w in body["weeks"]] == ["2026-W28", "2026-W29", "2026-W31", W32]
    assert [w["state"] for w in body["weeks"]] == ["locked", "locked", "locked", "open"]
    assert body["current_week"] == W32
    assert body["gaps"] == [
        "no report between `2026-W29` and `2026-W31` — `2026-W30` is missing, so nothing on this "
        "page records what happened in that week."
    ]


def test_findings_are_week_pys_own_and_carry_its_headings(api, fake_now):
    fake_now(WEDNESDAY_W32)
    body = api.get(f"/api/findings/{WHO}/{W32}").json()

    assert body["error"] == ""
    assert body["filename"] == f"{WHO}-{W32}.md"
    assert all(set(f) == {"kind", "heading", "text"} for f in body["findings"])
    kinds = {f["kind"] for f in body["findings"]}
    assert kinds <= set(api.app.state.week.mod.ITEM_KINDS)
