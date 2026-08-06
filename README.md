# Weekly report — one file per week, and the diff is the report

Write **your** week down once. Keep every week forever. The page this builds is the *difference*
between those files, which is the only thing that says what actually moved.

One file, one folder, no install. `week.py` is standard-library Python: no pip, no container, no
network. Copy it anywhere and it runs.

```
python3 week.py --new-week nora              # this week's form, carrying your board forward
python3 week.py nora                         # read every week, write nora-weekly.html
```

Open **`nora-weekly.html`**. It is a worked four-week example that teaches every rule below by
showing it: a task finished, a task blocked for four weeks, a week of leave with no report at all,
a task with no id that gets retitled, and a task that left the board without anybody recording an
outcome.

## Why not just write it again each week

Because a weekly report written from scratch cannot say the four things that matter most, and no
amount of writing it more carefully will fix that:

- a task that has said *in progress* for six weeks looks exactly like one that started on Monday;
- a task that quietly disappeared leaves no trace at all;
- nobody can answer *how long has this been blocked, and who are we waiting on*;
- your reader has to remember what you said last week.

Carry the board forward instead and all four fall out for free. **The unit of record is a week,
not a task.** Each week is one Markdown file in `weeks/`, named for the ISO week it covers, holding
your board as it stood when that week ended. Nobody edits a past week — it is what was true on that
Friday. The next week starts as a copy of the last one, and the difference between the two files is
your work moving.

## The form

```markdown
# nora — 2026-W31 (2026-07-27 .. 2026-08-02)

## lsio-driver

### [T7] SPI driver: DMA descriptor path
- status: wip
- did: rewrote the descriptor ring; the scatter-gather path passes on qemu
- next: run it on the board once the FPGA image lands
- blocked:
- effort: 2
- link: MR !214
```

`## name` is a **domain** — the thing your work groups under. `### [T7] title` is a **task** inside
it. Everything else is a `- field: value` line, and a line indented two spaces continues the field
above it, so a bullet list inside `did` survives:

```markdown
- did:
    - ran the ring on the board; it survives an overnight soak
    - one hang after ~9 hours, always on a short transfer
```

Lines starting with `>` are the manual printed on the form itself. They are never data.

### The id is not decoration

`[T7]` is the only thing that makes a task **the same task next week**. Retitle a task that has one
and the page says *retitled*; retitle a task that has none and the page shows one task leaving and
another arriving, because that is all the file gives it to work with. Matching on how similar two
titles look would be a guess, and a guess in a history is a fabricated week. Give every task an id,
never reuse one, and `--new-week` carries it forward so you type it exactly once.

### status

`next` · `wip` · `review` · `blocked` · `done` · `dropped`

Blank means **nobody said** and is reported. A word outside the set is carried through exactly as
typed and reported — it is never bent onto the nearest match. `review` is kept apart from `blocked`
on purpose: *my part is finished and somebody has to judge it* and *I cannot move at all* read the
same in a status column and mean opposite things on Monday morning.

### `did` has three answers

| `did` | means |
|---|---|
| blank | **nothing was written down** — reported, for any task claiming to be in progress, in review or blocked |
| `-` | you **deliberately did not touch it** this week. A real answer, and a different one |
| prose | this is what happened |

Blank and `-` never merge. Silence is the one thing a report cannot be allowed to mean.

### `effort` is optional and never invented

| `effort` | means |
|---|---|
| blank | nobody wrote it down → the page shows **TBD** and counts it in no total |
| `-` | this task is not tracked that way |
| `2`, `0.5`, `1-2` | days, with an optional note: `1.5 (two sessions)` |

Every domain total prints **how many of its cells are still TBD** beside the number. Nothing here
is ever estimated from prose, from a status, or from how many days there are in a week.

### A question that belongs to no task, or to several

`blocked` works because a blocker of one task lives on that task. But *"which of these is the
design review actually about?"* belongs to no task, and *"do the SPI rework and the DMA rework
collide?"* belongs to two. Those go in a **question ledger** — a `## questions` section at the end:

```markdown
## questions

### [Q3] does the next FPGA image carry the new pinmux table?
- about: lsio-driver + T7
- answer:
```

`about` names domains or task ids, separated by `+`. It follows the same three answers as
everything else: **blank means nobody said what this is about** and is reported; `-` means somebody
looked and it belongs to none of them — that is how you write a question about the whole report.
Leaving it blank is not a way of saying "everything", because that would be a blank becoming an
answer.

## Each week, in two commands

```
python3 week.py --new-week nora          # Monday, or whenever you start writing
   ...fill in `did` for the week, move the statuses that moved, add what is new...
python3 week.py nora                     # Friday
```

`--new-week` refuses to overwrite a file that already exists, because a week that has been written
is a record. It carries forward every task that is not `done` or `dropped`, with its status, plan,
blocker, link and any field this tool does not read — **and it blanks `did` and `effort`, always.**
Those two describe one week. Copying either into the next file would write down work that nobody
did, and that is the one failure this tool exists to prevent.

A finished task is not carried forward at all. Its record lives in the week that finished it,
forever, and the board stays the size of the work in front of you.

## What the page shows

Six tabs, all computed from the files, nothing typed by hand:

- **This week** — the report itself, by domain: what finished, what moved, what is blocked and on
  whom, and one line gathering everything that did not change. At the bottom, the same week as
  plain text, to paste into an email or a chat window.
- **Board** — every live task: status, how many weeks it has been on the board, how many weeks
  since anything about it changed, who is blocking it, and its effort.
- **Movement** — week by week, newest first, every difference written out as a sentence. The newest
  week is open and every earlier one is folded behind its dates and how many differences it holds,
  so a year of reports is a page you can scan instead of a scroll nobody finishes. Nothing is
  summarised away, and printing opens every fold. Two weeks that genuinely say the same thing
  produce *No changes* — never silence. A repeated `did` is not one of them: writing the same
  progress line two weeks running claims the work happened twice, and the page says so.
- **Loose ends** — everything the tool noticed on its own, grouped so the explanation is said once
  per group, plus every live task sorted by how long it has sat still. **There is no threshold** —
  no "three weeks means stalled". The numbers are here and the judgement is yours.
- **Questions** — the ledger, oldest first, each answer kept directly beneath its question.
- **Timeline** — every task across every week, each cell carrying the status **in words**, so a run
  of eight identical cells is visible without reading a number and without telling two colours
  apart.

The page is one self-contained file: no server, no network, no fonts to fetch. Double-click it. It
prints. It is deterministic — the same week files produce the same bytes on any machine.

## The rules the tool keeps

They matter more across a history than in one file, because a history amplifies a lie:

- **It never guesses.** A status is a word somebody typed. A cell it cannot read is carried through
  exactly as typed and reported.
- **A task is finished by writing `status: done`.** Deleting it records that it **left the board
  with no outcome recorded** — a different and worse fact, and the page says so rather than letting
  it vanish. A week nobody filled in closes nothing at all.
- **`did` and `effort` are never copied forward.** See above; it is the first law of this tool.
- **Blank, `-` and prose stay three answers** in `did`; blank, `-` and a number stay three answers
  in `effort`; and every total says how much of itself is missing.
- **A rename is only claimed on total evidence.** A domain is said to have been renamed only when
  exactly one left, exactly one arrived, and the same tasks moved across whole. Anything less is
  reported as two facts instead of one guess.
- **A question is only closed by an answer somebody wrote.** A deleted question is *dropped*. A
  whole `## questions` section that stops being carried closes nothing. A new question typed beside
  a previous answer is refused rather than credited with it.
- **Ages are counted in calendar weeks**, and a week with no file at all is named as missing —
  because "sitting still since March" must not quietly become "sitting still for two reports".
- **Output is deterministic.** No timestamps of now, no randomness.

## Keeping it

`git init` in this folder is enough. Commit `weeks/` — that is the history, and it is the only
thing here that cannot be regenerated. `<who>-weekly.html` is rebuilt from those files on every
run, so never edit it and never commit a hand-edit of it.

`AGENTS.md` is the operating manual for whichever AI drives this folder: the same laws, the exact
commands, and the playbook for Friday afternoon.

## Running it for a team

`week.py` stays what it is: one file, one folder, no install. The server under `server/` puts the
same format in front of a whole team — accounts, view permissions a manager grants, Sunday locking
with an audited manager reopen, a hosted page per person, one aggregate page of everybody by
domain, a literal search across the weeks you are allowed to read, and an MCP server so an AI agent
can file your report for you. Its data directory is a git repo, so every accepted write is a commit
and the history is the audit trail — and one command puts that history and the database in
`backups/`, as a bundle you can `git clone` back, without stopping the server.

It keeps the same rules, for the same reason a history amplifies a lie. It never invents a metric.
It never merges two domains because their names look alike. It never closes a task. It never edits
a past week — a reopen is the week's owner writing their own file again, logged, and nobody else
can write it.

`server/README.md` has the install and the operations.

## Looking inside a file

```
python3 week.py --dump weeks/nora-2026-W31.md
```

Prints every domain, every task, every field, and everything it could not make sense of. It decides
nothing and writes nothing.

## License

MIT — see `LICENSE`. Copy `week.py` anywhere; that is what it is for.
