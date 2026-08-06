"""git, run as a subprocess against the DATA directory — never against the repository this code
lives in.

The commits are the audit trail: every accepted write lands as one commit whose author is the
person who wrote it and whose committer is this server. That is why the author is passed with
`--author` rather than by setting `user.name`, and why the repo-local identity is a machine one.

Everything here takes `data_dir` explicitly and passes `-C data_dir` to git. There is no cached
"current repository" and no default, because the one mistake this module could make that nobody
would notice for a week is committing in the wrong place.
"""
from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

# Seconds any single git invocation may take. See `_git`: these run inside the process-wide write
# lock, so an unbounded one is a permanent outage rather than a slow response.
GIT_TIMEOUT = 120

GIT_USER_NAME = "weekly-server"
GIT_USER_EMAIL = "server@weekly.local"
DEFAULT_BRANCH = "main"

# Git's own convention, and what `git log --oneline` and every forge assume.
SUBJECT_MAX = 72

# How many hex characters of a hash this server ever prints. Fixed rather than left to git's
# `core.abbrev`, and the same twelve `_sync_weekpy` puts in a commit subject.
ABBREV = 12

# Everything named here is derived state: rebuilt from weeks/ and the database on demand. Keeping
# it out of the history is what lets `git log` in the data directory read as the record of what
# people wrote, rather than as a list of times the cache was rewarmed.
GITIGNORE = """\
# Written by the weekly-report server when it first opened this directory.
# Everything below is derived state, rebuilt on demand. The record is weeks/.
db/
cache/
tmp/
backups/
__pycache__/
*-weekly.html
.lock
"""


class GitError(RuntimeError):
    """A git command failed. Carries git's own stderr, because "git failed" is not actionable."""

    def __init__(self, argv: Sequence[str], returncode: int, stderr: str) -> None:
        self.argv = [str(a) for a in argv]
        self.returncode = returncode
        self.stderr = stderr.strip()
        detail = self.stderr or "(no output on stderr)"
        super().__init__(f"{' '.join(self.argv)} exited {returncode}: {detail}")


def ensure_repo(data_dir: str | Path) -> None:
    """Make `data_dir` a git repository owned by this server, idempotently.

    Safe to call on every start: an existing repository keeps its history and only has its
    identity re-asserted.
    """
    data_dir = Path(data_dir)
    if not _is_repo(data_dir):
        _git(data_dir, "init", "--quiet", "--initial-branch", DEFAULT_BRANCH)

    _git(data_dir, "config", "user.name", GIT_USER_NAME)
    _git(data_dir, "config", "user.email", GIT_USER_EMAIL)
    # Repo-local, because a user's global config is allowed to be anything and two of its settings
    # would break this repository quietly:
    #   commit.gpgsign — every commit fails on a machine with no key, mid-write;
    #   core.autocrlf  — a week file saved with CRLF would go into the index as LF, so a restore
    #                    from this history would not return the bytes the person wrote.
    _git(data_dir, "config", "commit.gpgsign", "false")
    _git(data_dir, "config", "core.autocrlf", "false")

    ignore = data_dir / ".gitignore"
    if not ignore.exists():
        ignore.write_text(GITIGNORE, encoding="utf-8")

    if head(data_dir) is None:
        commit(data_dir, [".gitignore"], "init: data dir created")


def commit(
    data_dir: str | Path,
    paths: Sequence[str | Path],
    message: str,
    author: str | None = None,
    body: str | Sequence[str] | None = None,
) -> str:
    """Stage exactly `paths` and commit them. Returns the full hash of the new commit.

    `author` is `"Display Name <username@weekly.local>"` — the person whose record this is. The
    committer stays this server, so the history says both who wrote it and what wrote it down.

    Only the named paths are staged. Nothing here ever runs `git add -A`: the data directory holds
    other people's weeks, and a write for one person must not sweep up another's half-saved file.
    """
    data_dir = Path(data_dir)
    if not paths:
        raise ValueError("commit needs at least one path; there is no implicit 'everything'.")

    subject, extra = _subject(message)
    rel = [_relative(data_dir, p) for p in paths]

    argv = ["commit", "--quiet", "-m", subject]
    for paragraph in extra + _body_lines(body):
        argv += ["-m", paragraph]
    if author:
        argv.append(f"--author={author}")

    try:
        _git(data_dir, "add", "--", *rel)
        _git(data_dir, *argv, "--", *rel)
    except GitError:
        # Staging is part of the write. See _unstage.
        _unstage(data_dir, rel)
        raise

    return _git(data_dir, "rev-parse", "HEAD").stdout.strip()


def bundle(data_dir: str | Path, out_path: str | Path) -> Path:
    """`git bundle create <out_path> --all` — the whole history as one file. Returns the path.

    A bundle is git's own archive format, and the thing about it that matters here is that it is a
    REPOSITORY: `git clone weekly-….bundle data-restored` gives back `weeks/`, `week.py` and every
    commit that ever touched one, on any machine that has git and nothing else. A tar of the
    directory would be a copy of some bytes; this is the audit trail, restorable.

    **It takes no lock of ours, and it is safe to run while a server is writing.** git's own
    locking is what it reads through: the refs are enumerated, then `pack-objects` walks the objects
    they point at, and objects are written once and never rewritten. A commit that lands halfway
    through is simply not in the bundle. What comes out is the history as it stood at one instant,
    which is what a backup is; what cannot come out is half a commit.

    `--all` and not `HEAD`: every ref there is, so a restore returns the branch this directory is
    on whatever it has been called.
    """
    data_dir = Path(data_dir)
    # Absolute, because `-C data_dir` has already moved git by the time the filename is read: a
    # relative name would be written inside the data directory rather than where the caller asked.
    out = Path(out_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    _git(data_dir, "bundle", "create", "--quiet", out, "--all")
    return out


def is_dirty(data_dir: str | Path, relpath: str | Path) -> bool:
    """Does the working tree differ from HEAD for this one path — including "not tracked at all"?

    Asked before committing something that may already be recorded. Writing a file back to exactly
    the bytes that are already in the history is not a change, and `git commit` refuses it; that
    refusal is correct for a real write and wrong for a repair, so the repair asks first.
    """
    data_dir = Path(data_dir)
    if not _is_repo(data_dir):
        return True
    proc = _git(
        data_dir, "status", "--porcelain", "--untracked-files=all", "--",
        str(_relative(data_dir, relpath)), check=False,
    )
    return bool(proc.stdout.strip())


def head(data_dir: str | Path) -> str | None:
    """The short hash of HEAD, or None if this directory has no repository or no commit yet.

    `--short=ABBREV` and not a bare `--short`: the bare form takes its length from `core.abbrev`,
    which a user's global config is allowed to set to anything, so the same commit would print at
    one length here and another on the machine next to it. This is the string an operator compares
    against `git log`, and the same length everywhere is the whole use of it.
    """
    data_dir = Path(data_dir)
    if not _is_repo(data_dir):
        return None
    proc = _git(data_dir, "rev-parse", f"--short={ABBREV}", "HEAD", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def ssh_command(key_path: str) -> str:
    """What git should run instead of plain `ssh`, for a given private key.

    `IdentitiesOnly=yes` because ssh otherwise offers every key an agent is holding before the one
    it was told to use, and a server pushing a backup should present exactly one identity — the
    deploy key for this repository and nothing else that happens to be lying around.
    """
    return f"ssh -i {key_path} -o IdentitiesOnly=yes"


def push(data_dir: str | Path, remote: str, ssh_key: str = "") -> dict[str, str]:
    """Send this data directory's history to `remote`. One way, fast-forward only.

    This is the off-machine half of a backup, and it works because the data directory has been a
    git repository since the first start: `weeks/` and `week.py` are tracked, and everything
    derived — `db/`, `cache/`, `tmp/`, `backups/` — is in its `.gitignore`. So what leaves this
    machine is the RECORD and nothing else. **No password record, no session id, no CSRF token and
    no audit table travels**, because none of those is in the repository to begin with. That is a
    property of the layout rather than a filter applied here, which is why it cannot quietly stop
    being true.

    Three things it deliberately does not do.

    * **It never fetches, pulls or merges.** The data directory is the authority; a remote is a
      copy. Reading from one and merging it in is how somebody's week gets overwritten by an older
      version of itself.
    * **It never forces.** The history here only ever grows — one commit per accepted write — so
      an ordinary push always fast-forwards. A rejection means the remote holds something this
      machine has not got, and the honest answers to that are "you pointed two servers at one
      remote" or "somebody rewrote it". Either way a human decides, not a timer at 3 a.m.
    * **It does not create the remote or hold a credential.** The URL comes from the config; the
      key comes from the environment the process runs in — an SSH deploy key with write access is
      the usual answer. Nothing secret is stored by this server or written into the repository.

    The remote is set by URL on every call rather than remembered under a name, so changing the
    config changes where the next push goes, with nothing stale left in `.git/config` to disagree
    with it.
    """
    data_dir = Path(data_dir)
    if not _is_repo(data_dir):
        raise GitError(["git", "push"], 1, f"{data_dir} is not a git repository yet")
    if not remote or remote.startswith("-"):
        raise GitError(["git", "push"], 1, f"{remote!r} is not a usable git remote")

    branch = _git(data_dir, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not branch or branch == "HEAD":
        raise GitError(["git", "push"], 1, "this repository has no branch checked out")

    # The key travels as a per-invocation `-c`, not as an environment variable and not written
    # into the repository's config. An environment variable is the version of this that breaks:
    # the operator exports it in the shell where they tested the push, and then the SERVER — which
    # is where the dashboard button runs, and the timer — has never heard of it, so the button
    # fails on a machine where the command line worked. One setting, read from the config by every
    # door. Nothing is mutated in `.git/config` either, so changing the key in the config changes
    # the next push with nothing stale left behind to disagree with it.
    opts = ["-c", f"core.sshCommand={ssh_command(ssh_key)}"] if ssh_key else []

    # `--` is not accepted by `git push`, so the guard against a URL that looks like an option is
    # the check above and the one in config.py, at startup, where somebody is watching.
    proc = _git(data_dir, *opts, "push", remote, f"{branch}:{branch}", check=False)
    if proc.returncode != 0:
        raise GitError(
            ["git", "push", remote, branch], proc.returncode,
            proc.stderr.strip() or proc.stdout.strip(),
        )
    return {"remote": remote, "branch": branch, "head": head(data_dir) or ""}


def last_modified(data_dir: str | Path, relpath: str | Path) -> str | None:
    """ISO 8601 author date of the last commit touching `relpath`, or None if it has none.

    The AUTHOR date, not the committer date: it is when the person wrote the week, which is what
    a page saying "last changed" has to mean.
    """
    data_dir = Path(data_dir)
    if not _is_repo(data_dir):
        return None
    proc = _git(
        data_dir, "log", "-1", "--format=%aI", "--", str(_relative(data_dir, relpath)), check=False
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


# --- the plumbing ------------------------------------------------------------------------------


def _is_repo(data_dir: Path) -> bool:
    """A repository OF ITS OWN, tested by the directory and not by `git rev-parse`.

    `git rev-parse` walks upwards, so a data directory sitting inside somebody's home repository
    would answer yes and every commit would land in that repository instead.
    """
    return (data_dir / ".git").exists()


def _git(data_dir: Path, *args: str | Path, check: bool = True) -> subprocess.CompletedProcess[str]:
    # Everything is stringified here rather than at the call sites: subprocess would take a Path
    # happily, and then GitError could not join the arguments into the message that says what
    # failed — a crash in the reporting instead of a report.
    argv = ["git", "-C", str(data_dir), *(str(a) for a in args)]
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            # A bound, because of WHERE this runs. `commit` is called inside DATA_LOCK, the one
            # lock every write in this process takes, so a git that never returns is not a slow
            # request — it is every future write in the server, for ever, with nothing to do but
            # kill the process. Git has several ways to sit and wait: a hook, a credential helper
            # that wants a terminal, a data directory on a stalled mount. Two minutes is far past
            # anything a commit in a directory of text files takes, and `weekfs.staged_new_week`
            # already bounds its own subprocess with the same number.
            timeout=GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(
            argv, 124,
            f"git did not finish within {GIT_TIMEOUT} seconds and was stopped. Nothing was "
            f"written. A hook, a credential prompt, or a data directory on an unresponsive "
            f"filesystem are the usual reasons.",
        ) from exc
    except FileNotFoundError as exc:
        # No git on PATH at all. Worth its own sentence rather than a raised OSError with a
        # traceback: the history in the data directory IS the audit trail, so a machine without
        # git cannot run this server, and the operator has to be told that and not shown a stack.
        raise GitError(
            argv, 127,
            "git is not installed, or it is not on this process's PATH. The data directory's git "
            "history is this system's audit trail, so the server does not run without it.",
        ) from exc
    except OSError as exc:
        raise GitError(argv, 126, f"cannot run git: {exc.strerror or exc}") from exc
    if check and proc.returncode != 0:
        # "nothing to commit" is reported on stdout, so a stderr-only error loses the reason.
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise GitError(argv, proc.returncode, detail)
    return proc


def _unstage(data_dir: Path, rel: Sequence[Path]) -> None:
    """Put the index back for exactly these paths, after a commit that did not happen.

    `git add` can succeed and `git commit` still fail — a hook, a full disk, a repository somebody
    broke — and the staged copies would then sit in the index for ever. The caller has already
    removed the files again by that point, so `git status` in the data directory would report four
    week files as added and then deleted, in the one repository whose history is this system's
    audit trail. Law 4 of the extension says a write that did not commit is rolled back, and what
    was staged is part of what the write did.

    Only the paths this call staged, and never a bare `git reset`: another write's staged work is
    not ours to throw away.

    `check=False` throughout, because we are already on the failure path. The caller's GitError
    names the thing that actually went wrong and a second failure here must not replace it.
    """
    if not rel:
        return
    if head(data_dir) is None:
        # No commit yet, so there is no state to reset these paths TO — the index entries are all
        # there is. `--ignore-unmatch` because a path `git add` never reached is not in the index,
        # and that is not an error here.
        _git(
            data_dir, "rm", "--cached", "--quiet", "--force", "--ignore-unmatch", "--", *rel,
            check=False,
        )
    else:
        _git(data_dir, "reset", "--quiet", "HEAD", "--", *rel, check=False)


def _relative(data_dir: Path, path: str | Path) -> Path:
    """Paths are given relative to the data directory; an absolute one must be inside it."""
    p = Path(path)
    if not p.is_absolute():
        return p
    try:
        return p.resolve().relative_to(data_dir.resolve())
    except ValueError:
        raise ValueError(f"{p} is outside the data directory {data_dir}; refusing to commit it.")


def _subject(message: str) -> tuple[str, list[str]]:
    """One line, at most SUBJECT_MAX characters. A longer one is cut, never dropped: the full text
    becomes the first paragraph of the body, so nothing that was said is lost."""
    subject = " ".join(str(message).split())
    if not subject:
        raise ValueError("a commit needs a message.")
    if len(subject) <= SUBJECT_MAX:
        return subject, []
    return subject[: SUBJECT_MAX - 1] + "…", [subject]


def _body_lines(body: str | Sequence[str] | None) -> list[str]:
    if body is None:
        return []
    if isinstance(body, str):
        return [body] if body.strip() else []
    text = "\n".join(str(line) for line in body)
    return [text] if text.strip() else []
