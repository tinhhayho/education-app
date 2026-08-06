"""The data directory: its layout, its lock, its copy of `week.py`, and how bytes get into it.

The data directory is the whole state of this system and it lives outside the repository. It holds

    weeks/            the record — one Markdown file per person per week, and nothing derived
    week.py           a checksum-synced copy of the tool, which is what anchors ROOT here
    db/               the database
    cache/render/     rendered pages, keyed by a manifest of weeks/
    cache/aggregate/  the same, for the pages that span people
    tmp/              scratch for atomic writes, previews and validation. Never read from.
    backups/
    .lock             held with flock for the lifetime of the process
    .git              the audit trail

Only `weeks/`, `week.py` and the git repository are the record. Everything else is derived and is
in the data directory's own .gitignore.
"""
from __future__ import annotations

import datetime
import fcntl
import hashlib
import itertools
import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import gitstore
from .config import Config

# The server's own naming rule for the files it accepts and writes. Deliberately stricter than
# week.py's discovery, which will read anything ending in a suffix it knows: the server names a
# person with a username and must be able to get that username back out of a filename, so the
# owner of a file is never a guess.
#
# `\Z` and not `$` in all three, because `$` also matches just BEFORE a final newline. A newline is
# a legal character in a POSIX filename, so `nora-2026-W32.md\n` would otherwise be classified as
# nora's 2026-W32 — a second file wearing another week's identity — and a username ending in one
# would reach path construction.
FILENAME_RE = re.compile(r"^([a-z0-9_]+)-(\d{4}-W\d{2})\.(md|markdown|txt)\Z")

# The two halves of that name on their own. Anything that builds a path out of a username or a
# week has to check them first: both arrive from a request, and `..` in either one is a write
# outside the directory it was meant for.
WHO_RE = re.compile(r"^[a-z0-9_]+\Z")
ISO_RE = re.compile(r"^\d{4}-W\d{2}\Z")

DIRS = ("weeks", "db", "cache/render", "cache/aggregate", "tmp", "backups")
LOCK_NAME = ".lock"
WEEKPY = "week.py"

# The modes everything in a data directory is given, and they are deliberately the strictest ones
# that still let the server work.
#
# This matters more than it looks. The directory holds every person's weeks, the git history of
# them, and a SQLite database carrying scrypt password records, live session ids and the CSRF
# token that goes with each one. A session id read out of that file IS that person until it
# expires — no password needed — so a database another local account can read is a manager account
# another local account can wear. The default umask on a normal Linux install is 022, which makes
# every one of those files world-readable; that is a decision nobody made, and this undoes it.
#
# It is not the same question as the network one. This server runs on a trusted LAN over plain
# HTTP on purpose, and that is about who can reach the port. This is about who else has a shell on
# the machine the port is on, which is a different set of people and a different answer.
DIR_MODE = 0o700
FILE_MODE = 0o600

# Everything the process creates from here on, including files made by the git subprocesses and
# the WAL and shm files SQLite opens on its own, neither of which this module ever names.
UMASK = 0o077

# itertools.count rather than a generator of our own: its __next__ is atomic, and two threads
# writing the same file at once must not stage through the same temporary name.
_staging = itertools.count(1)


class BootstrapError(RuntimeError):
    """The data directory cannot be opened. One line, and the process stops — see __main__."""


@dataclass
class Bootstrap:
    """An opened data directory, and the proof that this process is the one that opened it."""

    cfg: Config
    data_dir: Path
    weekpy_path: Path
    lock_fd: int
    weekpy_sha: str
    # The commit that replaced the copy of week.py, if this process replaced it — None on the
    # ordinary start where the copy was already right. Carried here because bootstrap runs before
    # the database is open, and the audit row for it can only be written once it is; see
    # audit.record_weekpy_sync.
    weekpy_commit: str | None = None

    def lock_ok(self) -> bool:
        """Are we still holding the lock file we locked?

        Re-locking our own descriptor would always succeed and prove nothing. What can actually go
        wrong is that somebody deletes or replaces `.lock` while we run, after which our flock is
        on an unlinked inode and the next process locks a different file and starts happily. So
        the check is identity: same device, same inode.
        """
        try:
            held = os.fstat(self.lock_fd)
            here = os.stat(self.data_dir / LOCK_NAME)
        except OSError:
            return False
        return (held.st_dev, held.st_ino) == (here.st_dev, here.st_ino)

    def weekpy_matches(self) -> bool:
        """Is the copy of week.py in the data directory still the one we checked at startup?"""
        try:
            return sha256_bytes((self.data_dir / WEEKPY).read_bytes()) == self.weekpy_sha
        except OSError:
            return False

    def release(self) -> None:
        """Drop the lock. For tests and for whoever opened this; the server itself holds it until
        the process exits, which is what makes the lock mean "one process"."""
        if self.lock_fd >= 0:
            os.close(self.lock_fd)
            self.lock_fd = -1


def classify(name: str) -> tuple[str, str, str] | None:
    """`nora-2026-W32.md` -> ("nora", "2026-W32", "md"), or None if that is not a week file.

    Shape only. Whether `2026-W53` is a week that exists is week.py's question, asked by iso_span.
    """
    m = FILENAME_RE.match(name)
    return (m.group(1), m.group(2), m.group(3)) if m else None


def iso_start(iso: str) -> datetime.date:
    """`2026-W32` -> the Monday of it. ValueError for a week that does not exist.

    This is week.py's `iso_span`, first half, deliberately mirrored rather than borrowed — the same
    two lines, `WEEK_RE` and `date.fromisocalendar`, and `test_clock.py` checks the two against each
    other across a range that includes `2025-W53` and `2026-W53`.

    It is here because ORDERING a week is a fact about a filename, which is what this module is
    about, and because the lifecycle (clock.py) has to be able to order two weeks without a loaded
    copy of week.py — which is a module imported out of the data directory and is not there while
    a directory is being opened.

    The SENTENCE for a week that does not exist is never this one: everything a person reads comes
    from week.py through `errors.bad_iso`. Callers validate with `mod.iso_span` and order with this.
    """
    if not ISO_RE.match(iso or ""):
        raise ValueError(f"{iso!r} is not an ISO week: write it as YYYY-Www, e.g. 2026-W31.")
    # Fixed by ISO_RE: four digits, `-W`, two digits.
    return datetime.date.fromisocalendar(int(iso[0:4]), int(iso[6:8]), 1)


def week_files(data_dir: str | Path, who: str) -> list[tuple[str, Path]]:
    """Every file in `weeks/` whose NAME says it belongs to `who`, oldest first, as (iso, path).

    The server's `classify`, not week.py's `discover`: this decides who OWNS a file, and an owner
    must never be a guess. `discover` prefix-matches and reports anything it cannot read on the
    page, which is the right behaviour for a renderer and the wrong one for an authorisation check.

    Sorted by `(iso, filename)`, which is `discover`'s own sort, so a week that somehow has two
    files is in the same order here as it is on the page. The ISO strings are fixed width, so that
    sort is chronological — but every DECISION about older and newer is made on `iso_start` dates,
    because the day a `2026-W9` reaches this it would not be.
    """
    weeks = Path(data_dir) / "weeks"
    if not weeks.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for p in sorted(weeks.iterdir()):
        if not p.is_file():
            continue
        parsed = classify(p.name)
        if parsed is None:
            continue
        owner, iso, _suffix = parsed
        if owner == who:
            found.append((iso, p))
    found.sort(key=lambda pair: (pair[0], pair[1].name))
    return found


def week_file(data_dir: str | Path, who: str, iso: str) -> Path | None:
    """The ONE file that is `who`'s `iso`, whatever it is called, or None.

    One week is one file. A legacy import can leave `.markdown` or `.txt` behind, and — because
    nothing in a data directory is ever deleted to make room — it can leave TWO files claiming one
    week. When it has, the canonical `{who}-{iso}.md` wins and the other keeps its name and its
    place in the sequence untouched. That choice is what makes a save and a preview agree: a save
    writes the name this returns, and `weekmod.render_preview` substitutes by the canonical name.
    """
    candidates = [p for i, p in week_files(data_dir, who) if i == iso]
    if not candidates:
        return None
    canonical = f"{who}-{iso}.md"
    for p in candidates:
        if p.name == canonical:
            return p
    return candidates[0]


def bootstrap(cfg: Config) -> Bootstrap:
    """Open the data directory for this process: layout, lock, repository, copy of week.py.

    Everything here is idempotent. Running it on a directory that has been in use for a year makes
    no commit and changes nothing.
    """
    data_dir = Path(cfg.data_dir).resolve()
    # Before anything is created, so that nothing is ever briefly world-readable — not the
    # database, not a git object, not the WAL file SQLite makes without telling anybody.
    os.umask(UMASK)
    _make_layout(data_dir)

    lock_fd = _take_lock(data_dir)
    try:
        try:
            gitstore.ensure_repo(data_dir)
            weekpy_path, weekpy_sha, weekpy_commit = _sync_weekpy(data_dir)
        except gitstore.GitError as exc:
            # Everything that reaches here means the same thing to the person starting the server:
            # the directory could not be opened. It leaves as one line and exit 2, like every other
            # startup failure, instead of as a traceback out of a subprocess call.
            raise BootstrapError(
                f"git failed while opening the data directory {data_dir}: {exc}"
            ) from exc
        except OSError as exc:
            raise BootstrapError(
                f"cannot open the data directory {data_dir}: {exc.strerror or exc}."
            ) from exc
        harden(data_dir)
    except Exception:
        os.close(lock_fd)
        raise

    return Bootstrap(
        cfg=cfg,
        data_dir=data_dir,
        weekpy_path=weekpy_path,
        lock_fd=lock_fd,
        weekpy_sha=weekpy_sha,
        weekpy_commit=weekpy_commit,
    )


def atomic_write(data_dir: str | Path, relpath: str | Path, content: bytes) -> Path:
    """Write `content` to `data_dir/relpath` so that a reader sees either the old file or the new
    one, never half of either, and so that the new one survives losing power.

    Through tmp/ in the same directory tree, because os.replace is only atomic within a filesystem.
    """
    data_dir = Path(data_dir)
    target = data_dir / relpath
    target.parent.mkdir(parents=True, exist_ok=True)

    tmp_dir = data_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    staging = tmp_dir / f".write-{os.getpid()}-{next(_staging)}-{target.name}"

    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    try:
        written = 0
        while written < len(content):
            # os.write may write less than it was given — rare on a regular file, and a silently
            # truncated week is exactly the failure this function exists to prevent.
            written += os.write(fd, content[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.replace(staging, target)
    except OSError:
        staging.unlink(missing_ok=True)
        raise
    _fsync_dir(target.parent)
    return target


def create_exclusive(data_dir: str | Path, relpath: str | Path, content: bytes) -> Path:
    """`atomic_write`, except that it REFUSES a target that already exists.

    `atomic_write` ends in `os.replace`, which overwrites silently — correct for saving a draft
    over its own previous version, and the one thing a create must never do. Law 7 says a week that
    has been written is a record, so the check and the write have to be the same operation: a
    create that looked first and wrote afterwards has a gap in it, and in that gap is somebody
    else's file.

    Staged in `tmp/` and linked into place: `os.link` fails with FileExistsError if the name is
    taken, and until it succeeds no reader can see a half-written week. FileExistsError is the
    caller's signal, and it is raised with the same name whichever of the two paths detects it.
    """
    data_dir = Path(data_dir)
    target = data_dir / relpath
    target.parent.mkdir(parents=True, exist_ok=True)

    tmp_dir = data_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    staging = tmp_dir / f".create-{os.getpid()}-{next(_staging)}-{target.name}"

    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    try:
        written = 0
        while written < len(content):
            written += os.write(fd, content[written:])
        os.fsync(fd)
    finally:
        os.close(fd)

    try:
        try:
            os.link(staging, target)
        except FileExistsError:
            raise
        except OSError:
            # A filesystem with no hard links. Open the target exclusively instead and copy into
            # it: a reader can in principle catch it half-written, which is worse than the link
            # and better than not being able to create a week at all. Anything really wrong with
            # the directory raises again here, with its own errno.
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
            try:
                written = 0
                while written < len(content):
                    written += os.write(fd, content[written:])
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        staging.unlink(missing_ok=True)
    _fsync_dir(target.parent)
    return target


def staged_new_week(
    boot: Bootstrap, who: str, iso: str, sample: bool = False
) -> tuple[bytes | None, str, str, int]:
    """Run `week.py --new-week` against a SNAPSHOT of this person's older weeks, and bring the
    bytes back. Returns (content or None, stdout, stderr, returncode). Nothing touches `weeks/`.

    Why a snapshot and not the real folder: `cmd_new_week` writes its file into `ROOT/weeks/`
    itself, and the server has to decide whether to accept it — under the write lock, refusing if
    the name was taken while we were thinking — before it becomes a record. So week.py is pointed
    at a copy of the directory instead, and what comes back is bytes, not a path: the scratch
    directory is gone before this returns.

    Only files STRICTLY OLDER than `iso` go into the snapshot, and that is the whole point of R2.
    `--new-week` carries the board forward from the newest week it can see, so a backfill run in
    the real folder would carry today's board into a week that ended a month ago — work that
    nobody had done yet, written into a past week's file, which is law 1 with a date on it.

    A file whose name says a week that does not exist (`2026-W53` in a year with 52) is left out.
    It cannot be ordered against `iso`, and week.py would not read it either: `discover` reports it
    and moves on, so it contributes nothing to a carry-forward.
    """
    data_dir = boot.data_dir
    target_start = iso_start(iso)
    scratch = data_dir / "tmp" / f"new-{secrets.token_hex(6)}"
    try:
        (scratch / "weeks").mkdir(parents=True)
        shutil.copyfile(data_dir / WEEKPY, scratch / WEEKPY)
        for file_iso, path in week_files(data_dir, who):
            try:
                older = iso_start(file_iso) < target_start
            except ValueError:
                continue
            if older:
                shutil.copyfile(path, scratch / "weeks" / path.name)

        argv = [sys.executable, WEEKPY, "--new-week", who, iso] + (["--sample"] if sample else [])
        proc = subprocess.run(
            argv, cwd=scratch, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        produced = scratch / "weeks" / f"{who}-{iso}.md"
        content = produced.read_bytes() if proc.returncode == 0 and produced.is_file() else None
        return content, proc.stdout, proc.stderr, proc.returncode
    finally:
        rmtree_quiet(scratch)


def manifest(data_dir: str | Path) -> str:
    """One hash standing for the entire content of weeks/, used as the render cache key.

    Every regular file directly in weeks/ counts, including files that are not week files at all:
    the rendered page reports those as ignored, so a stray file appearing changes the page and
    must therefore change the key. Name, size and content — a rename with identical bytes is a
    different folder, because the filename is where the week comes from.
    """
    weeks = Path(data_dir) / "weeks"
    rows: list[tuple[str, int, str]] = []
    if weeks.is_dir():
        for p in sorted(weeks.iterdir()):
            if not p.is_file():
                continue
            data = p.read_bytes()
            rows.append((p.name, len(data), sha256_bytes(data)))
    rows.sort()
    h = hashlib.sha256()
    for name, size, digest in rows:
        h.update(f"{name}\0{size}\0{digest}\n".encode())
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def repo_weekpy() -> Path:
    """The week.py this server was installed next to — the source of the data directory's copy."""
    return Path(__file__).resolve().parent.parent / WEEKPY


# --- the plumbing under bootstrap ---------------------------------------------------------------


def _make_layout(data_dir: Path) -> None:
    """The directories this server needs, created if they are missing and never replaced.

    Something that is not a directory sitting on one of these names is a directory that cannot be
    opened, and it is said in those words: a data directory holds people's records and this server
    does not move or delete anything in one to make room for itself.
    """
    for rel in DIRS:
        target = data_dir / rel
        if target.exists() and not target.is_dir():
            raise BootstrapError(
                f"{target} exists and is not a directory. This server needs "
                f"{', '.join(DIRS)} as folders inside {data_dir} — move that file out of the way "
                f"yourself; nothing in a data directory is deleted to make room."
            )
        try:
            target.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
        except OSError as exc:
            raise BootstrapError(
                f"cannot create {target}, which this server needs: {exc.strerror or exc}."
            ) from exc


def harden(data_dir: Path) -> int:
    """Take every file and directory under `data_dir` private to the account that runs the server.

    Run on every start, not once, and that is the point: it repairs a directory restored from a
    backup with somebody's umask on it, a week file an operator copied in by hand, and a database
    created by an older build of this server that did not do this. A start-up cost of one `chmod`
    per file is a few tens of milliseconds on a team's whole history — cheaper than the first time
    somebody reads it who should not have.

    Modes are SET, not widened: an operator who deliberately opened a file up will find it closed
    again on the next start. That is the intended answer. If a second account needs to read the
    backups, give it the backups by copying them somewhere it can read, rather than by opening the
    directory that holds live session ids.

    Returns how many things it changed, so that a caller can say so.
    """
    changed = 0
    for path in [data_dir, *data_dir.rglob("*")]:
        try:
            mode = path.stat().st_mode
        except OSError:
            continue
        if path.is_dir():
            want = DIR_MODE
        else:
            # The owner's execute bit is KEPT, and this is not a detail. A git hook an operator
            # installed in the data directory is a file whose whole meaning is that bit; taking it
            # away would disable their hook silently, which is a change to how the system behaves
            # made by something that was only supposed to be changing who can look. This function
            # closes a door to other accounts — it does not decide what the owner may run.
            want = 0o700 if (mode & 0o100) else FILE_MODE
        try:
            # Symlinks are left exactly alone: chmod follows them, so hardening one would change
            # the mode of whatever it points at, which may be outside this directory entirely.
            if path.is_symlink():
                continue
            if (mode & 0o777) != want:
                path.chmod(want)
                changed += 1
        except OSError:
            # A file that vanished under us (a git pack being rewritten, a staging file being
            # renamed) is not a reason to refuse to start. The next start sees it.
            continue
    return changed


def _take_lock(data_dir: Path) -> int:
    lock_path = data_dir / LOCK_NAME
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, FILE_MODE)
    except OSError as exc:
        raise BootstrapError(
            f"cannot open the lock file {lock_path}: {exc.strerror or exc}. This server takes an "
            f"exclusive lock on its data directory before it does anything else."
        ) from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise BootstrapError(
            f"data dir {data_dir} is already locked ({lock_path}): another weekly-report process "
            f"is serving it, or one is still running after a failed stop. This server runs as one "
            f"process per data directory — stop the other one, do not delete the lock file."
        )
    except Exception:
        os.close(fd)
        raise
    return fd


def _sync_weekpy(data_dir: Path) -> tuple[Path, str, str | None]:
    """Copy this repository's week.py into the data directory when it differs, and commit it.

    Returns the path, the checksum, and the hash of the commit if one was made — None when there
    was nothing to record, which is every start after the first.

    The server imports the DATA-DIR copy, never this one: week.py resolves its ROOT against its own
    file location, so the copy is what makes `weeks/` mean the data directory's weeks. The copy is
    never edited, here or there — it is replaced wholesale, and the commit records which version
    the records were read with.
    """
    source = repo_weekpy()
    try:
        content = source.read_bytes()
    except OSError as exc:
        raise BootstrapError(
            f"cannot read {source}, the week.py this server copies into its data directory: "
            f"{exc.strerror or exc}"
        ) from exc

    sha = sha256_bytes(content)
    target = data_dir / WEEKPY
    try:
        same = target.is_file() and sha256_bytes(target.read_bytes()) == sha
    except OSError:
        same = False

    if not same:
        atomic_write(data_dir, WEEKPY, content)
    # Asked of git rather than assumed from `same`: somebody who edited the copy by hand gets it
    # replaced above, and the replacement is then byte-for-byte what the history already holds.
    # That is a repair, not a change, and there is nothing for the audit trail to record.
    commit = None
    if gitstore.is_dirty(data_dir, WEEKPY):
        commit = gitstore.commit(data_dir, [WEEKPY], f"weekpy: sync week.py to {sha[:12]}")
    return target, sha, commit


def _fsync_dir(path: Path) -> None:
    """A renamed file is not durable until its directory is flushed too."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError:
        pass  # some filesystems refuse fsync on a directory; the replace itself still happened
    finally:
        os.close(fd)


def rmtree_quiet(path: str | Path) -> None:
    """Remove a scratch directory under tmp/. Never raises: the caller is on a finally line."""
    shutil.rmtree(path, ignore_errors=True)
