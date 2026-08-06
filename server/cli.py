"""`python -m server.cli` — the operations that happen at a terminal, not in a browser.

Eight commands: make the first manager, add a colleague, deactivate and reactivate one, reset a
password, mint an API token, bring an existing folder of week files under the server, and take a
backup. Everything else this system does belongs to somebody with a session, and putting it here
would be a way around the audit trail rather than a convenience.

**There is no acting user.** Whoever can run this has the machine, the config file and the data
directory; asking them to sign in first would be theatre. So every row these commands write into
the audit table says `via='cli'` and `actor_name='cli'`, and that is the honest record of what
happened: something with shell access did this. A change made in the web UI names a person.

**The flock is taken only by the command that writes into `weeks/`.** `import-weeks` puts bytes
there and makes a git commit, so it opens the data directory the way the server does and dies on
the lock if a server is running — one process writes that directory, ever (law 5). The
database-only commands take no flock and are meant to be run against a live server: they wait
politely on SQLite's own lock and are done in a millisecond. `backup` takes none either, and that
one is deliberate rather than merely harmless — see `cmd_backup`: it writes only into `backups/`,
it is what a nightly timer runs against a server that is up, and both halves of it are safe to take
while somebody is saving a week.

**The account operations are `services.py`'s, not this file's.** Creating, deactivating,
reactivating and resetting a password all go through the same functions the manager's Users page
calls, so a rule — the username grammar, the taken name, the last active manager — is decided once
and says the same thing at a terminal and in a browser. What stays here is what is genuinely the
CLI's: the printed line, the exit code, and the prompt for a password. Those functions take a
connection and an actor rather than a `Ctx` and a `Principal`, because this program has neither: a
database-only command opens no data directory (see above) and there is nobody signed in.

Every failure leaves as ONE line on stderr and exit 2. No tracebacks: an operator at a terminal
being shown a stack from inside `subprocess` has been told nothing. The one place with more than
one line of output is `import-weeks`, whose per-file refusals go to STDOUT as part of its report —
so `stderr` stays exactly "empty, or the single sentence that says why this failed".
"""
from __future__ import annotations

import argparse
import getpass
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

from . import audit, auth, db, errors, gitstore, services, weekfs
from .config import PROG, Config, load_config

# The suffixes a week file can have. week.py's own SUFFIXES and the tail of weekfs.FILENAME_RE say
# the same thing; the authority for whether one particular name is a week file is `classify`, and
# this tuple only decides which files are worth showing to it.
IMPORT_SUFFIXES = (".md", ".markdown", ".txt")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help(sys.stderr)
        return 2

    cfg = load_config(getattr(args, "config", None))
    try:
        return args.func(args, cfg)
    except db.DbError as exc:
        die(str(exc))
    except weekfs.BootstrapError as exc:
        die(str(exc))
    except gitstore.GitError as exc:
        die(f"git failed: {exc}")
    except sqlite3.OperationalError as exc:
        # Almost always "database is locked": somebody is holding a write transaction for longer
        # than busy_timeout, which on this system means something is wrong rather than busy.
        die(f"the database could not be written: {exc}")
    except KeyboardInterrupt:
        die("interrupted; nothing was changed.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m server.cli",
        description="Administer a weekly-report data directory.",
    )
    parser.add_argument(
        "--config", metavar="PATH", default=None,
        help="TOML config file (default: $WEEKLY_CONFIG, then environment variables and defaults)",
    )
    # Accepted after the subcommand too, because that is where a hand reaches for it. SUPPRESS so
    # that leaving it off the subcommand does not overwrite one given before it with None.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", metavar="PATH", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    sub = parser.add_subparsers(dest="cmd", metavar="<command>")

    p = sub.add_parser(
        "init-admin", parents=[common],
        help="create the first account, a manager. Refuses if any account exists.",
    )
    p.add_argument("username")
    p.add_argument("--display-name", default="", help="the name people see; defaults to the username")
    p.add_argument("--password", default=None,
                   help="VISIBLE in the process list and shell history; prefer --password-stdin")
    p.add_argument("--password-stdin", action="store_true",
                   help="read the password from the first line of standard input")
    p.set_defaults(func=cmd_init_admin)

    p = sub.add_parser("add-user", parents=[common], help="create an account")
    p.add_argument("username")
    p.add_argument("--role", choices=auth.ROLES, default="reporter")
    p.add_argument("--display-name", default="")
    p.add_argument("--password", default=None,
                   help="VISIBLE in the process list and shell history; prefer --password-stdin")
    p.add_argument("--password-stdin", action="store_true",
                   help="read the password from the first line of standard input")
    p.set_defaults(func=cmd_add_user)

    p = sub.add_parser(
        "deactivate", parents=[common],
        help="stop an account signing in. The person's weeks stay exactly where they are.",
    )
    p.add_argument("username")
    p.set_defaults(func=cmd_deactivate)

    p = sub.add_parser("reactivate", parents=[common], help="let a deactivated account sign in again")
    p.add_argument("username")
    p.set_defaults(func=cmd_reactivate)

    p = sub.add_parser(
        "reset-password", parents=[common],
        help="set a new password and end every session that account has open",
    )
    p.add_argument("username")
    p.add_argument("--password", default=None,
                   help="VISIBLE in the process list and shell history; prefer --password-stdin")
    p.add_argument("--password-stdin", action="store_true",
                   help="read the password from the first line of standard input")
    p.set_defaults(func=cmd_reset_password)

    p = sub.add_parser(
        "mint-token", parents=[common],
        help="create an API token for an account and print it ONCE",
    )
    p.add_argument("username")
    p.add_argument("name", help="what this token is for, e.g. laptop, ci, the assistant")
    p.set_defaults(func=cmd_mint_token)

    p = sub.add_parser(
        "import-weeks", parents=[common],
        help="copy an existing folder of week files into the data directory, byte for byte",
    )
    p.add_argument("--user", required=True, metavar="USERNAME")
    p.add_argument("--from", dest="source", required=True, metavar="DIR")
    p.set_defaults(func=cmd_import_weeks)

    p = sub.add_parser(
        "backup", parents=[common],
        help="write a git bundle of the history and a copy of the database into backups/",
    )
    p.add_argument(
        "--push", action="store_true",
        help="also push weeks/ to the configured backup remote (a copy that survives this machine)",
    )
    p.set_defaults(func=cmd_backup)

    return parser


# --- accounts ---------------------------------------------------------------------------------------


def cmd_init_admin(args: argparse.Namespace, cfg: Config) -> int:
    """The first account on a new instance, and the only one that can be made with nobody to
    authorise it. Everything after this is done by a manager."""
    conn = db.connect(cfg.data_dir)
    if auth.any_user_exists(conn):
        die(
            "this instance already has accounts, and init-admin makes the FIRST one. Use "
            "`add-user` to add another, or `reset-password` if you have lost the manager's."
        )
    name = valid_username(args.username)
    password = ask_password(args.password, f"a password for {name}", stdin=args.password_stdin)

    # `first` goes in the audit detail because it is a fact about this instance that nothing else
    # records: there is exactly one account that was made with nobody to authorise it.
    create(conn, name, password, "manager", args.display_name, detail={"first": True})
    print(f"created manager {name} — sign in at {cfg.base_url}/login")
    return 0


def cmd_add_user(args: argparse.Namespace, cfg: Config) -> int:
    conn = db.connect(cfg.data_dir)
    name = valid_username(args.username)
    password = ask_password(args.password, f"a password for {name}", stdin=args.password_stdin)

    create(conn, name, password, args.role, args.display_name)
    print(f"created {args.role} {name} — their weeks will be weeks/{name}-YYYY-Www.md")
    return 0


def cmd_deactivate(args: argparse.Namespace, cfg: Config) -> int:
    conn = db.connect(cfg.data_dir)
    user = must_find(conn, args.username)
    account(services.account_set_active, conn, str(user["username"]), False)
    print(
        f"deactivated {user['username']} — sessions ended, weeks untouched. "
        f"Nothing in weeks/ is ever removed."
    )
    return 0


def cmd_reactivate(args: argparse.Namespace, cfg: Config) -> int:
    conn = db.connect(cfg.data_dir)
    user = must_find(conn, args.username)
    account(services.account_set_active, conn, str(user["username"]), True)
    print(f"reactivated {user['username']} — they can sign in again with the same password")
    return 0


def cmd_reset_password(args: argparse.Namespace, cfg: Config) -> int:
    conn = db.connect(cfg.data_dir)
    user = must_find(conn, args.username)
    password = ask_password(args.password, f"a new password for {user['username']}", stdin=args.password_stdin)
    account(services.account_reset_password, conn, str(user["username"]), password)
    print(f"password reset for {user['username']} — every session that account had open is closed")
    return 0


def cmd_mint_token(args: argparse.Namespace, cfg: Config) -> int:
    """An API token for one account, printed once and never recoverable.

    Stored as its SHA-256, so this line is the only time the secret exists anywhere outside the
    holder's hands. Losing it means minting another one, which is why the name is required: a
    person with four tokens has to be able to say which of them to revoke.

    It is at a terminal because there is no page yet that could make one, and because the first
    token on a new instance has to come from somewhere that is not itself an API call.
    """
    conn = db.connect(cfg.data_dir)
    user = must_find(conn, args.username)
    if not user["is_active"]:
        die(f"{user['username']} is deactivated; a token for them could not be used. "
            f"Reactivate the account first.")
    name = " ".join(str(args.name).split())
    if not name:
        die("a token needs a name — it is how you tell two of them apart when revoking one.")

    secret, token_id = auth.create_token(conn, int(user["id"]), name)
    audit.record(
        conn, "cli", audit.VIA_CLI, audit.TOKEN_CREATE, subject=str(user["username"]),
        detail={"token_id": token_id, "name": name},
    )
    print(f"token for {user['username']} ({name}) — shown once, not stored anywhere you can read:")
    print(secret)
    print(f"use it as: Authorization: Bearer {auth.TOKEN_PREFIX}…")
    return 0


# --- import ---------------------------------------------------------------------------------------


def cmd_import_weeks(args: argparse.Namespace, cfg: Config) -> int:
    """Copy a folder of week files into `weeks/`, byte for byte, as one commit.

    What this does NOT do is as important as what it does. It does not read the files, does not
    check that a week parses, does not repair a name, and does not overwrite anything. A file whose
    name says a week that does not exist is copied and week.py reports it on the page, loudly and
    for ever, until a human decides what it should be — which is the only place that decision
    belongs.

    Per-file refusals are printed on stdout as part of the report and counted in the summary. The
    command fails, as one line on stderr, only when nothing at all was imported.
    """
    source = Path(args.source).expanduser()
    if not source.is_dir():
        die(f"--from {source} is not a directory.")

    conn = db.connect(cfg.data_dir)
    user = must_find(conn, args.user)
    name = str(user["username"])
    if not user["is_active"]:
        die(f"{name} is deactivated. Reactivate the account before importing their weeks.")

    # This one writes into weeks/ and commits, so it takes the data directory the way the server
    # does: one writer, ever. A running server holds this lock and this fails with its message.
    boot = weekfs.bootstrap(cfg)
    try:
        audit.record_weekpy_sync(conn, boot, by="cli")
        return _import(conn, boot, user, name, source)
    finally:
        boot.release()


def _import(
    conn: sqlite3.Connection,
    boot: weekfs.Bootstrap,
    user: sqlite3.Row,
    name: str,
    source: Path,
) -> int:
    candidates = sorted(
        p for p in source.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in IMPORT_SUFFIXES
    )
    if not candidates:
        die(f"nothing to import from {source}: no .md, .markdown or .txt files in it.")

    weeks_dir = boot.data_dir / "weeks"
    taken: list[tuple[str, str]] = []   # (filename, iso)
    refused = 0

    for path in candidates:
        # Before the name is even looked at. A symlink in the source directory is not a week file
        # that happens to live elsewhere — it is an instruction to copy whatever it points at, and
        # `read_bytes()` would follow it without a word. Somebody who can write the folder an
        # operator is about to import (an export directory, a share, /tmp) could plant
        # `alex-2026-W30.md -> /etc/shadow`, and the import would put that in `weeks/`, commit it,
        # and serve it through the API to everyone who may read alex's weeks.
        if path.is_symlink():
            refuse(
                f"{path.name}: it is a symbolic link, and nothing here follows one. Copy the file "
                f"it points at into {source} yourself if that is what you meant to import."
            )
            refused += 1
            continue
        parsed = weekfs.classify(path.name)
        if parsed is None:
            refuse(f"{path.name}: not a week filename. A week file is <who>-YYYY-Www.md.")
            refused += 1
            continue
        who, iso, _suffix = parsed
        if who != name:
            # Deliberately says nothing about whether a user called `who` exists. Anybody who can
            # run this can look in the database, but a refusal that answers a question it was not
            # asked is how a message becomes an oracle.
            refuse(
                f"{path.name}: it is not one of {name}'s files — the name says it belongs to "
                f"someone else. Import it with --user for its own owner."
            )
            refused += 1
            continue
        if (weeks_dir / path.name).exists():
            refuse(
                f"{path.name}: weeks/{path.name} already exists. A week that has been written is "
                f"a record — nothing here overwrites one."
            )
            refused += 1
            continue
        taken.append((path.name, iso))

    if not taken:
        die(f"nothing imported from {source}: all {refused} file(s) were refused; see above.")

    written: list[Path] = []
    try:
        for filename, _iso in taken:
            written.append(
                weekfs.atomic_write(boot.data_dir, Path("weeks") / filename,
                                    (source / filename).read_bytes())
            )
        subject = f"import: {len(taken)} file{'' if len(taken) == 1 else 's'} for {name}"
        body = [filename for filename, _ in taken] + ["", f"imported from {source} by server.cli"]
        commit = gitstore.commit(
            boot.data_dir,
            [Path("weeks") / filename for filename, _ in taken],
            subject,
            author=f"{user['display_name'] or name} <{name}@weekly.local>",
            body=body,
        )
    except Exception:
        # Law 4 of the extension: a write that did not commit is rolled back. Only the exact
        # files this run created, and only because they are not a record until the commit that
        # makes them one — nothing that was in the directory before is touched.
        for path in written:
            path.unlink(missing_ok=True)
        raise

    isos = sorted(iso for _, iso in taken)
    span = f"{isos[0]} -> {isos[-1]}" if len(isos) > 1 else isos[0]
    audit.record(
        conn, "cli", audit.VIA_CLI, audit.IMPORT, subject=name,
        detail={"files": [f for f, _ in taken], "source": str(source), "refused": refused},
        git_commit=commit,
    )
    print(
        f"imported {len(taken)} file{'' if len(taken) == 1 else 's'} for {name} — {span}, "
        f"commit {commit[:gitstore.ABBREV]}, "
        f"{refused} refused"
    )
    return 0


# --- backup -----------------------------------------------------------------------------------------


def cmd_backup(args: argparse.Namespace, cfg: Config) -> int:
    """Both halves of a backup into `backups/`, while the server carries on serving.

    **This takes NO flock, and that is the point of it.** It is the command a systemd timer runs at
    night on a machine whose server is up, so a lock would mean either a failed unit every day or a
    server that has to be stopped to be backed up — and a red unit nobody can act on teaches
    everybody to ignore red units. Neither half needs the lock: `git bundle` reads through git's own
    locking, and SQLite's online backup is WAL-safe over a connection of its own. The reasoning is
    written out in full above `services.take_backup`, which both this and `POST /api/admin/backup`
    call — and the stamp on the two filenames is the REAL clock, because a backup is an operation
    and not a render.

    One line, because a backup that succeeded is one fact: two filenames, two sizes and the commit
    the bundle ends at.
    """
    conn = db.connect(cfg.data_dir)
    try:
        made = services.take_backup(conn, cfg.data_dir, "cli", audit.VIA_CLI)
    except errors.WrError as exc:
        die(str(exc))
    print(
        f"wrote {made['dir']}/{made['bundle']} ({made['bundle_bytes']} bytes) and "
        f"{made['dir']}/{made['db']} ({made['db_bytes']} bytes) — git head {made['git_head']}"
    )
    if not args.push:
        return 0

    # The local half has already happened and is already reported, whatever comes next. The two
    # lines are printed separately for exactly that reason: a push that fails must not read as a
    # backup that did not happen, and a backup that only landed on this machine must not read as
    # one that left it.
    if not cfg.backup_remote:
        die(
            "--push was given but no backup remote is configured: set [backup] remote in the "
            "config file or WEEKLY_BACKUP_REMOTE in the environment. The local backup above was "
            "written."
        )
    try:
        sent = services.push_backup(
            conn, cfg.data_dir, cfg.backup_remote, "cli", audit.VIA_CLI,
            ssh_key=cfg.backup_ssh_key,
        )
    except gitstore.GitError as exc:
        # Exit 2, so a timer goes red. An off-machine backup that silently did not happen is the
        # backup somebody finds out about on the day they need it.
        die(f"the local backup was written, but the push failed: {exc}")
    print(f"pushed {sent['branch']} to {sent['remote']} — git head {sent['head']}")
    return 0


# --- the plumbing --------------------------------------------------------------------------------


def die(message: str) -> NoReturn:
    """One line on stderr, exit 2. Every CLI failure ends here.

    The whitespace is collapsed here rather than at the call sites, and that is not tidiness: git
    reports its refusals over several lines with hints under them, and a caller that passed one
    through would break the contract this function exists to keep. One place enforces it, so no
    message can be the exception.
    """
    print(f"{PROG}: {' '.join(str(message).split())}", file=sys.stderr, flush=True)
    raise SystemExit(2)


def refuse(message: str) -> None:
    """One file that will not be imported, on stdout, as part of the report."""
    print(f"refused {message}")


def valid_username(name: str) -> str:
    """The name, or one line saying which rule it broke — the character set or the length.

    Asked here, before the password prompt, so a mistyped name is refused without anybody being
    made to type a password twice for an account that was never going to exist.
    `services.account_create` asks the same question again with the same sentence; this is not a
    second rule, it is the same one asked earlier. The wording is `errors.bad_username`.
    """
    try:
        return auth.check_username(name)
    except auth.AuthError:
        die(str(errors.bad_username(name)))


def must_find(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    """The account, or the CLI's own sentence for a name that has none.

    Deliberately not `errors.unknown_who`, which names the web UI: somebody at a terminal wants the
    command that fixes it, and they have one.
    """
    user = auth.user_by_name(conn, name)
    if user is None:
        die(f'no user named "{name}". Create one with: python -m server.cli add-user {name}')
    return user


def create(
    conn: sqlite3.Connection,
    name: str,
    password: str,
    role: str,
    display_name: str,
    detail: dict | None = None,
) -> dict:
    """Create the account through `services`, or say in one line why not.

    `created_by` is None from here, always: the CLI has no acting user, and a foreign key pointing
    at whichever manager happened to exist would be a claim about who did this that nobody made.
    """
    return account(
        services.account_create, conn, name,
        role=role, display_name=display_name, password=password, created_by=None, detail=detail,
    )


def account(
    operation: Callable[..., dict],
    conn: sqlite3.Connection,
    name: str,
    *rest: Any,
    **kwargs: Any,
) -> dict:
    """Run one `services.account_*` operation as the CLI: actor `cli`, via `cli`, refusals as lines.

    Every refusal those functions make is a `WrError` whose text is the sentence in errors.py, and
    at a terminal a sentence is one line and exit 2 — which is what `die` is. Nothing is reworded
    on the way: a manager clicking the same button reads the same words on the page.
    """
    try:
        return operation(conn, "cli", audit.VIA_CLI, name, *rest, **kwargs)
    except errors.WrError as exc:
        die(str(exc))


def ask_password(given: str | None, what: str, stdin: bool = False) -> str:
    """`--password-stdin`, then `--password`, otherwise ask twice and check they match.

    **`--password-stdin` is the one to use in a script.** A password passed as `--password` is an
    argument, and arguments are public: they are in `/proc/<pid>/cmdline`, which every account on
    the machine can read for as long as the process runs, in `ps` output, in the shell's history
    file, and in `docker inspect` for a container started with one. That is a real exposure and
    not a theoretical one — the deployment script used to do exactly this, and reading it back is
    how it was found.

    `--password` is kept, because tests use it and because an operator's own machine is their
    decision to make. It is documented as what it is.
    """
    if stdin:
        if given is not None:
            die("pass --password or --password-stdin, not both.")
        # One line, and the newline a shell's `echo` adds is not part of the password. Anything
        # after the first line is ignored rather than silently concatenated.
        typed = sys.stdin.readline().rstrip("\n").rstrip("\r")
        if not typed:
            die("nothing arrived on stdin; no password set.")
        return typed
    if given is not None:
        if not given:
            die("--password cannot be empty.")
        return given
    if not sys.stdin.isatty():
        die("no password given and no terminal to ask at. Pass --password-stdin.")
    first = getpass.getpass(f"Choose {what}: ")
    if not first:
        die("nothing typed; no password set.")
    second = getpass.getpass("Type it again: ")
    if first != second:
        die("the two passwords are not the same; nothing was changed.")
    return first


if __name__ == "__main__":
    raise SystemExit(main())
