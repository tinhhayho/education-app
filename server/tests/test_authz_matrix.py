"""Every kind of caller against every guarded route, as a table with no empty cells.

The individual guards are tested in `test_auth.py`. What this file tests is the thing that has no
single place in the code: the WHOLE grid. An authorisation bug is almost never a guard that does
the wrong thing on its own — it is one cell nobody wrote down, found later by the person who was
shown somebody else's report.

So the table below is the specification. Every principal times every route is a row in `EXPECTED`,
`test_the_table_has_no_empty_cells` refuses to let the product grow without one, and each cell
asserts the exact JSON body as well as the status: these refusals are the same sentences the web
UI and an MCP client will show, and a 403 with the wrong sentence in it tells somebody to go and
ask for the wrong thing.

The three routes stand for the three real ones that arrive in P4 and P5:

    require_self    writing a week          — nobody writes another person's file, manager included
    can_view        reading a week          — self, a manager, or a live grant with a name on it
    require_manager the user and grant list — the jobs the role exists for

They are mounted on the REAL application, so the state, the dependency wiring and the registered
`WrError` handler are the ones that will serve requests, and not a second arrangement that could
drift away from it.
"""
from __future__ import annotations

import itertools
import sqlite3

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from server import auth, errors

from .conftest import grant_view, revoke_view

# The person all three routes are about. `reporter` in the fixtures.
WHO = "nora"


# --- the three doors --------------------------------------------------------------------------


@pytest.fixture
def guarded(app: FastAPI) -> FastAPI:
    """Three routes on the real app, one per guard, each returning something recognisable."""

    @app.get("/matrix/{who}/write")
    def write(who: str, principal: auth.Principal = Depends(auth.require_self)) -> dict:
        return {"wrote": who, "actor": principal.username}

    @app.get("/matrix/{who}/read")
    def read(
        request: Request,
        who: str,
        principal: auth.Principal = Depends(auth.current_principal),
    ) -> dict:
        # `can_view` is a function and not a dependency because it needs the connection and the
        # subject together; the refusal it turns into is the one the reader will be shown.
        if not auth.can_view(request.app.state.db, principal, who):
            raise errors.permission_denied(principal.username, who)
        return {"read": who, "actor": principal.username}

    @app.get("/matrix/users")
    def users(principal: auth.Principal = Depends(auth.require_manager)) -> dict:
        return {"actor": principal.username}

    return app


@pytest.fixture
def probe(guarded: FastAPI) -> TestClient:
    with TestClient(guarded) as client:
        yield client


ROUTES = {
    "write": f"/matrix/{WHO}/write",   # require_self
    "read": f"/matrix/{WHO}/read",     # can_view
    "users": "/matrix/users",          # require_manager
}


# --- the callers ------------------------------------------------------------------------------


def as_none(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    """Nobody. No cookie, no header — a stranger who found the port."""


def as_self_web(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    sign_in(client, conn, people[WHO])


def as_self_token(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    bearer(client, conn, people[WHO])


def as_colleague(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    """Another reporter, with no grant. The ordinary case, and the one that must stay shut."""
    sign_in(client, conn, people["hoa"])


def as_colleague_granted(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    grant_view(conn, people["hoa"], people[WHO], people["boss"])
    sign_in(client, conn, people["hoa"])


def as_colleague_revoked(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    """Granted and then revoked. The row is still in the table; the door is shut again."""
    grant_view(conn, people["hoa"], people[WHO], people["boss"])
    revoke_view(conn, people["hoa"], people[WHO], people["boss"])
    sign_in(client, conn, people["hoa"])


def as_manager(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    sign_in(client, conn, people["boss"])


def as_deactivated_token(client: TestClient, conn: sqlite3.Connection, people: dict) -> None:
    """A token minted while the account was live, used after it was turned off.

    401 and not 403: `lookup_token` gives one answer to every failure, so a deactivated person's
    token is indistinguishable from a token that was never real — which is what it should be.
    """
    bearer(client, conn, people[WHO])
    auth.set_active(conn, int(people[WHO]["id"]), False)


# name -> (how to become them, the username a refusal will name — None when nobody is signed in)
PRINCIPALS = {
    "none": (as_none, None),
    "self_web": (as_self_web, WHO),
    "self_token": (as_self_token, WHO),
    "colleague": (as_colleague, "hoa"),
    "colleague_granted": (as_colleague_granted, "hoa"),
    "colleague_revoked": (as_colleague_revoked, "hoa"),
    "manager": (as_manager, "boss"),
    "deactivated_token": (as_deactivated_token, None),
}


def sign_in(client: TestClient, conn: sqlite3.Connection, user: sqlite3.Row) -> str:
    client.cookies.clear()
    sid, _csrf = auth.create_session(conn, user, "127.0.0.1")
    client.cookies.set(auth.SESSION_COOKIE, sid)
    return sid


def bearer(client: TestClient, conn: sqlite3.Connection, user: sqlite3.Row) -> str:
    secret, _id = auth.create_token(conn, int(user["id"]), "matrix")
    client.headers["Authorization"] = f"Bearer {secret}"
    return secret


# --- the table --------------------------------------------------------------------------------
#
# 200 means the route ran. Anything else is a code from errors.py, and the message is the one that
# factory produces for this actor — computed in `expected_body` rather than pasted, so a change to
# a sentence shows up in test_errors.py (where the wording lives) and not as twenty-four diffs.

EXPECTED: dict[tuple[str, str], tuple[int, str | None]] = {
    # nobody: one answer, and it names both doors
    ("none", "write"): (401, "not_authenticated"),
    ("none", "read"): (401, "not_authenticated"),
    ("none", "users"): (401, "not_authenticated"),
    # nora, in a browser
    ("self_web", "write"): (200, None),
    ("self_web", "read"): (200, None),
    ("self_web", "users"): (403, "not_a_manager"),
    # nora, with an API token — the same answers through the other door
    ("self_token", "write"): (200, None),
    ("self_token", "read"): (200, None),
    ("self_token", "users"): (403, "not_a_manager"),
    # hoa, no grant
    ("colleague", "write"): (403, "not_your_report"),
    ("colleague", "read"): (403, "permission_denied"),
    ("colleague", "users"): (403, "not_a_manager"),
    # hoa, with a live grant: reading opens, writing does not
    ("colleague_granted", "write"): (403, "not_your_report"),
    ("colleague_granted", "read"): (200, None),
    ("colleague_granted", "users"): (403, "not_a_manager"),
    # hoa, granted and revoked: exactly as if it had never been given
    ("colleague_revoked", "write"): (403, "not_your_report"),
    ("colleague_revoked", "read"): (403, "permission_denied"),
    ("colleague_revoked", "users"): (403, "not_a_manager"),
    # the manager: reads everybody, runs the user list, and still writes nobody's report but her own
    ("manager", "write"): (403, "not_your_report"),
    ("manager", "read"): (200, None),
    ("manager", "users"): (200, None),
    # a token whose owner was deactivated: not a caller at all any more
    ("deactivated_token", "write"): (401, "not_authenticated"),
    ("deactivated_token", "read"): (401, "not_authenticated"),
    ("deactivated_token", "users"): (401, "not_authenticated"),
}


def refusal(code: str, actor: str | None) -> errors.WrError:
    """The error object this cell expects, built by errors.py's own factory."""
    return {
        "not_authenticated": lambda: errors.not_authenticated(),
        "not_your_report": lambda: errors.not_your_report(str(actor)),
        "permission_denied": lambda: errors.permission_denied(str(actor), WHO),
        "not_a_manager": lambda: errors.not_a_manager(str(actor)),
    }[code]()


def expected_body(code: str, actor: str | None) -> dict:
    """The exact JSON the handler renders for this refusal — errors.py's own words.

    `detail` is whatever the factory carried beside the sentence, and it is present exactly when
    there is some: the same rule `wr_error_handler` applies, written out here rather than imported,
    so that a change to the envelope has to be made twice on purpose.
    """
    err = refusal(code, actor)
    body = {"error": err.code, "message": err.text}
    if err.extra:
        body["detail"] = err.extra
    return body


@pytest.fixture
def people(conn: sqlite3.Connection, manager, reporter, colleague) -> dict:
    """The three accounts every cell is decided between."""
    return {"boss": manager, WHO: reporter, "hoa": colleague}


@pytest.mark.parametrize(("who", "route"), sorted(EXPECTED))
def test_cell(who: str, route: str, probe: TestClient, conn: sqlite3.Connection, people: dict):
    become, actor = PRINCIPALS[who]
    become(probe, conn, people)

    status, code = EXPECTED[(who, route)]
    response = probe.get(ROUTES[route])

    assert response.status_code == status, (
        f"{who} -> {route}: expected {status}, got {response.status_code} {response.text}"
    )
    if code is None:
        assert response.json()["actor"] == actor
    else:
        assert response.json() == expected_body(code, actor), f"{who} -> {route}"


def test_the_table_has_no_empty_cells():
    """The point of the file. A principal or a route added without a decision is the bug."""
    assert set(EXPECTED) == set(itertools.product(PRINCIPALS, ROUTES))


def test_every_refusal_in_the_table_is_a_factory_in_errors_py():
    """No cell may expect a sentence that is not in the one file where the wording lives, and no
    cell may expect a status the factory itself does not carry."""
    for (who, route), (status, code) in sorted(EXPECTED.items()):
        if code is None:
            assert status == 200, f"{who} -> {route}"
            continue
        err = refusal(code, "somebody")
        assert err.code == code, f"{who} -> {route}"
        assert err.http_status == status, f"{who} -> {route}"


# --- what the grid cannot say on its own -------------------------------------------------------
#
# Each cell is one caller and one route. These are the questions that need two of either: a grant
# read against the person it is NOT about, the same grant read backwards, and a credential that
# worked a moment before it stopped.


def test_a_grant_is_about_one_named_person_and_not_about_reading_in_general(
    probe, conn, people, seeded_dir
):
    """hoa may read nora because somebody said so. That says nothing about anybody else.

    `seeded_dir` is here so the person being read actually has weeks on record: the guard has to
    be the thing that refuses, not an empty folder.
    """
    grant_view(conn, people["hoa"], people[WHO], people["boss"])
    sign_in(probe, conn, people["hoa"])

    assert probe.get(f"/matrix/{WHO}/read").status_code == 200
    r = probe.get("/matrix/boss/read")
    assert r.status_code == 403
    assert r.json() == {
        "error": "permission_denied",
        "message": errors.permission_denied("hoa", "boss").text,
        "detail": {"actor": "hoa", "who": "boss"},
    }


def test_a_grant_runs_one_way_over_http_too(probe, conn, people):
    """Being allowed to read somebody is not being read by them."""
    grant_view(conn, people["hoa"], people[WHO], people["boss"])

    sign_in(probe, conn, people["hoa"])
    assert probe.get(f"/matrix/{WHO}/read").status_code == 200

    sign_in(probe, conn, people[WHO])
    r = probe.get("/matrix/hoa/read")
    assert r.status_code == 403
    assert r.json()["message"] == errors.permission_denied(WHO, "hoa").text


def test_a_signed_in_reader_asking_about_a_name_that_does_not_exist_is_refused_not_answered(
    probe, conn, people
):
    """`can_view` says False for a name with no account, and the route refuses. It must never fall
    through to a page: an unknown name is not a person with no weeks."""
    sign_in(probe, conn, people["hoa"])
    r = probe.get("/matrix/nobody_at_all/read")
    assert r.status_code == 403
    assert r.json()["error"] == "permission_denied"


def test_the_deactivated_token_would_have_worked_a_moment_earlier(probe, conn, people):
    """The 401 in the table is the deactivation and not a broken token. Said here because a test
    that only ever sees a refusal cannot tell those apart."""
    bearer(probe, conn, people[WHO])
    assert probe.get(f"/matrix/{WHO}/write").status_code == 200

    auth.set_active(conn, int(people[WHO]["id"]), False)
    assert probe.get(f"/matrix/{WHO}/write").status_code == 401

    auth.set_active(conn, int(people[WHO]["id"]), True)
    assert probe.get(f"/matrix/{WHO}/write").status_code == 200, (
        "the token was never revoked; reactivating the account brings it back"
    )


def test_a_deactivated_persons_session_dies_with_the_account(probe, conn, people):
    """The cookie half of the same question. `set_active` deletes the sessions outright, so there
    is nothing left to check the `is_active` flag against."""
    sign_in(probe, conn, people[WHO])
    assert probe.get(f"/matrix/{WHO}/write").status_code == 200

    auth.set_active(conn, int(people[WHO]["id"]), False)
    r = probe.get(f"/matrix/{WHO}/write")
    assert r.status_code == 401
    assert r.json() == {"error": "not_authenticated", "message": errors.not_authenticated().text}
