"""Fixtures: a real data directory, opened the way the server opens one.

Two rules hold everywhere below.

  * **Nothing here writes into the repository.** The four `weeks/nora-*.md` files are read and
    copied into a throwaway data directory. They are fixtures for these tests and records for
    their owner, and law 7 is the reason the copy goes one way only.
  * **One bootstrap per data directory.** `bootstrap` takes an exclusive flock, so a second one on
    the same directory fails by design. Every test that wants a second one releases the first, and
    the `boot` fixture releases at teardown whether the test passed or not — a leaked lock would
    fail the NEXT test, in a place that says nothing about why.

Data directories land under `$WEEKLY_TEST_TMPDIR` when it is set, and in pytest's own `tmp_path`
otherwise. Either way they are outside the repository and outside `weeks/`.
"""
from __future__ import annotations

import html
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import audit, auth, db, services, weekfs, weekmod
from server.app import create_app
from server.config import Config

# server/tests/conftest.py -> the repository this server was installed next to.
REPO_ROOT = Path(__file__).resolve().parents[2]
# The four example weeks this suite is built on. They live under `server/tests/fixtures/` and not
# at the top of the repository, because that is what they are: fixtures. A folder of somebody's
# weekly reports sitting in the root of a public repository reads as a person's record, and this
# one is a worked example written to exercise the ugly cases — a gap, a task with no id, a task
# that left without an outcome.
REPO_WEEKS = Path(__file__).resolve().parent / "fixtures" / "weeks"
REPO_WEEKPY = REPO_ROOT / "week.py"

# Not UTC: a render must not depend on the machine's zone, and the tests run in one that is not
# the machine's default so that a dependence would show up here rather than on somebody's laptop.
TIMEZONE = "Asia/Ho_Chi_Minh"

WHO = "nora"


def repo_week_files() -> list[Path]:
    """The record this repository ships with, oldest first. Read-only, always."""
    return sorted(REPO_WEEKS.glob(f"{WHO}-*.md"))


def git_subjects(data_dir: Path) -> list[str]:
    """Every commit subject in the data directory's own repository, newest first."""
    proc = subprocess.run(
        ["git", "-C", str(data_dir), "log", "--format=%s"],
        capture_output=True, text=True, check=True,
    )
    return proc.stdout.splitlines()


def git_tracked(data_dir: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(data_dir), "ls-files"], capture_output=True, text=True, check=True
    )
    return proc.stdout.split()


def clean_env() -> dict[str, str]:
    """The environment without any WEEKLY_* override.

    Environment beats the config file (see config.py), so a stray `WEEKLY_DATA_DIR` in the shell
    that runs the tests would point a subprocess at somebody's real records.
    """
    return {k: v for k, v in os.environ.items() if not k.startswith("WEEKLY_")}


def run_weekpy(data_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """`python3 week.py <args>` inside the data directory, which is what an operator would run.

    The data directory's own copy, so ROOT is the data directory and `weeks/` means its weeks.
    """
    return subprocess.run(
        [sys.executable, weekfs.WEEKPY, *args],
        cwd=data_dir, capture_output=True, text=True, timeout=120, env=clean_env(),
    )


@pytest.fixture
def scratch(tmp_path: Path) -> Iterator[Path]:
    """The parent of everything one test writes."""
    override = os.environ.get("WEEKLY_TEST_TMPDIR")
    if not override:
        yield tmp_path
        return
    d = Path(tempfile.mkdtemp(prefix="p1-tests-", dir=override))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def cfg(scratch: Path) -> Config:
    """A Config for a data directory that does not exist yet — bootstrap creates it."""
    return Config(data_dir=scratch / "data", timezone=TIMEZONE)


@pytest.fixture
def boot(cfg: Config) -> Iterator[weekfs.Bootstrap]:
    """An opened data directory: layout, lock, git repository, copy of week.py."""
    b = weekfs.bootstrap(cfg)
    try:
        yield b
    finally:
        b.release()


@pytest.fixture
def data_dir(boot: weekfs.Bootstrap) -> Path:
    """The opened data directory itself. Empty of weeks."""
    return boot.data_dir


@pytest.fixture
def seeded_dir(data_dir: Path) -> Path:
    """The same directory with this repository's four week files copied into `weeks/`.

    Copied through `atomic_write`, which is how every byte the server accepts gets in.
    """
    files = repo_week_files()
    assert len(files) == 4, f"expected four {WHO}-*.md fixtures in {REPO_WEEKS}, found {len(files)}"
    for src in files:
        weekfs.atomic_write(data_dir, Path("weeks") / src.name, src.read_bytes())
    return data_dir


@pytest.fixture
def week(boot: weekfs.Bootstrap, seeded_dir: Path) -> weekmod.WeekPy:
    """week.py, loaded from the seeded data directory and pointed at it."""
    return weekmod.load(boot)


# --- P2: the database, the accounts, and an app that has both ---------------------------------


@pytest.fixture
def conn(data_dir: Path) -> Iterator[sqlite3.Connection]:
    """A migrated database in the opened data directory.

    On `data_dir` and not on `cfg`, because everything that reads this needs the directory to
    exist and be locked by us — the database lives inside it and the CLI tests open a second one
    from a subprocess.
    """
    c = db.connect(data_dir)
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def manager(conn: sqlite3.Connection) -> sqlite3.Row:
    """One manager, `boss`. Created through auth.create_user, like every real account."""
    return auth.create_user(conn, "boss", "boss-password", role="manager", display_name="The Boss")


@pytest.fixture
def reporter(conn: sqlite3.Connection, manager: sqlite3.Row) -> sqlite3.Row:
    """One reporter, `nora` — the same name as the week fixtures, so the two line up."""
    return auth.create_user(
        conn, WHO, "nora-password", role="reporter", display_name="Tinh",
        created_by=int(manager["id"]),
    )


@pytest.fixture
def colleague(conn: sqlite3.Connection, manager: sqlite3.Row) -> sqlite3.Row:
    """A second reporter, `hoa` — the colleague every grant in these tests is about.

    Separate from `reporter` because the interesting authorisation questions all need two people
    who are not each other and neither of whom is the manager.
    """
    return auth.create_user(
        conn, "hoa", "hoa-password", role="reporter", display_name="Hoa",
        created_by=int(manager["id"]),
    )


def principal_of(row: sqlite3.Row, via: str = audit.VIA_WEB) -> auth.Principal:
    """A users row as the Principal a request would carry. One spelling, used by every test."""
    return auth.Principal(
        id=int(row["id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"] or ""),
        role=str(row["role"]),
        via=via,
    )


def grant_view(conn: sqlite3.Connection, viewer: sqlite3.Row, subject: sqlite3.Row,
               by: sqlite3.Row) -> None:
    """One live grant: `viewer` may read `subject`'s weeks, because `by` said so.

    Written as SQL here rather than through a helper in auth.py because there is no such helper
    yet — the manager surface (P5) is what creates grants, and until it exists this is the only
    place that knows the shape of the row. When it arrives, this becomes a call to it.
    """
    with db.writing(conn):
        conn.execute(
            "INSERT INTO view_grants(viewer_id, subject_id, granted_by, granted_at) "
            "VALUES(?, ?, ?, ?)",
            (int(viewer["id"]), int(subject["id"]), int(by["id"]), db.utcnow()),
        )


def revoke_view(conn: sqlite3.Connection, viewer: sqlite3.Row, subject: sqlite3.Row,
                by: sqlite3.Row) -> None:
    """Take the grant back. The row stays and gains a revoker: giving and taking away are two
    facts, and the partial unique index is what lets both live in the table."""
    with db.writing(conn):
        conn.execute(
            "UPDATE view_grants SET revoked_at = ?, revoked_by = ? "
            "WHERE viewer_id = ? AND subject_id = ? AND revoked_at IS NULL",
            (db.utcnow(), int(by["id"]), int(viewer["id"]), int(subject["id"])),
        )


# --- P3: the write path ---------------------------------------------------------------------------


@pytest.fixture
def ctx(cfg: Config, boot: weekfs.Bootstrap, conn: sqlite3.Connection) -> services.Ctx:
    """The seam's own state, on an opened data directory with no weeks in it yet.

    The same object `create_app` puts on `app.state.ctx`, built the same way, so a test that calls
    a service function directly is exercising what a request would.
    """
    return services.Ctx(cfg=cfg, boot=boot, conn=conn, week=weekmod.load(boot))


@pytest.fixture
def seeded_ctx(ctx: services.Ctx, seeded_dir: Path) -> services.Ctx:
    """The same, with this repository's four week files copied in. `weeks/` is 2026-W28..W32."""
    return ctx


@pytest.fixture
def nora(reporter: sqlite3.Row) -> auth.Principal:
    """`nora`, signed in with an API token — the door the JSON API and MCP come through."""
    return principal_of(reporter, audit.VIA_TOKEN)


@pytest.fixture
def boss(manager: sqlite3.Row) -> auth.Principal:
    return principal_of(manager, audit.VIA_WEB)


@pytest.fixture
def fake_now(monkeypatch: pytest.MonkeyPatch):
    """Freeze the clock at an instant, in the team's timezone. See clock.FAKE_NOW_ENV.

    A function, so one test can move time forward: `fake_now("2026-08-05T09:00:00")` is Wednesday
    of 2026-W32, which is the week this repository's newest fixture file is for.
    """
    def freeze(when: str) -> str:
        monkeypatch.setenv("WEEKLY_FAKE_NOW", when)
        return when
    return freeze


def signed_in(client: TestClient, conn: sqlite3.Connection, user: sqlite3.Row) -> TestClient:
    """Give `client` a bearer token for `user` — the door the JSON API and MCP come through.

    A token and not a cookie, because a test that signed in with a session would be exercising
    the browser path for every API assertion and the two are identified in different places (see
    `auth.principal_from_request`).
    """
    secret, _id = auth.create_token(conn, int(user["id"]), "tests")
    client.headers["Authorization"] = f"Bearer {secret}"
    return client


def sign_in_web(client: TestClient, conn: sqlite3.Connection, user: sqlite3.Row) -> str:
    """Give `client` a browser session for `user`, and return the CSRF token its forms must carry.

    The other door, and the one with the ambient authority: a cookie travels by itself, so every
    write made with it has to prove the caller read one of our pages. `signed_in` above is a bearer
    token and is exempt by design — a test that used it for the web UI would be exercising the half
    of auth.py that the web UI does not go through.
    """
    sid, csrf = auth.create_session(conn, user, "127.0.0.1")
    client.cookies.set(auth.SESSION_COOKIE, sid)
    return csrf


def web_client(app: FastAPI, conn: sqlite3.Connection, user: sqlite3.Row) -> TestClient:
    """A SECOND BROWSER over the same application, signed in as somebody else. Carries `wr_csrf`.

    The cookie twin of `other_client` below, and it exists because of one trap: `web`, `boss_web`
    and `fresh` are all the SAME `client` fixture with a cookie set on it, so a test that asks for
    two of them gets one object holding whichever session was set last — and then quietly asserts
    something about the wrong person. Anywhere two people are on the two ends of a question (a
    grant, a colleague's report, a manager and the person they just deactivated), the second one
    comes from here.
    """
    client = TestClient(app)
    client.wr_csrf = sign_in_web(client, conn, user)  # type: ignore[attr-defined]
    return client


def other_client(app: FastAPI, conn: sqlite3.Connection, user: sqlite3.Row) -> TestClient:
    """A SECOND client over the same application, signed in as somebody else.

    Deliberately not a swapped header on the first one: half of what the reopen tests are about is
    that two different people do the two halves.

    No `with`: the lifespan has already run for the first client, and running it twice on one app
    would open a second database connection over the first. A TestClient that was never entered
    also starts its own event loop per request, which is what makes two of them from two threads
    genuinely concurrent — see test_race.py.
    """
    return signed_in(TestClient(app), conn, user)


@pytest.fixture
def app(cfg: Config, boot: weekfs.Bootstrap) -> Iterator[FastAPI]:
    """The real application on the opened data directory, lifespan not yet run.

    `boot` is passed in rather than opened by create_app, so the flock is the fixture's and the
    app does not release it out from under a test that is still using the directory.
    """
    application = create_app(cfg, boot=boot)
    try:
        yield application
    finally:
        application.state.db.close()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """A client that has run the lifespan, so the app is in the state a request would find it in."""
    with TestClient(app) as c:
        yield c


# --- P4: the browser's door -------------------------------------------------------------------
#
# The web tests all need the same two clients — somebody with a history and somebody on their first
# day — and the same two ways of reading a page. They live here rather than in one test module
# because five modules ask for them, and a second copy of a fixture is a second answer to "what
# does signed in mean".

# Wednesday of 2026-W32, which is the week this repository's newest fixture file covers. Midweek on
# purpose: the current week is OPEN, the four files are on record, and nothing is on a boundary.
WEDNESDAY_W32 = "2026-08-05T09:00:00"


@pytest.fixture
def web(client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir, fake_now) -> TestClient:
    """`nora`, signed in the way a browser is: a cookie and nothing else.

    `wr_csrf` on the client is this session's token — what every form on every page carries, and
    what a test has to send for a write to be anything but a 403. A bearer header is deliberately
    absent: `signed_in` is the other door and it is exempt from the CSRF check by design.
    """
    fake_now(WEDNESDAY_W32)
    client.headers.pop("Authorization", None)
    client.wr_csrf = sign_in_web(client, conn, reporter)  # type: ignore[attr-defined]
    return client


@pytest.fixture
def fresh(client: TestClient, conn: sqlite3.Connection, manager, seeded_dir, fake_now) -> TestClient:
    """Somebody's first day: an account, no weeks, nothing to render.

    On `seeded_dir` so that `weeks/` is not empty — nora's four files are in it. A user with no
    files in a folder that HAS files is the real first day, and it is the case where a bug that
    listed the folder instead of the person would go unnoticed.
    """
    fake_now(WEDNESDAY_W32)
    user = auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    client.wr_csrf = sign_in_web(client, conn, user)  # type: ignore[attr-defined]
    return client


def shown(response) -> str:
    """The page as a reader sees it, not as the HTML spells it.

    Jinja escapes on the way out, so `nora's reports` is `nora&#39;s reports` in the source. A test
    that asserted a sentence against the raw HTML would pass or fail on whether that sentence
    happens to contain an apostrophe, which is not what any of these tests are about.
    """
    return html.unescape(response.text)


def flat(text: str) -> str:
    """One line, single-spaced.

    A paragraph in a template wraps wherever its author's editor did, and the browser collapses
    that on the way to a reader's eye. A sentence quoted in a test is one line, so the page has to
    be one line too before the two can be the same sentence.
    """
    return " ".join(text.split())


def textarea_of(page: str) -> str:
    """The raw text in the editor's box, un-escaped exactly as a browser would hand it back.

    The newline right after the opening tag is the parser's — HTML eats one there, which is why
    edit.html puts one in — so it is not part of the file and is not returned here.
    """
    match = re.search(r'<textarea id="content"[^>]*>\n(.*)</textarea>', page, re.S)
    assert match is not None, "the edit page has no textarea"
    return html.unescape(match.group(1))


# --- P5: the manager's door -------------------------------------------------------------------
#
# Six modules ask for "the manager, signed in", and they have to mean one thing. All three fixtures
# below stand up the SAME team — boss (a manager), nora (this repository's four week files, W28..W32)
# and hoa (an account with nothing filed at all) — and differ only in which door the manager arrives
# through, because that difference is what the CSRF rule is about and nothing else here turns on it.
#
# `team` is the seam itself and takes no HTTP; the two clients are the two doors. A test that needs
# a colleague's client builds one with `other_client`, which is deliberate: half of what the grant
# tests are about is that two different people are on the two ends of a grant.


@pytest.fixture
def team(seeded_ctx: services.Ctx, manager, reporter, colleague, fake_now) -> services.Ctx:
    """boss (manager), nora (four weeks on record, W28..W32) and hoa (nothing at all)."""
    fake_now(WEDNESDAY_W32)
    return seeded_ctx


@pytest.fixture
def boss_web(
    client: TestClient, conn: sqlite3.Connection, manager, reporter, colleague, seeded_dir,
    fake_now,
) -> TestClient:
    """The manager in a browser: a cookie, and the CSRF token every form on every page carries."""
    fake_now(WEDNESDAY_W32)
    client.headers.pop("Authorization", None)
    client.wr_csrf = sign_in_web(client, conn, manager)  # type: ignore[attr-defined]
    return client


@pytest.fixture
def boss_api(
    client: TestClient, conn: sqlite3.Connection, manager, reporter, colleague, seeded_dir,
    fake_now,
) -> TestClient:
    """The manager with a bearer token — the door a script and (in P7) an assistant come through."""
    fake_now(WEDNESDAY_W32)
    return signed_in(client, conn, manager)


# What a browser puts in its Accept header, and what `TestClient` does not: its default is `*/*`,
# which is a program's header, and `wr_error_handler` correctly answers it with JSON. A test about
# what a PERSON reads when something is refused has to ask for a page, or it is asserting against
# the API's answer under a page's name.
BROWSER = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


def refusal_on(response) -> str:
    """The alert a page is carrying, as a reader sees it — or "" when it carries none.

    There are two shapes and one meaning. A refused admin FORM is rendered back onto the page it
    happened on (`bad wrap-bad`, above the list the manager was reading); a refused PAGE is
    message.html (`bad`, on its own). Both are the sentence from errors.py and neither is edited.

    Worth a helper rather than a substring search over the document, because these pages are full
    of helpful paragraphs: the Users page explains why a dash is not allowed, and a test asking
    whether "dash" appears anywhere on it is asking whether the word exists rather than whether it
    was said about this refusal.
    """
    found = re.findall(r'<p class="bad[^"]*" role="alert">(.*?)</p>', response.text, re.S)
    assert len(found) <= 1, f"a page says what was refused once, got {len(found)}"
    return html.unescape(found[0]).strip() if found else ""


def secret_shown(page: str) -> str:
    """The password on a Users-page response, which is the only place it will ever be.

    A helper and not four copies of one `split`, because every test that resets or creates an
    account reads it, and the assertion those tests are making is about the password working — not
    about where in the markup it sits.
    """
    match = re.search(r'<pre class="manual" id="secret">(.*?)</pre>', page, re.S)
    assert match is not None, "no password was shown on this page"
    return html.unescape(match.group(1)).strip()
