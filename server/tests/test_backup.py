"""`server.cli backup` and `POST /api/admin/backup` — the two files that put this instance back.

The claim being tested is not "two files appeared". It is that each of them RESTORES:

  * the bundle is a repository — `git bundle verify` accepts it, and `git clone` of it gives back
    every week file byte for byte, which is the whole reason the record is kept in git;
  * the database copy opens as SQLite and holds the same accounts, tokens, grants and audit rows;
  * and neither of them needs the server stopped, which is what makes a nightly timer possible at
    all. The flock is held by the `boot` fixture in the test that proves it.

Two smaller decisions are asserted because they are easy to get wrong later. The stamp comes from
the real clock and not from `WEEKLY_FAKE_NOW` — law 10 is about renders, and a drill must not be
able to file a backup under a date it was told. And nothing already in `backups/` is written over:
two backups inside one second collide on the name, and the second is refused.

The systemd units are checked here too, with `systemd-analyze verify`. They are part of this
command: a backup that only runs when somebody remembers to type it is not a backup.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import audit, auth, config, db, errors, gitstore, services, weekfs

from .conftest import (REPO_ROOT, REPO_WEEKS, TIMEZONE, WHO, clean_env, other_client,
                       repo_week_files, signed_in)
from .test_cli import audit_rows, one_line_failure, one_line_success, run

DEPLOY = REPO_ROOT / "server" / "deploy"

# `wrote backups/weekly-<stamp>.bundle (N bytes) and backups/db-<stamp>.sqlite3 (N bytes) — git
# head <12 hex>`. Asserted as a shape rather than a string, because two of its five fields are
# sizes and one is the clock.
LINE = (
    r"^wrote backups/weekly-(\d{8}T\d{6}Z)\.bundle \((\d+) bytes\) and "
    r"backups/db-\1\.sqlite3 \((\d+) bytes\) — git head ([0-9a-f]{12})$"
)


@pytest.fixture
def filled(scratch: Path) -> Path:
    """A data directory with a team, four weeks of nora's on record, and a git history.

    Built through the CLI, the way an operator builds one: `init-admin`, `add-user`,
    `import-weeks`. Nothing here holds the flock afterwards, so `backup` is being run the ordinary
    way — the test that runs it against a HELD lock is `test_a_backup_runs_while_a_server_holds_
    the_flock` below.
    """
    d = scratch / "instance"
    one_line_success(run(d, "init-admin", "boss", "--password", "x"))
    one_line_success(run(d, "add-user", WHO, "--display-name", "Nora", "--password", "y"))
    one_line_success(run(d, "import-weeks", "--user", WHO, "--from", str(REPO_WEEKS)))
    return d


def backups(data_dir: Path) -> list[str]:
    directory = data_dir / "backups"
    return sorted(p.name for p in directory.iterdir()) if directory.is_dir() else []


def git(data_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(data_dir), *args], capture_output=True, text=True, timeout=120
    )


def rows(path: Path, sql: str) -> list[tuple]:
    """A query against a database file, opened as a file and nothing else."""
    conn = sqlite3.connect(path)
    try:
        return [tuple(r) for r in conn.execute(sql)]
    finally:
        conn.close()


# --- the command at a terminal ----------------------------------------------------------------------


def test_backup_writes_both_halves_and_says_so_in_one_line(filled: Path):
    line = one_line_success(run(filled, "backup"))
    match = re.match(LINE, line)
    assert match is not None, line
    stamp, bundle_bytes, db_bytes, head = match.groups()

    bundle = filled / "backups" / f"weekly-{stamp}.bundle"
    copy = filled / "backups" / f"db-{stamp}.sqlite3"
    assert backups(filled) == [copy.name, bundle.name]
    # The sizes in the line are the sizes on disk, not a guess about them.
    assert bundle.stat().st_size == int(bundle_bytes)
    assert copy.stat().st_size == int(db_bytes)
    assert head == gitstore.head(filled)


def test_the_bundle_is_a_git_bundle_that_git_itself_accepts(filled: Path):
    one_line_success(run(filled, "backup"))
    (bundle,) = [p for p in (filled / "backups").iterdir() if p.suffix == ".bundle"]

    verified = git(filled, "bundle", "verify", str(bundle))
    assert verified.returncode == 0, verified.stderr
    assert "The bundle" in (verified.stdout + verified.stderr)


def test_cloning_the_bundle_gives_back_every_week_file_byte_for_byte(filled: Path, scratch: Path):
    """The restore drill, in miniature. A backup of an audit trail has to come back as one."""
    one_line_success(run(filled, "backup"))
    (bundle,) = [p for p in (filled / "backups").iterdir() if p.suffix == ".bundle"]

    restored = scratch / "data-restored"
    cloned = subprocess.run(
        ["git", "clone", "--quiet", str(bundle), str(restored)],
        capture_output=True, text=True, timeout=120,
    )
    assert cloned.returncode == 0, cloned.stderr

    for src in repo_week_files():
        assert (restored / "weeks" / src.name).read_bytes() == src.read_bytes()
    # And the tool that reads them came back too, so the restored folder runs on its own.
    assert (restored / weekfs.WEEKPY).read_bytes() == (filled / weekfs.WEEKPY).read_bytes()
    assert git(restored, "log", "--format=%s").stdout.splitlines()[0] == (
        f"import: 4 files for {WHO}"
    )


def test_the_database_copy_opens_and_holds_the_same_rows(filled: Path):
    one_line_success(run(filled, "backup"))
    (copy,) = [p for p in (filled / "backups").iterdir() if p.suffix == ".sqlite3"]

    live = db.db_path(filled)
    assert rows(copy, "SELECT username, role, is_active FROM users ORDER BY username") == rows(
        live, "SELECT username, role, is_active FROM users ORDER BY username"
    )
    assert [r[0] for r in rows(copy, "SELECT username FROM users ORDER BY username")] == [
        "boss", WHO
    ]
    # Not just the users: the copy is the whole database, password records and all.
    assert rows(copy, "SELECT password_hash FROM users ORDER BY username")[0][0].startswith(
        "scrypt$"
    )
    assert rows(copy, "SELECT value FROM settings WHERE key = 'instance_id'") == rows(
        live, "SELECT value FROM settings WHERE key = 'instance_id'"
    )


def test_the_copy_holds_the_audit_trail_as_it_stood_when_it_was_taken(filled: Path):
    """The files are written and THEN the row is recorded, like an import. So the copy holds every
    row that existed at the moment it was taken and not the one describing itself — which is the
    honest shape: a process that died between the two leaves a backup nobody logged, rather than a
    row claiming a backup that is not there."""
    before = [r["action"] for r in audit_rows(filled)]
    one_line_success(run(filled, "backup"))
    (copy,) = [p for p in (filled / "backups").iterdir() if p.suffix == ".sqlite3"]

    assert [r[0] for r in rows(copy, "SELECT action FROM audit ORDER BY id")] == before
    assert [r["action"] for r in audit_rows(filled)][-1] == audit.BACKUP


def test_the_audit_row_names_both_files_their_sizes_and_the_commit(filled: Path):
    line = one_line_success(run(filled, "backup"))
    (row,) = [r for r in audit_rows(filled) if r["action"] == audit.BACKUP]
    detail = json.loads(row["detail"])

    assert (row["via"], row["actor_name"]) == ("cli", "cli")
    assert row["subject"] == detail["bundle"].removeprefix("weekly-").removesuffix(".bundle")
    assert detail["bundle"] in line and detail["db"] in line
    assert str(detail["bundle_bytes"]) in line and str(detail["db_bytes"]) in line
    assert detail["git_head"] == gitstore.head(filled)
    assert set(detail) == {"bundle", "bundle_bytes", "db", "db_bytes", "git_head"}
    # A backup is not a write into weeks/, so there is no commit of its own to point at.
    assert row["git_commit"] is None


def test_a_backup_changes_nothing_it_is_a_backup_of(filled: Path):
    before = {p.name: p.read_bytes() for p in (filled / "weeks").iterdir()}
    head_before = gitstore.head(filled)

    one_line_success(run(filled, "backup"))

    assert {p.name: p.read_bytes() for p in (filled / "weeks").iterdir()} == before
    assert gitstore.head(filled) == head_before, "a backup made a commit"
    assert git(filled, "status", "--porcelain").stdout.strip() == "", "backups/ is not ignored"


def test_a_backup_runs_while_a_server_holds_the_flock(boot, data_dir: Path):
    """The whole point of taking no lock. `import-weeks` dies here, on purpose; this must not.

    `boot` is this test holding the data directory exactly as a running server holds it.
    """
    assert boot.lock_ok() is True
    one_line_success(run(data_dir, "init-admin", "boss", "--password", "x"))

    line = one_line_success(run(data_dir, "backup"))
    assert line.startswith("wrote backups/weekly-")
    assert len(backups(data_dir)) == 2
    # And the lock is untouched — the server that owns it is still the one that owns it.
    assert boot.lock_ok() is True
    assert "is already locked" in one_line_failure(
        run(data_dir, "import-weeks", "--user", "boss", "--from", str(REPO_WEEKS))
    )


def test_the_stamp_is_the_real_clock_and_a_frozen_one_does_not_move_it(filled: Path):
    """`WEEKLY_FAKE_NOW` freezes the LIFECYCLE clock so Sunday can be rehearsed. A backup is an
    operation and not a render: law 10 does not reach it, and a drill must not be able to file
    tonight's backup under a date in 2020."""
    env = clean_env()
    env["WEEKLY_DATA_DIR"] = str(filled)
    env["WEEKLY_TIMEZONE"] = TIMEZONE
    env["WEEKLY_FAKE_NOW"] = "2020-01-01T00:00:00"
    proc = subprocess.run(
        [sys.executable, "-m", "server.cli", "backup"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert "2020" not in proc.stdout
    assert not any(name.startswith(("weekly-2020", "db-2020")) for name in backups(filled))


def test_two_backups_in_one_second_do_not_write_over_each_other(
    filled: Path, monkeypatch: pytest.MonkeyPatch
):
    """In-process, because the collision needs the same stamp twice and a second is a long time.

    Nothing in a data directory is written over to make room, and the copy somebody would restore
    from is the last file that should be an exception.
    """
    monkeypatch.setattr(services, "backup_stamp", lambda: "20260806T101500Z")
    conn = db.connect(filled)
    try:
        first = services.take_backup(conn, filled, "cli", audit.VIA_CLI)
        kept = (filled / "backups" / first["bundle"]).read_bytes()

        with pytest.raises(errors.WrError) as exc:
            services.take_backup(conn, filled, "cli", audit.VIA_CLI)
    finally:
        conn.close()

    assert exc.value.code == "backup_exists"
    assert exc.value.text == errors.backup_exists(f"backups/{first['bundle']}").text
    assert (filled / "backups" / first["bundle"]).read_bytes() == kept
    assert len([r for r in audit_rows(filled) if r["action"] == audit.BACKUP]) == 1


def test_a_directory_with_no_history_at_all_fails_as_one_line(scratch: Path):
    """`init-admin` makes no repository — it is database-only by design — so there is nothing to
    bundle yet. git says so and the CLI's contract holds: one line, exit 2, no traceback."""
    bare = scratch / "no-git"
    one_line_success(run(bare, "init-admin", "boss", "--password", "x"))
    assert not (bare / ".git").exists()

    line = one_line_failure(run(bare, "backup"))
    assert line.startswith("weekly-report: git failed:")
    assert "\n" not in line
    # Half a backup is worse than none: the bundle is the first of the two, so the database copy is
    # never taken and there is no row claiming either of them.
    assert backups(bare) == []
    assert [r for r in audit_rows(bare) if r["action"] == audit.BACKUP] == []


# --- the same operation through the API --------------------------------------------------------------


def test_a_manager_takes_the_same_backup_with_a_token(
    boss_api: TestClient, conn: sqlite3.Connection, data_dir: Path
):
    response = boss_api.post("/api/admin/backup")
    assert response.status_code == 200, response.text
    made = response.json()

    assert backups(data_dir) == sorted([made["bundle"], made["db"]])
    assert made["bundle"] == f"weekly-{made['stamp']}.bundle"
    assert made["db"] == f"db-{made['stamp']}.sqlite3"
    assert made["git_head"] == gitstore.head(data_dir)
    assert made["bundle_bytes"] == (data_dir / "backups" / made["bundle"]).stat().st_size

    row = conn.execute(
        "SELECT * FROM audit WHERE action = ? ORDER BY id DESC", (audit.BACKUP,)
    ).fetchone()
    assert (row["via"], row["actor_name"], row["subject"]) == ("token", "boss", made["stamp"])


def test_the_two_doors_write_the_same_row(filled: Path, monkeypatch: pytest.MonkeyPatch):
    """One implementation, one audit row shape. The CLI has no acting user and the API has one;
    that difference is `via` and `actor_name` and nothing else about the row.

    The second stamp is pinned a minute later, because both backups really would land in the same
    second here and the collision this asserts nothing about is refused on purpose (see below).
    """
    one_line_success(run(filled, "backup"))
    monkeypatch.setattr(services, "backup_stamp", lambda: "20260806T101500Z")
    conn = db.connect(filled)
    try:
        boss = auth.user_by_name(conn, "boss")
        services.take_backup(conn, filled, boss, audit.VIA_WEB)
        rows_out = [
            dict(r) for r in conn.execute(
                "SELECT * FROM audit WHERE action = ? ORDER BY id", (audit.BACKUP,)
            )
        ]
    finally:
        conn.close()

    assert len(rows_out) == 2
    by_cli, by_web = rows_out
    assert (by_cli["via"], by_cli["actor_name"]) == ("cli", "cli") and by_cli["actor_id"] is None
    assert (by_web["via"], by_web["actor_name"]) == ("web", "boss")
    assert set(json.loads(by_cli["detail"])) == set(json.loads(by_web["detail"]))


def test_a_reporter_is_refused_in_the_managers_own_words(
    client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir, data_dir: Path
):
    api = signed_in(client, conn, reporter)
    response = api.post("/api/admin/backup")

    assert response.status_code == 403
    assert response.json() == {
        "error": "not_a_manager",
        "message": errors.not_a_manager(WHO).text,
        "detail": {"actor": WHO},
    }
    assert backups(data_dir) == [], "a refused backup wrote nothing"


def test_a_browser_needs_the_session_token_and_then_it_works(
    boss_web: TestClient, data_dir: Path
):
    """The CSRF rule, on the one write a manager might reasonably make from a page."""
    refused = boss_web.post("/api/admin/backup")
    assert refused.status_code == 403 and refused.json()["error"] == "csrf_missing"
    assert backups(data_dir) == []

    done = boss_web.post("/api/admin/backup", headers={"X-WR-CSRF": boss_web.wr_csrf})
    assert done.status_code == 200, done.text
    assert len(backups(data_dir)) == 2


def test_a_backup_taken_through_the_api_holds_the_write_that_happened_before_it(
    boss_api: TestClient, client: TestClient, conn: sqlite3.Connection, reporter,
    data_dir: Path, scratch: Path,
):
    """An accepted write is a commit, so it is in the bundle, so it comes back out of a clone.

    That sentence is the whole reason the record lives in git, and this is it end to end: somebody
    saves a week, a manager takes a backup, and the bytes that were saved are in a folder on
    another disk.
    """
    nora = other_client(boss_api.app, conn, reporter)
    read = nora.get(f"/api/draft/{WHO}/2026-W32")
    saved = read.json()["content"].replace("pinmux", "pin-mux").encode("utf-8")
    assert nora.put(
        f"/api/draft/{WHO}/2026-W32", content=saved,
        headers={"If-Match": read.json()["revision"]},
    ).status_code == 200

    made = boss_api.post("/api/admin/backup").json()
    restored = scratch / "from-the-api"
    cloned = subprocess.run(
        ["git", "clone", "--quiet", str(data_dir / "backups" / made["bundle"]), str(restored)],
        capture_output=True, text=True, timeout=120,
    )
    assert cloned.returncode == 0, cloned.stderr
    assert (restored / "weeks" / f"{WHO}-2026-W32.md").read_bytes() == saved
    assert git(restored, "log", "-1", "--format=%s").stdout.strip() == (
        f"week: draft {WHO} 2026-W32"
    )


def test_the_server_goes_on_serving_while_a_backup_is_taken(
    boss_api: TestClient, client: TestClient, conn: sqlite3.Connection, reporter, data_dir: Path
):
    """A backup that needed the server stopped would be one nobody takes. The write path is
    exercised on both sides of it, with a second client, and the copy is a database either way."""
    nora = other_client(boss_api.app, conn, reporter)
    before = nora.get(f"/api/draft/{WHO}/2026-W32")
    assert before.status_code == 200

    made = boss_api.post("/api/admin/backup").json()

    saved = nora.put(
        f"/api/draft/{WHO}/2026-W32",
        content=before.json()["content"].replace("pinmux", "pin-mux").encode("utf-8"),
        headers={"If-Match": before.json()["revision"]},
    )
    assert saved.status_code == 200, saved.text
    assert rows(data_dir / "backups" / made["db"], "SELECT count(*) FROM users")[0][0] == 3


# --- the units that run it -----------------------------------------------------------------------------


def test_no_deployment_file_still_says_it_is_a_template_that_cannot_be_enabled():
    """The marker was true while `server.cli backup` did not exist. A file that still says so
    teaches an operator to leave the timer off."""
    for unit in sorted(DEPLOY.iterdir()):
        text = unit.read_text(encoding="utf-8")
        for phrase in ("DO NOT ENABLE", "NOT READY", "TEMPLATE —", "does not exist yet",
                       "in a later phase", "When the command exists"):
            assert phrase not in text, f"{unit.name}: {phrase}"


def test_the_backup_unit_runs_the_command_this_repository_ships():
    service = (DEPLOY / "weekly-backup.service").read_text(encoding="utf-8")
    lines = service.splitlines()

    assert "ExecStart=/opt/weekly-report/server/.venv/bin/python -m server.cli backup " \
           "--config /etc/weekly-report.toml" in lines
    assert "Type=oneshot" in lines
    # It writes into the data directory and nowhere else, and ProtectSystem=strict is what makes
    # that a fact rather than an intention.
    assert "ProtectSystem=strict" in lines and "ReadWritePaths=/var/lib/weekly-report" in lines
    # No [Install] section: the timer starts it. One enabled on its own would run at boot and
    # never again. (The prose above it in the file says so, which is why this reads whole lines.)
    assert "[Install]" not in lines


def test_the_timer_is_daily_and_catches_up_after_downtime():
    timer = (DEPLOY / "weekly-backup.timer").read_text(encoding="utf-8")
    assert "OnCalendar=daily" in timer
    assert "Persistent=true" in timer
    assert "WantedBy=timers.target" in timer


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="no systemd-analyze here")
def test_every_unit_passes_systemd_analyze_verify(scratch: Path):
    """Verified with the interpreter path rewritten to one that exists on THIS machine.

    `systemd-analyze verify` refuses an ExecStart it cannot find, and the units ship the path they
    will have on the server (`/opt/weekly-report/...`), which is not a path here. Rewriting only
    that leaves every directive, every sandbox setting and the whole syntax of the files being
    checked — which is what this is for. The shipped ExecStart line is asserted above.
    """
    staged = scratch / "units"
    staged.mkdir()
    # `deploy/` holds the deployment script as well as the units, and systemd-analyze has nothing
    # to say about a shell script. The suffixes are the filter, so a unit added later is picked up
    # by this the day it appears and anything else beside it is left alone.
    units = [p for p in sorted(DEPLOY.iterdir()) if p.suffix in (".service", ".timer")]
    assert units, "deploy/ has no systemd units in it any more"
    for unit in units:
        staged.joinpath(unit.name).write_text(
            unit.read_text(encoding="utf-8").replace(
                "/opt/weekly-report/server/.venv/bin/python", sys.executable
            ),
            encoding="utf-8",
        )

    for unit in sorted(staged.iterdir()):
        proc = subprocess.run(
            ["systemd-analyze", "verify", str(unit)],
            capture_output=True, text=True, timeout=120, cwd=staged,
        )
        assert proc.returncode == 0, f"{unit.name}:\n{proc.stdout}{proc.stderr}"
        assert (proc.stdout + proc.stderr).strip() == "", f"{unit.name} verified with complaints"


# --- the copy that survives this machine ------------------------------------------------------------
#
# A backup in `backups/` is on the same disk as the thing it is a backup of: it covers a mistake and
# nothing else. `--push` is the other half, and it works because the data directory has been a git
# repository since the first start. What makes it safe to point at somebody's own hosted repository
# is the `.gitignore` written when the directory was created: `db/` has been in it from the
# beginning, so the record travels and the credentials do not.


def bare_remote(scratch: Path, name: str = "their-backup.git") -> Path:
    """An empty repository standing in for a fork's private sibling on a hosting service."""
    path = scratch / name
    subprocess.run(["git", "init", "--bare", "-q", str(path)], check=True, timeout=60)
    return path


def clone_of(remote: Path, into: Path, branch: str = "") -> Path:
    """Clone the branch the data directory actually uses.

    Named explicitly rather than left to the remote's HEAD, and the reason is worth knowing when
    setting one of these up: an empty repository made with `git init --bare` has its HEAD on
    whatever `init.defaultBranch` says, which need not be the branch the data directory is on. A
    hosting service adopts the first branch pushed to an empty repository; a bare directory does
    not. `git push` reports the branch it sent, and the CLI prints it.
    """
    branch = branch or subprocess.run(
        ["git", "--git-dir", str(remote), "for-each-ref", "--format=%(refname:short)",
         "refs/heads/"],
        capture_output=True, text=True, timeout=60,
    ).stdout.split()[0]
    subprocess.run(
        ["git", "clone", "-q", "-b", branch, str(remote), str(into)], check=True, timeout=120
    )
    return into


def test_the_push_sends_the_record_and_the_tool_that_reads_it(filled: Path, scratch: Path):
    """What lands on the far end is a working copy of the whole history — not an archive of it.

    This is the property that makes git the right shape for this backup: what comes back is
    `weeks/` and `week.py`, so somebody who has lost the server entirely can clone their own
    backup, run `python3 week.py <who>` and read the report, with no server, no database and
    nothing installed.
    """
    remote = bare_remote(scratch)
    sent = services.push_backup(db.connect(filled), filled, str(remote), "cli", audit.VIA_CLI)
    assert sent["remote"] == str(remote)
    assert sent["head"] == gitstore.head(filled)

    back = clone_of(remote, scratch / "restored")
    assert sorted(p.name for p in (back / "weeks").iterdir()) == [
        f"{WHO}-2026-W28.md", f"{WHO}-2026-W29.md", f"{WHO}-2026-W31.md", f"{WHO}-2026-W32.md"
    ]
    for original in (filled / "weeks").iterdir():
        assert (back / "weeks" / original.name).read_bytes() == original.read_bytes()

    proc = subprocess.run(
        [sys.executable, "week.py", WHO], cwd=back, capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith(f"wrote {WHO}-weekly.html")


def test_no_database_no_session_and_no_audit_row_ever_leaves_the_machine(
    filled: Path, scratch: Path
):
    """THE test on this feature. A backup remote is somewhere else — often somebody else's server —
    and the database holds scrypt password records, live session ids and the audit table.

    None of it travels, and not because anything here filters it: `db/`, `cache/`, `tmp/` and
    `backups/` are in the data directory's `.gitignore`, written when the directory was created.
    A property of the layout cannot quietly stop being true the way a filter can.
    """
    remote = bare_remote(scratch)
    services.push_backup(db.connect(filled), filled, str(remote), "cli", audit.VIA_CLI)
    back = clone_of(remote, scratch / "restored")

    for forbidden in ("db", "cache", "tmp", "backups", ".lock"):
        assert not (back / forbidden).exists(), f"{forbidden} was pushed to the backup remote"

    everything = b"".join(
        p.read_bytes() for p in back.rglob("*") if p.is_file() and ".git/" not in str(p)
    )
    assert b"scrypt$" not in everything, "a password record reached the backup remote"


def test_the_push_is_recorded_and_the_row_holds_no_credential(filled: Path, scratch: Path):
    remote = bare_remote(scratch)
    conn = db.connect(filled)
    services.push_backup(conn, filled, str(remote), "cli", audit.VIA_CLI)

    row = conn.execute(
        "SELECT * FROM audit WHERE action = ? ORDER BY id DESC LIMIT 1", (audit.BACKUP_PUSH,)
    ).fetchone()
    assert row["subject"] == str(remote)
    assert (row["actor_name"], row["via"]) == ("cli", audit.VIA_CLI)
    assert json.loads(row["detail"])["git_head"] == gitstore.head(filled)


def test_a_remote_that_has_moved_on_is_refused_rather_than_forced(filled: Path, scratch: Path):
    """A push never forces, and this is what that is for.

    The history here only grows — one commit per accepted write — so an ordinary push always
    fast-forwards. A rejection means the remote holds something this machine has not got: two
    servers pointed at one remote, or somebody rewriting it. Forcing past that would delete
    whichever of the two was not this one, at three in the morning, with nobody watching.
    """
    remote = bare_remote(scratch)
    services.push_backup(db.connect(filled), filled, str(remote), "cli", audit.VIA_CLI)

    # Somebody else commits to the remote, so it is now ahead of us.
    other = clone_of(remote, scratch / "other")
    (other / "weeks" / f"{WHO}-2026-W33.md").write_text("# somebody else\n", encoding="utf-8")
    for argv in (
        ["git", "add", "-A"],
        ["git", "-c", "user.name=X", "-c", "user.email=x@y", "commit", "-qm", "theirs"],
        ["git", "push", "-q"],
    ):
        subprocess.run(argv, cwd=other, check=True, timeout=120)

    with pytest.raises(gitstore.GitError) as exc:
        services.push_backup(db.connect(filled), filled, str(remote), "cli", audit.VIA_CLI)
    assert "reject" in str(exc.value).lower() or "fetch first" in str(exc.value).lower()

    # And the far end still holds their commit: nothing was overwritten.
    theirs = clone_of(remote, scratch / "check")
    assert (theirs / "weeks" / f"{WHO}-2026-W33.md").exists()


def test_pushing_never_pulls_anything_back_into_the_record(filled: Path, scratch: Path):
    """The data directory is the authority and a remote is a copy. A backup that could write back
    into `weeks/` would be a way for an older version of somebody's week to overwrite theirs."""
    remote = bare_remote(scratch)
    services.push_backup(db.connect(filled), filled, str(remote), "cli", audit.VIA_CLI)

    other = clone_of(remote, scratch / "other")
    (other / "weeks" / f"{WHO}-2026-W28.md").write_text("# tampered\n", encoding="utf-8")
    for argv in (
        ["git", "add", "-A"],
        ["git", "-c", "user.name=X", "-c", "user.email=x@y", "commit", "-qm", "tampered"],
        ["git", "push", "-q"],
    ):
        subprocess.run(argv, cwd=other, check=True, timeout=120)

    before = (filled / "weeks" / f"{WHO}-2026-W28.md").read_bytes()
    with pytest.raises(gitstore.GitError):
        services.push_backup(db.connect(filled), filled, str(remote), "cli", audit.VIA_CLI)
    assert (filled / "weeks" / f"{WHO}-2026-W28.md").read_bytes() == before
    assert b"tampered" not in before


def test_the_cli_pushes_after_writing_the_local_pair(filled: Path, scratch: Path):
    remote = bare_remote(scratch)
    env = {"WEEKLY_BACKUP_REMOTE": str(remote)}
    proc = run(filled, "backup", "--push", env_extra=env)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.strip().splitlines()
    assert lines[0].startswith("wrote backups/weekly-")
    assert lines[1].startswith("pushed ") and str(remote) in lines[1]
    assert len(backups(filled)) == 2


def test_push_with_no_remote_configured_says_the_local_backup_was_still_written(filled: Path):
    """Two facts, and they must not be confused with each other. The local half happened."""
    proc = run(filled, "backup", "--push")
    line = one_line_failure(proc)
    assert "no backup remote is configured" in line
    assert "The local backup above was written." in line
    assert len(backups(filled)) == 2, "the local backup was thrown away"
    assert proc.stdout.strip().startswith("wrote backups/weekly-")


def test_a_push_that_fails_goes_red_and_names_what_did_happen(filled: Path, scratch: Path):
    """Exit 2, so a systemd timer shows red. An off-machine backup that quietly did not happen is
    the one somebody finds out about on the day they need it."""
    proc = run(filled, "backup", "--push",
               env_extra={"WEEKLY_BACKUP_REMOTE": str(scratch / "nowhere.git")})
    line = one_line_failure(proc)
    assert "the local backup was written, but the push failed" in line
    assert len(backups(filled)) == 2


def test_a_backup_remote_that_looks_like_an_option_is_refused_at_startup(filled: Path):
    """`--upload-pack=...` as a remote is an argument git would obey. It is caught where an
    operator is watching rather than inside a timer at three in the morning."""
    proc = run(filled, "backup", env_extra={"WEEKLY_BACKUP_REMOTE": "--upload-pack=/bin/sh"})
    line = one_line_failure(proc)
    assert "must not start with '-'" in line


# --- the key the push presents ------------------------------------------------------------------


def test_the_configured_key_reaches_the_git_command_itself(filled: Path, scratch: Path, monkeypatch):
    """`[backup] ssh_key` has to arrive as a `-c core.sshCommand` on the push, and this asserts the
    wiring end to end because the failure it prevents is invisible.

    An environment variable is the version of this that breaks. An operator exports
    `GIT_SSH_COMMAND` in the shell where they tested the push, it works, and then the SERVER —
    which is where the dashboard button runs, and the timer — has never heard of it. The push that
    worked at a terminal fails from the button, with an error about permissions that points at
    the key rather than at the missing setting.
    """
    seen: list[list[str]] = []
    real = gitstore._git

    def spy(data_dir, *args, **kwargs):
        seen.append([str(a) for a in args])
        return real(data_dir, *args, **kwargs)

    monkeypatch.setattr(gitstore, "_git", spy)
    remote = bare_remote(scratch)
    gitstore.push(filled, str(remote), ssh_key="/keys/deploy_ed25519")

    ((pushed,),) = [[a for a in seen if "push" in a]]
    assert pushed[0] == "-c"
    assert pushed[1] == "ssh -i /keys/deploy_ed25519 -o IdentitiesOnly=yes".join(
        ["core.sshCommand=", ""]
    )
    assert "push" in pushed


def test_no_key_configured_means_no_ssh_option_at_all(filled: Path, scratch: Path, monkeypatch):
    """The default has to stay "whatever ssh would do on its own", or a laptop with an agent
    stops working the day this feature was added."""
    seen: list[list[str]] = []
    real = gitstore._git
    monkeypatch.setattr(
        gitstore, "_git",
        lambda d, *a, **k: (seen.append([str(x) for x in a]), real(d, *a, **k))[1],
    )
    gitstore.push(filled, str(bare_remote(scratch)))

    ((pushed,),) = [[a for a in seen if "push" in a]]
    assert "-c" not in pushed
    assert not any("sshCommand" in part for part in pushed)


def test_the_key_is_never_written_into_the_repositorys_own_config(filled: Path, scratch: Path):
    """Passed per invocation, not persisted. Changing the key in the server's config has to change
    the next push, with nothing stale left in `.git/config` to disagree with it."""
    gitstore.push(filled, str(bare_remote(scratch)), ssh_key="/keys/deploy_ed25519")
    assert "sshCommand" not in (filled / ".git" / "config").read_text(encoding="utf-8")


def test_a_configured_key_that_is_not_there_stops_the_server_at_startup(scratch: Path, monkeypatch):
    """At startup, where an operator is watching — not at three in the morning inside a timer."""
    monkeypatch.setenv("WEEKLY_DATA_DIR", str(scratch / "d"))
    monkeypatch.setenv("WEEKLY_BACKUP_SSH_KEY", str(scratch / "no-such-key"))
    with pytest.raises(SystemExit) as exc:
        config.load_config(None)
    assert exc.value.code == 2
