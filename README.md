# Weekly report — one file per week, and the diff is the report

Write your week down once. Keep every week for ever. The page this builds is the **difference**
between those files, which is the only thing that says what actually moved.

One file, one folder, no install. `week.py` is standard-library Python: no pip, no container, no
network. Copy it anywhere and it runs.

```sh
python3 week.py --new-week alex        # this week's form, carrying your board forward
                                       #   ...fill it in...
python3 week.py alex                   # rebuild alex-weekly.html
```

Open `alex-weekly.html` by double-clicking it. That is the whole tool.

---

## Getting started

You need Python 3 and nothing else. Put `week.py` in a folder and pick a name for yourself — it
becomes part of every filename, so use lowercase letters, digits and underscore.

**Your first week:**

```sh
python3 week.py --new-week alex --sample
```

`--sample` writes a first week already filled in with an illustrative task, a blocked one and a
question, so the shape of a filled form is obvious. Overwrite every line of it with your own work.
Leave `--sample` off if you would rather start from a blank form.

That creates `weeks/alex-2026-W32.md`. Open it in any text editor. The manual is printed at the top
of the file itself, as lines starting with `>`, which are never read as data.

## The form

```markdown
# alex — 2026-W31 (2026-07-27 .. 2026-08-02)

## lsio-driver

### [T7] SPI driver: DMA descriptor path
- status: wip
- did: rewrote the descriptor ring; the scatter-gather path passes on qemu
- next: run it on the board once the FPGA image lands
- blocked:
- effort: 2
- link: MR !214
```

Four line shapes and no others:

| Line | Means |
| --- | --- |
| `# who — ISO week (dates)` | the title. Written for you by `--new-week`. |
| `## name` | a **domain** — the thing your work groups under |
| `### [T7] title` | a **task** inside that domain |
| `- key: value` | a field on the task above |

A line indented by two spaces continues the field above it, so a bullet list inside `did` survives:

```markdown
- did:
    - ran the ring on the board; it survives an overnight soak
    - one hang after ~9 hours, always on a short transfer
```

### Give every task an id, and never reuse one

`[T7]` is the only thing that makes a task **the same task next week**. Retitle a task that has an
id and the page says *renamed*; retitle one without an id and the page shows a task leaving and
another arriving, because that is all the file gave it to work with.

`--new-week` carries ids forward, so you type each one exactly once. The manual at the top of every
form tells you the next free id.

### status

`next` · `wip` · `review` · `blocked` · `done` · `dropped`

Blank means **nobody said**, and the page reports it as that. A word outside the set is carried
through exactly as you typed it and reported — it is never bent onto the nearest match.

`review` and `blocked` are kept apart on purpose: *my part is finished and somebody has to judge
it* and *I cannot move at all* look the same in a status column and mean opposite things on Monday
morning.

Only `done` and `dropped` close a task. Everything else stays on the board.

### `did` has three answers

| `did` | Means |
| --- | --- |
| blank | **nothing was written down** — reported, for any task claiming to be in progress, in review or blocked |
| `-` | you **deliberately did not touch it** this week. A real answer, and a different one |
| prose | this is what happened |

Blank and `-` never merge.

### `effort` is optional and never invented

| `effort` | Means |
| --- | --- |
| blank | nobody wrote it down → the page shows **TBD** and counts it in no total |
| `-` | this task is not tracked that way |
| `2`, `0.5`, `1-2` | days, with an optional note: `1.5 (two sessions)` |

Every domain total prints how many of its cells are still TBD beside the number. Nothing is ever
estimated from prose, from a status, or from how many days there are in a week.

### `blocked`

Name who or what is stopping the task. A task marked `blocked` with nothing named is reported,
because nobody can chase it.

### Questions that belong to no task, or to several

`blocked` works when a blocker lives on one task. But *"which of these is the design review
actually about?"* belongs to no task, and *"do the SPI rework and the DMA rework collide?"* belongs
to two. Those go in a `## questions` section at the end:

```markdown
## questions

### [Q3] does the next FPGA image carry the new pinmux table?
- about: lsio-driver + T7
- answer:
```

`about` names domains or task ids separated by `+`. It follows the same three answers as everything
else: blank means nobody said what this is about and is reported; `-` means somebody looked and it
belongs to none of them, which is how you write a question about the whole report.

## Each week, in two commands

```sh
python3 week.py --new-week alex        # Monday, or whenever you start writing
                                       #   fill in `did`, move the statuses that moved, add what is new
python3 week.py alex                   # Friday
```

`--new-week` **refuses to overwrite** a file that already exists, because a week that has been
written is a record. If it refuses, that file *is* this week's draft — open it.

It carries forward every task that is not `done` or `dropped`, with its status, plan, blocker, link
and any field this tool does not read — **and it blanks `did` and `effort`, always.** Those two
describe one week; copying either into the next file would write down work that nobody did.

A finished task is not carried forward at all. Its record lives in the week that finished it, and
your board stays the size of the work in front of you.

Pass a week explicitly to write one by hand:

```sh
python3 week.py --new-week alex 2026-W32
```

## What the page shows

Six tabs, all computed from the files, nothing typed by hand:

- **This week** — the report itself, by domain: what finished, what moved, what is blocked and on
  whom. At the bottom, the same week as plain text, to paste into an email or a chat window.
- **Board** — every live task: status, how many weeks it has been on the board, how many weeks
  since anything about it changed, who is blocking it, and its effort.
- **Movement** — week by week, newest first, every difference written out as a sentence. The newest
  week is open; earlier ones are folded behind their dates and how many differences they hold.
- **Loose ends** — everything the tool noticed on its own, plus every live task sorted by how long
  it has sat still. **There is no threshold** — no "three weeks means stalled". The numbers are
  here and the judgement is yours.
- **Questions** — the ledger, oldest first, each answer kept beneath its question.
- **Timeline** — every task across every week, each cell carrying the status **in words**.

The page is one self-contained file: no server, no network, no fonts to fetch. It prints. The same
week files produce the same bytes on any machine.

## Looking inside a file

```sh
python3 week.py --dump weeks/alex-2026-W31.md
```

Prints every domain, every task, every field, and everything it could not make sense of. It decides
nothing and writes nothing — run it when the tool reports something about a file and you want to
see what it actually read.

## Keeping it

`git init` in this folder is enough. Commit `weeks/` — that is the history, and the only thing here
that cannot be regenerated. `<who>-weekly.html` is rebuilt on every run, so never edit it by hand
and never commit a hand-edit of it.

Nobody edits a past week. It is what was true on that Friday.

## Running it for a team

`week.py` stays what it is: one file, one folder, no install. The server under `server/` puts the
same format in front of a whole team — accounts, view permissions a manager grants, Sunday locking
with an audited manager reopen, a hosted page per person, one aggregate page of everybody by
domain, a search across the weeks you are allowed to read, and an MCP server so an AI assistant can
file your report for you.

```sh
server/deploy/deploy-docker.sh --admin boss     # a fresh machine to a running server, in Docker
```

Its data directory is a git repository, so every accepted write is a commit and the history is the
audit trail. That is also how it backs up: point `[backup] remote` at a **private repository of
your own** and `server.cli backup --push` mirrors every week ever filed there, with its authors and
its history. Clone that anywhere and `python3 week.py <who>` reads the reports back with no server
at all. The database — accounts, passwords, sessions — stays on your machine, because `db/` is in
the data directory's `.gitignore`.

It keeps the same rules: it never invents a metric, never merges two domains because their names
look alike, never closes a task, and never edits a past week.

**`server/README.md` is the install and the operations.**

## For an AI assistant

`AGENTS.md` is the operating manual for whichever assistant drives this folder: the same rules, the
exact commands, and the playbook for Friday afternoon. It is the only instruction file here.

## License

MIT — see `LICENSE`. Copy `week.py` anywhere; that is what it is for.
