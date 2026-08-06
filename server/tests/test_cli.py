"""`python -m server.cli`, run as a subprocess, because that is how an operator runs it.

In-process calls to `main()` would test the argument parsing and nothing else. What actually has
to hold is the contract at the terminal: a failure is ONE line on stderr and exit 2, a success
says what happened in one line on stdout, and nothing anywhere prints a traceback.

`import-weeks` gets the most attention because it is the only command here that writes into
`weeks/`, and law 7 says what is already there is a record.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from server import audit, auth, db, gitstore, weekfs

from .conftest import REPO_ROOT, REPO_WEEKS, TIMEZONE, clean_env, git_subjects, repo_week_files


def run(
    data_dir: Path, *args: str, stdin: str = "", env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """The CLI as a second process against `data_dir`, configured the way the server is.

    `env_extra` is for the settings a particular command reads out of the environment — the backup
    remote, say. Set here rather than in the caller's own environment, so one test cannot leak a
    setting into the next one.
    """
    env = clean_env()
    env["WEEKLY_DATA_DIR"] = str(data_dir)
    env["WEEKLY_TIMEZONE"] = TIMEZONE
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, "-m", "server.cli", *args],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, env=env, input=stdin,
    )


def one_line_failure(proc: subprocess.CompletedProcess[str]) -> str:
    assert proc.returncode == 2, f"exit {proc.returncode}; stderr:\n{proc.stderr}"
    assert "Traceback" not in proc.stderr, f"a traceback instead of a message:\n{proc.stderr}"
    lines = proc.stderr.strip().splitlines()
    assert len(lines) == 1, f"a CLI failure is one line, got {len(lines)}:\n{proc.stderr}"
    return lines[0]


def one_line_success(proc: subprocess.CompletedProcess[str]) -> str:
    assert proc.returncode == 0, f"exit {proc.returncode}; stderr:\n{proc.stderr}"
    assert proc.stderr.strip() == "", f"a success writes nothing to stderr:\n{proc.stderr}"
    lines = proc.stdout.strip().splitlines()
    assert len(lines) == 1, f"expected one line, got {len(lines)}:\n{proc.stdout}"
    return lines[0]


def users(data_dir: Path) -> list[dict]:
    conn = db.connect(data_dir)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY id")]
    finally:
        conn.close()


def week_files(data_dir: Path) -> list[str]:
    """What is in `weeks/` — and `[]` for a directory a refused command never created."""
    weeks = data_dir / "weeks"
    return sorted(p.name for p in weeks.iterdir()) if weeks.is_dir() else []


def subjects(data_dir: Path) -> list[str]:
    """Commit subjects, or `[]` for a data directory nothing has bootstrapped yet.

    `init-admin` and `add-user` touch the database only — they take no flock and make no
    repository, deliberately, so they can be run against a live server. Until the first
    `import-weeks` there is no `.git` here at all and `git log` is a failure, not an empty list.
    """
    return git_subjects(data_dir) if (data_dir / ".git").is_dir() else []


def audit_rows(data_dir: Path) -> list[dict]:
    conn = db.connect(data_dir)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY id")]
    finally:
        conn.close()


# --- init-admin ---------------------------------------------------------------------------------


def test_init_admin_on_an_untouched_directory(scratch):
    """A data directory the server has never opened. This is day one, and it has to work."""
    fresh = scratch / "day-one"
    line = one_line_success(run(fresh, "init-admin", "boss", "--password", "s3cret"))
    assert line.startswith("created manager boss — sign in at http")
    assert line.endswith("/login")

    (row,) = users(fresh)
    assert (row["username"], row["role"], row["is_active"]) == ("boss", "manager", 1)
    assert row["password_hash"].startswith("scrypt$")
    assert "s3cret" not in row["password_hash"]

    (event,) = audit_rows(fresh)
    assert (event["action"], event["via"], event["actor_name"]) == ("user_create", "cli", "cli")
    assert event["subject"] == "boss"


def test_init_admin_refuses_when_there_is_already_an_account(scratch):
    fresh = scratch / "day-two"
    run(fresh, "init-admin", "boss", "--password", "s3cret")
    line = one_line_failure(run(fresh, "init-admin", "boss2", "--password", "x"))
    assert "already has accounts" in line
    assert "add-user" in line
    assert len(users(fresh)) == 1


def test_a_piped_password_is_refused_rather_than_read_off_the_pipe(scratch):
    """`getpass` on a pipe would echo and would read whatever a script happened to send. The
    program says so instead and names the flag that means "yes, I meant to script this"."""
    fresh = scratch / "piped"
    proc = run(fresh, "init-admin", "boss", stdin="one\ntwo\n")
    assert one_line_failure(proc) == (
        "weekly-report: no password given and no terminal to ask at. Pass --password-stdin."
    )
    assert users(fresh) == []


def test_password_stdin_reads_one_line_and_leaves_it_out_of_the_process_list(scratch):
    """The flag that sentence names, doing what it says.

    It exists because `--password` is an ARGUMENT, and arguments are public: `/proc/<pid>/cmdline`
    is world-readable while the process runs, `ps` shows it to everybody, the shell writes it to a
    history file, and `docker inspect` keeps it for the life of the container. The deployment
    script did exactly that until this was found by reading it back.

    One line, and the trailing newline a shell's `echo` adds is not part of the password — a
    password that silently gained a `\\n` would work from the script that set it and from nowhere
    else, which is the worst way for this to fail.
    """
    fresh = scratch / "stdin-password"
    proc = run(fresh, "init-admin", "boss", "--password-stdin", stdin="s3cret\n")
    assert proc.returncode == 0, proc.stderr
    assert [u["username"] for u in users(fresh)] == ["boss"]

    conn = db.connect(fresh)
    assert auth.authenticate(conn, "boss", "s3cret") is not None, "the newline was not kept"
    assert auth.authenticate(conn, "boss", "s3cret\n") is None
    conn.close()


def test_the_two_ways_of_giving_a_password_cannot_be_used_at_once(scratch):
    """Ambiguity about which one won is the kind of thing an operator finds out by being locked
    out, so it is refused rather than resolved."""
    fresh = scratch / "both-passwords"
    line = one_line_failure(
        run(fresh, "init-admin", "boss", "--password", "x", "--password-stdin", stdin="y\n")
    )
    assert line == "weekly-report: pass --password or --password-stdin, not both."
    assert users(fresh) == []


def test_a_password_that_is_never_typed_twice_the_same_changes_nothing(scratch, monkeypatch):
    """In-process, because reaching the second prompt needs a terminal and a subprocess has none.

    The prompts are the real ones — only `getpass` and the isatty check are replaced.
    """
    from server import cli

    fresh = scratch / "typo"
    monkeypatch.setenv("WEEKLY_DATA_DIR", str(fresh))
    monkeypatch.setenv("WEEKLY_TIMEZONE", TIMEZONE)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    typed = iter(["one", "two"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(typed))

    with pytest.raises(SystemExit) as exc:
        cli.main(["init-admin", "boss"])
    assert exc.value.code == 2
    assert users(fresh) == []


# --- add-user -----------------------------------------------------------------------------------


def test_add_user_creates_a_reporter_by_default(scratch):
    d = scratch / "team"
    run(d, "init-admin", "boss", "--password", "x")
    line = one_line_success(run(d, "add-user", "nora", "--display-name", "Tinh", "--password", "y"))
    assert line == "created reporter nora — their weeks will be weeks/nora-YYYY-Www.md"

    nora = users(d)[1]
    assert (nora["role"], nora["display_name"], nora["is_active"]) == ("reporter", "Tinh", 1)
    # The CLI has no acting user, so it never claims one created this account.
    assert nora["created_by"] is None


def test_add_user_can_make_another_manager(scratch):
    d = scratch / "two-bosses"
    run(d, "init-admin", "boss", "--password", "x")
    assert one_line_success(run(d, "add-user", "boss2", "--role", "manager", "--password", "y")) == (
        "created manager boss2 — their weeks will be weeks/boss2-YYYY-Www.md"
    )


def test_a_dash_in_a_username_is_refused_in_exactly_these_words(scratch):
    d = scratch / "dash"
    run(d, "init-admin", "boss", "--password", "x")
    line = one_line_failure(run(d, "add-user", "anna-maria", "--password", "y"))
    assert line == (
        'weekly-report: "anna-maria" is not a usable username: lowercase letters, digits and '
        "underscore only (a dash would collide with the week-file naming)."
    )
    assert len(users(d)) == 1


@pytest.mark.parametrize("name", ["Tinh", "nora ", "nora.md", "", "tình", "nora/x"])
def test_every_other_bad_username_is_refused_the_same_way(scratch, name):
    d = scratch / "bad-names"
    run(d, "init-admin", "boss", "--password", "x")
    line = one_line_failure(run(d, "add-user", name, "--password", "y"))
    assert "is not a usable username" in line
    assert "lowercase letters, digits and underscore only" in line


def test_a_name_that_is_only_too_long_is_told_that_and_not_about_dashes(scratch):
    """A refusal that names the wrong rule sends somebody hunting for a dash that is not there."""
    d = scratch / "too-long"
    run(d, "init-admin", "boss", "--password", "x")
    assert one_line_success(run(d, "add-user", "a" * 32, "--password", "y")).startswith("created")

    line = one_line_failure(run(d, "add-user", "a" * 33, "--password", "y"))
    assert line == (
        f'weekly-report: "{"a" * 33}" is not a usable username: it is 33 characters and the '
        f"limit is 32."
    )
    assert "dash" not in line
    assert len(users(d)) == 2


def test_a_taken_username_is_refused_and_says_why_it_is_permanent(scratch):
    d = scratch / "taken"
    run(d, "init-admin", "boss", "--password", "x")
    run(d, "add-user", "nora", "--password", "y")
    line = one_line_failure(run(d, "add-user", "nora", "--password", "z"))
    assert "is taken" in line and "weeks/" in line
    assert len(users(d)) == 2


# --- deactivate, reactivate, reset-password ------------------------------------------------------


def test_deactivate_and_reactivate(scratch):
    d = scratch / "leavers"
    run(d, "init-admin", "boss", "--password", "x")
    run(d, "add-user", "nora", "--password", "y")

    line = one_line_success(run(d, "deactivate", "nora"))
    assert line.startswith("deactivated nora")
    assert "Nothing in weeks/ is ever removed." in line
    assert users(d)[1]["is_active"] == 0

    assert one_line_failure(run(d, "deactivate", "nora")).endswith(
        "nora is already deactivated; nothing changed."
    )

    assert one_line_success(run(d, "reactivate", "nora")).startswith("reactivated nora")
    assert users(d)[1]["is_active"] == 1
    assert "already active" in one_line_failure(run(d, "reactivate", "nora"))


def test_reset_password_says_the_sessions_are_closed(scratch):
    d = scratch / "forgot"
    run(d, "init-admin", "boss", "--password", "x")
    line = one_line_success(run(d, "reset-password", "boss", "--password", "brand-new"))
    assert line == "password reset for boss — every session that account had open is closed"

    conn = db.connect(d)
    try:
        assert auth.authenticate(conn, "boss", "brand-new") is not None
        assert auth.authenticate(conn, "boss", "x") is None
    finally:
        conn.close()


def test_an_unknown_user_is_one_line_that_names_the_command_that_fixes_it(scratch):
    d = scratch / "who"
    run(d, "init-admin", "boss", "--password", "x")
    for args in (("deactivate", "hoa"), ("reactivate", "hoa"), ("reset-password", "hoa", "--password", "p")):
        line = one_line_failure(run(d, *args))
        assert line == (
            'weekly-report: no user named "hoa". Create one with: python -m server.cli add-user hoa'
        )


def test_the_database_commands_run_while_a_server_holds_the_flock(boot, data_dir):
    """Deliberate: only the command that writes files takes the data directory's lock. Adding a
    colleague at four in the afternoon must not need the server stopped."""
    assert boot.lock_ok() is True
    assert one_line_success(run(data_dir, "init-admin", "boss", "--password", "x")).startswith(
        "created manager boss"
    )
    assert one_line_success(run(data_dir, "add-user", "nora", "--password", "y")).startswith(
        "created reporter nora"
    )


# --- mint-token ------------------------------------------------------------------------------------


def test_mint_token_prints_the_secret_once_and_stores_only_its_hash(scratch):
    d = scratch / "tokens"
    run(d, "init-admin", "boss", "--password", "x")
    run(d, "add-user", "nora", "--password", "y")

    proc = run(d, "mint-token", "nora", "laptop")
    assert proc.returncode == 0 and proc.stderr.strip() == ""
    lines = proc.stdout.strip().splitlines()
    assert lines[0] == "token for nora (laptop) — shown once, not stored anywhere you can read:"
    secret = lines[1]
    assert secret.startswith(auth.TOKEN_PREFIX)

    conn = db.connect(d)
    try:
        row = conn.execute("SELECT * FROM tokens").fetchone()
        assert row["name"] == "laptop"
        # The secret itself is nowhere in the database — only its SHA-256.
        assert row["token_hash"] == auth.token_digest(secret)
        assert secret not in json.dumps([dict(r) for r in conn.execute("SELECT * FROM tokens")])
        # And it works: the token identifies the person it was made for.
        assert conn.execute(
            "SELECT username FROM users WHERE id = ?", (row["user_id"],)
        ).fetchone()["username"] == "nora"
    finally:
        conn.close()

    trail = [r for r in audit_rows(d) if r["action"] == audit.TOKEN_CREATE]
    assert len(trail) == 1
    assert (trail[0]["subject"], trail[0]["via"], trail[0]["actor_name"]) == ("nora", "cli", "cli")
    assert secret not in trail[0]["detail"]


def test_mint_token_for_a_name_with_no_account_is_one_line(scratch):
    d = scratch / "tokens2"
    run(d, "init-admin", "boss", "--password", "x")
    assert one_line_failure(run(d, "mint-token", "nobody", "laptop")) == (
        'weekly-report: no user named "nobody". Create one with: python -m server.cli add-user '
        "nobody"
    )


def test_mint_token_for_a_deactivated_account_is_refused(scratch):
    d = scratch / "tokens3"
    run(d, "init-admin", "boss", "--password", "x")
    run(d, "add-user", "nora", "--password", "y")
    run(d, "deactivate", "nora")
    assert one_line_failure(run(d, "mint-token", "nora", "laptop")) == (
        "weekly-report: nora is deactivated; a token for them could not be used. Reactivate the "
        "account first."
    )


# --- import-weeks -------------------------------------------------------------------------------


@pytest.fixture
def ready(scratch) -> Path:
    """A data directory with a manager and `nora`, and no weeks yet."""
    d = scratch / "import"
    run(d, "init-admin", "boss", "--password", "x")
    run(d, "add-user", "nora", "--display-name", "Tinh", "--password", "y")
    return d


def test_import_copies_the_repositorys_four_weeks_byte_for_byte(ready):
    line = one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS)))
    assert line.startswith("imported 4 files for nora — 2026-W28 -> 2026-W32, commit ")
    assert line.endswith(", 0 refused")

    for src in repo_week_files():
        assert (ready / "weeks" / src.name).read_bytes() == src.read_bytes()

    # One commit for the batch, authored by the person whose record it is.
    assert git_subjects(ready)[0] == "import: 4 files for nora"
    author = subprocess.run(
        ["git", "-C", str(ready), "log", "-1", "--format=%an <%ae>%n%b"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert author.splitlines()[0] == "Tinh <nora@weekly.local>"
    assert "nora-2026-W28.md" in author and str(REPO_WEEKS) in author

    # One audit row, with the commit already in it.
    imports = [r for r in audit_rows(ready) if r["action"] == "import"]
    assert len(imports) == 1
    assert imports[0]["subject"] == "nora"
    assert imports[0]["via"] == "cli" and imports[0]["actor_name"] == "cli"
    assert imports[0]["git_commit"] and imports[0]["git_commit"].startswith(line.split()[-3][:-1])


def test_the_import_is_exactly_one_commit_holding_exactly_those_four_files(ready):
    """One commit for the batch, and the bytes IN it are the bytes that were handed over.

    The working tree is checked elsewhere; this asks the history, because the history is the audit
    trail. A commit that recorded four files and a copy that happened to be right would still be a
    system that cannot answer "what did nora actually write in 2026-W28" a year from now.
    """
    before = subjects(ready)
    one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS)))
    after = subjects(ready)

    # The first import also bootstraps the repository, so what is asserted is the import itself:
    # exactly one commit whose subject is an import, and it is the newest thing in the history.
    assert before == []
    assert after[0] == "import: 4 files for nora"
    assert [s for s in after if s.startswith("import:")] == ["import: 4 files for nora"]

    names = subprocess.run(
        ["git", "-C", str(ready), "show", "--name-only", "--format=", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert sorted(names) == sorted(f"weeks/{p.name}" for p in repo_week_files())

    for src in repo_week_files():
        recorded = subprocess.run(
            ["git", "-C", str(ready), "show", f"HEAD:weeks/{src.name}"],
            capture_output=True, check=True,
        ).stdout
        assert recorded == src.read_bytes(), f"{src.name} went into the history changed"

    full = subprocess.run(
        ["git", "-C", str(ready), "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
    ).stdout.strip()
    imports = [r for r in audit_rows(ready) if r["action"] == "import"]
    assert len(imports) == 1, "one import, one row"
    assert imports[0]["git_commit"] == full, "the audit row points at the commit it describes"
    assert json.loads(imports[0]["detail"])["files"] == [p.name for p in repo_week_files()]


def test_the_imported_weeks_render_as_week_py_renders_them(ready):
    """The point of importing: `python3 week.py nora` in the data directory has to work after it."""
    run(ready, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS))
    proc = subprocess.run(
        [sys.executable, weekfs.WEEKPY, "nora"],
        cwd=ready, capture_output=True, text=True, timeout=120, env=clean_env(),
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("wrote nora-weekly.html — 4 weeks (2026-W28 -> 2026-W32)")


def test_nothing_already_in_weeks_is_ever_overwritten(ready):
    run(ready, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS))
    before = {p.name: p.read_bytes() for p in (ready / "weeks").iterdir()}
    log_before = git_subjects(ready)

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS))
    line = one_line_failure(proc)
    assert "nothing imported" in line and "all 4 file(s) were refused" in line
    assert proc.stdout.count("already exists") == 4
    assert "A week that has been written is a record" in proc.stdout

    assert {p.name: p.read_bytes() for p in (ready / "weeks").iterdir()} == before
    assert git_subjects(ready) == log_before


def test_a_file_belonging_to_somebody_else_is_refused_without_saying_who_exists(ready, scratch):
    source = scratch / "mixed"
    source.mkdir()
    for name in ("nora-2026-W28.md", "hoa-2026-W28.md", "boss-2026-W28.md"):
        (source / name).write_text(f"# {name}\n", encoding="utf-8")

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(source))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == (
        "imported 1 file for nora — 2026-W28, commit "
        + gitstore.head(ready) + ", 2 refused"
    )
    assert (ready / "weeks" / "nora-2026-W28.md").is_file()
    assert not (ready / "weeks" / "hoa-2026-W28.md").exists()

    # `boss` exists and `hoa` does not, and the two refusals read identically. A message that
    # answered a question it was not asked would be an account oracle for anybody with the folder.
    refusals = [ln for ln in proc.stdout.splitlines() if ln.startswith("refused")]
    assert len(refusals) == 2
    assert refusals[0].replace("boss", "WHO") == refusals[1].replace("hoa", "WHO")


def test_a_file_named_for_a_user_that_does_not_exist_is_refused_and_says_nothing_about_that(
    ready, scratch
):
    """`evil` has no account. The refusal must not say so — and must not say the opposite either.

    The refusal for a name that DOES have an account is the same sentence with the name swapped,
    which is the only way to state "this message is not an oracle" as an assertion rather than as
    a hope. And nothing lands: the batch was entirely refused, so the command fails as one line.
    """
    # One real week imported first, so there is a repository and a record for the refused batch to
    # leave alone. Without it this directory has no git history at all yet.
    first = scratch / "one-real-week"
    first.mkdir()
    (first / "nora-2026-W28.md").write_bytes((REPO_WEEKS / "nora-2026-W28.md").read_bytes())
    one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(first)))

    source = scratch / "evil"
    source.mkdir()
    (source / "evil-2026-W30.md").write_text("# evil - 2026-W30\n", encoding="utf-8")
    (source / "boss-2026-W30.md").write_text("# boss - 2026-W30\n", encoding="utf-8")
    log_before = subjects(ready)

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(source))
    line = one_line_failure(proc)
    assert "nothing imported" in line and "all 2 file(s) were refused" in line

    refusals = sorted(ln for ln in proc.stdout.splitlines() if ln.startswith("refused"))
    assert refusals == [
        "refused boss-2026-W30.md: it is not one of nora's files — the name says it belongs to "
        "someone else. Import it with --user for its own owner.",
        "refused evil-2026-W30.md: it is not one of nora's files — the name says it belongs to "
        "someone else. Import it with --user for its own owner.",
    ]
    # `boss` is an account and `evil` is not, and the two sentences differ only in the filename.
    assert refusals[0].replace("boss", "WHO") == refusals[1].replace("evil", "WHO")
    for oracle in ("no user named", "does not exist", "unknown", "no such", "not a user"):
        assert oracle not in proc.stdout.lower(), oracle

    assert week_files(ready) == ["nora-2026-W28.md"], "the week that was already there is untouched"
    assert subjects(ready) == log_before, "a refused import makes no commit"
    assert len([r for r in audit_rows(ready) if r["action"] == "import"]) == 1


def test_deactivating_at_the_terminal_kills_a_live_token(scratch):
    """The CLI writes and the server reads, and they are two processes on one SQLite file.

    The unit-level rule is in test_auth; what is being tested here is that it holds ACROSS the
    process boundary — an operator who deactivates somebody at four in the afternoon has closed
    the API door too, without restarting anything.

    **And the door stays closed.** This test used to end by asserting that reactivating brought the
    same token back to life, so that somebody returning from leave did not need a new one. That
    convenience was containment with a hole in it: a token was merely GATED by `is_active`, the row
    stayed live, and the only person who could actually revoke one was its owner. A manager with a
    leaked token on their hands had no move at all — deactivating only postponed it, and the day
    the account came back, so did the leak. So deactivating now revokes, permanently and with a
    date, and this fixture is called `left-the-company` for a reason. Minting a new token takes ten
    seconds and the person coming back can do it themselves.
    """
    d = scratch / "left-the-company"
    run(d, "init-admin", "boss", "--password", "x")
    one_line_success(run(d, "add-user", "nora", "--password", "y"))

    conn = db.connect(d)
    try:
        nora = auth.user_by_name(conn, "nora")
        secret, _ = auth.create_token(conn, int(nora["id"]), "laptop")
        assert auth.lookup_token(conn, secret) is not None

        one_line_success(run(d, "deactivate", "nora"))
        assert auth.lookup_token(conn, secret) is None, "the token outlived the deactivation"

        one_line_success(run(d, "reactivate", "nora"))
        assert auth.lookup_token(conn, secret) is None, (
            "reactivating brought a revoked token back to life"
        )
        # The account itself is back — it is the keys that are not.
        assert bool(auth.user_by_name(conn, "nora")["is_active"])
        fresh, _ = auth.create_token(conn, int(nora["id"]), "a new laptop")
        assert auth.lookup_token(conn, fresh) is not None
    finally:
        conn.close()

    actions = [r["action"] for r in audit_rows(d)]
    assert actions.count("user_deactivate") == 1 and actions.count("user_reactivate") == 1


def test_a_file_that_is_not_a_week_filename_is_refused_and_counted(ready, scratch):
    source = scratch / "junk"
    source.mkdir()
    (source / "nora-2026-W28.md").write_text("# a week\n", encoding="utf-8")
    (source / "README.md").write_text("# notes\n", encoding="utf-8")
    (source / "nora-2026-w28.txt").write_text("# lowercase w\n", encoding="utf-8")
    (source / "notes.pdf").write_bytes(b"%PDF-")          # not a candidate at all
    (source / ".hidden.md").write_text("x\n", encoding="utf-8")

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(source))
    assert proc.returncode == 0
    assert proc.stdout.strip().endswith(", 2 refused")
    assert "refused README.md: not a week filename" in proc.stdout
    assert "refused nora-2026-w28.txt: not a week filename" in proc.stdout
    assert "notes.pdf" not in proc.stdout and ".hidden.md" not in proc.stdout
    assert week_files(ready) == ["nora-2026-W28.md"]


def test_a_filename_carrying_another_persons_name_as_a_prefix_never_gets_in(ready, scratch):
    """`anna` and `anna-maria`, in the name this directory has an account for.

    `nora-maria-2026-W28.md` starts with `nora-`, and week.py's `discover` globs `<who>-*.md` — so
    a file with that name in `weeks/` is a file TINH's page has to account for, for ever, and there
    is no repair for it that is not "do not let it in". The rule that keeps it out is the same one
    that refuses a dash in a username (`auth.USERNAME_RE`), asked here of the filename, and the
    refusal says what a week filename is rather than naming a person.
    """
    source = scratch / "prefix"
    source.mkdir()
    (source / "nora-2026-W28.md").write_text("# nora — 2026-W28\n", encoding="utf-8")
    (source / "nora-maria-2026-W28.md").write_text("# nora-maria — 2026-W28\n", encoding="utf-8")

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(source))

    assert proc.returncode == 0
    assert proc.stdout.strip().endswith(", 1 refused")
    assert "refused nora-maria-2026-W28.md: not a week filename" in proc.stdout
    assert "maria" not in proc.stdout.replace("nora-maria-2026-W28.md", ""), (
        "the refusal said something about a person"
    )
    assert week_files(ready) == ["nora-2026-W28.md"]


def test_a_week_that_does_not_exist_is_imported_and_left_for_week_py_to_report(ready, scratch):
    """Not repaired, not refused. week.py reports `2025-W53` as a week that does not exist, on the
    page, for ever, until a human decides what it should have been. That decision is not this
    program's to make and hiding the file would make it nobody's."""
    source = scratch / "impossible"
    source.mkdir()
    (source / "nora-2025-W53.md").write_text("# nora - 2025-W53\n", encoding="utf-8")

    assert run(ready, "import-weeks", "--user", "nora", "--from", str(source)).returncode == 0
    assert (ready / "weeks" / "nora-2025-W53.md").is_file()

    proc = subprocess.run(
        [sys.executable, weekfs.WEEKPY, "--dump", "weeks/nora-2025-W53.md"],
        cwd=ready, capture_output=True, text=True, timeout=120, env=clean_env(),
    )
    assert proc.returncode == 0


def test_a_file_that_will_not_decode_is_imported_byte_for_byte_and_reported_by_week_py(
    ready, scratch
):
    """The ugly case, end to end: a BOM, CRLF line endings and a byte that is not UTF-8 at all.

    `import-weeks` does not read the files. It must not: a week that cannot be decoded is a fact
    about somebody's folder that a human has to decide about, and a program that refused it at the
    door would be deciding. So the bytes go in unchanged, they come back out of the history
    unchanged — this is what `core.autocrlf = false` in the data directory's git config is for —
    and week.py says what is wrong with the file, in its own words, whenever anybody looks.
    """
    source = scratch / "not-utf8"
    source.mkdir()
    raw = (
        b"\xef\xbb\xbf# nora - 2026-W30\r\n\r\n## domain\r\n\r\n### [T1] a task\r\n"
        b"- status: wip\r\n- did: \xff\xfe not text\r\n"
    )
    (source / "nora-2026-W30.md").write_bytes(raw)

    line = one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(source)))
    assert line.startswith("imported 1 file for nora — 2026-W30, commit ")
    assert (ready / "weeks" / "nora-2026-W30.md").read_bytes() == raw

    recorded = subprocess.run(
        ["git", "-C", str(ready), "show", "HEAD:weeks/nora-2026-W30.md"],
        capture_output=True, check=True,
    ).stdout
    assert recorded == raw, "the CRLF, the BOM or the undecodable byte changed on the way into git"

    dump = subprocess.run(
        [sys.executable, weekfs.WEEKPY, "--dump", "weeks/nora-2026-W30.md"],
        cwd=ready, capture_output=True, text=True, timeout=120, env=clean_env(),
    )
    assert dump.returncode == 0, dump.stderr
    assert "is not UTF-8 text" in dump.stdout, dump.stdout


def test_a_second_file_for_a_week_that_already_has_one_is_taken_and_reported_not_refused(
    ready, scratch
):
    """The refusal is on the FILENAME, not on the week, and the difference is permanent.

    `nora-2026-W32.txt` beside an imported `nora-2026-W32.md` is a free name, so it goes in. What
    comes out is a week with two files claiming it — and nothing in this system ever deletes or
    renames one of them to make room for the other (law 7), so week.py reports the pair for ever.
    That is the "legacy import" the search page and `/aggregate` both talk about, and the README
    says so in those words.

    The alternative would be an import that refuses a file because of what some OTHER file is
    called, which is a program deciding which of somebody's two records is the real one.
    """
    first = scratch / "md-only"
    first.mkdir()
    (first / "nora-2026-W32.md").write_bytes((REPO_WEEKS / "nora-2026-W32.md").read_bytes())
    one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(first)))

    legacy = scratch / "legacy-txt"
    legacy.mkdir()
    raw = b"# nora - 2026-W32 (the old export)\n\n## lsio-driver\n\n### [T5] a task\n- status: wip\n"
    (legacy / "nora-2026-W32.txt").write_bytes(raw)

    line = one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(legacy)))
    assert line.startswith("imported 1 file for nora — 2026-W32, commit ")
    assert line.endswith(", 0 refused"), "the second file for that week was NOT refused"

    assert week_files(ready) == ["nora-2026-W32.md", "nora-2026-W32.txt"]
    assert (ready / "weeks" / "nora-2026-W32.md").read_bytes() == (
        REPO_WEEKS / "nora-2026-W32.md"
    ).read_bytes(), "the week that was already a record was written over"
    assert (ready / "weeks" / "nora-2026-W32.txt").read_bytes() == raw

    # Two imports, two commits, and the second holds only the file it brought.
    assert [s for s in subjects(ready) if s.startswith("import:")] == [
        "import: 1 file for nora", "import: 1 file for nora",
    ]
    names = subprocess.run(
        ["git", "-C", str(ready), "show", "--name-only", "--format=", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert names == ["weeks/nora-2026-W32.txt"]

    # And week.py reads BOTH of them, rather than one quietly winning: two files for one week are
    # two weeks on its own summary line, spanning that one week at both ends.
    proc = subprocess.run(
        [sys.executable, weekfs.WEEKPY, "nora"],
        cwd=ready, capture_output=True, text=True, timeout=120, env=clean_env(),
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith(
        "wrote nora-weekly.html — 2 weeks (2026-W32 -> 2026-W32),"
    ), proc.stdout
    # week.py's own titles for the pair — what `/aggregate` puts on its two entries.
    dumps = [
        subprocess.run(
            [sys.executable, weekfs.WEEKPY, "--dump", f"weeks/{name}"],
            cwd=ready, capture_output=True, text=True, timeout=120, env=clean_env(),
        )
        for name in ("nora-2026-W32.md", "nora-2026-W32.txt")
    ]
    assert [d.returncode for d in dumps] == [0, 0], [d.stderr for d in dumps]
    assert "[T5]" in dumps[0].stdout and "[T5]" in dumps[1].stdout, (
        "one of the two files claiming 2026-W32 could not be read on its own"
    )

    # Running the same import again refuses it, because now the NAME is taken.
    again = run(ready, "import-weeks", "--user", "nora", "--from", str(legacy))
    assert "weeks/nora-2026-W32.txt already exists" in again.stdout
    assert one_line_failure(again).startswith("weekly-report: nothing imported from ")
    assert week_files(ready) == ["nora-2026-W32.md", "nora-2026-W32.txt"], "a third file appeared"


def test_a_filename_with_a_newline_in_it_never_becomes_a_week(ready, scratch):
    r"""A newline is a legal character in a POSIX filename, and `$` matches just before one.

    `nora-2026-W30.md\n` would be nora's 2026-W30 under a `$`-anchored rule — a second file
    wearing another week's identity. Both of the rules that stand between it and `weeks/` are
    checked here, because either one alone would be enough today and neither is enough for ever.
    """
    assert weekfs.classify("nora-2026-W30.md\n") is None, "the classifier is not \\Z-anchored"

    source = scratch / "newline"
    source.mkdir()
    (source / "nora-2026-W30.md\n").write_bytes(b"# nora - 2026-W30\n")
    (source / "nora-2026-W31.md").write_bytes((REPO_WEEKS / "nora-2026-W31.md").read_bytes())

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(source))
    assert proc.returncode == 0, proc.stderr
    assert week_files(ready) == ["nora-2026-W31.md"]
    assert not any("\n" in name for name in week_files(ready))


def test_import_refuses_an_unknown_or_deactivated_user(ready):
    assert 'no user named "hoa"' in one_line_failure(
        run(ready, "import-weeks", "--user", "hoa", "--from", str(REPO_WEEKS))
    )
    run(ready, "deactivate", "nora")
    line = one_line_failure(run(ready, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS)))
    assert line.endswith("nora is deactivated. Reactivate the account before importing their weeks.")
    # Not even the directory layout: a command that will not run creates nothing on its way to
    # saying so, and it never took the data directory's lock either.
    assert week_files(ready) == []
    assert not (ready / weekfs.LOCK_NAME).exists()


def test_import_refuses_a_source_that_is_not_a_directory_or_holds_nothing(ready, scratch):
    assert "is not a directory" in one_line_failure(
        run(ready, "import-weeks", "--user", "nora", "--from", str(scratch / "nowhere"))
    )
    empty = scratch / "empty"
    empty.mkdir()
    line = one_line_failure(run(ready, "import-weeks", "--user", "nora", "--from", str(empty)))
    assert "nothing to import" in line and ".md, .markdown or .txt" in line


def test_import_dies_on_the_flock_while_a_server_is_running(boot, data_dir):
    """The one command here that writes files, so the one that takes the data directory's lock."""
    run(data_dir, "init-admin", "nora", "--password", "x")
    line = one_line_failure(
        run(data_dir, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS))
    )
    assert "is already locked" in line
    assert "do not delete the lock file" in line
    assert week_files(data_dir) == []


def test_a_write_that_did_not_commit_is_rolled_back(ready, scratch):
    """Law 4 of the extension. The files went in, git refused, and they are gone again — with
    nothing in the audit table claiming an import happened and HEAD where it was.

    Sabotaged by ignoring `weeks/` in the data directory's own .gitignore, which makes `git add`
    refuse. It is a stand-in for a full disk or a repository somebody broke; what is being tested
    is what happens after the write, not the particular way git said no.
    """
    # One week imported the ordinary way first, so there is a history and a record for the failed
    # import to leave alone.
    first = scratch / "first"
    first.mkdir()
    (first / "nora-2026-W28.md").write_bytes((REPO_WEEKS / "nora-2026-W28.md").read_bytes())
    one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(first)))

    source = scratch / "will-not-commit"
    source.mkdir()
    (source / "nora-2026-W29.md").write_bytes((REPO_WEEKS / "nora-2026-W29.md").read_bytes())
    with (ready / ".gitignore").open("a", encoding="utf-8") as handle:
        handle.write("weeks/\n")
    head_before = gitstore.head(ready)
    assert head_before is not None

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(source))
    line = one_line_failure(proc)
    assert line.startswith("weekly-report: git failed:"), line
    # git says this over several lines with hints under it. One line is the contract, always.
    assert "\n" not in line and "hint:" in line

    assert week_files(ready) == ["nora-2026-W28.md"], "the file that failed to commit was left"
    assert gitstore.head(ready) == head_before
    assert git_subjects(ready)[0] == "import: 1 file for nora"
    assert len([r for r in audit_rows(ready) if r["action"] == "import"]) == 1


def test_a_commit_that_fails_after_the_add_leaves_nothing_staged(ready, scratch):
    """The other half of law 4, and the half that is easy to miss.

    The test above sabotages `git add`, so nothing ever reaches the index and the rollback has
    nothing to undo there. This one lets the add succeed and fails the COMMIT — a pre-commit hook,
    standing in for a hook somebody installed, a full disk, or a repository in a state git will not
    write to. The file is removed again either way; what this asserts is that the staging went with
    it, because a data directory left reporting a week file as added-and-then-deleted is a dirty
    index in the one repository whose history is the audit trail.
    """
    # One week imported the ordinary way first, so there is a history and a record for the failed
    # import to leave alone.
    first = scratch / "hook-first"
    first.mkdir()
    (first / "nora-2026-W28.md").write_bytes((REPO_WEEKS / "nora-2026-W28.md").read_bytes())
    one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(first)))
    head_before = gitstore.head(ready)

    source = scratch / "hook-says-no"
    source.mkdir()
    (source / "nora-2026-W29.md").write_bytes((REPO_WEEKS / "nora-2026-W29.md").read_bytes())

    hook = ready / ".git" / "hooks" / "pre-commit"
    hook.write_text('#!/bin/sh\necho "pre-commit hook says no" >&2\nexit 1\n', encoding="utf-8")
    hook.chmod(0o755)

    proc = run(ready, "import-weeks", "--user", "nora", "--from", str(source))
    line = one_line_failure(proc)
    assert line.startswith("weekly-report: git failed:"), line

    assert week_files(ready) == ["nora-2026-W28.md"], "the file that failed to commit was left"
    assert gitstore.head(ready) == head_before, "HEAD moved on a commit that did not happen"
    assert len([r for r in audit_rows(ready) if r["action"] == "import"]) == 1

    status = subprocess.run(
        ["git", "-C", str(ready), "status", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert status.strip() == "", f"the index was left dirty by a commit that did not happen:\n{status}"

    # And the directory still works: with the hook gone, the same import goes in as one commit.
    hook.unlink()
    one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(source)))
    assert git_subjects(ready)[0] == "import: 1 file for nora"


def test_a_single_file_import_says_one_file_and_one_week(ready, scratch):
    source = scratch / "one"
    source.mkdir()
    (source / "nora-2026-W28.md").write_bytes((REPO_WEEKS / "nora-2026-W28.md").read_bytes())
    line = one_line_success(run(ready, "import-weeks", "--user", "nora", "--from", str(source)))
    assert line == (
        f"imported 1 file for nora — 2026-W28, commit {gitstore.head(ready)}, 0 refused"
    )


# --- the shape of the command itself --------------------------------------------------------------


def test_no_subcommand_prints_the_help_and_exits_2(scratch):
    proc = run(scratch / "d", )
    assert proc.returncode == 2
    assert "init-admin" in proc.stderr and "import-weeks" in proc.stderr


def test_a_config_file_works_before_or_after_the_subcommand(scratch):
    d = scratch / "configured"
    config = scratch / "cli.toml"
    config.write_text(f'[data]\ndir = "{d}"\n\n[time]\ntimezone = "{TIMEZONE}"\n', encoding="utf-8")

    env = clean_env()  # no WEEKLY_DATA_DIR at all: the file is the only source
    for args in (
        ["--config", str(config), "init-admin", "boss", "--password", "x"],
        ["add-user", "nora", "--config", str(config), "--password", "y"],
    ):
        proc = subprocess.run(
            [sys.executable, "-m", "server.cli", *args],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, env=env,
        )
        assert proc.returncode == 0, proc.stderr
    assert [u["username"] for u in users(d)] == ["boss", "nora"]


def test_a_data_directory_that_cannot_be_written_is_one_line(scratch):
    d = scratch / "readonly"
    d.mkdir()
    d.chmod(0o555)
    try:
        line = one_line_failure(run(d, "init-admin", "boss", "--password", "x"))
    finally:
        d.chmod(0o755)
    assert "not writable by this user" in line


def _status() -> str:
    """`git status --porcelain` for the paths this test is about, or "" outside a checkout.

    Outside one — in a built image, say — there is no `.git` to ask, which is why the hash walk
    above is the primary assertion and this is the second one.
    """
    if not (REPO_ROOT / ".git").is_dir():
        return ""
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--",
         str(REPO_WEEKS.relative_to(REPO_ROOT)), "week.py"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

def test_the_repository_is_never_the_target(ready):
    """Every commit this makes is in the DATA directory. The repository stays untouched.

    Asserted on the bytes themselves — every file under the repository's `weeks/` and `week.py`,
    hashed before and after — so the claim holds in a checkout and inside a built image alike,
    where there is no `.git` to ask. Where there IS one, git is asked as well: `status` also sees
    a file appearing somewhere a hash walk was not looking.
    """
    def tree() -> dict[str, str]:
        state = {
            str(p.relative_to(REPO_ROOT)): weekfs.sha256_bytes(p.read_bytes())
            for p in sorted(REPO_WEEKS.rglob("*")) if p.is_file()
        }
        state["week.py"] = weekfs.sha256_bytes((REPO_ROOT / "week.py").read_bytes())
        return state

    before, was_dirty = tree(), _status()
    run(ready, "import-weeks", "--user", "nora", "--from", str(REPO_WEEKS))
    assert (ready / ".git").is_dir()
    assert tree() == before, "the CLI touched the repository"

    if (REPO_ROOT / ".git").is_dir():
        # Compared BEFORE against AFTER rather than against empty. `git status` also reports
        # whatever the person running the suite is in the middle of, and a test that demanded a
        # clean tree would fail for a reason that has nothing to do with what it is asking.
        assert _status() == was_dirty, "the CLI touched the repository"


def test_import_refuses_a_symlink_rather_than_following_it(scratch, tmp_path):
    """A planted link is an instruction to copy something else, and this program does not take it.

    The shape of the attack is somebody who can write the folder an operator is about to import —
    an export directory, a share, /tmp — leaving `alex-2026-W30.md` pointing at a file the CLI can
    read. `read_bytes()` follows a link without saying anything, so the secret would land in
    `weeks/`, get committed, and be served to everyone allowed to read alex's weeks.
    """
    fresh = scratch / "symlink-import"
    run(fresh, "init-admin", "boss", "--password-stdin", stdin="s3cret\n")
    run(fresh, "add-user", "alex", "--password-stdin", stdin="alex-password\n")

    source = tmp_path / "to-import"
    source.mkdir()
    secret = tmp_path / "not-a-week.txt"
    secret.write_text("PRIVATE\n")
    (source / "alex-2026-W30.md").symlink_to(secret)
    # One real file beside it, so what is asserted is that the link was singled out rather than
    # that the whole import happened to fail.
    (source / "alex-2026-W31.md").write_text("# alex — 2026-W31\n\n## work\n")

    proc = run(fresh, "import-weeks", "--user", "alex", "--from", str(source))
    assert proc.returncode == 0, proc.stderr
    assert "symbolic link" in proc.stdout
    assert "1 refused" in proc.stdout

    weeks = sorted(p.name for p in (fresh / "weeks").glob("*"))
    assert weeks == ["alex-2026-W31.md"]
    assert "PRIVATE" not in (fresh / "weeks" / "alex-2026-W31.md").read_text()
