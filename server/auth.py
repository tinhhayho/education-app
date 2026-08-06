"""Accounts, passwords, tokens, sessions, and the five questions every request asks.

Who are you (`current_principal`), are you a manager (`require_manager`), is this your own report
(`require_self`), may you read this person's weeks (`can_view`), and — for a write arriving on a
browser's ambient cookie — did the caller have to read our page to make it (`require_csrf`).
Everything else in this file exists to answer one of those five honestly.

Three things are decided here and nowhere else:

  * **No secret is ever stored as it was given.** A password becomes a scrypt record; a token
    becomes its SHA-256. Somebody who walks off with the database file gets a list of usernames and
    a pile of hashes, and cannot sign in as anybody or replay a single token.
  * **Every comparison of a secret is constant-time.** `hmac.compare_digest`, always, even where
    the value being compared is already a hash — an early-exit `==` on a hash is still a timing
    signal about a hash, and the habit is worth more than the argument about whether this one
    matters.
  * **A refusal is `errors.not_authenticated()`, not a bare 401.** The message names both doors,
    the browser one and the bearer one, because the caller might be either and neither knows about
    the other.

`week.py` shapes one rule from outside: `discover()` finds a person's weeks by prefix-matching
`<who>-` against filenames, so the username grammar has to make a prefix collision impossible. See
USERNAME_RE.
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import re
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from . import audit, db, errors
from .config import DEFAULT_SESSION_TTL_HOURS

# A username is lowercase letters, digits and underscore. NO DASHES, ON PURPOSE.
#
# The dash is the separator in `<who>-<ISO week>.md`, and two things break the moment a username
# can contain one.
#
#   * `weekfs.classify()` cannot get an owner back out of a filename. `anna-maria-2026-W10.md` is
#     anna-maria's week 2026-W10 and there is no second reading — but only because `maria` is not
#     a year. The server would be splitting a name on a character that occurs inside names, which
#     is a rule that works until it does not.
#   * week.py's `discover()` matches the filename prefix `<who>-`, so every one of anna-maria's
#     files also matches `anna`. It does not misread them as anna's weeks — the leftover
#     `maria-2026-W10` is not an ISO week and `iso_span` refuses it — but it does report each one
#     on ANNA's page, by name, as a file it could not read. One person's filenames appearing as
#     findings on another person's report is not a rendering bug anybody would think to look for.
#
# Without the dash neither can happen: the character right after a username is always the
# separator, so no username is ever a prefix of another user's filenames.
#
# `\A...\Z` and not `^...$`: `$` also matches just before a trailing newline, so `nora\n` would be
# accepted as a username and then reach a path. That bug has shipped here once already.
USERNAME_RE = re.compile(r"\A[a-z0-9_]{1,32}\Z")

# The same grammar with the length taken off. A refusal has to be able to tell "you used a
# character that is not allowed" from "this is simply too long", because a message that names the
# wrong reason sends somebody looking for a dash in a name that has none. See cli.valid_username.
USERNAME_MAX = 32
USERNAME_CHARS_RE = re.compile(r"\A[a-z0-9_]+\Z")

ROLES = ("manager", "reporter")

SESSION_COOKIE = "wr_session"
TOKEN_PREFIX = "wr_"

# scrypt at n=2**14, r=8, p=1 — the parameters RFC 7914 calls interactive. About 30 ms and 16 MiB
# per verification on this hardware: slow enough that a stolen database is not a wordlist away
# from being passwords, fast enough that signing in feels immediate.
SCRYPT_LN = 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16
# 128 * r * n is 16 MiB; the default cap is 32 MiB and OpenSSL wants headroom above the working
# set. Stated rather than left to the library, so raising SCRYPT_LN fails here and not at the
# first login after a deploy.
SCRYPT_MAXMEM = 64 * 1024 * 1024

# A session row is touched at most this often. Every request updating `last_seen_at` would turn a
# page load into a write transaction, and the column is used to answer "when was this person last
# here", where a minute is not a meaningful difference.
TOUCH_SECONDS = 60


class AuthError(ValueError):
    """A username, role or password that this module will not accept. Callers word the refusal —
    the CLI has one sentence for it and the web UI has another."""


@dataclass(frozen=True)
class Principal:
    """Who this request is, and how they proved it.

    `via` is `audit.VIA_WEB` or `audit.VIA_TOKEN` and travels with the principal so that every
    audit row written downstream says which door was used, without anybody having to remember to
    pass it along separately.
    """

    id: int
    username: str
    display_name: str
    role: str
    via: str

    @property
    def is_manager(self) -> bool:
        return self.role == "manager"

    @property
    def name(self) -> str:
        """What to put in front of a human. The display name if there is one, else the username."""
        return self.display_name or self.username


# --- passwords --------------------------------------------------------------------------------------


def hash_password(pw: str) -> str:
    """`scrypt$14$8$1$<salt-hex>$<hash-hex>` — a self-describing record, not just a digest.

    The parameters are in the string because they will change: the day SCRYPT_LN goes up, every
    password already stored still has to verify against the parameters it was made with, and a
    bare digest could not say what those were.
    """
    if not pw:
        raise AuthError("a password cannot be empty.")
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    digest = _scrypt(pw, salt, SCRYPT_LN, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_LN}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(pw: str, rec: str) -> bool:
    """Constant-time check of `pw` against a stored record. False for anything unreadable.

    A malformed record returns False rather than raising: a row somebody edited by hand must fail
    to authenticate, and it must fail the same way a wrong password does.
    """
    try:
        scheme, ln, r, p, salt_hex, want_hex = str(rec).split("$")
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        want = bytes.fromhex(want_hex)
        got = _scrypt(pw, salt, int(ln), int(r), int(p), dklen=len(want))
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(got, want)


def _scrypt(pw: str, salt: bytes, ln: int, r: int, p: int, dklen: int = SCRYPT_DKLEN) -> bytes:
    return hashlib.scrypt(
        pw.encode("utf-8"), salt=salt, n=2**ln, r=r, p=p, dklen=dklen, maxmem=SCRYPT_MAXMEM
    )


# --- users --------------------------------------------------------------------------------------


def check_username(name: str) -> str:
    """Return `name` if it is a username, else raise AuthError. See USERNAME_RE for the dash."""
    if not USERNAME_RE.match(name or ""):
        raise AuthError(name or "")
    return name


def create_user(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    role: str = "reporter",
    display_name: str = "",
    created_by: int | None = None,
) -> sqlite3.Row:
    """Create one account. Raises AuthError for a bad name or role, sqlite3.IntegrityError if taken.

    Nothing here writes a file. A user with no week files is a user with no weeks, which is exactly
    what a new colleague is on their first day, and `week.py` says so on the page by itself.
    """
    check_username(username)
    if role not in ROLES:
        raise AuthError(f"role must be one of {', '.join(ROLES)}; got {role!r}.")
    with db.writing(conn):
        conn.execute(
            "INSERT INTO users(username, display_name, role, password_hash, is_active, "
            "created_at, created_by) VALUES(?, ?, ?, ?, 1, ?, ?)",
            (username, display_name or "", role, hash_password(password), db.utcnow(), created_by),
        )
    row = user_by_name(conn, username)
    assert row is not None  # just inserted, inside the same process's write lock
    return row


def user_by_name(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def user_by_id(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def any_user_exists(conn: sqlite3.Connection) -> bool:
    """Is this an empty instance? What `init-admin` asks before it makes the first manager."""
    return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def set_active(conn: sqlite3.Connection, user_id: int, active: bool) -> None:
    """Deactivate or reactivate. Never a delete: the weeks stay, so the name has to stay too.

    Deactivating also drops the person's sessions, because "cannot sign in any more" that leaves a
    live cookie working for another six days is not what anybody who clicked it meant.
    """
    with db.writing(conn):
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (1 if active else 0, user_id))
        if not active:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def set_password(conn: sqlite3.Connection, user_id: int, password: str) -> None:
    """Set a new password and end every session that was opened with the old one."""
    record = hash_password(password)
    with db.writing(conn):
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (record, user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


# A generated password: four groups of four hex digits, `9c1f-40ab-2e75-b301`. 64 bits of
# randomness, which is far past guessing, and it is the shape rather than the entropy that is
# decided here — a manager reads this out or pastes it into a message, and a wall of base64 is
# mistyped by whoever receives it. Hex and dashes are unambiguous out loud.
#
# It is an INITIAL password and this server has no page for changing your own, so it stays the
# password until a manager resets it. That is why it is generated and never suggested: a manager
# typing one in for somebody would be choosing a secret two people know by heart.
PASSWORD_GROUPS = 4


def new_password() -> str:
    """One generated password. Shown once by whoever asked for it and never recoverable after."""
    return "-".join(secrets.token_hex(2) for _ in range(PASSWORD_GROUPS))


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> sqlite3.Row | None:
    """The password check behind /login. None for wrong name, wrong password, or inactive.

    One answer for all three on purpose: a login form that distinguishes "no such user" from "wrong
    password" is a way to enumerate the team. The verify runs even when there is no such user, so
    the two cases take the same time as well as saying the same thing.
    """
    row = user_by_name(conn, username or "")
    record = row["password_hash"] if row is not None else _DUMMY_RECORD
    ok = verify_password(password or "", record)
    if row is None or not ok or not row["is_active"]:
        return None
    return row


# A well-formed record over bytes that are not the hash of anything. `verify_password` does the
# full scrypt against it and then fails the compare, which is what makes a login attempt for a name
# that does not exist cost the same 30 ms as a real one. Built from random bytes rather than by
# hashing a random password, so importing this module stays free — the CLI imports it to print a
# usage message.
_DUMMY_RECORD = (
    f"scrypt${SCRYPT_LN}${SCRYPT_R}${SCRYPT_P}"
    f"${secrets.token_bytes(SCRYPT_SALT_BYTES).hex()}${secrets.token_bytes(SCRYPT_DKLEN).hex()}"
)


# --- tokens --------------------------------------------------------------------------------------


def mint_token() -> tuple[str, str]:
    """A new API token: (secret, sha256-hex). The secret is returned once and never stored.

    `wr_` in front because a token that leaks into a paste, a log or a commit should be
    recognisable as one at a glance — by a human reading it and by a secret scanner.
    """
    secret = TOKEN_PREFIX + secrets.token_hex(24)
    return secret, token_digest(secret)


def token_digest(secret: str) -> str:
    """SHA-256, not scrypt. A token is 192 bits of randomness with no dictionary behind it, so
    there is nothing for a slow hash to defend against, and this one is checked on every API
    request."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def create_token(conn: sqlite3.Connection, user_id: int, name: str) -> tuple[str, int]:
    """Store a new token for `user_id` and return (secret, token id). Show the secret once."""
    secret, digest = mint_token()
    with db.writing(conn):
        cur = conn.execute(
            "INSERT INTO tokens(user_id, name, token_hash, created_at) VALUES(?, ?, ?, ?)",
            (user_id, name or "", digest, db.utcnow()),
        )
    return secret, int(cur.lastrowid or 0)


def revoke_token(conn: sqlite3.Connection, token_id: int) -> None:
    """Revoked, never deleted — the row is how the audit line about creating it still reads."""
    with db.writing(conn):
        conn.execute(
            "UPDATE tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (db.utcnow(), token_id),
        )


def revoke_all_tokens(conn: sqlite3.Connection, user_id: int) -> int:
    """Revoke every live token this account has. Returns how many there were.

    What deactivation calls, and the reason it has to. A token was only ever GATED by `is_active`
    — `lookup_token` refuses one belonging to a deactivated account — which reads like containment
    and is not: the row stayed live, so reactivating the account a month later re-armed every
    token it had, including the one that leaked and was the reason for turning it off. Revoking is
    a fact with a date on it and it does not come back.
    """
    with db.writing(conn):
        cur = conn.execute(
            "UPDATE tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
            (db.utcnow(), user_id),
        )
    return int(cur.rowcount or 0)


def lookup_token(conn: sqlite3.Connection, secret: str) -> sqlite3.Row | None:
    """The user this bearer token belongs to, or None. Touches `last_used_at`.

    None covers every failure with one answer: not a token, no such token, revoked, or the account
    is deactivated. The caller cannot tell them apart and neither can an attacker.
    """
    if not secret or not secret.startswith(TOKEN_PREFIX):
        return None
    digest = token_digest(secret)
    row = conn.execute(
        "SELECT * FROM tokens WHERE token_hash = ?", (digest,)
    ).fetchone()
    if row is None:
        return None
    # The SELECT above already matched, so this compare cannot fail — which is the point. It is
    # here so that the ONE place a token is checked reads as a constant-time comparison, and stays
    # one if the lookup is ever rewritten to scan.
    if not hmac.compare_digest(str(row["token_hash"]), digest):
        return None
    if row["revoked_at"] is not None:
        return None
    user = user_by_id(conn, int(row["user_id"]))
    if user is None or not user["is_active"]:
        return None
    with db.writing(conn):
        conn.execute("UPDATE tokens SET last_used_at = ? WHERE id = ?", (db.utcnow(), row["id"]))
    return user


# --- sessions --------------------------------------------------------------------------------------


def create_session(
    conn: sqlite3.Connection,
    user: Any,
    ip: str = "",
    ttl_hours: int = DEFAULT_SESSION_TTL_HOURS,
) -> tuple[str, str]:
    """Open a browser session for `user`. Returns (session id, csrf token).

    Two independent 256-bit secrets, and they do different jobs: the session id travels in a cookie
    the browser sends by itself, and the csrf token has to be put in the form by the page, which is
    what a cross-site POST cannot do.

    `ttl_hours` defaults to the built-in rather than reading a Config, so this function stays
    callable from a test and from the CLI; the request path passes `cfg.session_ttl_hours`.
    """
    user_id, _ = audit.actor_fields(user)
    if user_id is None:
        raise AuthError("a session needs a user with an id.")
    sid = secrets.token_hex(32)
    csrf = secrets.token_hex(32)
    now = db.utcnow()
    expires = db.to_utc(db.from_utc(now) + datetime.timedelta(hours=int(ttl_hours)))
    with db.writing(conn):
        conn.execute(
            "INSERT INTO sessions(id, user_id, csrf, created_at, last_seen_at, expires_at, ip) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            (sid, user_id, csrf, now, now, expires, ip or ""),
        )
    return sid, csrf


def get_session(conn: sqlite3.Connection, sid: str) -> sqlite3.Row | None:
    """The live session row for `sid`, or None if there is none or it has expired.

    An expired row is deleted here rather than swept later: the request that found it is the one
    place we are certain it is dead, and a session table that cleans itself needs no timer.
    """
    if not sid:
        return None
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    if row is None:
        return None
    now = db.utcnow()
    # String comparison: every timestamp in this database is fixed-width UTC with a Z, so
    # lexicographic order is chronological order. See db.py.
    if str(row["expires_at"]) <= now:
        with db.writing(conn):
            conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
        return None
    if _touch(conn, row, now):
        # Re-read, because `row` is the copy from before the update and a caller reading
        # `last_seen_at` off it would get the value we have just replaced. Only on the request
        # that actually wrote, which is at most one a minute per session.
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    return row


def end_session(conn: sqlite3.Connection, sid: str) -> None:
    """Sign out. The row goes: a session is not a record of anything, the audit row is."""
    if not sid:
        return
    with db.writing(conn):
        conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))


def _touch(conn: sqlite3.Connection, row: sqlite3.Row, now: str) -> bool:
    """Move `last_seen_at` forward, at most once a TOUCH_SECONDS. Says whether it wrote."""
    try:
        seen = db.from_utc(str(row["last_seen_at"]))
    except ValueError:
        seen = None
    if seen is not None and (db.from_utc(now) - seen).total_seconds() < TOUCH_SECONDS:
        return False
    with db.writing(conn):
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
    return True


# --- who is asking -----------------------------------------------------------------------------------


def principal_from_request(request: Request) -> Principal | None:
    """Identify the caller from a bearer token or a session cookie, or None.

    **Bearer wins when both are present.** A browser sends its cookie with every request it makes,
    including one a script fired with an explicit `Authorization` header — so if the cookie won,
    an API call made from a signed-in browser would quietly run as the cookie's owner and the
    token would do nothing. The explicit credential is the one the caller chose.
    """
    conn = request.app.state.db

    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        user = lookup_token(conn, value.strip())
        return None if user is None else _principal(user, audit.VIA_TOKEN)

    sid = request.cookies.get(SESSION_COOKIE, "")
    if sid:
        session = get_session(conn, sid)
        if session is not None:
            user = user_by_id(conn, int(session["user_id"]))
            if user is not None and user["is_active"]:
                # Stashed so a route that needs the csrf token for a form does not look it up
                # again, and so logout knows which row to delete.
                request.state.session = session
                return _principal(user, audit.VIA_WEB)
    return None


def current_principal(request: Request) -> Principal:
    """FastAPI dependency: the signed-in caller, or the 401 that names both doors.

    Answered once per request and then remembered. Two dependencies on one route ask this — the
    CSRF check and `require_self` — and identifying a bearer caller twice would touch
    `last_used_at` twice for one call, which is a lie about how often that token is used.
    """
    cached = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    principal = principal_from_request(request)
    if principal is None:
        raise errors.not_authenticated()
    request.state.principal = principal
    return principal


def optional_principal(request: Request) -> Principal | None:
    """The same, without the refusal — for a page that renders differently when signed in.

    Remembered on the request like `current_principal`, and for the same reason: a page asks this
    once, and then a refusal on that page asks it again to decide whether to draw a toolbar.
    """
    cached = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    principal = principal_from_request(request)
    if principal is not None:
        request.state.principal = principal
    return principal


def require_manager(request: Request) -> Principal:
    """FastAPI dependency: the caller, if they are a manager.

    Written against the Request rather than as `Depends(current_principal)` so it can be used in a
    router-level `dependencies=[...]` list, where the return value is thrown away and a nested
    dependency would still have to be declared on every function.
    """
    principal = current_principal(request)
    if not principal.is_manager:
        raise errors.not_a_manager(principal.username)
    return principal


def require_self(request: Request, who: str) -> Principal:
    """FastAPI dependency: the caller, if `who` in the path is them.

    `who` is resolved by FastAPI from the path parameter of whatever route depends on this, so the
    guard cannot drift away from the person the route is about. Law 4 and law 7 are the reason it
    exists: a manager may reopen a week, and nobody at all may write somebody else's.
    """
    principal = current_principal(request)
    if principal.username != who:
        raise errors.not_your_report(principal.username)
    return principal


async def require_csrf(request: Request) -> Principal:
    """FastAPI dependency: a state-changing request from a BROWSER carries the session's token.

    The whole rule in one paragraph. A session cookie is ambient authority — the browser attaches
    it to any request another site can cause it to make, including a form POST from a page nobody
    here wrote. A bearer token is not: it only travels when the caller put it there deliberately,
    which is why a token principal is exempt and gets no CSRF check at all. So the question this
    asks is not "is there a token" but "did the caller have to read our page to make this request",
    and the answer is the per-session secret that only our own HTML carries.

    Declared as a route-level dependency, which FastAPI solves BEFORE the endpoint's own — so a
    cross-site POST is refused before anything reads a week. Both the absent token and the wrong
    one leave as `errors.csrf_missing`, one sentence, see the factory.

    GET and HEAD never reach here: they are wired only onto the routes that change something.
    """
    principal = current_principal(request)
    if principal.via != audit.VIA_WEB:
        # Bearer. There is no ambient authority to protect: nothing a hostile page can do makes a
        # browser send somebody's Authorization header.
        return principal

    session = getattr(request.state, "session", None)
    want = "" if session is None else str(session["csrf"] or "")
    got = await _submitted_csrf(request)
    # Encoded before the comparison, not merely compared. `hmac.compare_digest` refuses two `str`
    # arguments unless both are pure ASCII, and it refuses them by raising TypeError — so a cross-
    # site form carrying one non-ASCII character in the token turned this check, the thing that
    # exists to refuse that form, into an unhandled 500. It still refused the write, but it
    # answered "Internal Server Error" instead of the sentence errors.py promises, and a security
    # control that crashes is one nobody can tell from a broken one. UTF-8 both sides and the
    # comparison stays constant-time over bytes.
    if not want or not got or not hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8")):
        raise errors.csrf_missing()
    return principal


CSRF_HEADER = "X-WR-CSRF"
CSRF_FIELD = "csrf"
FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")


async def _submitted_csrf(request: Request) -> str:
    """The token this request carried: the header, else the form field, else nothing.

    The header first, because it is the one shape that costs nothing to look at. A form is only
    parsed when the content type says the body IS a form — the draft save sends a week file as raw
    bytes, and parsing that as a form would consume the body the handler is about to store.

    `request.body()` before `request.form()` on purpose, and it is not redundant: Starlette's form
    parser reads the stream, while `body()` caches the bytes in a way the parser then replays. Read
    in this order, a handler that wants the RAW body after us still gets it. The exception is a
    route the framework itself has already form-parsed (`_form` is set), where the stream is gone
    and the parsed copy is what both of us read.
    """
    header = (request.headers.get(CSRF_HEADER) or "").strip()
    if header:
        return header
    kind, _, _ = (request.headers.get("content-type") or "").partition(";")
    if kind.strip().lower() not in FORM_TYPES:
        return ""
    if getattr(request, "_form", None) is None:
        await request.body()
    form = await request.form()
    return str(form.get(CSRF_FIELD) or "").strip()


def can_view(conn: sqlite3.Connection, principal: Principal, who: str) -> bool:
    """May `principal` read `who`'s weeks?

    Self, always — a person's own report is theirs. A manager, always — that is what the role is.
    Otherwise there has to be a live grant row, given by a manager and not yet revoked. There is no
    fourth case and no "everyone can see everyone" setting: colleagues read each other's weeks
    because somebody decided they should, and the decision is a row with a name and a date on it.
    """
    if principal.username == who:
        return True
    if principal.is_manager:
        return True
    subject = user_by_name(conn, who)
    if subject is None:
        return False
    row = conn.execute(
        "SELECT 1 FROM view_grants WHERE viewer_id = ? AND subject_id = ? AND revoked_at IS NULL",
        (principal.id, int(subject["id"])),
    ).fetchone()
    return row is not None


def _principal(user: sqlite3.Row, via: str) -> Principal:
    return Principal(
        id=int(user["id"]),
        username=str(user["username"]),
        display_name=str(user["display_name"] or ""),
        role=str(user["role"]),
        via=via,
    )
