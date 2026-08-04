# Seed prompts — rebuilding this tool with a code-generation model

Nineteen prompts, pasted **one at a time, in order**. Each is under 100 words. After each one, let
the model build, run what it built, and show you the output before you paste the next.

What this gets you: a tool in the same family as this one. Not this one byte for byte — short
prompts cannot pin an implementation that precisely. If a stage comes out wrong, fix it there
before moving on; drift compounds.

Five prompts exist because of things that only became visible after the tool was working, and not
one of them is something a model proposes on its own. `7` separates two numbers a single counter
silently merges. `10` is the design pass whose absence made an earlier build correct and
unreadable. `10b`, `12b` and `13b` came from measuring a real render rather than reading it: a
1,200-character `did` in a browser at five window widths, and a year of weeks in one folder.

---

## 0 — the frame

```
You will build a tool in stages. I give one instruction at a time. Build only what it says, then
stop and wait for the next. Rules that hold for every stage: Python 3.10+, standard library only,
no pip, no network. Everything lives in ONE file, week.py, which must work when copied alone into
an empty folder. Output is English. Output is deterministic: no timestamps of now, no randomness,
the same input always producing byte-identical output. After each stage, run what you built and
show me what it printed. Reply OK.
```

## 1 — what it is for

```
The tool records one engineer's work at the end of each week, grouped by domain, one entry per
task. One week is one Markdown file at weeks/<who>-YYYY-Www.md holding the whole board as it stood
that Friday. A past week is never edited. Next week starts as a copy of the last one, so the
difference between two files is the work moving, and that difference IS the report. Two fields are
never copied forward: what you did, and how long it took. Build nothing yet. Restate this back to
me in your own words.
```

## 2 — the week file grammar

```
Build the reader. Five line shapes and nothing else. A line starting with > is the manual printed
on the form, never data. A line starting with one # is the title. ## name opens a domain. ### [T7]
title opens a task, and the id in brackets is what makes it the same task next week. A line
starting with - key: value is a field. A line indented two spaces continues the field above it,
newline kept. Anything else is reported, never guessed into a field. UTF-8 with an optional BOM,
CRLF tolerated.
```

## 3 — three answers, and a closed vocabulary

```
Fields you read: status, did, next, blocked, effort, link. Any other key is reported once and
carried through untouched. status is one of next, wip, review, blocked, done, dropped. Blank means
nobody said, and a word outside the set is kept verbatim and reported, never bent onto the nearest
match. did has three answers that never merge: blank is nothing written down, a dash is a
deliberate decision not to touch it, prose is what happened. effort is optional days: blank shows
as TBD and enters no total, a dash means not tracked.
```

## 4 — weeks and discovery

```
Build the snapshot layer. discover(who) globs weeks/<who>-*.md, .markdown and .txt, requires the
name to end in a real ISO week, and sorts by it. Resolve YYYY-Www to its Monday and Sunday with
datetime.date.fromisocalendar, so 2026-W53 exists and 2025-W53 is refused with a reason. A badly
named file is excluded AND reported. Two files claiming one week are both kept and reported. A file
that is not UTF-8 becomes an error on that week and never raises, and the weeks around it still
compare with each other.
```

## 5 — the honesty contract

```
Make the reporting loud, and grouped. Every item the tool finds carries a kind, and the sentence
explaining a kind is printed ONCE per group, not once per item. Report by name: a task with no id,
a repeated id, a task with no status, a word that is not a status, a live task whose did is empty,
wip with no next, blocked with nothing named as blocking it, a field you do not read, a line
matching nothing, and a placeholder domain. A week nobody filled in says exactly that.
```

## 6 — the diff engine

```
Build the diff between two consecutive weeks. Match tasks by id. Report: appeared, finished,
dropped, status moved with both statuses spelled out, moved domain, retitled, the plan changed, the
blocker changed, and what the did line says. A task on last week, absent this week, and not marked
done or dropped LEFT THE BOARD WITH NO OUTCOME RECORDED, and is never read as finished. A week with
no tasks at all closes nothing. Claim a domain rename only when one left, one arrived, and the same
tasks moved across whole.
```

## 7 — how long, counted honestly

```
Now the numbers nobody writes by hand. For every task compute weeks on the board since it first
appeared, and weeks since anything about it last changed. Keep blocked-since apart from both: a
task blocked only last week must never be reported as blocked since it appeared. Count in calendar
weeks, not in files, and name any week between the first report and the last that has no file at
all. Apply no threshold anywhere. Print the numbers, sorted, and let the reader judge.
```

## 8 — a question that belongs to no task, or to several

```
Add a question ledger: a section whose heading is questions, holding entries in the same shape,
with fields about and answer. about names domains or task ids separated by + only, never comma. It
follows the same three answers: blank means nobody said what this is about and is reported, a dash
means it belongs to none. A name matching nothing is reported, and one matching two things is
reported as ambiguous. A question is closed by an answer somebody wrote. Deleting it is dropped. A
section that stops being carried closes nothing.
```

## 9 — the page, structure

```
Build the renderer: one self-contained HTML file, no server, no network, no external fonts or
scripts. Server-render it from Python. The only JavaScript is about fifteen lines switching tabs,
and the page stays readable with JavaScript off. Six tabs: This week, Board, Movement, Loose ends,
Questions, Timeline. Above them a strip of large numbers: weeks recorded, tasks on the board,
finished this week, weeks without a change, questions waiting, loose ends. Deterministic
throughout. Render twice and cmp the two files.
```

## 10 — the page, design

```
Now the visual design. One decision drives it: this is a printed engineering document that opens in
a browser, not a dashboard. One centred wrapper near 1500px. One system sans stack, monospace only
for ids and values. Prose at 75ch and line-height 1.55. Every compared number gets
font-variant-numeric: tabular-nums. Numbers right, labels left, prose never centred. One accent
colour, for what changed and the current tab. No shadows, gradients, icon fonts or emoji. Then
render it, open it, print it to PDF, and say what still looks wrong.
```

## 10b — a long value must not cost you a word

```
A long value must not cost the reader a word of it. Put overflow-wrap on every box holding prose,
a link or a path: a token with no space in it grows past the page, and overflow-x hidden on the
body then cuts the rest off with no scrollbar to reach it. Give a field label a hanging indent, so
a long value keeps its column. Wrap the plain-text block, never clip it. Put every wide table in a
box that scrolls. Then measure in a browser at five widths down to 480 and report what is
unreachable.
```

## 11 — the timeline

```
Fill in the Timeline tab: one row per task, one column per calendar week between the first report
and the last, INCLUDING weeks nobody reported, drawn differently and labelled as missing. Leaving
them out makes four reports across two months draw the same picture as four across four weeks. Each
cell carries the status as a word, so nothing depends on telling two colours apart. Give the table
box its own height, let it scroll inside itself, and keep the header row and the task column fixed
while it scrolls.
```

## 12 — the report you actually send

```
The This week tab is the report. Group by domain: what finished, what moved with its did line, what
is blocked and for how long and on whom, and one line gathering everything that did not change. End
the tab with the same week as plain text in a pre block, no styling, to paste into an email. Every
line in it must come from the files. Print no total of effort without saying beside it how many of
its cells are still TBD.
```

## 12b — say it once, and never ask for a scroll nobody finishes

```
Two rules about reading. A change sentence printed under a task must not repeat the task name that
is the heading directly above it: start it at the verb. The same sentence in the week-by-week tab
keeps the full name, because nothing there names it for you. Then fold that tab: the newest week
open, every earlier one collapsed behind its week, its dates and how many differences it holds.
Fold nothing away, summarise nothing, and let a printed copy open every fold. At fifty weeks this
is the difference between five screens and fifty.
```

## 13 — the commands

```
Add the commands. --new-week <who> [YYYY-Www] [--sample] writes the next week's form, carrying
every task not marked done or dropped, with its status, plan, blocker, link and any field you do
not read. It BLANKS did and effort, always: those describe one week, and copying either would write
down work nobody did. Answered questions are not carried. It refuses to overwrite a file that
exists. --dump <file> prints what the tool sees and writes nothing. The only clock in the program
picks a filename.
```

## 13b — the form teaches itself

```
The form must be fillable by somebody who has read nothing else, so print the rules on it, as
lines starting with > that are never data. Say what a domain line and a task line look like; that
the id in brackets is what makes a task the same task next week and is never reused; the six
statuses, spelled out; what a blank and a dash mean in did and in effort; that blocked names who;
that typing done finishes a task and deleting it does not; and the next free id. --sample writes
one filled in.
```

## 14 — verify by running

```
Now verify by running, never by reasoning. Build and run each: a week nobody filled in; a field
written Status: or - next :; a file saved with a BOM and CRLF; a bullet list inside did; two
identical weeks, which must say No changes; a file that will not decode; two files claiming one
week; a task that vanished unfinished; a duplicate id; a task with no id; a skipped week; 2026-W53
against 2025-W53; --new-week twice; and the same render under another locale and timezone. Report
what remains unverified.
```

## 15 — the documents

```
Finally write three documents. README.md: what the tool is, the commands, how to fill the form, the
three answers, and what each tab shows. AGENTS.md: instructions for an AI operating the folder, the
laws, the exact commands, a playbook for Friday afternoon, and a list of things never to do, whose
first entry is that did and effort are never carried forward. CLAUDE.md: two things only, that
week.py stays one file, and that you verify by running the ugly cases.
```

---

## Which ones to plan first

If your model has a plan mode that plans without executing, it is a review gate, not a step: turn
it on, read what the model intends, correct it, then turn it off and let it run. That doubles the
work, so use it only where a wrong move is expensive to undo.

| | plan mode | why |
|---|---|---|
| `0` `1` | off | they only orient the model |
| `2` `3` | **on first** | the grammar and the three answers are the contract everything else rests on |
| `6` `7` | **on first** | this is where a tool starts inventing history if it guesses |
| `13` `13b` | **on first** | the one command that writes a file people rely on, and the words printed on that file |
| `10b` `12b` | off | they end in a measurement, and a measurement argues better than a plan |
| everything else | off | build it and look at the output |

What to watch for in a plan: a field claimed **by name**, never by position; a task closed only by a
word somebody typed, never by a deletion; **no similarity heuristic anywhere near task identity**;
and `did` and `effort` blanked on every carry-forward. A model asked to decide whether two tasks are
"the same" will reach for text matching on its own, and that silently merges two tasks and hands
the new one the old one's history.

---

## If you will not paste nineteen times

`one-shot-prompt.md` in this folder is the same specification as a single paste. It trades every
one of the stops above for speed, so it ends in a list of things the tool must never do and a list
of cases it must run and report on. Read that report, and run the five checks at the foot of that
file yourself. They are the only gate that version has.
