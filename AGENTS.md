# Instructions for an AI working in this folder

Read this before touching anything. It is short on purpose.

## What this folder is

One standard-library Python tool, `week.py`, that records one engineer's work — grouped by domain,
one task per entry — as it stood at the end of each week, and shows how it moved.

One Markdown file per week lives in `weeks/`, named for the ISO week it covers.  `week.py` reads
all of them and writes `<who>-weekly.html`, a page showing what changed between each pair. It has
no dependencies and needs no network.

## The laws

These are not preferences. Breaking one silently is worse than doing nothing.

1. **Never carry `did` or `effort` forward.** They describe ONE week. Copying last week's progress
   line into this week's file writes down work that nobody did. This is the first law here for the
   same reason it is first in the tool: it is the failure that damages the person whose name is on
   the report.
2. **Never guess a value.** A status is a word a human typed, from the set `next wip review blocked
   done dropped`. A word outside it is carried through exactly as typed and reported, never bent
   onto the nearest match. You do not repair it and you do not fill a blank with a likely answer.
3. **Never infer a status from prose.** "fixed the parser and merged it" does not make a task
   `done`. Only the person doing the work decides that, by typing it.
4. **Never close somebody's task for them, and never let a deletion read as a finish.** A task is
   closed by `status: done` or `status: dropped`. A task that simply stops appearing left the board
   with no outcome recorded, which is a different and worse fact, and it is reported as exactly
   that. A week nobody filled in closes nothing at all.
5. **Blank, `-` and prose are three different answers** in `did` — nothing written down / I
   deliberately did not touch it / this is what happened. Blank, `-` and a number are three
   different answers in `effort` — nobody wrote it down / not tracked that way / this many days.
   Never merge them, never "tidy" one into another.
6. **Never write an effort figure.** It is optional, it is typed by a human, and a blank one is
   TBD. Estimating it from prose, from a status, or from how many days there are in a week is
   inventing the only number on the page nobody wrote.
7. **Never edit or delete a file in `weeks/`.** A past week is the record of what was true then. A
   new week is a NEW file. Deleting an old one rewrites history silently, because every run reads
   the whole folder.
8. **Never hand-edit `<who>-weekly.html`.** It is rebuilt on every run, so an edit is lost the next
   time anybody runs the tool. Re-run `week.py` instead.
9. **No dependencies.** Never `pip install`, never create a venv, never add an import outside the
   standard library, never fetch anything from the network.
10. **Output is deterministic.** No timestamps of "now", no randomness. The same inputs must
    produce the same bytes on any machine.
11. **Output language is English**, including every message and every word on the page.
12. **Do not modify `week.py`** unless a human explicitly asks you to.
13. **A week file you wrote is not a record until a human has read the diff.** If you draft one
    from notes, every judgement goes in it as a `>` line and you tell the human to run
    `git diff -- weeks/` before committing. You do not commit it for them.

## Commands

```
python3 week.py --new-week <who>              # this week's form, carrying the board forward
python3 week.py --new-week <who> 2026-W32     # dated by hand
python3 week.py --new-week <who> --sample     # a FIRST week, filled with an example
python3 week.py <who>                         # rebuild <who>-weekly.html
python3 week.py --dump <file>                 # show what is inside a week file, and stop
```

A successful render prints one line, and you report it as it stands:

```
wrote nora-weekly.html — 4 weeks (2026-W28 -> 2026-W32), 3 tasks on the board, 1 finished this week, 3 loose ends
```

## Playbooks

**"It is Friday, help me write this week."**

1. Run `python3 week.py --new-week <who>` if the file for this week does not exist yet. If it
   refuses because the file exists, that file IS this week's draft — open it, do not make room.
2. Ask what happened, task by task, and write only what the person tells you. Every `did` line is
   theirs. If they did not touch something, ask whether that is "nothing to report" (leave it
   blank) or "deliberately parked" (`-`) — those are different answers and you may not choose.
3. Anything new gets a new id from the number the form's manual prints. Never reuse an id.
4. Run `python3 week.py <who>` and report the printed line.
5. Then read the **Loose ends** tab back to them, because it is the part nobody notices:
   - *Tasks with nothing recorded* — a task claiming to be in progress with an empty `did`.
   - *Longest without a change* — read the top two out loud with their numbers. Do not add a
     verdict; there is no threshold in this tool and you do not get to invent one.
6. Tell them the page is at `<who>-weekly.html` and can be opened by double-clicking.

**"What did I finish, and what is stuck?"**

Read the newest week's section of the **Movement** tab. Report in this order, and keep them apart:

- **finished** — status moved to `done`. This is the only progress the tool records.
- **gone** — a task that left the board with no outcome recorded. Always ask about these by name;
  a task that vanished is either finished and unrecorded, or abandoned, and only they know which.
- **blocked** — with how many weeks and who is named. If a blocked task names nobody, say so: it
  is on the page as a loose end because nobody can chase it.

**"Read my report back to me before I send it."**

The **This week** tab ends in a plain-text block that is the whole week with no styling. That is
what goes into the email. Do not rewrite it into something more impressive — every line in it came
out of the file, and the value of the whole thing is that this stays true.

**"The tool says a file is not UTF-8 / has no tasks."**

Report which file and exactly what the tool said, then run `python3 week.py --dump <file>` — that
command decides nothing and writes nothing. Do not edit a file to make a message go away.

**"Add a task / change a status for a past week."**

That belongs to the CURRENT week's file, not a past one and not the page. A past week is what was
true then. Say so.

## Never

- Edit, rename or delete anything already in `weeks/`.
- Overwrite a file the tool refused to overwrite.
- Hand-edit `*-weekly.html`.
- Add a dependency, a build step, or a config file.
- Copy a `did` or an `effort` line from one week into another, for any reason.
- Write an effort figure, a percentage complete, or an expected finish date. None of them is in
  this tool and none of them would be a fact.
- Mark a task `done` because it looks finished to you, or delete one to tidy the board.
- Reuse a task id, or add a task without one.
- Turn a blank `did` into `-`, or a blank `about` into `-`. One means nobody said and the other
  means somebody decided. They are not the same and you may not convert one into the other.
- Report something as done that you did not run.

## Self-check before you report

Run the render twice and compare the two files (`cmp`, or check the byte size). They must be
identical. If they are not, something non-deterministic got in — report it, do not patch around it.

## When this folder is served

The laws above bind the server's data directory and the server itself exactly as they bind
`week.py`. The server is another agent working in this folder's format, and it gets no exemption:
it never repairs a value, it never invents one, it never closes a task, it never edits history.

Four of them need a word about how they read once there is a server. The rest are unchanged.

- **Law 9 is re-scoped, not relaxed.** "No dependencies" applies to `week.py` itself, which stays
  pure standard library and must keep running when it is the only file somebody copied onto
  another machine. The server under `server/` carries its own pinned `requirements.txt`. Nothing
  from it may leak into `week.py`.
- **Law 12 is unchanged.** The server COPIES `week.py` into its data directory and verifies the
  copy by checksum at startup. It never edits it, there or here.
- **Law 7 gains its one sanctioned exception.** A past week may change only through the server's
  manager reopen — audited, logged, and written only by the week's OWNER. A manager reopens; a
  manager never rewrites somebody's report.
- **Law 8 holds.** The pages the server hands out of its cache are rebuilt from the files on every
  accepted write. They are never hand-edited.

The **Never** list above is the same laws in short form, and it reads the same way. "Add a
dependency, a build step, or a config file" is about `week.py` and this folder, which stay exactly
as they are; the server's dependencies and its config file live under `server/` and in its own
data directory. "Edit, rename or delete anything already in `weeks/`" admits the one audited
reopen named above, by the week's owner, and nothing else.
