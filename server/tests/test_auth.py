"""Usernames, passwords, tokens, sessions, and the four questions a request asks.

Two of these tests are about `week.py` rather than about authentication, and they are the most
important ones here. The username grammar has no dash because `discover()` prefix-matches
`<who>-` against filenames, and a username that could be a prefix of another user's files would
put one person's weeks on another person's page. That is the worst output this system can produce
and it would look like a rendering bug.
"""
from __future__ import annotations

import json
import datetime
import sqlite3
import time

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from server import audit, auth, db, errors, services

from .conftest import principal_of


# --- the username grammar --------------------------------------------------------------------------


def test_a_username_is_lowercase_letters_digits_and_underscore():
    for good in ("nora", "a", "a_b9", "x" * 32, "0", "_"):
        assert auth.USERNAME_RE.match(good), good
    for bad in ("", "Tinh", "nora ", "nora.", "nora/x", "x" * 33, "..", "tình"):
        assert auth.USERNAME_RE.match(bad) is None, bad


def test_no_dashes_on_purpose_because_discover_prefix_matches(week, data_dir):
    """The reason, demonstrated against week.py rather than asserted in a comment.

    `anna` is a prefix of every one of `anna-maria`'s filenames. week.py does not misread them as
    anna's weeks — the leftover `maria-2026-W10` is not an ISO week and `iso_span` refuses it —
    but it does name each of them on ANNA's page as a file it could not read. One person's
    filenames appearing as findings on another person's report is not a rendering bug anybody
    would think to look for, and there is no repair for it that is not "do not allow the dash".
    """
    assert auth.USERNAME_RE.match("anna-maria") is None

    from server import weekfs
    for iso in ("2026-W10", "2026-W11"):
        weekfs.atomic_write(
            data_dir, f"weeks/anna-maria-{iso}.md",
            f"# anna-maria - {iso}\n\n## d\n\n### [T1] a task\n- status: wip\n".encode(),
        )

    found, notes = week.mod.discover("anna")
    assert found == [], "no file of anna-maria's may ever be read as one of anna's weeks"
    assert len(notes) == 2 and all("anna-maria-2026-W1" in note for note in notes), (
        f"anna-maria's filenames landed on anna's page: {notes}"
    )
    # And the server's own naming rule refuses to give such a file an owner at all.
    assert weekfs.classify("anna-maria-2026-W10.md") is None


def test_a_trailing_newline_is_not_a_username():
    r"""`$` matches before a final newline; `\Z` does not. That bug has shipped here once."""
    assert auth.USERNAME_RE.match("nora\n") is None
    assert auth.USERNAME_RE.pattern.startswith("\\A") and auth.USERNAME_RE.pattern.endswith("\\Z")


def test_check_username_raises_rather_than_returning_a_flag():
    assert auth.check_username("nora") == "nora"
    with pytest.raises(auth.AuthError):
        auth.check_username("anna-maria")


# --- passwords ------------------------------------------------------------------------------------


def test_a_password_record_says_what_made_it():
    rec = auth.hash_password("correct horse battery staple")
    scheme, ln, r, p, salt, digest = rec.split("$")
    assert (scheme, ln, r, p) == ("scrypt", "14", "8", "1")
    assert len(bytes.fromhex(salt)) == auth.SCRYPT_SALT_BYTES
    assert len(bytes.fromhex(digest)) == auth.SCRYPT_DKLEN


def test_the_same_password_hashes_differently_every_time():
    """A shared salt would make two people with the same password visible as the same row."""
    a, b = auth.hash_password("hunter2"), auth.hash_password("hunter2")
    assert a != b
    assert auth.verify_password("hunter2", a) and auth.verify_password("hunter2", b)


def test_verify_says_no_to_the_wrong_password_and_to_a_damaged_record():
    rec = auth.hash_password("hunter2")
    assert auth.verify_password("hunter2", rec) is True
    assert auth.verify_password("hunter3", rec) is False
    assert auth.verify_password("", rec) is False
    for damaged in ("", "not a record", "scrypt$14$8$1$zz$zz", "bcrypt$14$8$1$aa$bb", rec[:-1]):
        assert auth.verify_password("hunter2", damaged) is False, damaged


def test_an_empty_password_cannot_be_set():
    with pytest.raises(auth.AuthError):
        auth.hash_password("")


def test_a_record_somebody_edited_by_hand_does_not_verify():
    """Not "unreadable" — well-formed, and wrong. One nibble of the hash, one of the salt, or a
    cost parameter changed: each has to fail, and fail the same way a wrong password does."""
    rec = auth.hash_password("hunter2")
    scheme, ln, r, p, salt, digest = rec.split("$")

    def flip(hex_text: str) -> str:
        return hex_text[:-1] + ("0" if hex_text[-1] != "0" else "1")

    for tampered in (
        f"{scheme}${ln}${r}${p}${salt}${flip(digest)}",   # the stored hash
        f"{scheme}${ln}${r}${p}${flip(salt)}${digest}",   # the salt
        f"{scheme}$12${r}${p}${salt}${digest}",           # the cost
        f"{scheme}${ln}$4${p}${salt}${digest}",           # the block size
        f"{scheme}${ln}${r}$2${salt}${digest}",           # the parallelism
        f"{scheme}${ln}${r}${p}${salt}${digest[:-1]}",    # odd-length hex: not a record at all
    ):
        assert auth.verify_password("hunter2", tampered) is False, tampered
    assert auth.verify_password("hunter2", rec) is True, "the untouched record still opens"


def test_shortening_a_record_does_not_let_a_different_password_in():
    """`verify_password` takes the key length from the record, so a record cut to 31 bytes still
    verifies the SAME password — scrypt's last step is PBKDF2 and its output is a prefix.

    Written down rather than left as a surprise. It is not a door: it takes write access to the
    users table, and anybody with that can replace the record outright. What would be a door is if
    a shortened record started accepting ANY password, and that is what this asserts.
    """
    rec = auth.hash_password("hunter2")
    short = rec[:-2]  # two hex characters off the end of the digest: a 31-byte key
    assert auth.verify_password("hunter2", short) is True
    assert auth.verify_password("hunter3", short) is False
    assert auth.verify_password("", short) is False


def test_a_record_carries_its_parameters_so_they_can_change_later():
    """Verification uses the parameters in the record, not today's constants — otherwise raising
    SCRYPT_LN would lock every existing account out at once."""
    import hashlib

    salt = bytes(range(16))
    digest = hashlib.scrypt(b"hunter2", salt=salt, n=2**12, r=8, p=1, dklen=32)
    old = f"scrypt$12$8$1${salt.hex()}${digest.hex()}"
    assert auth.verify_password("hunter2", old) is True
    assert auth.verify_password("hunter3", old) is False


# --- accounts -------------------------------------------------------------------------------------


def test_create_user_stores_a_hash_and_never_the_password(conn):
    auth.create_user(conn, "nora", "s3cret", display_name="Tinh")
    row = auth.user_by_name(conn, "nora")
    assert row["role"] == "reporter" and row["is_active"] == 1
    assert row["display_name"] == "Tinh"
    assert "s3cret" not in row["password_hash"]
    assert row["password_hash"].startswith("scrypt$")
    assert row["created_at"].endswith("Z")


def test_create_user_refuses_a_bad_name_or_a_bad_role(conn):
    with pytest.raises(auth.AuthError):
        auth.create_user(conn, "anna-maria", "pw")
    with pytest.raises(auth.AuthError):
        auth.create_user(conn, "nora", "pw", role="admin")
    assert auth.any_user_exists(conn) is False


def test_a_username_is_taken_only_once(conn, reporter):
    with pytest.raises(sqlite3.IntegrityError):
        auth.create_user(conn, "nora", "another")


def test_authenticate_answers_the_same_way_for_every_kind_of_failure(conn, reporter):
    assert auth.authenticate(conn, "nora", "nora-password") is not None
    assert auth.authenticate(conn, "nora", "wrong") is None
    assert auth.authenticate(conn, "nobody", "nora-password") is None
    assert auth.authenticate(conn, "", "") is None


def test_a_login_for_a_name_that_does_not_exist_still_costs_a_hash(conn, reporter):
    """A form that answers "no such user" quickly and "wrong password" slowly is a way to
    enumerate the team. Both paths run one scrypt."""
    def took(name: str) -> float:
        start = time.perf_counter()
        auth.authenticate(conn, name, "whatever")
        return time.perf_counter() - start

    real, absent = took("nora"), took("no_such_person")
    assert absent > real / 4, f"the missing-user path took {absent:.4f}s against {real:.4f}s"


def test_deactivating_ends_the_sessions_too(conn, reporter):
    sid, _ = auth.create_session(conn, reporter, "127.0.0.1")
    assert auth.get_session(conn, sid) is not None

    auth.set_active(conn, int(reporter["id"]), False)
    assert auth.get_session(conn, sid) is None
    assert auth.authenticate(conn, "nora", "nora-password") is None
    # And nothing was deleted: the account is still there, because the weeks still are.
    assert auth.user_by_name(conn, "nora") is not None


def test_reactivating_restores_the_same_password(conn, reporter):
    auth.set_active(conn, int(reporter["id"]), False)
    auth.set_active(conn, int(reporter["id"]), True)
    assert auth.authenticate(conn, "nora", "nora-password") is not None


def test_a_password_reset_ends_every_open_session(conn, reporter):
    sid, _ = auth.create_session(conn, reporter, "")
    auth.set_password(conn, int(reporter["id"]), "brand new")
    assert auth.get_session(conn, sid) is None
    assert auth.authenticate(conn, "nora", "brand new") is not None
    assert auth.authenticate(conn, "nora", "nora-password") is None


# --- tokens ---------------------------------------------------------------------------------------


def test_a_minted_token_is_recognisable_and_stored_only_as_its_hash(conn, reporter):
    import hashlib

    secret, token_id = auth.create_token(conn, int(reporter["id"]), "laptop")
    assert secret.startswith("wr_") and len(secret) == 3 + 48

    stored = conn.execute("SELECT * FROM tokens WHERE id = ?", (token_id,)).fetchone()
    assert stored["token_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in stored["token_hash"]
    assert stored["last_used_at"] is None


def test_lookup_finds_the_user_and_marks_the_token_used(conn, reporter):
    secret, token_id = auth.create_token(conn, int(reporter["id"]), "laptop")
    user = auth.lookup_token(conn, secret)
    assert user is not None and user["username"] == "nora"
    assert conn.execute(
        "SELECT last_used_at FROM tokens WHERE id = ?", (token_id,)
    ).fetchone()[0] is not None


def test_lookup_says_no_to_everything_that_is_not_a_live_token(conn, reporter):
    secret, token_id = auth.create_token(conn, int(reporter["id"]), "laptop")
    for junk in ("", "nonsense", "wr_" + "0" * 48, secret[:-1], secret.upper()):
        assert auth.lookup_token(conn, junk) is None, junk

    auth.revoke_token(conn, token_id)
    assert auth.lookup_token(conn, secret) is None
    # Revoked, not deleted — the audit line about creating it still has something to point at.
    assert conn.execute("SELECT count(*) FROM tokens").fetchone()[0] == 1


def test_a_deactivated_users_token_stops_working(conn, reporter):
    secret, _ = auth.create_token(conn, int(reporter["id"]), "laptop")
    auth.set_active(conn, int(reporter["id"]), False)
    assert auth.lookup_token(conn, secret) is None


def test_no_secret_this_module_hands_out_is_anywhere_in_the_database_file(conn, data_dir, reporter):
    """The promise, checked against the bytes on disk and not against a SELECT.

    Somebody who walks off with `db/weekly.sqlite3` gets usernames and hashes. They cannot sign in
    as anybody and they cannot replay a token. A test that only asked the `tokens` table would pass
    just as happily if the secret had been written into an audit detail, a session row or a column
    added later — so this reads every byte of the database, including the write-ahead log, where a
    row committed seconds ago actually lives.
    """
    secret, _ = auth.create_token(conn, int(reporter["id"]), "laptop")
    sid, csrf = auth.create_session(conn, reporter, "127.0.0.1")
    audit.record(conn, reporter, audit.VIA_TOKEN, audit.TOKEN_CREATE, subject="laptop")

    # Fold the WAL into the main file, then read all three anyway: a checkpoint is not a promise
    # about which file a given byte ends up in, and the point is that it is in none of them.
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    blob = b"".join(
        p.read_bytes() for p in sorted((data_dir / "db").glob("weekly.sqlite3*")) if p.is_file()
    )
    assert blob, "no database file was read; this test would pass on an empty string"

    assert secret.encode() not in blob, "the bearer token is stored in the clear"
    assert b"nora-password" not in blob, "the password is stored in the clear"

    # What IS there: the digest of the token, and a scrypt record for the password.
    assert auth.token_digest(secret).encode() in blob
    assert b"scrypt$" in blob

    # The session id is a different kind of secret and it IS stored — a cookie is compared to the
    # row, so there is nothing to compare against if the row does not hold it. Said out loud here
    # because "no secrets in the database" is not true of this one and the difference is the point:
    # a session dies at its TTL and with a password reset, a token does not.
    assert sid.encode() in blob and csrf.encode() in blob


# --- sessions -------------------------------------------------------------------------------------


def test_a_session_has_two_independent_secrets(conn, reporter):
    sid, csrf = auth.create_session(conn, reporter, "10.0.0.9")
    assert sid != csrf
    assert len(sid) == 64 and len(csrf) == 64
    row = auth.get_session(conn, sid)
    assert row["user_id"] == int(reporter["id"])
    assert row["ip"] == "10.0.0.9"
    assert row["csrf"] == csrf


def test_a_session_expires_and_the_dead_row_goes(conn, reporter):
    sid, _ = auth.create_session(conn, reporter, "", ttl_hours=1)
    stale = db.to_utc(datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1))
    with db.writing(conn):
        conn.execute("UPDATE sessions SET expires_at = ? WHERE id = ?", (stale, sid))

    assert auth.get_session(conn, sid) is None
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0, (
        "the request that found the dead session is the one place we are sure it is dead"
    )


def test_the_ttl_is_honoured(conn, reporter):
    sid, _ = auth.create_session(conn, reporter, "", ttl_hours=3)
    row = auth.get_session(conn, sid)
    span = db.from_utc(row["expires_at"]) - db.from_utc(row["created_at"])
    assert span == datetime.timedelta(hours=3)


def test_last_seen_is_touched_at_most_once_a_minute(conn, reporter):
    """Every request writing to the sessions table would turn a page load into a transaction."""
    sid, _ = auth.create_session(conn, reporter, "")
    first = auth.get_session(conn, sid)["last_seen_at"]
    for _ in range(5):
        auth.get_session(conn, sid)
    assert auth.get_session(conn, sid)["last_seen_at"] == first

    old = db.to_utc(datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=90))
    with db.writing(conn):
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (old, sid))

    # The row that comes back is the one after the touch, not the copy read before it — a caller
    # reading `last_seen_at` off the return value must not get the value we just replaced.
    assert auth.get_session(conn, sid)["last_seen_at"] > old
    assert conn.execute(
        "SELECT last_seen_at FROM sessions WHERE id = ?", (sid,)
    ).fetchone()[0] > old


def test_ending_a_session_removes_it(conn, reporter):
    sid, _ = auth.create_session(conn, reporter, "")
    auth.end_session(conn, sid)
    assert auth.get_session(conn, sid) is None
    auth.end_session(conn, sid)  # twice is not an error; signing out is idempotent


def test_get_session_says_no_to_nonsense(conn):
    assert auth.get_session(conn, "") is None
    assert auth.get_session(conn, "0" * 64) is None


# --- who is asking, over HTTP -----------------------------------------------------------------------


@pytest.fixture
def guarded(app) -> FastAPI:
    """Four routes, one per dependency, added to the real app so the real state is in play."""

    @app.get("/probe/me")
    def me(principal: auth.Principal = Depends(auth.current_principal)) -> dict:
        return {"username": principal.username, "via": principal.via, "role": principal.role}

    @app.get("/probe/manager")
    def manager_only(principal: auth.Principal = Depends(auth.require_manager)) -> dict:
        return {"username": principal.username}

    @app.get("/probe/{who}/write")
    def write(who: str, principal: auth.Principal = Depends(auth.require_self)) -> dict:
        return {"who": who, "actor": principal.username}

    @app.get("/probe/{who}/read")
    def read(who: str, principal: auth.Principal = Depends(auth.current_principal)) -> dict:
        return {"can_view": auth.can_view(app.state.db, principal, who)}

    return app


@pytest.fixture
def probe(guarded: FastAPI) -> TestClient:
    with TestClient(guarded) as c:
        yield c


def sign_in(client: TestClient, conn, user) -> str:
    sid, _ = auth.create_session(conn, user, "127.0.0.1")
    client.cookies.set(auth.SESSION_COOKIE, sid)
    return sid


def test_no_credential_is_the_401_that_names_both_doors(probe):
    r = probe.get("/probe/me")
    assert r.status_code == 401
    assert r.json() == {"error": "not_authenticated", "message": errors.not_authenticated().text}


def test_a_session_cookie_identifies_the_caller(probe, conn, reporter):
    sign_in(probe, conn, reporter)
    assert probe.get("/probe/me").json() == {"username": "nora", "via": "web", "role": "reporter"}


def test_a_bearer_token_identifies_the_caller(probe, conn, reporter):
    secret, _ = auth.create_token(conn, int(reporter["id"]), "laptop")
    r = probe.get("/probe/me", headers={"Authorization": f"Bearer {secret}"})
    assert r.json() == {"username": "nora", "via": "token", "role": "reporter"}


def test_bearer_wins_when_a_browser_sends_both(probe, conn, manager, reporter):
    """A browser sends its cookie with every request, including one a script fired with an
    explicit Authorization header. If the cookie won, the token would silently do nothing and the
    call would run as somebody else."""
    sign_in(probe, conn, manager)
    secret, _ = auth.create_token(conn, int(reporter["id"]), "script")
    r = probe.get("/probe/me", headers={"Authorization": f"Bearer {secret}"})
    assert r.json()["username"] == "nora", "the cookie won over the explicit credential"
    assert r.json()["via"] == "token"


def test_a_bad_bearer_token_is_not_quietly_downgraded_to_the_cookie(probe, conn, manager):
    sign_in(probe, conn, manager)
    r = probe.get("/probe/me", headers={"Authorization": "Bearer wr_" + "0" * 48})
    assert r.status_code == 401


def test_require_manager_lets_a_manager_through_and_names_the_job_to_anybody_else(
    probe, conn, manager, reporter
):
    sign_in(probe, conn, manager)
    assert probe.get("/probe/manager").json() == {"username": "boss"}

    sign_in(probe, conn, reporter)
    r = probe.get("/probe/manager")
    assert r.status_code == 403
    assert r.json() == {
        "error": "not_a_manager",
        "message": errors.not_a_manager("nora").text,
        "detail": {"actor": "nora"},
    }


def test_require_self_is_the_path_parameter_and_not_a_guess(probe, conn, reporter, manager):
    sign_in(probe, conn, reporter)
    assert probe.get("/probe/nora/write").json() == {"who": "nora", "actor": "nora"}

    r = probe.get("/probe/boss/write")
    assert r.status_code == 403
    assert r.json() == {
        "error": "not_your_report",
        "message": errors.not_your_report("nora").text,
        "detail": {"actor": "nora"},
    }


def test_a_manager_may_not_write_somebody_elses_report_either(probe, conn, manager, reporter):
    """Law 7's one exception is a reopen, and a reopen is not a rewrite. `require_self` has no
    manager branch and this is the test that says so."""
    sign_in(probe, conn, manager)
    r = probe.get("/probe/nora/write")
    assert r.status_code == 403
    assert r.json()["message"] == errors.not_your_report("boss").text


# --- can_view ----------------------------------------------------------------------------------------


def test_self_and_manager_always_and_a_stranger_never(conn, manager, reporter):
    nora, boss = principal_of(reporter), principal_of(manager)
    hoa = principal_of(auth.create_user(conn, "hoa", "pw"))

    assert auth.can_view(conn, nora, "nora") is True
    assert auth.can_view(conn, boss, "nora") is True
    assert auth.can_view(conn, hoa, "nora") is False
    assert auth.can_view(conn, nora, "nobody_at_all") is False


def test_a_live_grant_opens_it_and_a_revoked_one_closes_it_again(conn, manager, reporter):
    hoa_row = auth.create_user(conn, "hoa", "pw")
    hoa = principal_of(hoa_row)

    with db.writing(conn):
        conn.execute(
            "INSERT INTO view_grants(viewer_id, subject_id, granted_by, granted_at) "
            "VALUES(?, ?, ?, ?)",
            (int(hoa_row["id"]), int(reporter["id"]), int(manager["id"]), db.utcnow()),
        )
    assert auth.can_view(conn, hoa, "nora") is True

    with db.writing(conn):
        conn.execute("UPDATE view_grants SET revoked_at = ?, revoked_by = ?",
                     (db.utcnow(), int(manager["id"])))
    assert auth.can_view(conn, hoa, "nora") is False


def test_a_grant_runs_one_way(conn, manager, reporter):
    hoa_row = auth.create_user(conn, "hoa", "pw")
    with db.writing(conn):
        conn.execute(
            "INSERT INTO view_grants(viewer_id, subject_id, granted_by, granted_at) "
            "VALUES(?, ?, ?, ?)",
            (int(hoa_row["id"]), int(reporter["id"]), int(manager["id"]), db.utcnow()),
        )
    assert auth.can_view(conn, principal_of(hoa_row), "nora") is True
    assert auth.can_view(conn, principal_of(reporter), "hoa") is False, (
        "being allowed to read somebody is not being read by them"
    )


def test_the_length_limit_and_the_character_set_are_two_separate_rules():
    """`cli.valid_username` tells them apart to word its refusal, so they have to agree here."""
    assert auth.USERNAME_MAX == 32
    assert auth.USERNAME_RE.match("a" * auth.USERNAME_MAX) is not None
    assert auth.USERNAME_RE.match("a" * (auth.USERNAME_MAX + 1)) is None
    # The character rule alone says yes to the long one; only the length rule refuses it.
    assert auth.USERNAME_CHARS_RE.match("a" * (auth.USERNAME_MAX + 1)) is not None
    assert auth.USERNAME_CHARS_RE.match("anna-maria") is None
    assert auth.USERNAME_CHARS_RE.match("") is None


# --- containing a token that got out ----------------------------------------------------------------


def test_deactivating_revokes_every_token_and_reactivating_does_not_give_them_back(
    conn: sqlite3.Connection, reporter, manager
):
    """The containment property, and the bug it replaces.

    A token was only GATED by `is_active` — `lookup_token` refuses one whose owner is switched off
    — which looks like containment and is not. The rows stayed live, so turning the account back on
    months later re-armed every token it had ever held, including the leaked one that was the
    reason for turning it off. There was no other way for anybody but the owner to revoke one.

    Now deactivating is a complete answer to "this person's credentials are out there": the tokens
    are revoked, with a date, and reactivating returns the account without returning the keys.
    """
    secret, token_id = auth.create_token(conn, int(reporter["id"]), "the assistant")
    assert auth.lookup_token(conn, secret) is not None

    services.account_set_active(conn, manager, "web", str(reporter["username"]), False)
    assert auth.lookup_token(conn, secret) is None

    services.account_set_active(conn, manager, "web", str(reporter["username"]), True)
    assert auth.lookup_token(conn, secret) is None, "reactivating re-armed a revoked token"

    row = conn.execute("SELECT revoked_at FROM tokens WHERE id = ?", (token_id,)).fetchone()
    assert row["revoked_at"], "the token row must carry the date it was revoked"


def test_the_audit_row_counts_the_tokens_a_deactivation_took_away(
    conn: sqlite3.Connection, reporter, manager
):
    """A manager containing an incident needs to know whether there were any, and how many."""
    auth.create_token(conn, int(reporter["id"]), "laptop")
    auth.create_token(conn, int(reporter["id"]), "ci")

    services.account_set_active(conn, manager, "web", str(reporter["username"]), False)

    row = conn.execute(
        "SELECT detail FROM audit WHERE action = 'user_deactivate' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert json.loads(row["detail"])["tokens_revoked"] == 2


def test_one_persons_deactivation_leaves_everybody_elses_tokens_alone(
    conn: sqlite3.Connection, reporter, colleague, manager
):
    theirs, _ = auth.create_token(conn, int(colleague["id"]), "not mine to revoke")
    auth.create_token(conn, int(reporter["id"]), "mine")

    services.account_set_active(conn, manager, "web", str(reporter["username"]), False)

    assert auth.lookup_token(conn, theirs) is not None
