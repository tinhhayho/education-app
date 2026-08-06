"""Opening a data directory: its layout, its lock, its repository, its copy of week.py, and the
one naming rule that decides whose file a filename is.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from pathlib import Path

from server import db, gitstore, weekfs, weekmod

from .conftest import REPO_ROOT, REPO_WEEKPY, TIMEZONE, clean_env, git_subjects, git_tracked

# A second process opening the same data directory. Written out rather than calling bootstrap
# again in-process because the interesting failure is between processes: flock is held by an open
# file description, and a test that re-locked our own descriptor could pass on a broken lock.
LOCK_PROBE = """
import sys
from server import weekfs
from server.config import Config, PROG
cfg = Config(data_dir=sys.argv[1], timezone=sys.argv[2])
try:
    boot = weekfs.bootstrap(cfg)
except weekfs.BootstrapError as exc:
    print(f"{PROG}: {exc}", file=sys.stderr, flush=True)
    raise SystemExit(2)
boot.release()
print("acquired", flush=True)
"""


def second_process(data_dir) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", LOCK_PROBE, str(data_dir), TIMEZONE],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, env=clean_env(),
    )


# --- the layout ---------------------------------------------------------------------------------


def test_bootstrap_creates_every_directory(data_dir):
    for rel in weekfs.DIRS:
        assert (data_dir / rel).is_dir(), f"{rel} was not created"
    # Named one by one as well, so that deleting one from DIRS does not quietly delete the test.
    for rel in ("weeks", "db", "cache/render", "cache/aggregate", "tmp", "backups"):
        assert (data_dir / rel).is_dir()


def test_bootstrap_is_idempotent_on_a_directory_in_use(boot, seeded_dir):
    """Opening a directory that has been in use makes no commit and moves nothing."""
    before_files = sorted(p.name for p in (seeded_dir / "weeks").iterdir())
    before_log = git_subjects(seeded_dir)

    boot.release()  # one lock per data directory; the second bootstrap needs it free
    again = weekfs.bootstrap(boot.cfg)
    try:
        assert again.weekpy_sha == boot.weekpy_sha
        assert git_subjects(seeded_dir) == before_log
        assert sorted(p.name for p in (seeded_dir / "weeks").iterdir()) == before_files
    finally:
        again.release()


# --- the lock -----------------------------------------------------------------------------------


def test_lock_file_exists_and_is_ours(boot, data_dir):
    assert (data_dir / weekfs.LOCK_NAME).is_file()
    assert boot.lock_ok() is True


def test_a_second_process_cannot_open_the_same_directory(data_dir):
    proc = second_process(data_dir)
    assert proc.returncode == 2, f"expected exit 2, got {proc.returncode}: {proc.stdout!r}"
    assert "acquired" not in proc.stdout
    assert "is already locked" in proc.stderr
    assert weekfs.LOCK_NAME in proc.stderr
    assert "do not delete the lock file" in proc.stderr


def test_the_lock_is_released_when_this_process_lets_go(boot, data_dir):
    assert second_process(data_dir).returncode == 2
    boot.release()
    proc = second_process(data_dir)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "acquired"


def test_python_m_server_dies_on_the_lock_before_it_binds_a_port(boot, data_dir, scratch):
    """Law 5, end to end: one process per data directory, and the loser never opens a socket."""
    config = scratch / "server.toml"
    config.write_text(
        f'[server]\nbind = "127.0.0.1"\nport = 8399\n\n'
        f'[data]\ndir = "{data_dir}"\n\n'
        f'[time]\ntimezone = "{TIMEZONE}"\n',
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "server", "--config", str(config)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, env=clean_env(),
    )
    assert proc.returncode == 2, f"exit {proc.returncode}; stdout {proc.stdout!r}"
    assert "serving on" not in proc.stdout, "it bound the port before checking the lock"
    assert "is already locked" in proc.stderr
    assert len(proc.stderr.strip().splitlines()) == 1, "a configuration failure is one line"


# --- the repository -----------------------------------------------------------------------------


def test_git_repo_is_initialised_with_an_initial_commit(data_dir):
    assert (data_dir / ".git").is_dir()
    assert gitstore.head(data_dir) is not None
    assert git_subjects(data_dir)[-1] == "init: data dir created"
    assert ".gitignore" in git_tracked(data_dir)


def test_head_is_the_same_length_whatever_the_machines_git_config_says(data_dir, scratch, monkeypatch):
    """`git rev-parse --short` takes its length from `core.abbrev`, which a user's global config
    is allowed to set. An operator comparing this string against `git log` needs it to be the same
    string on every machine, so the length is pinned here and not left to the environment."""
    plain = gitstore.head(data_dir)
    assert plain is not None
    assert len(plain) == gitstore.ABBREV, plain
    assert all(c in "0123456789abcdef" for c in plain), plain

    global_config = scratch / "global-git.cfg"
    global_config.write_text("[core]\n\tabbrev = 20\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    # The setting really does reach git from there — otherwise this test proves nothing.
    steered = subprocess.run(
        ["git", "-C", str(data_dir), "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert len(steered) == 20, "GIT_CONFIG_GLOBAL did not reach git; rewrite this test"

    assert gitstore.head(data_dir) == plain


def test_git_identity_is_the_servers_own_and_local_to_this_repository(data_dir):
    def config(key: str) -> str:
        return subprocess.run(
            ["git", "-C", str(data_dir), "config", "--local", key],
            capture_output=True, text=True, check=True,
        ).stdout.strip()

    assert config("user.name") == gitstore.GIT_USER_NAME
    assert config("user.email") == gitstore.GIT_USER_EMAIL
    # Both would break a commit mid-write on somebody else's machine. See gitstore.ensure_repo.
    assert config("commit.gpgsign") == "false"
    assert config("core.autocrlf") == "false"


def test_data_gitignore_holds_the_derived_state_and_nothing_else(data_dir):
    text = (data_dir / ".gitignore").read_text(encoding="utf-8")
    assert text == gitstore.GITIGNORE
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    assert lines == ["db/", "cache/", "tmp/", "backups/", "__pycache__/", "*-weekly.html", ".lock"]
    # The record is not ignored. If `weeks/` ever appeared here the audit trail would be empty.
    assert "weeks/" not in lines
    assert "week.py" not in lines


# --- a directory that cannot be opened ------------------------------------------------------------
#
# Every one of these is an operator standing at a terminal wondering why the server did not come
# up. The contract is the same as a bad config file: one line on stderr, exit 2, no traceback and
# no port. A stack trace out of `mkdir` or out of `subprocess` is a failure to report a failure.


def run_server(data_dir, scratch, env_extra: dict[str, str] | None = None):
    config = scratch / "server.toml"
    config.write_text(
        f'[server]\nport = 8398\n\n[data]\ndir = "{data_dir}"\n\n'
        f'[time]\ntimezone = "{TIMEZONE}"\n',
        encoding="utf-8",
    )
    env = clean_env()
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, "-m", "server", "--config", str(config)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120, env=env,
    )


def assert_one_line_and_exit_2(proc) -> str:
    assert proc.returncode == 2, f"exit {proc.returncode}; stderr:\n{proc.stderr}"
    assert "Traceback" not in proc.stderr, f"a traceback instead of a message:\n{proc.stderr}"
    assert "serving on" not in proc.stdout, "it started anyway"
    lines = proc.stderr.strip().splitlines()
    assert len(lines) == 1, f"a startup failure is one line, got {len(lines)}:\n{proc.stderr}"
    return lines[0]


def test_a_file_where_a_directory_belongs_is_one_line_not_a_traceback(scratch):
    data_dir = scratch / "data"
    data_dir.mkdir()
    (data_dir / "weeks").write_text("somebody put a file here\n", encoding="utf-8")

    line = assert_one_line_and_exit_2(run_server(data_dir, scratch))
    assert "exists and is not a directory" in line
    assert "weeks" in line
    # And it is still there. Nothing in a data directory is moved to make room for this server.
    assert (data_dir / "weeks").is_file()


def test_no_git_on_the_path_is_one_line_not_a_traceback(scratch):
    """The history in the data directory is the audit trail, so no git means no server — said in
    one sentence rather than as a FileNotFoundError out of subprocess."""
    empty_bin = scratch / "empty-bin"
    empty_bin.mkdir()
    data_dir = scratch / "data"

    line = assert_one_line_and_exit_2(run_server(data_dir, scratch, {"PATH": str(empty_bin)}))
    assert "git is not installed" in line
    assert "audit trail" in line


def test_a_data_directory_that_cannot_be_written_is_one_line_not_a_traceback(scratch):
    data_dir = scratch / "data"
    data_dir.mkdir()
    data_dir.chmod(0o555)
    try:
        line = assert_one_line_and_exit_2(run_server(data_dir, scratch))
    finally:
        data_dir.chmod(0o755)
    assert "not writable by this user" in line


def test_git_that_cannot_be_run_is_a_giterror_carrying_the_reason(tmp_path, monkeypatch):
    """gitstore's own promise: a git that will not run is reported with the reason, not with an
    OSError from the depths of subprocess."""
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    repo = tmp_path / "repo"
    repo.mkdir()

    with pytest.raises(gitstore.GitError) as exc:
        gitstore.ensure_repo(repo)
    assert "git is not installed" in str(exc.value)
    assert exc.value.returncode == 127


# --- the copy of week.py ------------------------------------------------------------------------


def test_weekpy_is_copied_byte_for_byte_and_committed(data_dir, boot):
    copy = data_dir / weekfs.WEEKPY
    source = REPO_WEEKPY.read_bytes()
    assert copy.read_bytes() == source
    assert boot.weekpy_sha == weekfs.sha256_bytes(source)
    assert boot.weekpy_matches() is True
    assert weekfs.WEEKPY in git_tracked(data_dir)
    assert git_subjects(data_dir)[0] == f"weekpy: sync week.py to {boot.weekpy_sha[:12]}"


def test_a_second_bootstrap_with_the_same_sha_makes_no_commit(boot, data_dir):
    before = git_subjects(data_dir)
    assert len(before) == 2  # init, then the week.py sync

    boot.release()
    again = weekfs.bootstrap(boot.cfg)
    try:
        assert git_subjects(data_dir) == before, "an unchanged week.py was committed again"
        assert again.weekpy_sha == boot.weekpy_sha
    finally:
        again.release()


def test_a_hand_edited_copy_is_replaced_and_that_repair_is_not_a_commit(boot, data_dir):
    """The copy is replaced wholesale, never edited. Putting back exactly what the history already
    holds is a repair; there is nothing for the audit trail to record."""
    before = git_subjects(data_dir)
    (data_dir / weekfs.WEEKPY).write_bytes(b"# somebody edited the copy\n")

    boot.release()
    again = weekfs.bootstrap(boot.cfg)
    try:
        assert (data_dir / weekfs.WEEKPY).read_bytes() == REPO_WEEKPY.read_bytes()
        assert again.weekpy_matches() is True
        assert git_subjects(data_dir) == before
    finally:
        again.release()


def test_the_loaded_module_anchors_itself_at_the_data_directory(week, data_dir):
    """Law 1: the imported week.py is the data directory's, so `weeks/` means the data
    directory's weeks and not this repository's."""
    from pathlib import Path

    assert Path(week.mod.ROOT) == data_dir
    assert Path(week.mod.ROOT) != REPO_ROOT
    assert Path(week.mod.__file__).resolve() == (data_dir / weekfs.WEEKPY).resolve()


# --- the naming rule ----------------------------------------------------------------------------


def test_classify_reads_a_week_filename():
    assert weekfs.classify("nora-2026-W28.md") == ("nora", "2026-W28", "md")
    assert weekfs.classify("nora-2026-W28.markdown") == ("nora", "2026-W28", "markdown")
    assert weekfs.classify("nora-2026-W28.txt") == ("nora", "2026-W28", "txt")
    assert weekfs.classify("a_b9-2026-W01.md") == ("a_b9", "2026-W01", "md")


def test_classify_refuses_a_username_with_a_dash_in_it():
    """`anna-maria-2026-W31.md` is not "who=anna-maria" and not "who=anna" either.

    The username half of FILENAME_RE is `[a-z0-9_]+`, which has no dash, and the regex is anchored
    at both ends — so the whole name fails to match and the file has no owner this server will
    guess at. A dash is the separator; a name that contains one cannot be taken back out of a
    filename, and the server refuses rather than picking a reading.
    """
    assert weekfs.classify("anna-maria-2026-W31.md") is None
    assert weekfs.WHO_RE.match("anna-maria") is None
    assert weekfs.WHO_RE.match("anna") is not None


def test_classify_refuses_anything_that_is_not_a_bare_week_filename():
    for name in (
        "../evil",
        "../nora-2026-W28.md",
        "weeks/nora-2026-W28.md",
        "nora-2026-W28.md/../../evil",
        "Tinh-2026-W28.md",          # the username half is lowercase only
        "nora-2026-W28.html",        # a rendered page is not a record
        "nora-2026-W28",             # no suffix
        "nora-2026-w28.md",          # the W is capital
        "nora-26-W28.md",
        "notes.txt",
        "-2026-W28.md",              # no username at all
        ".nora-2026-W28.md",
        "",
    ):
        assert weekfs.classify(name) is None, f"{name!r} was accepted as a week file"


def test_a_trailing_newline_does_not_buy_another_persons_week():
    """A newline is legal in a POSIX filename, and `$` matches before a final one.

    Without an absolute end-of-string anchor, a file literally named `nora-2026-W32.md\\n` would
    classify as nora's 2026-W32 — a second file wearing another week's identity — and a username
    ending in a newline would pass on its way into a path.
    """
    assert weekfs.classify("nora-2026-W32.md\n") is None
    assert weekfs.WHO_RE.match("nora\n") is None
    assert weekfs.ISO_RE.match("2026-W32\n") is None


def test_who_and_iso_on_their_own():
    assert weekfs.WHO_RE.match("nora") is not None
    assert weekfs.WHO_RE.match("..") is None
    assert weekfs.WHO_RE.match("nora/../root") is None
    assert weekfs.ISO_RE.match("2026-W31") is not None
    assert weekfs.ISO_RE.match("../../weeks/nora-2026-W32") is None
    assert weekfs.ISO_RE.match("2026-W3") is None


def test_classify_is_shape_only_and_week_existing_is_weekpys_question(boot, data_dir):
    """The division of labour, stated as an assertion because it is not obvious.

    `classify` answers "is this a filename this server writes and reads", which is shape. Whether
    `2026-W99` is a week that exists is a calendar question, and week.py's `discover` asks it with
    `iso_span` and reports the file instead of reading it. Both halves are checked here so that
    moving the calendar check into `classify` cannot pass silently.
    """
    assert weekfs.classify("x-2026-W99.md") == ("x", "2026-W99", "md")

    weekfs.atomic_write(data_dir, "weeks/x-2026-W99.md", b"# x\n")
    mod = weekmod.load(boot).mod

    with pytest.raises(ValueError) as exc:
        mod.iso_span("2026-W99")
    reason = str(exc.value)

    found, notes = mod.discover("x")
    assert found == []
    assert notes == [
        f"`x-2026-W99.md` is not named for a week that exists ({reason}). It was not read."
    ]
    # And the file is still there. Nothing repairs a name.
    assert (data_dir / "weeks" / "x-2026-W99.md").is_file()


def test_2026_w53_exists_and_2025_w53_does_not(week):
    """The pair from the standard ugly set: one is a 53-week year and the other is not."""
    assert week.mod.iso_span("2026-W53") is not None
    with pytest.raises(ValueError):
        week.mod.iso_span("2025-W53")


# --- who else on this machine can read the team's weeks ---------------------------------------------


def test_nothing_in_a_data_directory_is_readable_by_anybody_else(boot, data_dir: Path):
    """Every file private, every directory private, and the database most of all.

    The database is the sharp end. It holds scrypt password records, every live session id, and
    the CSRF token that goes with each — and a session id is a bearer credential: whoever reads it
    IS that person until it expires, with no password involved. A world-readable database is
    therefore every other local account on this machine holding a manager's session.

    This is not the same question as the network one. Plain HTTP on a trusted LAN is a decision
    about who can reach the port. This is about who else has a shell on the machine the port is on,
    and the default umask on a normal install (022) answered it with "everybody".
    """
    conn = db.connect(data_dir)
    conn.close()
    weekfs.atomic_write(data_dir, Path("weeks") / "alex-2026-W32.md", b"# alex\n")

    for path in [data_dir, *data_dir.rglob("*")]:
        if path.is_symlink():
            continue
        mode = path.stat().st_mode & 0o777
        assert not (mode & 0o077), f"{path.relative_to(data_dir.parent)} is mode {mode:o}"

    assert (data_dir / "db" / "weekly.sqlite3").stat().st_mode & 0o777 == 0o600
    assert (data_dir / "weeks" / "alex-2026-W32.md").stat().st_mode & 0o777 == 0o600
    assert data_dir.stat().st_mode & 0o777 == 0o700


def test_a_directory_restored_with_somebody_elses_umask_is_closed_again_on_the_next_start(
    cfg, data_dir: Path, boot
):
    """The repair half. A backup restored with a permissive umask, a week file an operator copied
    in by hand, a database made by a build of this server that predates this — all of them arrive
    world-readable, and none of them announces itself. So the modes are set on every start rather
    than once at creation."""
    victim = data_dir / "weeks" / "alex-2026-W28.md"
    victim.write_bytes(b"# alex\n")
    victim.chmod(0o644)
    (data_dir / "db").chmod(0o755)

    changed = weekfs.harden(data_dir)

    assert changed >= 2
    assert victim.stat().st_mode & 0o777 == 0o600
    assert (data_dir / "db").stat().st_mode & 0o777 == 0o700


def test_hardening_keeps_the_owners_execute_bit_so_a_git_hook_still_runs(data_dir: Path):
    """It closes a door to other accounts; it does not decide what the owner may run.

    A git hook an operator installed in the data directory is a file whose entire meaning is that
    bit. Stripping it would disable their hook silently — a change to how the system behaves, made
    by something that was only supposed to be changing who can look.
    """
    hooks = data_dir / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)

    weekfs.harden(data_dir)

    mode = hook.stat().st_mode & 0o777
    assert mode == 0o700, f"the hook is {mode:o}"
    assert mode & 0o100, "the owner's execute bit was taken away"
    assert not (mode & 0o077), "and it is still private to the owner"


def test_hardening_never_follows_a_symlink_out_of_the_directory(data_dir: Path, tmp_path: Path):
    """`chmod` follows links, so hardening one would change the mode of whatever it points at —
    which may be a file outside this directory that has nothing to do with this server."""
    outside = tmp_path / "someone-elses-file"
    outside.write_text("not ours\n")
    outside.chmod(0o644)
    (data_dir / "weeks" / "link.md").symlink_to(outside)

    weekfs.harden(data_dir)

    assert outside.stat().st_mode & 0o777 == 0o644
