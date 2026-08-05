# One prompt, one pass

The other file in this folder, `seed-prompts.md`, is the same tool as nineteen prompts pasted one
at a time, with you looking at the output between each. This file is the whole thing in one paste.

**What you give up.** Not correctness of the obvious kind: a one-pass build will parse the files,
draw the tabs and look right. What you give up is the chance to catch the quiet mistakes, and they
are all the same shape — a model filling a gap with something reasonable. `did` copied into next
week. A deleted task read as a finished one. Two tasks merged because their titles look alike. None
of those announce themselves, and all three corrupt a history rather than crash it.

So the prompt below ends with two things a staged run gets for free: a list of what the tool must
never do, and a list of cases it must run and report on before claiming to be finished. Read that
report. It is the only gate this version has.

---

## The prompt

```
Build a complete, working tool in one pass. Everything below is the specification. When you are
finished, run the checks at the end and report the result of each one.

## Frame

Python 3.10 or newer, standard library only. No pip, no network, no container. Everything lives in
ONE file called week.py which must work when copied alone into an empty folder. All output is in
English. All output is deterministic: no timestamps of now, no randomness, the same input files
always producing byte-identical output. The only clock in the whole program is the one that picks a
default filename.

## What the tool is for

It records one engineer's work at the end of each week, grouped by domain, one entry per task.

One week is one Markdown file at weeks/<who>-YYYY-Www.md holding the WHOLE board as it stood that
Friday. A past week is never edited. Next week starts as a copy of the last one, so the difference
between two files is the work moving, and that difference IS the report.

Two fields are never copied forward: what you did, and how long it took. This is the point of the
tool, not a detail of it.

## The week file grammar

Five line shapes and nothing else.

A line starting with > is the manual printed on the form itself and is never data.
A line starting with one # is the title.
## name opens a domain.
### [T7] title opens a task. The id in square brackets is what makes it the same task next week.
- key: value is a field.
A line indented two spaces continues the field above it, newline kept, so a bullet list inside a
field survives.

Anything else is reported, never guessed into a field. Read UTF-8 with an optional BOM, tolerate
CRLF, tolerate "Status:" and "- next :" spacing.

## The fields, and three answers

Fields you read: status, did, next, blocked, effort, link. Any other key is carried through
untouched and reported once.

status is one of: next, wip, review, blocked, done, dropped. Blank means nobody said, and is
reported. A word outside the set is kept exactly as typed and reported, and is never bent onto the
nearest match: "almost done" does not become done.

did has three answers that never merge. Blank means nothing was written down, and is reported for
any task claiming to be in progress, in review or blocked. A dash means the person deliberately did
not touch it this week. Prose is what happened.

effort is optional and never invented. Blank shows as TBD and enters no total. A dash means this
task is not tracked that way. Otherwise it is days, with an optional note like 1.5 (two sessions).
Every total prints how many of its cells are still TBD beside the number.

## Weeks and discovery

discover(who) globs weeks/<who>-*.md, .markdown and .txt, requires the name to end in a real ISO
week, and sorts by it. Resolve YYYY-Www to its Monday and Sunday with datetime.date.fromisocalendar,
so 2026-W53 exists and is accepted and 2025-W53 is refused WITH a reason rather than dropped. A
badly named file is excluded AND reported. Two files claiming one week are both kept and reported.
A file that is not UTF-8 becomes an error recorded against that week and never raises, and the weeks
either side of it still compare with each other.

## The honesty contract

Every item the tool finds on its own carries a kind, and the sentence explaining a kind is printed
ONCE for the group, not once per item. Report by name: a task with no id, a repeated id, a task with
no status, a word that is not a status, a live task whose did is empty, wip with no next, blocked
with nothing named as blocking it, a field you do not read, a line matching nothing, and a
placeholder domain. A week nobody filled in says exactly that, and closes nothing.

## The diff between two consecutive weeks

Match tasks BY ID. Report: appeared, finished, dropped, status moved with both statuses spelled out
in words, moved domain, retitled, the plan changed, the blocker changed, and what the did line says.

A task on last week, absent this week, and not marked done or dropped LEFT THE BOARD WITH NO OUTCOME
RECORDED. It is never read as finished. A week with no tasks at all closes nothing.

Claim a domain rename only on total evidence: exactly one domain left, exactly one arrived, and the
same set of tasks moved across whole. Anything less is reported as two facts instead of one guess.

## Counting, honestly

For every task compute weeks on the board since it first appeared, and weeks since anything about it
last changed. Keep blocked-since apart from both: a task blocked only last week must never be
reported as blocked since it appeared. Count in calendar weeks, not in files, and name any week
between the first report and the last that has no file at all. Apply no threshold anywhere: print
the numbers, sorted, and let the reader judge.

## The question ledger

A section whose heading is questions, holding entries in the same shape, with the fields about and
answer. about names domains or task ids separated by + only, never a comma. It follows the same
three answers: blank means nobody said what this is about and is reported, a dash means it belongs
to none of them. A name matching nothing is reported, one matching two things is reported as
ambiguous. A question is closed only by an answer somebody wrote. Deleting it is dropped. A whole
questions section that stops being carried closes nothing.

## The commands

week.py <who> reads every week and writes <who>-weekly.html.

week.py --new-week <who> [YYYY-Www] [--sample] writes the next week's form. It carries every task
not marked done or dropped, with its status, plan, blocker, link and any field you do not read. It
BLANKS did and effort, always. Answered questions are not carried. It refuses to overwrite a file
that already exists, because a week that has been written is a record.

week.py --dump <file> prints what the tool sees inside one file and writes nothing.

## The form must teach the person filling it in

The form --new-week writes must be fillable by somebody who has read nothing else, so print the
rules on the form itself as > lines that are never data. Say what a domain line and a task line look
like; that the id in brackets is what makes a task the same task next week and is never reused; the
six statuses spelled out; what a blank and what a dash each mean in did, and in effort; that blocked
names who or what; that typing done finishes a task and deleting it does not; and the next free id
in the series, which the tool works out by scanning the ids already used. --sample writes a first
week filled in with a worked example.

## The page

One self-contained HTML file, server-rendered from Python. No server, no network, no external fonts
or scripts. The only JavaScript is about fifteen lines switching tabs, and the page stays readable
with JavaScript off.

Above the tabs, a strip of large numbers: weeks recorded, tasks on the board, finished this week,
weeks without a change, questions waiting, loose ends. Then six tabs.

This week is the report itself, by domain: what finished, what moved with its did line, what is
blocked and for how long and on whom, and one line gathering everything that did not change. A
change sentence printed under a task must NOT repeat the task name that is the heading directly
above it: start it at the verb. End the tab with the same week as plain text in a pre block, with no
styling, to paste into an email.

Board is every live task: status, weeks on the board, weeks since anything changed, who is blocking
it, and its effort.

Movement is week by week, newest first, every difference as a sentence, and there the sentence keeps
the full task name because nothing above it says what it is. Two weeks that say the same thing
produce "No changes" rather than silence. The newest week is open and every earlier week is folded
behind its week, its dates and how many differences it holds. Fold nothing away and summarise
nothing, and let a printed copy open every fold.

Loose ends is everything the tool noticed on its own, grouped so the explanation is said once per
group, plus every live task sorted by how long it has sat still, with no threshold anywhere.

Questions is the ledger, oldest first, each answer directly beneath its question, answered ones
folded.

Timeline is one row per task and one column per calendar week between the first report and the last,
INCLUDING weeks nobody reported, drawn differently and labelled as missing. Leaving those out makes
four reports across two months draw the same picture as four across four weeks. Each cell carries
the status as a WORD, so nothing depends on telling two colours apart. Give the table its own height,
let it scroll inside itself, keep the header row and the first column fixed while it scrolls, and
give any label you truncate a title attribute carrying the whole thing.

## The page, as a designed object

It is a printed engineering document that opens in a browser, not a dashboard. One centred wrapper
near 1500px. One system sans stack, monospace only for ids and values. Prose around 100ch and
line-height 1.55. Every compared number gets font-variant-numeric: tabular-nums. Numbers right,
labels left, prose never centred. One accent colour, used for what changed and for the current tab.
No shadows, no gradients, no icon fonts, no emoji.

## The page must survive a long value

It will get one. Put overflow-wrap on every box holding prose, a link or a path: a token with no
space in it grows past the page, and overflow-x hidden on the body then cuts the rest off with no
scrollbar to reach it. Give a field label a hanging indent rather than a first-line one, so the
second line of a long value keeps its column instead of sliding back under the label. Wrap the
plain-text block, never clip it. Put every wide table in a box that scrolls.

## Never

These are not preferences. Breaking one silently is worse than doing nothing.

Never carry did or effort forward.
Never guess a value, and never bend a word onto the nearest one in a set.
Never infer a status from prose.
Never let a deletion read as a finish, and never let an empty week close anything.
Never merge blank, a dash and prose into one answer.
Never write an effort figure nobody typed.
Never use text similarity, prefix matching, normalisation or any other heuristic to decide that two
tasks, or two questions, are the same one. Identity is the typed id and nothing else. If you find
yourself comparing two titles to decide whether they are the same task, stop: report a departure and
an arrival instead.
Never apply a threshold nobody asked for, such as calling three weeks stalled.
Never put a clock, a random number or a locale-dependent format in the render path.

## Now run these and report each result

Build first, then run every one of these and tell me what happened, including anything you could not
verify:

a week file nobody filled in; a field written Status: or - next :; a file saved with a BOM and CRLF;
a bullet list inside did; two weeks whose did is a dash, which must say No changes; two
byte-identical weeks whose did carries prose, which must NOT say No changes because a repeated did
claims the work happened again; a file that will not decode; two files claiming one week; a task that
vanished unfinished; a duplicate id; a task with no id; a skipped week; 2026-W53 against 2025-W53;
--new-week run twice; --new-week output inspected to confirm did and effort are blank; the page
measured in a browser at 1920, 1280, 900, 768 and 480 with a 1200-character did and a 150-character
unbroken path in it, reporting any width at which content is unreachable; and the same render under
two different locales and timezones, compared byte for byte.
```

---

## The moment it says it is done

Do not read the summary. Check these five yourself, in this order, because each one is a place a
one-pass build goes quietly wrong:

1. **Run `--new-week` and open the file it wrote.** If `did:` or `effort:` carries anything over
   from last week, throw the build away. Nothing else matters until this is right.
2. **Delete a task from the newest week and re-render.** It must say *left the board with no outcome
   recorded*. If it says finished, or says nothing, throw the build away.
3. **Grep the source for the words `similar`, `ratio`, `SequenceMatcher`, `difflib`, `startswith`
   near a title, and `normalize`.** A model asked to decide whether two tasks are the same reaches
   for text matching on its own. It is the one mistake here that silently hands a new task another
   task's history.
4. **Write `status: almost done` and re-render.** It must appear on the page as typed, in the loose
   ends, and must not have become `done`.
5. **Render twice under two timezones and `cmp` the files.** If they differ, something is reading a
   clock in the render path.

If any of the five fails, that failure is not a bug to patch: it is a sign the model filled a gap
with a guess, and there will be more of them in the parts you did not check.

## Then the look, separately

The prompt above asks for a correct page, and a correct page from one paste is a plain one. Expect
a dashboard: cards, shadows, four accent colours, an emoji per heading. That is the genre a model
falls back on, and no amount of "make it nicer" moves it off.

`one-shot-ui-prompt.md` in this folder is a second single paste that fixes only the look, with the
numbers written out. Run it once the content is right, never before: a design pass over a build
that still gets its facts wrong just makes the wrong facts handsome.
