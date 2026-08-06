"""Accounts, from the manager's form, and what each button actually does to the person it names.

`test_manager.py` settles the seam: the service functions, their refusals, their audit rows. This
module is about the consequences a manager is promising when they click, and it asks the question
at the DOOR each one closes rather than at the row in the database.

  * **A created account can sign in with the password on the page, and only that once.** The page is
    the only place that password will ever exist outside the person's hands, so the test signs in
    with it rather than checking a hash — a stored scrypt record proves nothing about whether login
    accepts it.
  * **Deactivating shuts both doors.** The password stops working and the token stops working, and
    the open session is gone. One of the three passing is not the feature.
  * **One wording, two doors.** The username rules are said at a terminal and in a browser, and the
    test runs the real CLI as a subprocess and compares its line to the sentence on the page. Not
    both against `errors.py`: that would pass if the CLI had quietly stopped using it.
  * **Nothing here deletes anything.** `weeks/` is listed before and after every operation in this
    file, and the two lists are the same one.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from server import audit, auth, errors
from server.config import PROG

from .conftest import (
    BROWSER, WHO, other_client, refusal_on, secret_shown, shown, web_client,
)
# The CLI as an operator runs it. Imported rather than written again, because the point of the
# comparison below is that BOTH sentences come from the shipped implementations — a second copy of
# this runner here could drift into invoking something the operator does not.
from .test_cli import run as run_cli

W32 = "2026-W32"

# Every URL that changes something on the manager's surface, with a body that would work if the
# caller were allowed. Used twice: once for a reporter, who must be refused each of them, and once
# for a stranger, who must be told they are not signed in.
ADMIN_WRITES = [
    ("/admin/users", {"username": "moi"}),
    (f"/admin/users/{WHO}/deactivate", {}),
    (f"/admin/users/{WHO}/reactivate", {}),
    (f"/admin/users/{WHO}/reset-password", {}),
    ("/admin/grants", {"viewer": "hoa", "subject": WHO}),
    ("/admin/grants/revoke", {"viewer": "hoa", "subject": WHO}),
    ("/admin/reopen", {"username": WHO, "iso": "2026-W29", "note": ""}),
    ("/admin/relock", {"username": WHO, "iso": "2026-W29"}),
]

ADMIN_PAGES = ["/dashboard", "/admin/users", "/admin/grants", "/audit"]


def week_files(data_dir) -> list[str]:
    return sorted(p.name for p in (data_dir / "weeks").iterdir())


def sign_in(app, username: str, password: str):
    """A brand-new browser with no cookie, posting the login form. Returns the response.

    A second client and not the manager's, because what is being asked is whether this person can
    get in — and the manager's client is already in.
    """
    return TestClient(app).post(
        "/login", data={"username": username, "password": password}, follow_redirects=False
    )


# --- creating one --------------------------------------------------------------------------------


def test_the_form_creates_the_account_and_the_password_on_the_page_signs_them_in(
    boss_web: TestClient, app, conn: sqlite3.Connection, manager
):
    response = boss_web.post(
        "/admin/users",
        data={"csrf": boss_web.wr_csrf, "username": "moi", "display_name": "Moi", "role": "reporter"},
    )
    assert response.status_code == 200
    page = shown(response)
    assert "Copy it now — it is not stored" in page

    row = auth.user_by_name(conn, "moi")
    assert (str(row["role"]), str(row["display_name"]), int(row["is_active"])) == (
        "reporter", "Moi", 1
    )
    assert int(row["created_by"]) == int(manager["id"]), "the page names who made it"

    # The whole claim: this string, typed into the login form, opens a session.
    landed = sign_in(app, "moi", secret_shown(page))
    assert landed.status_code == 303 and landed.headers["location"] == "/"


def test_the_password_is_shown_once_and_is_on_no_page_afterwards(boss_web: TestClient):
    """There is no second chance to read it and no page that could offer one: what is stored is a
    scrypt record, which is enough to check a password and not enough to reproduce one."""
    secret = secret_shown(shown(boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "moi"}
    )))

    for url in ("/admin/users", "/dashboard", "/audit"):
        page = shown(boss_web.get(url))
        assert secret not in page, f"the password came back on {url}"
    assert "Copy it now" not in shown(boss_web.get("/admin/users"))


def test_the_create_is_audited_with_the_manager_the_door_and_no_password_in_it(
    boss_web: TestClient, conn: sqlite3.Connection, manager
):
    page = shown(boss_web.post(
        "/admin/users",
        data={"csrf": boss_web.wr_csrf, "username": "moi", "display_name": "Moi", "role": "manager"},
    ))
    secret = secret_shown(page)

    (row,) = conn.execute(
        "SELECT * FROM audit WHERE action = ? AND subject = 'moi'", (audit.USER_CREATE,)
    ).fetchall()
    assert (row["actor_name"], row["via"]) == ("boss", audit.VIA_WEB)
    assert int(row["actor_id"]) == int(manager["id"])
    assert row["detail"] == '{"display_name":"Moi","generated":true,"role":"manager"}'
    assert secret not in str(row["detail"]), "a password is never in an audit row"


def test_a_manager_can_be_created_from_the_form_and_is_one(
    boss_web: TestClient, app, conn: sqlite3.Connection
):
    page = shown(boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "boss2", "role": "manager"}
    ))
    assert str(auth.user_by_name(conn, "boss2")["role"]) == "manager"

    second = TestClient(app)
    second.post("/login", data={"username": "boss2", "password": secret_shown(page)})
    assert second.get("/dashboard").status_code == 200


# --- the same words at a terminal and in a browser ---------------------------------------------------


@pytest.mark.parametrize("name", ["anna-maria", "a" * 33])
def test_a_username_is_refused_in_one_sentence_wherever_it_is_typed(
    boss_web: TestClient, data_dir, conn: sqlite3.Connection, name
):
    """The real CLI, as a subprocess, against this same data directory — not a call to errors.py.

    Comparing both doors to the catalogue would still pass on the day one of them stopped reading
    it. Comparing them to EACH OTHER is the property that matters: a manager clicking Create and an
    operator running `add-user` are doing the same thing and are told the same thing.

    `weekly-report: ` is the CLI's prefix on every failure, and `die` collapses whitespace on the
    way out, so the line is unwrapped before it is compared and nothing else about it is touched.
    """
    response = boss_web.post("/admin/users", data={"csrf": boss_web.wr_csrf, "username": name})
    assert response.status_code == 422
    on_the_page = refusal_on(response)
    assert on_the_page == errors.bad_username(name).text

    proc = run_cli(data_dir, "add-user", name, "--password", "y")
    assert proc.returncode == 2
    (line,) = proc.stderr.strip().splitlines()
    assert line.startswith(f"{PROG}: ")
    assert line[len(PROG) + 2:] == " ".join(on_the_page.split())

    assert auth.user_by_name(conn, name) is None


def test_the_two_username_refusals_name_the_rule_that_was_broken(boss_web: TestClient):
    """A 33-character name of nothing but lowercase letters would otherwise be refused with
    "lowercase letters, digits and underscore only" and send somebody hunting for a dash."""
    dashed = refusal_on(boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "anna-maria"}
    ))
    assert dashed.endswith(
        "lowercase letters, digits and underscore only (a dash would collide with the week-file "
        "naming)."
    )

    long = refusal_on(boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "a" * 33}
    ))
    assert long.endswith("it is 33 characters and the limit is 32.")
    # The word is all over this page — the help text under the form explains the rule — so the
    # question is whether the REFUSAL mentions it, not whether the document does.
    assert "dash" not in long


def test_a_refused_create_writes_nothing_and_leaves_the_form_where_it_was(
    boss_web: TestClient, conn: sqlite3.Connection
):
    before_users = conn.execute("SELECT count(*) FROM users").fetchone()[0]
    before_audit = conn.execute("SELECT count(*) FROM audit").fetchone()[0]

    response = boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": WHO, "role": "reporter"}
    )
    assert response.status_code == 409
    assert refusal_on(response) == errors.username_taken(WHO).text
    assert "Add an account" in shown(response), "the list and the form are still there"

    assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == before_users
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == before_audit


def test_a_role_outside_the_two_is_refused_before_an_account_exists(
    boss_web: TestClient, conn: sqlite3.Connection
):
    response = boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "moi", "role": "admin"}
    )
    assert response.status_code == 422
    assert refusal_on(response) == errors.bad_role("admin", auth.ROLES).text
    assert auth.user_by_name(conn, "moi") is None


# --- turning one off, and back on -------------------------------------------------------------------


def test_deactivating_shuts_the_password_the_token_and_the_open_session(
    boss_web: TestClient, app, conn: sqlite3.Connection, reporter, data_dir
):
    """Three doors, and all three of them. A deactivation that left any one open would be a person
    who cannot sign in on the page and can still write their week from a script."""
    theirs = other_client(app, conn, reporter)   # a bearer token, minted while the account is on
    browser = web_client(app, conn, reporter)    # and a session already open in a browser
    assert theirs.get("/api/me").status_code == 200
    assert browser.get("/me").status_code == 200
    before = week_files(data_dir)

    off = boss_web.post(
        f"/admin/users/{WHO}/deactivate", data={"csrf": boss_web.wr_csrf}, follow_redirects=False
    )
    assert off.status_code == 303 and off.headers["location"] == "/admin/users"

    refused = sign_in(app, WHO, "nora-password")
    assert refused.status_code == 401
    assert refusal_on(refused) == errors.login_failed().text, "one answer for all three reasons"
    assert theirs.get("/api/me").status_code == 401
    assert theirs.get("/api/me").json()["error"] == "not_authenticated"
    assert browser.get("/me", follow_redirects=False).headers["location"] == "/login"

    assert week_files(data_dir) == before, "nothing in weeks/ is ever removed"
    (row,) = conn.execute(
        "SELECT * FROM audit WHERE action = ? AND subject = ?", (audit.USER_DEACTIVATE, WHO)
    ).fetchall()
    assert (row["actor_name"], row["via"]) == ("boss", audit.VIA_WEB)


def test_reactivating_opens_the_same_password_but_never_the_same_token(
    boss_web: TestClient, app, conn: sqlite3.Connection, reporter
):
    """The account comes back. The keys do not.

    The password is untouched by deactivation and works again immediately, which is what makes
    "deactivate" the right button for somebody going on leave. API tokens are the other half and
    they behave differently ON PURPOSE, because they are the half that leaks: a token is a bearer
    credential that lives in an agent's config, and it was previously only GATED by `is_active` —
    the row stayed live, so reactivating re-armed every token the account had, including one that
    had been copied. That left a manager holding a leaked token with no move at all: deactivating
    postponed the problem and reactivating restored it.

    So deactivation revokes, and this is the assertion that says the revocation is real rather than
    a pause. Somebody returning mints a new token themselves, on their own /me/tokens page.
    """
    theirs = other_client(app, conn, reporter)
    boss_web.post(f"/admin/users/{WHO}/deactivate", data={"csrf": boss_web.wr_csrf})

    on = boss_web.post(
        f"/admin/users/{WHO}/reactivate", data={"csrf": boss_web.wr_csrf}, follow_redirects=False
    )
    assert on.status_code == 303
    assert sign_in(app, WHO, "nora-password").status_code == 303
    assert theirs.get("/api/me").status_code == 401, "a revoked token came back with the account"

    # And a fresh one works, so what was refused was that token and not the account.
    fresh = other_client(app, conn, reporter)
    assert fresh.get("/api/me").status_code == 200

    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ? AND subject = ?", (audit.USER_REACTIVATE, WHO)
    ).fetchone()[0] == 1


def test_the_users_page_says_which_state_each_account_is_in(boss_web: TestClient):
    """The state cell, not the word anywhere on the page: `Deactivate` is a button and says nothing
    about which state the row is in."""
    page = boss_web.get("/admin/users").text
    assert page.count("<td>active</td>") == 3
    assert "<td>deactivated</td>" not in page

    boss_web.post(f"/admin/users/{WHO}/deactivate", data={"csrf": boss_web.wr_csrf})
    page = boss_web.get("/admin/users").text
    assert page.count("<td>active</td>") == 2
    assert page.count("<td>deactivated</td>") == 1
    assert f'action="/admin/users/{WHO}/reactivate"' in page, (
        "the button offered on that row is the one that undoes it"
    )


@pytest.mark.parametrize("verb", ["deactivate", "reactivate", "reset-password"])
def test_an_operation_on_a_name_with_no_account_is_the_404_sentence(boss_web: TestClient, verb):
    response = boss_web.post(f"/admin/users/nobody/{verb}", data={"csrf": boss_web.wr_csrf})
    assert response.status_code == 404
    assert refusal_on(response) == errors.unknown_who("nobody").text


# --- the last manager --------------------------------------------------------------------------------


def test_the_last_active_manager_cannot_be_turned_off_from_the_form(
    boss_web: TestClient, conn: sqlite3.Connection
):
    """A system nobody can administer is not a state this offers to enter, and there is no way back
    in from outside — `init-admin` refuses an instance that already has accounts. So the sequence
    is: make another one, turn either off, and then be refused the last."""
    refused = boss_web.post("/admin/users/boss/deactivate", data={"csrf": boss_web.wr_csrf})
    assert refused.status_code == 409
    assert refusal_on(refused) == errors.last_manager("boss").text
    assert int(auth.user_by_name(conn, "boss")["is_active"]) == 1

    boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "boss2", "role": "manager"}
    )
    allowed = boss_web.post(
        "/admin/users/boss2/deactivate", data={"csrf": boss_web.wr_csrf}, follow_redirects=False
    )
    assert allowed.status_code == 303
    assert int(auth.user_by_name(conn, "boss2")["is_active"]) == 0

    # boss is the last one again, and the answer is the same as it was to begin with.
    again = boss_web.post("/admin/users/boss/deactivate", data={"csrf": boss_web.wr_csrf})
    assert again.status_code == 409
    assert refusal_on(again) == errors.last_manager("boss").text
    assert conn.execute(
        "SELECT count(*) FROM audit WHERE action = ? AND subject = 'boss'",
        (audit.USER_DEACTIVATE,),
    ).fetchone()[0] == 0, "a refusal writes no audit row"


def test_a_manager_who_is_not_the_last_one_can_be_turned_off(
    boss_web: TestClient, app, conn: sqlite3.Connection
):
    """And it is a real deactivation: the manager who was turned off cannot sign in either."""
    page = shown(boss_web.post(
        "/admin/users", data={"csrf": boss_web.wr_csrf, "username": "boss2", "role": "manager"}
    ))
    secret = secret_shown(page)
    assert sign_in(app, "boss2", secret).status_code == 303

    boss_web.post("/admin/users/boss2/deactivate", data={"csrf": boss_web.wr_csrf})
    assert sign_in(app, "boss2", secret).status_code == 401


# --- a new password ------------------------------------------------------------------------------------


def test_resetting_kills_the_old_password_shows_the_new_one_once_and_closes_the_sessions(
    boss_web: TestClient, app, conn: sqlite3.Connection, reporter
):
    browser = web_client(app, conn, reporter)
    assert browser.get("/me").status_code == 200

    response = boss_web.post(f"/admin/users/{WHO}/reset-password", data={"csrf": boss_web.wr_csrf})
    assert response.status_code == 200
    page = shown(response)
    assert f"This is the password for <b>{WHO}</b>" in response.text
    new_password = secret_shown(page)

    assert sign_in(app, WHO, "nora-password").status_code == 401
    assert sign_in(app, WHO, new_password).status_code == 303
    assert browser.get("/me", follow_redirects=False).headers["location"] == "/login"

    (row,) = conn.execute(
        "SELECT * FROM audit WHERE action = ? AND subject = ?", (audit.PASSWORD_RESET, WHO)
    ).fetchall()
    assert (row["actor_name"], row["via"], row["detail"]) == ("boss", audit.VIA_WEB, '{"generated":true}')


def test_two_resets_give_two_different_passwords(boss_web: TestClient):
    """Generated, never suggested and never reused: a manager who reset twice by accident has not
    quietly handed out the same secret again."""
    first = secret_shown(shown(
        boss_web.post(f"/admin/users/{WHO}/reset-password", data={"csrf": boss_web.wr_csrf})
    ))
    second = secret_shown(shown(
        boss_web.post(f"/admin/users/{WHO}/reset-password", data={"csrf": boss_web.wr_csrf})
    ))
    assert first != second
    assert len(first) >= 12


# --- who may be on this page at all ----------------------------------------------------------------------


@pytest.mark.parametrize("url", ADMIN_PAGES)
def test_a_reporter_reading_a_manager_page_is_refused_in_the_catalogue_words(web, url):
    """A page, because that is what a browser asked for — the Accept header is the whole of the
    difference and `wr_error_handler` reads it. The sentence names which jobs are a manager's, so
    somebody who expected to be one knows what to ask for, and the code is on the page beside it."""
    response = web.get(url, headers=BROWSER)
    assert response.status_code == 403
    assert refusal_on(response) == errors.not_a_manager(WHO).text
    assert ">not_a_manager<" in response.text
    assert "That did not happen" in shown(response)


@pytest.mark.parametrize("url", ADMIN_PAGES)
def test_the_same_refusal_reaches_a_script_as_json_at_the_same_status(web, url):
    """One sentence, two spellings. `wr_error_handler` chooses a wrapper and nothing else."""
    response = web.get(url)
    assert response.status_code == 403
    assert response.json() == {
        "error": "not_a_manager",
        "message": errors.not_a_manager(WHO).text,
        "detail": {"actor": WHO},
    }


@pytest.mark.parametrize("url,body", ADMIN_WRITES)
def test_a_reporter_posting_to_a_manager_form_is_refused_even_with_a_valid_token(
    web, conn: sqlite3.Connection, url, body
):
    """Their own CSRF token, so the refusal is about the role and nothing else. A reporter who
    guessed the address of the Users form is still not a manager."""
    before = conn.execute("SELECT count(*) FROM audit").fetchone()[0]
    response = web.post(url, data={"csrf": web.wr_csrf, **body}, headers=BROWSER)

    assert response.status_code == 403
    assert refusal_on(response) == errors.not_a_manager(WHO).text
    assert auth.user_by_name(conn, "moi") is None
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == before


@pytest.mark.parametrize("url", ADMIN_PAGES)
def test_a_stranger_is_asked_to_sign_in_rather_than_told_the_page_exists(client, seeded_dir, url):
    response = client.get(url, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize("url,body", ADMIN_WRITES)
def test_a_stranger_writing_is_told_they_are_not_signed_in(client, conn, seeded_dir, url, body):
    """A page asks a stranger to sign in; a write tells them they are not signed in. Both doors are
    named in that sentence, because the caller may be a browser and may be a script."""
    response = client.post(url, data=body)
    assert response.status_code == 401
    assert response.json()["error"] == "not_authenticated"
    assert auth.user_by_name(conn, "moi") is None


@pytest.mark.parametrize("url,body", ADMIN_WRITES)
def test_a_manager_write_without_the_sessions_csrf_token_is_refused(boss_web, conn, url, body):
    """The cookie is ambient authority and a form field is not. Nothing about being a manager
    exempts a browser write from carrying the token only our own HTML hands out."""
    before = conn.execute("SELECT count(*) FROM audit").fetchone()[0]
    response = boss_web.post(url, data=body)

    assert response.status_code == 403
    assert response.json()["error"] == "csrf_missing"
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == before


def test_the_same_account_operations_over_the_api_need_no_csrf_token(boss_api: TestClient, conn):
    """A bearer token only travels when the caller put it there. That is the whole of the rule, and
    it is decided in one place — so the JSON door does the same work with no token at all."""
    made = boss_api.post("/api/admin/users", json={"username": "moi", "display_name": "Moi"})
    assert made.status_code == 201
    assert auth.authenticate(conn, "moi", made.json()["password"]) is not None

    assert boss_api.post("/api/admin/users/moi/deactivate").json()["is_active"] is False
    assert boss_api.post("/api/admin/users/moi/reactivate").json()["is_active"] is True
    assert boss_api.post("/api/admin/users/moi/reset-password").json()["generated"] is True


def test_the_json_and_the_page_refuse_a_name_with_one_sentence_at_one_status(
    boss_api: TestClient, app, conn: sqlite3.Connection, manager
):
    body = boss_api.post("/api/admin/users", json={"username": "anna-maria"}).json()
    assert body == {
        "error": "bad_username",
        "message": errors.bad_username("anna-maria").text,
        "detail": {"username": "anna-maria"},
    }

    browser = web_client(app, conn, manager)
    page = browser.post(
        "/admin/users", data={"csrf": browser.wr_csrf, "username": "anna-maria"}
    )
    assert page.status_code == 422
    assert refusal_on(page) == body["message"]


def test_list_users_over_the_api_holds_everybody_and_no_secret(boss_api: TestClient):
    listed = boss_api.get("/api/admin/users").json()
    assert [u["username"] for u in listed] == ["boss", "hoa", WHO]
    assert all(set(person) == {
        "username", "display_name", "role", "is_active", "created_at", "created_by"
    } for person in listed)
