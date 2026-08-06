# weekly-report server — operator's runbook

The team server around `week.py`. It reads its configuration, refuses to start on a bad one, opens
and locks its data directory, keeps a database of accounts and an audit trail, serves a **JSON
API**, serves the **reporter's web UI** — sign in, read your report, write this week, validate it,
preview it, search the weeks you may read, take the whole history away as a zip — and serves the
**manager's five pages**: the team dashboard, one week across everybody by domain, accounts, grants
and the audit log. It also speaks **MCP** on `/mcp`, on the same port and with the same
tokens, so an AI assistant works the same records through the same rules — see
[Connecting an AI agent](#connecting-an-ai-agent). Every accepted write is committed to the data
directory's git history under the writer's own name. Accounts are made on the Users page or at a
terminal with `python -m server.cli`; API tokens are minted from your own page; and
[one command](#backups) puts the history and the database in `backups/` on a timer, without
stopping anything.

`week.py` at the top of this repo is unchanged and still works exactly as it did, with no
dependencies and no server. Nothing here is required to use it.

## Install

**Two ways, and you pick one.** Both give you the same server; they differ only in where it lives.

| | Script | What you end up with |
| --- | --- | --- |
| **On the machine** | `server/deploy/setup.sh` | a Python virtualenv under `server/.venv`, a config file, and a data directory. No Docker anywhere. |
| **In Docker** | `server/deploy/deploy-docker.sh --admin <name>` | an image built here (the whole test suite runs inside the build), a container, and your data directory bind-mounted into it. |

Run one or the other, never both on one machine: the data directory is flock-guarded, so whichever
server starts second refuses to start. Each script says which of the two it is when you run it.

### On the machine

**The short way**, on a machine that has just cloned this repository:

```sh
server/deploy/setup.sh
```

It builds the virtual environment, asks for the handful of things it cannot know — data directory,
timezone, the address colleagues will type — writes the config file, offers to set up
[backups to a git repository of your own](#getting-the-backup-off-this-machine) (making a deploy
key and testing the remote), and creates the first manager account, printing its password once.
That account makes every other account, in the browser. Run it again any time; it never overwrites
a config without asking and does nothing to an instance that already has accounts. `--help` lists
the flags, and `--no-input` makes it non-interactive for a provisioning script.

For Docker instead, see [Or run it in Docker](#or-run-it-in-docker).

The rest of this section is what `setup.sh` does, for doing it by hand.

Python 3.14, and [uv](https://docs.astral.sh/uv/) for the venv — this machine has no working
`python3 -m venv` and no system `pip`, so `uv venv --seed` (which brings its own pip) is the way
in. Run these from the repository root:

```sh
uv venv --seed --python /usr/bin/python3.14 server/.venv
uv pip install --python server/.venv/bin/python -r server/requirements.txt
```

Add the test tools if you are going to work on it:

```sh
uv pip install --python server/.venv/bin/python -r server/requirements-dev.txt
server/.venv/bin/python -m pytest server/tests
```

**Run the tests from the repository root, not from inside `server/`.** `server/mcp/` is a package
named `mcp`, and a working directory of `server/` puts it on `sys.path` where it shadows the MCP
SDK of the same name. It fails with one sentence saying exactly that, but the sentence is easier to
avoid than to read.

`requirements.txt` pins the five direct runtime dependencies exactly; the resolver pins
everything under them.

## Configure

Copy `config.example.toml` — it documents every key — and edit it:

```sh
sudo cp server/config.example.toml /etc/weekly-report.toml
sudo $EDITOR /etc/weekly-report.toml
```

Order of precedence, highest first: **environment variable → config file → built-in default**.
The config file is whatever `--config PATH` names, or `$WEEKLY_CONFIG` if you do not pass one.
Running with no config file at all is legal, as long as the data directory comes from the
environment.

| Setting | TOML | Environment | Default |
| --- | --- | --- | --- |
| Listen address | `[server] bind` | `WEEKLY_BIND` | `127.0.0.1` |
| Listen port | `[server] port` | `WEEKLY_PORT` | `8383` |
| Public address | `[server] base_url` | `WEEKLY_BASE_URL` | `http://<bind>:<port>` |
| MCP host allow-list | `[server] allowed_hosts` | `WEEKLY_ALLOWED_HOSTS` | derived — see below |
| Data directory | `[data] dir` | `WEEKLY_DATA_DIR` | **required, none** |
| Timezone | `[time] timezone` | `WEEKLY_TIMEZONE` | `UTC` |
| Session lifetime, hours | `[auth] session_ttl_hours` | `WEEKLY_SESSION_TTL_HOURS` | `168` |
| Max draft size, bytes | `[limits] max_draft_bytes` | `WEEKLY_MAX_DRAFT_BYTES` | `262144` |

Four of those deserve more than a table row:

- **`[data] dir` has no default and never will.** Everything the server owns lives under it, and
  guessing where a team's records live is the one mistake that would be quietly destructive. The
  server refuses to start until somebody says. It creates the directory if it is missing.
- **`[time] timezone` decides which ISO week a report belongs to.** Set it to the timezone the
  team works in, not the server's. The `UTC` default is a stated convention, not a guess about
  you: left alone in Hanoi it will file a Monday-morning submission into the previous week.
- **`[server] base_url` is what colleagues will actually type**, and it stops being right the
  moment you bind `0.0.0.0`. Links people receive are built from it, including the `html_url` the
  MCP tools hand an assistant.
- **`[server] allowed_hosts` is the MCP endpoint's guest list, and nothing else reads it.** The MCP
  transport carries DNS-rebinding protection: a `POST /mcp` whose `Host:` header is not on the
  list is refused **421** before a single tool runs. Left unset, the list is derived from what the
  server already knows —

  ```
  <bind>:<port>, <bind>, the host[:port] out of base_url, localhost:<port>, 127.0.0.1:<port>
  ```

  — which covers the normal case. Write it out by hand when this server is reached under a name
  none of those cover: a reverse proxy, a DNS alias, a second interface. In the environment it is
  comma-separated (`WEEKLY_ALLOWED_HOSTS=weekly.lan,weekly.lan:8383`); in the file it is a TOML
  array. If an agent reports a 421 and a token that works in a browser, this is the setting.

### Bad configuration stops the server

By design, and at startup rather than in the middle of somebody's week. Each of these prints one
line on stderr and exits **2**:

- no data directory configured at all;
- a data directory that is missing and cannot be created, is not a directory, or is not writable
  by the service user (tested by creating and deleting a dotfile, because the mode bits lie on a
  read-only mount and on a full disk);
- a timezone `zoneinfo` cannot load — check the system `tzdata` package;
- a port outside 1–65535, a session lifetime under 1 hour, a draft limit under 1 byte, or any of
  those written as something that is not a whole number;
- a config file that is missing, unreadable, or not valid TOML.

The message names the setting and where the value came from — `from $WEEKLY_PORT`, the file, or
the built-in default — so you know which place to go and fix.

## Run it by hand

From the repository root (the directory that *contains* `server/`, because `python -m server`
finds the package on the working directory):

```sh
server/.venv/bin/python -m server --config /etc/weekly-report.toml
```

Or with no file at all, which is how you try it on a laptop:

```sh
WEEKLY_DATA_DIR=/tmp/weekly-data WEEKLY_TIMEZONE=Asia/Ho_Chi_Minh \
  server/.venv/bin/python -m server
```

It prints one line and then serves:

```
serving on http://127.0.0.1:8383 (data: /tmp/weekly-data)
```

**One process, no `--workers` flag, and that is deliberate.** The write locking this system does
coordinates writers inside a single process image; a second worker would hold its own lock, believe
it was alone, and let two people write the same week file at once. Scaling past one process means
moving the locking out of the process first, not adding the flag back.

## Stopping it

There is one process and it holds one lock, so stopping it is stopping that process — and it is
always safe to do. A write is an atomic rename followed by a commit: whatever was in flight either
finished and is a record, or did not happen and left nothing behind. Nothing needs draining first.

| How you started it | How you stop it |
| --- | --- |
| `python -m server` in a terminal | **Ctrl-C**. uvicorn shuts down, the MCP session manager exits with the app's lifespan, and the flock is released with the process. |
| `weekly-report.service` | `sudo systemctl stop weekly-report` — and `restart`, `status`, `journalctl -u weekly-report -f` for the rest. |
| `deploy/deploy-docker.sh` | `docker stop weekly-report`, `docker start weekly-report`, `docker logs -f weekly-report`. The data directory is a bind mount, so the container is disposable and stopping it loses nothing. |

**The MCP endpoint has no separate lifecycle.** It is mounted into this application on the same
port with the same tokens, its session manager is entered by the app's own lifespan, and it goes
down when the app does. There is nothing to start, stop or restart on its own; `/healthz` reports
`"mcp": true` when it came up.

If a server was killed rather than stopped — `kill -9`, a power cut — the next one starts anyway.
The lock is an `flock` held by a process, so it dies with it; `.lock` staying behind on disk is
normal and it must not be deleted. A start that refuses with *"already locked"* means a server
really is still running: find it (`systemctl status`, `docker ps`, `pgrep -af "python -m server"`)
and stop that one. Deleting the lock file to get past the message lets a second server write the
same directory, which is the one thing the lock exists to prevent.

## The data directory

Opened at startup, before the port is bound. Starting on an empty directory is normal — that is
what a new team has on day one — and leaves this:

```
weeks/            the record: one Markdown file per person per week
week.py           a copy of the tool, verified by checksum on every start
db/weekly.sqlite3 accounts, sessions, tokens, grants, reopens, audit
cache/  tmp/  backups/          derived state, all of it rebuildable
.gitignore  .git  .lock
```

Four things it does that are worth knowing before they surprise you:

- **Everything in it is made private to the user the server runs as, on every start.** Directories
  `700`, files `600`, and the modes are *set* rather than widened — a directory restored from a
  backup with somebody else's umask on it is closed again on the next start. This is not the same
  question as the plain-HTTP one: that is about who can reach the port, this is about who else has
  a shell on the machine. The database holds scrypt password records, every live session id and
  the CSRF token beside it, and **a session id is a bearer credential** — read it and you are that
  person until it expires. The owner's execute bit is kept, so a git hook you installed still runs.

  The consequence to plan for: **a second account cannot read this directory**, so a backup agent
  that used to `tar` it will stop working. Copy `backups/` out as the server's own user instead
  (see [Backups](#backups)), which is the supported path and is what the timer already does.


- **It is a git repository, and the commits are the audit trail.** The server commits as
  `weekly-server <server@weekly.local>`; once people are writing weeks, the *author* of each
  commit is the person whose week it is and the committer stays the server. Only `weeks/`,
  `week.py` and `.gitignore` are tracked — everything derived is ignored, so `git log` reads as
  the record of what people wrote rather than a list of times a cache was rewarmed.
- **`week.py` is copied in and never edited, there or in the repository.** The server imports the
  copy, because `week.py` anchors itself to its own location and the copy is what makes `weeks/`
  mean *this* directory's weeks. A differing or missing copy is replaced wholesale and committed;
  an identical one is left alone and makes no commit. (One consequence: a data directory must not
  be *named* `tools`, which `week.py` reads as "my root is one level up". The server refuses to
  start rather than read the wrong folder.)
- **It is locked with `flock` for the lifetime of the process.** A second server on the same data
  directory prints one line and exits **2** without touching the port:

  ```
  weekly-report: data dir /var/lib/weekly-report is already locked (…/.lock): another
  weekly-report process is serving it, or one is still running after a failed stop. …
  ```

  Stop the other one. Do not delete the lock file: deleting it lets a second server in while the
  first is still writing, which is the one thing the lock exists to prevent. `/healthz` reports
  `flock_held: false` if it goes missing under a running server.

### The database is not the record

`weeks/` is the record and the git history is the audit trail of what people wrote.
`db/weekly.sqlite3` holds accounts, sessions, API tokens, view grants, reopens and a log of what
the server did. Losing it costs the team its passwords and its grants — **not one line of anybody's
report**. Every page this server renders comes from the files.

Two things it does that are worth knowing:

- **The audit table is append-only, and the database enforces it.** `DELETE` is refused by a
  trigger, and so is every `UPDATE` except one: filling in a git commit hash on a row that does not
  have one yet. Somebody who opens the file with `sqlite3` at a terminal gets the same refusal the
  server would.
- **No secret is stored as it was given.** Passwords are `scrypt` records with their parameters in
  the string; API tokens are stored as their SHA-256 and shown once, when they are made.

## Accounts

There is no sign-up and no first-run wizard. The **first** account is made at a terminal, by
whoever has the machine, with `python -m server.cli init-admin`; after that a manager makes the
rest on `/admin/users`, or you go on using the terminal — both doors call the same functions in
`services.py`, so a name refused in one is refused in the other, in the same words. Run it from the
repository root, with the same `--config` or `WEEKLY_*` environment the server uses:

```sh
server/.venv/bin/python -m server.cli --config /etc/weekly-report.toml init-admin anna
```

| Command | What it does |
| --- | --- |
| `init-admin <username>` | the **first** account, a manager. Refuses if any account exists. |
| `add-user <username> [--role manager\|reporter]` | another account; `reporter` by default |
| `deactivate <username>` / `reactivate <username>` | stop or restore signing in. **Deactivating also revokes every API token that account holds, permanently** — see below. Never deletes anything, and never the last active manager. |
| `reset-password <username>` | a new password, and every session that account had open is closed |
| `mint-token <username> <name>` | an API token, printed **once**. The name is how you tell two apart. |
| `import-weeks --user U --from DIR` | copy an existing folder of week files in, byte for byte |
| `backup` | a git bundle of the history and a copy of the database, into `backups/`. See [Backups](#backups). |

All of them take `--display-name` where it makes sense, and the three that set a password take it
three ways. Leave the flags off and you are asked for it twice, invisibly. In a script use
**`--password-stdin`**, which reads the first line of standard input:

```sh
printf '%s\n' "$PASSWORD" | server/.venv/bin/python -m server.cli init-admin anna --password-stdin
```

`--password` still exists and you should not use it. An argument is **public**: every account on
the machine can read `/proc/<pid>/cmdline` while the process runs, `ps` prints it, your shell
writes it to a history file, and `docker inspect` keeps it for the life of a container.

**Deactivating revokes tokens, and reactivating does not give them back.** That is what makes
"deactivate" a complete answer to *this person's credentials are out there*: sessions end, and
every token is revoked with a date on it. Previously a token was only gated while the account was
off, so turning the account back on months later re-armed it — including the leaked one that was
the reason for turning it off. Somebody returning from leave mints a new token on their own
`/me/tokens` page; it takes ten seconds. The audit row counts how many were revoked.

`mint-token` is the operator's way in; once somebody can sign in, their own **`/me/tokens`** page
mints and revokes their tokens without a terminal. Nobody mints a token for anybody else, there or
here — a token IS the person it belongs to, and one handed out by a manager would be a manager able
to write somebody's report under their name.

**Usernames are lowercase letters, digits and underscore, up to 32 — no dashes.** That is not
style. The dash separates the two halves of `<who>-<ISO week>.md`, and `week.py` finds a person's
weeks by matching that prefix, so a dash inside a name would put one person's filenames on another
person's page. The refusal says so.

**Which commands need the server stopped:** only `import-weeks`, because it is the only one that
writes into `weeks/`, and one process writes that directory at a time. Adding a colleague or
resetting a password works fine against a running server — they touch the database and wait
politely for it. `backup` needs it running just as little, and that is a design decision rather
than luck: it takes no lock at all, because a backup that needed the server down is a backup
somebody eventually skips.

Every command writes one audit row with `via='cli'` and the actor `cli`: whoever runs this has the
machine, and the honest record is "something with shell access did this" rather than a name it
would have to invent. The same operation done on `/admin/users` writes the same row with a name and
`via='web'` on it — that is the whole difference between the two doors, and it is visible on the
audit page.

### Importing an existing weeks/ folder

```sh
server/.venv/bin/python -m server.cli import-weeks --user nora --from /old/project/weeks
imported 4 files for nora — 2026-W28 -> 2026-W32, commit 4f317a15bbaf, 0 refused
```

Bytes are copied exactly and the batch becomes **one commit**, authored by the person whose record
it is. Nothing is read, repaired, renamed or overwritten on the way in — a file named for a week
that does not exist is imported as it stands and `week.py` reports it on the page until a human
decides what it should have been.

Files it will not take are printed as `refused …` lines and counted in the summary:

- a name that is not `<who>-YYYY-Www.md` (or `.markdown`, or `.txt`);
- a name that says it belongs to somebody else — the message is the same whether that person has
  an account here or not;
- a **filename** that is already in `weeks/`. A week that has been written is a record; nothing
  here overwrites one. Re-running an import that has already happened refuses every file and
  exits 2.

**That last check is on the filename, not on the week**, and the difference is worth a paragraph
because nothing undoes it. `nora-2026-W32.txt` is taken even when `nora-2026-W32.md` is already
there: the two names are two files, both are records, and neither is deleted or renamed to make
room for the other. What you have then is a week with **two files claiming it**, which every
surface reports rather than resolves — `week.py` reads both and counts them as two weeks
(`2 weeks (2026-W32 -> 2026-W32)`), `/aggregate` shows two entries titled `2026-W32 ·
nora-2026-W32.md` and `2026-W32 · nora-2026-W32.txt`, `GET /api/weeks/{who}` lists both, and
`/search` names the file each matching line came out of. Nothing picks a winner, and this server
has no command that tidies it up. So read the source folder before importing a second time with a
different extension in it; if a pair does get in, deciding which of the two is that week is a
human's job, at a terminal, exactly as it would be for any other file in `weeks/`.

If the git commit fails, every file that run had just written is removed again: a write that did
not commit did not happen.

## The pages

Open the base URL in a browser and sign in. There is no sign-up: accounts are made by a manager
with `add-user`, and the first one with `init-admin`.

| Page | What is on it |
| --- | --- |
| `/login` | the only unauthenticated page. A wrong password takes a second to answer and says one thing for "no such name", "wrong password" and "deactivated account" — it is not a way to find out who has an account here. |
| `/` | goes to `/me`, or to `/dashboard` for a manager. |
| `/me` | your toolbar, and your report below it in a full-height frame. The report inside the frame is week.py's own page, byte for byte — its six tabs, its folding, its timeline. Nothing of this server's is inside it. |
| `/me` (no weeks yet) | three choices instead: start with a filled example, start empty, or read the form manual first. Nothing is created until you pick one. |
| `/me/edit?iso=YYYY-Www` | the week file itself in a monospace box, with **Validate**, **Preview** and **Save**. Defaults to the current week. |
| `/manual` | the manual week.py prints at the top of your next form — including the next free id, counted over your own weeks — then the status set and the three-answer tables for `did` and `effort`. |
| `/search?q=&who=` | one literal substring across every week file you may read. See [Search](#search) below. |
| `/me/tokens` | your API tokens: mint one, revoke one. The secret is shown **once**, in that one response, and is never stored. |
| `/me/history.zip` | your week files and this data directory's copy of `week.py`, as one zip. |
| `/me/email` · `/u/{who}/email` | the plain-text block that goes in the email, as `text/plain`. |
| `/u/{who}` | a colleague's report, read-only, if a manager has granted you the view. |
| `/report/{who}` | the rendered page on its own, with an `ETag`; this is what the frame loads. |
| `/report/{who}/file/{iso}` | one week's file, byte for byte, as `text/plain` — the record the page was built from. |
| `/dashboard` · `/aggregate` · `/admin/users` · `/admin/grants` · `/audit` | a manager's five. See [The manager's pages](#the-managers-pages) below. |

Four things about the editor are worth knowing before you use it:

- **There is no autosave, and there will not be.** A save writes a file, a git commit with your
  name on it and an audit row. Half-typed text saved by a timer is a record of a week nobody
  finished writing. Leaving the page with unsaved text asks first.
- **Save is a precondition, not a merge.** The box carries the revision it was read at. If somebody
  (or an assistant with your token) saved in between, the answer is **412** with the catalogue
  sentence and a *Reload the file* button — which replaces the box with what is on disk and
  **never merges**. Two versions of somebody's week joined by a program is a report nobody wrote.
- **A past week opens read-only**, with the sentence that names the manager reopen. Preview still
  works: reading is allowed. Once a manager has reopened it, the same page saves normally and says
  in the status line that the write goes into a past week.
- **A browser cannot hand a BOM or a CRLF back, and the page says so out loud.** A textarea is
  given decoded text and returns `\n` for every line break, so a Save from this page rewrites a
  file that carried a byte-order mark or CRLF endings as plain UTF-8 with `\n`. You do not have to
  remember that: opening such a file puts one line under the lock line naming what it carries — on
  a page that can save, since a locked or undecodable week already says nothing will be written
  from it — and the save answers with a warning naming what it lost. Nothing is disabled or repaired
  — it is your Save, on text you are looking at. The warning is about the **bytes**, so it fires at
  the API door too if a script decodes a draft and saves the text back. To keep those bytes, edit
  the file at a terminal and save with `PUT /api/draft/...`, which stores the body exactly.
  Reading and downloading never touch a byte either: `/report/{who}/file/{iso}` and the history zip
  are the file itself.

### The manager's pages

A nav bar across the top of all of them: **Dashboard · Aggregate · Search · Users · Grants · Audit ·
My report · Manual · Sign out**. A manager is a person who files reports too, which is why `/me` is
on that bar. Anybody who is not a manager is refused the five that are a manager's with one
sentence — *"You are signed in as nora, who is not a manager. Creating users, granting access and
reopening a week are a manager's job."* — and a stranger is sent to `/login` like everywhere else.
**Search is the one button on that bar that is not a manager's**: it is on the reporter's toolbar
too, and what it searches is whatever the person asking may read.

| Page | What is on it |
| --- | --- |
| `/dashboard` | the team, as facts about files: one row per **active** account (any role) with whether they have a file for this week, when their record last changed, and week.py's own sentence for every missing week, folded behind a count. Below it: reopened weeks with a **Relock** button each and a reopen form; deactivated accounts with the number of weeks each still has on record; and files in `weeks/` nobody can account for. |
| `/aggregate` | one week, everybody's, grouped by domain rather than by person. See below. |
| `/admin/users` | every account, active or not. Create one, deactivate, reactivate, reset a password. |
| `/admin/grants` | who may read whom. Give one, revoke one, and the revoked ones folded away underneath. |
| `/audit` | what this server did, newest first, filtered by action, actor or subject. Read-only. |

Six things about that dashboard are decisions, not details:

- **It reports what IS.** A file exists or it does not; a week is missing or it is not. There is no
  "late", no "behind", no threshold and no colour that means somebody is in trouble. `week.py` does
  not judge a week (laws 2 and 3) and the page about other people's weeks does not judge them
  either. "yes" and "no" are the words, and this week is open until Sunday.
- **Deactivated is not missing.** They are two different facts and they never share a list. A
  deactivated person leaves the board and gets a row of their own saying how many weeks are still
  on record — because nothing in `weeks/` is ever deleted, and a name that vanished with the
  account would read as a record that vanished with it. Their files are **not** strays.
- **"Never filed" is not "has not filed this week".** An account with nothing at all on record is
  marked as such; a person with a history and no file for the current week simply has "no" in that
  column.
- **The gap sentences are week.py's**, word for word, the same ones on that person's own page. A
  second wording of the same hole would be two tools disagreeing about one folder.
- **Last change** is the newest audit row for a create, a save or an import; when there is none —
  an imported history, a restored database — it is the author date of the last commit that touched
  their newest file. "never" means neither says anything. The two spell an instant differently (one
  is UTC with a `Z`, the other carries the writer's offset) and neither is rewritten into the other.
- **Strays are two different troubles.** *unowned* is a file whose name belongs to no account —
  including a name that is not `<who>-YYYY-Www.md` at all. *unreadable* is a file week.py cannot
  read, reported in week.py's own words. Nothing is renamed, moved or deleted to tidy that list;
  what to do about one of those files is a human's decision, exactly as it is at a terminal.

**Reopening** lives on the dashboard because that is where you find out a week is missing. A reopen
is law 7's one sanctioned exception: it lets the week's **owner** write it again, it does not let a
manager write anybody's file, and it stays open until somebody presses Relock. The note is stored
on the reopen and in the audit row — it is what makes the exception accountable.

**A refused admin action shows its sentence on the page it happened on**, at the refusal's own
status, with the list and the form still there. Two of those refusals are worth knowing before you
meet them: a username that is taken or malformed is refused in exactly the words the CLI uses, and
**the last active manager cannot be deactivated** — a system nobody can administer is a lockout,
and there is no way back in from outside, since `init-admin` refuses an instance that already has
accounts. Make or reactivate another manager first.

### One week, everybody's — `/aggregate`

`/dashboard` is the folder read one person at a time. `/aggregate?week=2026-W32` is the same folder
read one **week** across everybody: every task filed for that week, under the domain heading its
owner typed, with the change sentences `week.py` itself wrote about each of them. The week picker
is a plain GET form listing every week anybody has a file for, newest first; with no `week` it
opens on the newest week that has **started**, because a week nobody has reached yet would be an
empty page every time.

**The one rule this page is built on: it groups by the heading exactly as it was typed, never by
week.py's slug.** `week.py` keys a domain by `_slug(heading)`, which lowercases and collapses
punctuation, so `LSIO Driver` and `lsio-driver` are the same slug and different strings. Grouping
by the slug would silently merge two people's domains on the strength of a spelling rule — law 2,
broken in the one place nobody would ever notice, because the merged group looks exactly like a
real one. So two spellings are **two groups**, and the collision is reported at the top of the page
in one sentence:

> "LSIO Driver" (hoa) and "lsio-driver" (nora) differ only in case, spacing or punctuation. They
> are grouped separately; if they are the same domain, align the spelling in next week's files.

Nothing is merged by that finding, and nothing ever will be. Whether two spellings are one domain
is a question about the work, and the people who typed them are the only ones who can answer it —
in next week's file, in `weeks/`, which is the only place a week is ever written.

The rest of the page follows from the same place:

- **No totals across people, no scores, no thresholds, no judgement words.** Effort is optional and
  typed by a human (law 6): a blank one shows as TBD, is carried verbatim in the model, and is
  added to nothing. There is no number on this page that is not a count of files.
- **A word that is not a status stays that word.** `waiting` is shown as *`waiting` (not a status
  this tool reads)* — week.py's own phrase, from its own `_say_status`, not a second wording.
- **Blank, `-` and prose stay three answers** in `did`, and the page says which of the three each
  task gave.
- **Two files claiming one week are two entries**, each titled the way week.py titles them
  (`2026-W31 · nora-2026-W31.txt`). The page reports the fact and never picks one.
- **A file that cannot be read is named**, with week.py's sentence, in a list of its own. It is not
  counted as "did not file" — a file that is there is not a missing one.
- **Deactivated is not missing**, exactly as on the dashboard: two lists, and a deactivated
  account's weeks are still on the page. Facts do not retire.
- **Files no account owns are counted in the footer and are on no list.** Nothing knows whose week
  they are; the dashboard names them one by one.
- **Each person's week is compared with the same week their own page compares it with** — the live
  week before it, so a hole in their history is named the same way in both places.
- **There is no timestamp on it.** The footer says it was built from *the week files as they
  stand*, because the same files must produce the same bytes on any machine on any day (law 10).

`GET /api/aggregate?week=` returns the model the page is rendered from — `domains`,
`near_duplicates`, `people` (what belongs to a file rather than to a domain: questions about the
whole report, questions nobody scoped, week.py's ledger findings, the file's own findings),
`not_filed_active`, `not_filed_deactivated`, `unreadable` and `footer`.

The rendered **body** of the page is cached at `cache/aggregate/{week}-{manifest}-{accounts}.html`,
keyed by the week, by a hash of every byte in `weeks/` **and** by a hash of the accounts (username,
display name, active or not). Anybody's write invalidates it and so does any change to an account,
and the next reader rebuilds it. Both halves are needed: who exists and who can still sign in
decides who is on *who has no file for this week*, which of the two not-filed lists they are on and
which rows are tagged `deactivated`, and none of that leaves a mark in `weeks/`. The manager's bar
is drawn **around** that body per request and is not in it: the bar carries the reader's name and
their session's CSRF token, and a cache keyed by the week would otherwise hand the first manager's
token to the second one.

### Search

`/search?q=pinmux&who=` is one **literal substring** across every week file the person asking may
read — their own, plus whoever a manager has granted them, and everybody for a manager. It is a
plain GET form, so a search is a link you can send somebody, and it writes nothing.

Six things about it, and none of them is a limitation to be lifted later:

- **It is a substring and never a pattern.** No regular expressions, no globs, no word boundaries.
  A task id is `T7`, a domain is `lsio-driver`, and somebody looking for `MR !214` should not have
  to know what `!` means to a regex engine. Case is ignored.
- **A match is the whole line, verbatim** — not stripped, not shortened, not highlighted — with the
  person, the ISO week, the filename and the line number. The two-space indent of a continuation
  line is part of the line and survives onto the page; `<` and `&` in somebody's prose reach it as
  characters and not as markup.
- **The filename is text and not a link**, deliberately. `/report/{who}/file/{iso}` resolves a week
  to one file, and a week that has two (a legacy import — nothing here is ever deleted to make
  room) would send you to the other one. A link pointing at a different file than the line came out
  of is worse than no link.
- **It stops at 200 matching lines and says so.** That is a cap and not a first page; there is no
  second one. A search that matches that much is a question with a different shape.
- **A file that will not decode is named, never skipped**, in the same sentence the editor and the
  dashboard use for it. A search that quietly ignored a file would be answering "no" to a question
  it never asked.
- **It sees exactly what its caller may read.** Naming somebody you have no grant for is refused
  before a single file is opened, in the same words as everywhere else.

`search_weeks` is the same call for an assistant over MCP, and there is no `/api` route for it: it
is `services.search_weeks` at both doors, so the page and the agent get the same hits in the same
order.

### Scripts and the CSRF rule

Every state-changing request made with the **session cookie** must carry that session's CSRF
token — as the hidden `csrf` field of a form, or as the `X-WR-CSRF` header. Without it the answer
is **403** and one sentence, the same one whether the token was missing or wrong.

**Bearer tokens are exempt, and that is the point.** A cookie is ambient authority: the browser
attaches it to any request another site can cause it to make. An `Authorization` header only
travels when the caller put it there. So a script, a `curl`, the CLI and an MCP tool use a token and
never think about CSRF — and nothing a hostile page can do makes a signed-in browser write a week.

**Every response carries four headers**, the other half of that sentence:
`Content-Security-Policy: frame-ancestors 'self'`, `X-Frame-Options: SAMEORIGIN`,
`X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`. The first two are one rule
said twice, for browsers that read the CSP and browsers that read only the header: this UI puts the
report in a frame of its own, so it says same-origin rather than deny — our frame keeps working and
somebody else's page cannot put a signed-in person's report inside theirs and collect the clicks
meant for **Save**. There is deliberately **no `script-src`**: the document inside that frame is
week.py's own page, inline style and script and all, and week.py is not modified to suit this
server. If you run a reverse proxy in front of this, let these through rather than adding a second
set of them.

## The API

Everything below needs `Authorization: Bearer <token>`; make one with `mint-token` at a terminal or
on your own `/me/tokens` page. It is stored as its SHA-256 and shown once, so if it is lost, mint
another and revoke the old one.

```sh
server/.venv/bin/python -m server.cli mint-token nora laptop
export WR=wr_...            # the second line of that output
export API=http://127.0.0.1:8383/api
```

| Endpoint | What it does |
| --- | --- |
| `GET /api/me` | who you are, the current week here, and whose reports you may read |
| `GET /api/weeks/{who}` | every week on record: ISO, filename, revision, state, size, plus week.py's notes and gaps |
| `POST /api/weeks/{who}/{iso}` | create that week's form. Body `{"sample": true}` for a first week with an example. |
| `GET /api/draft/{who}/{iso}` | the text, with the revision in the body and in an `ETag`, and `carries` — `bom`, `crlf`, or neither, because the text alone cannot tell you |
| `PUT /api/draft/{who}/{iso}` | save it. **Raw body**, and `If-Match` is required. |
| `POST /api/preview/{who}/{iso}` | the page these bytes WOULD produce. Writes nothing. Takes a raw body, or a form with a `content` field — that is how the editor's Preview button opens it in a new tab. |
| `POST /api/validate/{who}/{iso}` | what week.py makes of bytes that are **not** saved. Same two body shapes. Writes nothing at all — no file, no commit, no audit row. |
| `GET /api/findings/{who}/{iso}` | what week.py makes of the saved file |
| `GET /api/report/{who}` | the rendered page, from cache; `ETag` + `304` |
| `GET /api/report/{who}/email` | the plain-text block that goes in the email |

Everything a manager can do on a page can be done with a token, through the same functions:

| Endpoint | What it does |
| --- | --- |
| `POST /api/admin/reopen` · `POST /api/admin/relock` | open or close a past week for its owner to write |
| `GET /api/admin/dashboard` | the team as facts about files — exactly what `/dashboard` is built from |
| `GET /api/aggregate` | one week, everybody's, grouped by the domain heading as typed — exactly what `/aggregate` is built from. `?week=` for a week other than the default. Not under `/api/admin/` because it is a reading of the team's week rather than an administrative act; it is gated on a manager just the same. |
| `GET /api/admin/users` · `POST /api/admin/users` | list accounts; create one. The **password comes back once**, in the 201, generated unless you sent one. |
| `POST /api/admin/users/{who}/deactivate` · `.../reactivate` · `.../reset-password` | stop an account signing in, let it back in, set a new password (returned once) |
| `GET /api/admin/grants` · `POST /api/admin/grants` · `POST /api/admin/grants/revoke` | who may read whom. `?include_revoked=true` for the history; granting the same pair twice answers `"already": true` and makes no second row. |
| `GET /api/admin/audit` | the audit table, `?action=` `?actor=` `?subject=` `?limit=` `?before=`. `older` in the answer is the id to pass as the next `before`. |
| `POST /api/admin/backup` | take a backup now — the same operation and the same audit row as `server.cli backup`, with `via: token` (or `web`) instead of `cli`. The answer names both files, their sizes and the commit the bundle ends at. |

```sh
curl -s -H "Authorization: Bearer $WR" $API/draft/nora/2026-W32 -o draft.json
REV=$(python3 -c "import json;print(json.load(open('draft.json'))['revision'])")
curl -s -X PUT --data-binary @week.md -H "Authorization: Bearer $WR" \
     -H "If-Match: \"$REV\"" $API/draft/nora/2026-W32
```

Five things about it are not conveniences and will not be relaxed:

- **`If-Match` is required on every save.** Send the revision you read, or `new` for a file that
  does not exist yet. Without it you get **428** and nothing is written — because neither default
  is safe: "overwrite" loses whatever somebody else saved while you were typing, and "new" fails
  every real save. A revision that is no longer current is **412** and names the current one.
- **The body is stored byte for byte.** A BOM stays, CRLF stays, and nothing is reformatted. The
  server checks that the bytes decode as UTF-8 and that they are under `max_draft_bytes`; a check
  is not a conversion. Non-UTF-8 is **422** with the offset of the first bad byte.
- **A past week is refused with 423** and the message names the manager reopen. A future week is
  **422**. A week that already has a file is **409**, in week.py's own words, and the response
  carries the existing revision so you can go on editing it.
- **Creating a week runs `week.py --new-week`**, in a snapshot holding only that person's weeks
  *older* than the one being written. That is what makes a backfill carry the board as it stood
  then rather than as it stands today. Its printed line comes back as `tool_output`.
- **A save answers with `findings` and `warnings`.** Findings are week.py's. Warnings are this
  server noticing that a blank became a `-`, that a task left without an outcome, that a `did`
  repeats last week's word for word, that a closed id came back, or that these bytes dropped the
  file's byte-order mark or flattened its CRLF endings. **Neither ever blocks a save.** The first
  four are judgements only the person doing the work can make; the last is a change to their bytes,
  and `GET /api/draft/{who}/{iso}` carries the same fact as `carries` before you edit anything.

Every accepted write is one commit in the data directory, authored by the person whose week it is,
and one audit row carrying that commit's hash.

## Connecting an AI agent

The server speaks **MCP** at `POST /mcp`, on the same port as everything else and with the same
bearer tokens. Streamable HTTP, stateless, JSON responses; there is no listening stream to hold
open and no session to keep alive.

### 1. Mint a token

On your own `/me/tokens` page, or at a terminal:

```sh
server/.venv/bin/python -m server.cli mint-token nora assistant
```

It is shown **once**. If you lose it, revoke it and make another.

### 2. Point the agent at it

**An agent that speaks streamable HTTP** needs nothing else — the endpoint and a header:

```sh
http://weekly.lan:8383/mcp
Authorization: Bearer wr_...
```

**An agent that speaks only stdio** goes through the bridge in `server/bridge/wr_mcp_bridge.py` — one
standard-library file that runs on any `/usr/bin/python3` with no venv and no install. In
`~/.codex/config.toml`:

```toml
[mcp_servers.weekly-report]
command = "/usr/bin/python3"
args = ["/opt/weekly-report/server/bridge/wr_mcp_bridge.py", "http://weekly.lan:8383/mcp"]
env = { WR_MCP_TOKEN = "wr_..." }
```

**The token goes in the environment, or in a file named by `WR_MCP_TOKEN_FILE` / `--token-file`,
and not on the command line.** An argument is visible to every account on that machine for as long
as the bridge runs — `ps`, `/proc/<pid>/cmdline` — and an MCP token *is* the account it belongs to.
`--token` still works and prints a warning, so an agent configured before this changed keeps
running until somebody moves it.

`wr_mcp_bridge.py --help` documents the rest. Two things it refuses on purpose: `$http_proxy`, so
a laptop configured for a corporate proxy does not send a LAN request out through it, and
**redirects** — following a `302` would hand your token to whatever host answered and then feed
that host's replies to your agent as though they came from this server.

If the agent reports **421 Invalid Host header**, the address it is using is not on
[`allowed_hosts`](#configure) — that is the setting, not the token. A **401** is the token.

### What the agent can and cannot do

This is not a smaller copy of the API with the same powers. Read it before you hand a token over:

- **It writes ONE report: yours.** There is no tool that writes somebody else's week, and a
  manager's token does not change that. Reading is wider than writing — an agent can read whatever
  its owner has been granted, and a manager's token reads everybody's.
- **Saving is filing.** There is no submit tool and there will not be one. `write_draft` is the
  whole of it; the week is filed the moment it is saved, and it locks by itself when the week ends.
  After that only a manager's reopen — in the web UI, never from an agent — makes it writable.
- **Every write is audited under your name.** One git commit authored by you, one audit row saying
  `via: token`. Nothing an assistant does here is anonymous, and nothing is undone by writing over
  it.
- **Managing the team is not on this surface at all.** No accounts, no grants, no reopens, no
  dashboard. Those are a manager's job and they are done in the browser.
- **Warnings never block.** A save comes back with week.py's findings and this server's warnings
  and is saved anyway: every one of them is a judgement only the person doing the work can make.

### The fourteen tools

| Tool | What it does |
| --- | --- |
| `whoami` | who this token is, the current week, and the doctrine above in full |
| `get_started` | what to do next — different on somebody's first day |
| `list_visible_users` | whose reports this token may read, and why each one |
| `get_form_manual` | the manual week.py prints on YOUR next form, with your next free task id |
| `get_current_week` | the week, its state, and when it stops being writable |
| `start_week` | this week's form, from `week.py --new-week`. `created: false` means the file is already there and IS the draft |
| `read_draft` | your week: text, revision, `carries`, and whether the file is readable at all |
| `read_week` | the same, for anybody you may read |
| `list_weeks` | every week on record, with week.py's own notes and gaps |
| `search_weeks` | a literal substring across every week you may read — no regex |
| `write_draft` | save your week. `if_match` is required |
| `validate_draft` | what week.py makes of some text, or of the saved file. Writes nothing |
| `preview` | the summary line, the plain-text block for the email, and a link to the page |
| `get_report` | the same reading, for anybody you may read |

It also serves five documents an agent can read without calling anything — `wr://laws`,
`wr://manual`, `wr://sample-week`, `wr://status-vocabulary` and `wr://playbooks/{friday,catch-up,
read-back}` — and three prompts: `friday`, `start_my_week`, `catch_up`.

## Health check

```sh
curl -s http://127.0.0.1:8383/healthz
```

```json
{"ok":true,"version":"0.1.0","timezone":"Asia/Ho_Chi_Minh","checks":{"data_dir_writable":true,"flock_held":true,"weekpy_sha_match":true,"db":true,"mcp":true,"git_head":"4f317a15bbaf"}}
```

The one endpoint with no authentication, because the things that need to ask it — a monitor, a
systemd health check — cannot hold a session, and it discloses nothing you could not learn by
connecting to the port.

**It answers `200` whenever the process is alive; read `ok`, not the status code.** A server whose
data directory has gone read-only is running, reachable, and unable to record a single week —
`ok` goes `false` and the check that failed says which.

| Check | `false` means |
| --- | --- |
| `data_dir_writable` | the data directory cannot be written to — full disk, read-only mount, wrong owner |
| `flock_held` | the lock file was deleted or replaced under a running server; a second one could now start |
| `weekpy_sha_match` | the data directory's `week.py` is no longer the one this server checked at startup |
| `db` | the database stopped answering a `SELECT 1` — a corrupt file, or a connection that closed under the process |
| `mcp` | the MCP session manager is not running: `/mcp` answers nothing, and every agent pointed at this server is stuck. Pages and the JSON API are unaffected |

`git_head` is the data directory's current commit — twelve hex characters, the same length on
every machine whatever `core.abbrev` says — and is **not** part of `ok`: it is there so an operator
can see which commit the records are on, and no value of it means "unhealthy".

Every one of them is probed on the request, not remembered from startup, so a disk that filled up
an hour ago shows here.

## Install as a service

Three units in `deploy/`: the server, and the backup with its timer ([below](#install-the-timer)).
They assume `/opt/weekly-report` for the checkout, `/etc/weekly-report.toml` for the config,
`/var/lib/weekly-report` for the data, and a `weekly` user; the comment at the top of each says
what to adjust. If you move the data directory, change it in **both** the config file and
`ReadWritePaths=`, or the service will start and then fail to write anything —
`ProtectSystem=strict` makes the whole filesystem read-only apart from what that line names.

```sh
sudo useradd --system --home-dir /var/lib/weekly-report --create-home weekly
sudo chown -R weekly:weekly /var/lib/weekly-report
sudo cp server/deploy/weekly-report.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now weekly-report.service
systemctl status weekly-report.service
curl -s http://127.0.0.1:8383/healthz
```

Logs, including that startup line and every configuration refusal:

```sh
journalctl -u weekly-report.service -f
```

## Or run it in Docker

The other way to the same server: one image, one bind-mounted data directory, one script. Use
this **or** the systemd unit, never both on one machine — the data directory is flock-guarded,
so the second server refuses to start, on purpose.

```sh
server/deploy/deploy-docker.sh --admin boss
```

That builds the image — **running the whole test suite inside the build first**, so an image
whose tests fail is an image that never existed (`--skip-tests` to skip) — creates the data
directory, starts the container, waits for `/healthz`, makes the first manager account and
prints its password once. Run it again after a `git pull` and it does the same steps over: the
container is replaced, the data directory is not touched. `--help` lists the knobs (port,
timezone, data directory, base URL, extra `/mcp` Host names).

What the image is, in the terms the rest of this runbook already uses:

| | |
|---|---|
| data directory | mounted at `/data` — weeks/, the synced `week.py`, `db/`, the git history. **The container is disposable; this directory is everything.** |
| user | the container runs as *your* uid (the script passes `--user`), so `weeks/` and `git -C <dir> log` read plainly on the host |
| port | the server listens on 8383 in the container; the script maps `--port` onto it |
| config | the same `WEEKLY_*` variables, passed as `-e`; same fail-fast refusals, visible in `docker logs` |
| health | the image carries a `HEALTHCHECK` on `/healthz`, so `docker ps` says healthy/unhealthy on its own |
| CLI | every admin command works through exec: `docker exec -it weekly-report python -m server.cli add-user <name>` |
| backups | `docker exec weekly-report python -m server.cli backup`, then copy `<data-dir>/backups/` off the machine — the [restore drill](#backups) is unchanged, it only ever needed the data directory |
| TLS | none, exactly like bare metal: plain HTTP on a trusted LAN is the stated design. If it must leave the LAN, put a TLS-terminating reverse proxy in front and set `--base-url` (and `--allowed-hosts` for `/mcp`) to the proxy's address |

## Backups

One command, two files, and neither of them needs the server stopped:

```sh
server/.venv/bin/python -m server.cli --config /etc/weekly-report.toml backup
wrote backups/weekly-20260806T031500Z.bundle (48213 bytes) and backups/db-20260806T031500Z.sqlite3 (139264 bytes) — git head 4f317a15bbaf
```

- **`backups/weekly-<stamp>.bundle`** is `git bundle create … --all` — the whole history, every
  week file and every commit that ever touched one, in a file that is itself a repository. `git
  clone` it and you have the data directory's `weeks/` back.
- **`backups/db-<stamp>.sqlite3`** is SQLite's own online backup of `db/weekly.sqlite3`: accounts,
  password records, tokens, grants, reopens and the audit table. Not a `cp` — copying a WAL
  database file while a server is writing gives you a database missing every transaction since the
  last checkpoint, which opens cleanly and has quietly lost the afternoon.
- The stamp is UTC to the second and both files share it, so one backup is one pair. `WEEKLY_FAKE_NOW`
  is **not** read here: a backup is an operation, not a render, and a drill must not be able to file
  one under a date it was told. Two backups inside the same second are refused rather than allowed
  to overwrite each other.
- One audit row per backup, naming both filenames, both sizes and the commit — `via='cli'` from the
  timer, `via='token'` or `'web'` from `POST /api/admin/backup`, which is the same operation.

**It takes no flock**, so the timer runs against a live server. `git bundle` reads through git's own
locking and cannot see half a commit; the SQLite backup runs over a connection of its own and is
WAL-safe by construction. Nothing in `backups/` is in the git history (it is in the data directory's
`.gitignore`), and nothing there is ever deleted by this server — pruning old backups is yours.

### The button on the dashboard

A backup is the one piece of operations a team without a sysadmin still has to do, and telling
somebody to open a terminal is how it stops being done. So **Back up now** is on the manager's
dashboard, it runs the same function the timer runs, and it pushes as well when a remote is
configured. The page says which two files were written, how big they are, the commit they are at,
and whether the copy left the machine — and on an ordinary load it says when a backup last
happened and who took it, which is the question somebody actually has on a Monday.

If the push fails the page still reports the local pair as written, because those are two facts
and confusing them is how an off-machine backup quietly stops happening. `POST /api/admin/backup`
is the same operation for a script.

### Getting the backup off this machine

`backups/` is on the same disk as the thing it is a backup of. It covers a mistake; it does not
cover the machine. The other half is a **git remote of your own**:

```toml
[backup]
remote = "git@github.com:you/weekly-report-data.git"
```

```sh
server/.venv/bin/python -m server.cli --config /etc/weekly-report.toml backup --push
wrote backups/weekly-20260806T031500Z.bundle (48213 bytes) and backups/db-…sqlite3 (139264 bytes) — git head 4f317a15bbaf
pushed main to git@github.com:you/weekly-report-data.git — git head 4f317a15bbaf
```

This works because the data directory has been a git repository since the first start, so there is
nothing to invent: the push sends the commits that are already there, one per accepted write, with
their real authors and dates.

**Make it a SECOND, PRIVATE repository — not the one you cloned this code from.** The code is
public and replaceable and you will want to pull updates into it; the weeks are neither, and a
`git pull` of a code update into a repository full of your team's reports is a bad afternoon. If
you forked this project, make the data repository its private sibling.

**What travels, and what does not.** `weeks/`, `week.py` and the data directory's `.gitignore` —
which is to say the record, and the tool that reads it. The database does **not**: `db/` has been
in that `.gitignore` since the directory was created, so no password record, no live session id
and no audit row is ever pushed anywhere. That is a property of the layout rather than a filter,
which is why it cannot quietly stop being true — and it is what makes this safe to point at a
hosting service. If you want the database off the machine as well, copy `backups/` yourself, where
you can see what you are copying.

**What comes back is a working copy, not an archive.** Clone your backup repository on any machine
with git and Python and you can read the reports immediately, with no server and nothing installed:

```sh
git clone git@github.com:you/weekly-report-data.git recovered
cd recovered && python3 week.py alex
```

That is the whole restore for the record. The [drill below](#the-restore-drill) is the one that
also brings back accounts and the audit trail, from the bundle and the database copy.

Three things it deliberately will not do:

- **It never fetches, pulls or merges.** The data directory is the authority and the remote is a
  copy. A backup that could write back into `weeks/` would be a way for an old version of somebody's
  week to overwrite theirs.
- **It never forces.** The history only grows, so an ordinary push always fast-forwards. A rejection
  means the remote holds something this machine does not — two servers pointed at one remote, or
  somebody rewriting it — and a human decides that, not a timer at three in the morning.
- **It holds no credential.** The URL and the path to a key are configuration; the key itself is a
  file on disk that only the service user can read. Name it with `[backup] ssh_key`:

  ```toml
  [backup]
  remote  = "git@github.com:you/weekly-report-data.git"
  ssh_key = "/var/lib/weekly-report/.ssh/backup_key"
  ```

  **Set that rather than exporting `GIT_SSH_COMMAND`.** A variable belongs to the shell that
  exported it, so you would test a push at a terminal, watch it work, and then find the dashboard
  button and the nightly timer failing — they are other processes and had never heard of it. The
  config line is read by all three. It is handed to git per invocation and never written into the
  repository's own config, so changing it changes the next push with nothing stale left behind.

  `setup.sh` writes both lines for you. It will generate the key, or take one you made yourself
  with `--ssh-key PATH` — which is the quieter choice on a machine running endpoint-security
  software, where a process that generates a credential and then immediately uses it to reach a
  host on the internet is a shape those agents are built to notice.

A failed push exits **2** while the local pair of files is still written and still named on stdout.
Those are two facts and the command keeps them apart: a push that failed must not read as a backup
that did not happen, and a backup that only landed on this machine must not read as one that left
it. On a timer, exit 2 is a red unit, which is the point.

One note when you create the remote empty by hand: `git init --bare` puts its `HEAD` on whatever
`init.defaultBranch` says, which need not be the branch the data directory is on. The push prints
the branch it sent; clone with `-b <that branch>`, or set the default branch on the remote. A
hosting service adopts the first branch pushed to an empty repository and this does not come up.

### Install the timer

```sh
sudo cp server/deploy/weekly-backup.service server/deploy/weekly-backup.timer /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/weekly-backup.service
sudo systemctl daemon-reload
sudo systemctl start weekly-backup.service       # run it once by hand FIRST
journalctl -u weekly-backup.service -n 5         # the one line it printed
sudo systemctl enable --now weekly-backup.timer
systemctl list-timers weekly-backup.timer
```

`OnCalendar=daily` with a ten-minute spread, and `Persistent=true` so a machine that was off at the
appointed hour gets its backup on the next boot instead of silently skipping a day. Adjust the paths
at the top of the `.service` first — they assume the same layout as `weekly-report.service`, and
`ReadWritePaths=` must name your data directory or the unit will run and be unable to write.

### The restore drill

Do this once, on a spare directory, before you need it. It is the only way to find out that a backup
restores.

```sh
B=/var/lib/weekly-report/backups                       # where the two files are
S=20260806T031500Z                                     # the stamp both of them share

sudo systemctl stop weekly-report.service              # one writer per data directory (law 5)
sudo install -d -o weekly -g weekly /var/lib/data-restored
sudo -u weekly git clone "$B/weekly-$S.bundle" /var/lib/data-restored/data
sudo -u weekly mkdir -p /var/lib/data-restored/data/db
sudo -u weekly cp "$B/db-$S.sqlite3" /var/lib/data-restored/data/db/weekly.sqlite3

sudo $EDITOR /etc/weekly-report.toml                   # [data] dir = "/var/lib/data-restored/data"
sudo $EDITOR /etc/systemd/system/weekly-report.service # ReadWritePaths=/var/lib/data-restored
sudo systemctl daemon-reload
sudo systemctl start weekly-report.service
curl -s http://127.0.0.1:8383/healthz
```

**Both edits, not one.** `ProtectSystem=strict` makes the whole filesystem read-only apart from what
`ReadWritePaths=` names, so pointing only the config at the restored directory gives you a server
that starts, answers, and cannot write a single week.

What you are looking for:

- every check in `healthz` **true**, and `git_head` equal to the head the backup line named;
- signing in with the password you had, and an API token minted before the backup still working —
  both come out of the database copy;
- each person's page holding every week they had, and `/audit` holding the trail up to the moment
  the backup was taken. The audit row for the backup itself is in the ORIGINAL database and not in
  this one, because the files are written and then the row is recorded;
- week.py's own sentences about that folder unchanged — the same gaps named, the same file it
  cannot read named, the same two files claiming one week. The bytes came back, so the reading of
  them does too.

Then put both files back, start the real one, and keep `/var/lib/data-restored` or remove it
yourself. The server never deletes a data directory, including one you made to rehearse with.

### What a person can take for themselves

**`/me/history.zip`**: their week files and this data directory's copy of `week.py`, in one file
that runs — unzip it anywhere with Python and `python3 week.py <who>` rebuilds the page with no
server, no network and no account. Two downloads of an unchanged history are byte-identical (every
timestamp in the zip is pinned), so it can be diffed and stored like any other artefact. It is not a
backup of the server — no database, no audit trail, nobody else's weeks — but it does mean nobody's
record is trapped in here.

## How it is put together

`services.py` holds every operation as a plain function taking `(ctx, principal, …)`; the JSON API,
the pages and the MCP tools are three thin wrappers over it, so a rule is written once and cannot
say different things to a person and to an assistant. Where an operation has to work at a terminal
too — the account commands, `backup` — it comes in two levels: one function taking a connection and
an actor, which is all the CLI has, and a manager-gated wrapper for the doors that have a signed-in
caller. `create_app()` in `app.py` is where routers get included, and its `lifespan` is where the
data-directory bootstrap and the MCP session manager are started.

## Freezing the clock for a drill

`WEEKLY_FAKE_NOW` makes the server read a fixed instant as "now" — an ISO 8601 string, interpreted
in the configured timezone if it carries no offset:

```sh
WEEKLY_FAKE_NOW=2026-08-10T09:00:00 server/.venv/bin/python -m server
```

It exists so that "this week locks on Sunday" can be rehearsed and tested without waiting for
Sunday. **Only lifecycle decisions read it.** Renders never read a clock at all (law 10), and the
audit table's timestamps are the real UTC clock — a drill must not be able to write a false time
into the record of what happened. Never set it on a server holding real records: every week
created under it is filed under the date it was told, for ever.
