#!/usr/bin/env python3
"""Weekly report tracking — one file per week, and the DIFF between two weeks is the report.

    python3 week.py --new-week <who>              next week's form, carrying the board forward
    python3 week.py --new-week <who> 2026-W32     the same, dated by hand
    python3 week.py --new-week <who> --sample     a FIRST week, filled with an example
    python3 week.py <who>                         read every week, write <who>-weekly.html
    python3 week.py --dump <file>                 show what this tool sees, and stop

The unit of record is a WEEK, not a task. Each week is one whole Markdown file in `weeks/`,
named `<who>-YYYY-Www.md` for the ISO week it covers, holding your board as it stood when that
week ended. A past week is never edited: it is what was true on that Friday. The next week starts
as a copy of the last one, and the difference between two files is your work moving.

That is the whole point. A weekly report written from scratch every week cannot say that a task
has read `wip` for six weeks, cannot say that one left the board without an outcome, and cannot
say how long anything has been blocked. Carried forward, all three fall out for free.

Two things are NEVER carried forward: `did` and `effort`. They are facts about one week. Copying
last week's progress line into this week's file would be inventing work, and a report is the one
document where that cannot be allowed to happen by accident.

Nothing here guesses. A status is only ever a word somebody typed, from a fixed set; a word
outside that set is carried through verbatim and reported, never bent onto the nearest match. A
task is finished by writing `status: done` — deleting it records that it LEFT THE BOARD with no
outcome, which is a different and worse fact. `did` has three answers that never merge: blank
means nothing was written down, a dash means you deliberately did not touch it this week, and
prose means this is what happened. `effort` is optional, typed by a human only, and a blank one
shows as TBD and is counted in no total.

Pure standard library on purpose: no pip, no container, no lockfile. The page is one
self-contained HTML file that opens from disk with no server and no network.
"""
from __future__ import annotations

import datetime
import html
import re
import sys
from pathlib import Path
from typing import NamedTuple

# This file is meant to travel alone: inside a repo it may sit in tools/ and work against the repo
# root, but copied by itself into a folder it must not write a directory ABOVE where somebody put
# it — exactly the surprise that makes people abandon a tool.
_HERE = Path(__file__).resolve().parent
ROOT = _HERE.parent if _HERE.name == "tools" else _HERE
INVOKE = "./tools/week.py" if _HERE.name == "tools" else f"python3 {Path(__file__).name}"
WEEKDIR = "weeks"

# ── the grammar of a week file ──────────────────────────────────────────────────
# Markdown, because an engineer writes a weekly report in an editor and because prose does not
# live in a spreadsheet cell. The grammar is deliberately small: four line shapes and nothing
# else, so there is never a second way to write the same thing.
#
#   >  ...            the manual printed on the form. Never data. (`#` is a heading in Markdown,
#                     so the comment marker `track.py` uses had to move.)
#   #  ...            the title line. The week comes from the FILENAME; a title that disagrees is
#                     reported and the filename wins.
#   ## name           a domain — the grouping this report is organised by.
#   ### [T7] title    a task. The id in square brackets is what makes it the same task next week.
#   - key: value      a field of the task above.
#     continued       a line indented two spaces continues the field above it, newline kept, so a
#                     bullet list inside `did` survives.
MANUAL_MARK = ">"
DOMAIN_MARK = "## "
TASK_MARK = "### "
TITLE_MARK = "# "

# The id must be unmistakable. Without the brackets `### SPI driver` would silently donate the
# word "SPI" as an id, and a misread identity is worse than a missing one — it merges two tasks.
ID_RE = re.compile(r"^\[\s*([^\]\s]+)\s*\]\s*(.*)$")
# A field line starts at column 0. An indented `- something` is a bullet inside a field, not a
# field: that one rule is what lets `did` hold a list without a second syntax.
FIELD_RE = re.compile(r"^[-*]\s*([^:]{1,40}?)\s*:\s?(.*)$")
WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$")

STATUS, DID, NEXT, BLOCKED, EFFORT, LINK = "status", "did", "next", "blocked", "effort", "link"
TASK_FIELDS = (STATUS, DID, NEXT, BLOCKED, EFFORT, LINK)
# The two that describe ONE week and must never be copied into another one.
WEEKLY_FIELDS = (DID, EFFORT)

# The question ledger, straight across from the sizing tool: a question that belongs to no single
# task — "when does the package team answer?" — or to several — "do the SPI and the DMA rework
# collide?" — has nowhere to sit on a task, and buried in one task's prose it stops being chased.
QUESTIONS = "questions"
ABOUT, ANSWER = "about", "answer"
ASK_FIELDS = (ABOUT, ANSWER)
# `about` is split on `+` and nothing else, so a comma inside a name can never shift a line.
ABOUT_SEP = "+"

DASHES = ("-", "–", "—")

# The status vocabulary, closed and spelled out here rather than read from anywhere: a form the
# tool cannot describe by itself is a form nobody can fill in without a second file open.
#
# `review` is kept apart from `blocked` on purpose. "my part is finished, somebody else has to
# judge it" and "I cannot move at all" read the same in a status column and mean opposite things
# to whoever is deciding where to spend Monday.
STATUSES = {
    "next":    ("planned", "planned, and nobody has started it"),
    "wip":     ("in progress", "being worked on now"),
    "review":  ("in review", "your part is finished; somebody else has to judge it"),
    "blocked": ("blocked", "it cannot move until somebody else acts"),
    "done":    ("done", "finished, and this is the week it finished"),
    "dropped": ("dropped", "deliberately stopped, and this is the week it stopped"),
}
CLOSED = ("done", "dropped")
# Everything else — including a blank status and a word this tool does not know — stays ON the
# board. Closing a task takes a word somebody typed; it never happens because a cell was empty.

STATUS_SHORT = {"next": "next", "wip": "wip", "review": "rev", "blocked": "blk",
                "done": "done", "dropped": "drop"}

PLACEHOLDER_DOMAINS = ["domain-1", "domain-2"]

# ILLUSTRATIVE ONLY — a plausible week for a firmware engineer, shown so the shape of a filled
# form is obvious. Not a claim about anybody's real work.
SAMPLE = [
    ("lsio-driver", [
        ("T1", "SPI driver: DMA descriptor path", [
            (STATUS, "wip"),
            (DID, "rewrote the descriptor ring; the scatter-gather path passes on qemu"),
            (NEXT, "run it on the board once the FPGA image lands"),
            (BLOCKED, ""),
            (EFFORT, "2"),
            (LINK, "MR !214"),
        ]),
        ("T2", "pinmux table generator", [
            (STATUS, "review"),
            (DID, "sent MR !214 with the generated table for both boards"),
            (NEXT, ""),
            (BLOCKED, "waiting on Hoa to review !214"),
            (EFFORT, "1"),
            (LINK, "MR !214"),
        ]),
    ]),
    ("zephyr-port", [
        ("T3", "bring up the console UART on the dev board", [
            (STATUS, "blocked"),
            (DID, "-"),
            (NEXT, "wire the pinmux once the board revision is confirmed"),
            (BLOCKED, "the package team has not confirmed which pads the UART lands on"),
            (EFFORT, ""),
            (LINK, ""),
        ]),
    ]),
]
SAMPLE_ASKS = [
    ("Q1", "does the next FPGA image carry the new pinmux table?",
     [(ABOUT, "lsio-driver + T1"), (ANSWER, "")]),
]

MANUAL = [
    "weekly report — YOUR work at the end of ONE week. This file IS the record of that week.",
    "Do not edit it once the week is over. Next week is a NEW file:",
    "    {invoke} --new-week {who}",
    "",
    "1. `## name` starts a domain. `### [T7] title` starts a task inside it.",
    "2. Give every task an id in square brackets and NEVER reuse it. The id is the only thing",
    "   that makes a task the same task next week, so a retitled task keeps its history.",
    "3. status is one of: " + " ".join(STATUSES) + ". Blank means nobody said.",
    "4. `did` is what happened THIS week. Blank means nothing was written down. A dash `-` means",
    "   you deliberately did not touch it. Those are two different answers and both are read.",
    "5. `effort` is days and it is OPTIONAL. Blank shows as TBD and is counted in no total.",
    "   Write `-` if this task is not tracked that way. Nothing is ever estimated for you.",
    "6. `blocked` names who or what is stopping it. Marked blocked with nothing named is reported.",
    "7. A task is finished by writing `status: done`. Deleting it instead records that it left",
    "   the board with no outcome recorded, which is a different and worse fact.",
    "8. `## {questions}` at the end holds a question that belongs to no single task, or to",
    "   several. `about` names them separated by `+`; a dash `-` means it belongs to none.",
    "9. The next free id is {nextid}.",
    "",
    "See the whole history: {invoke} {who}",
]


# ── what the tool found on its own ──────────────────────────────────────────────
class Item(NamedTuple):
    """One thing the tool noticed, as opposed to something a person wrote.

    `kind` exists so the page can say the explanation ONCE per group instead of once per item.
    Six findings that end in the same twenty words are what makes a long list unreadable."""
    kind: str
    text: str


# kind -> (heading, the sentence that is true of every item in the group)
ITEM_KINDS = {
    "form": ("The file itself", ""),
    "silent": ("Tasks with nothing recorded",
               "A task still on the board with an empty `did` says nothing about the week. Write "
               "`-` if you deliberately did not touch it — that is an answer, and silence is not."),
    "nostatus": ("Tasks with no status",
                 "Blank means nobody said. It is never read as `next` and never as `wip`."),
    "badstatus": ("Words this tool does not read as a status",
                  "Carried through exactly as typed and bent onto nothing. The set is: "
                  + ", ".join(f"`{s}`" for s in STATUSES) + "."),
    "noplan": ("Tasks in progress with no `next`",
               "The one line that says what happens after this week is the one nobody writes."),
    "noblock": ("Tasks marked blocked with nothing named as blocking them",
                "`blocked` is only useful if it says who owes what. Otherwise nobody can chase it."),
    "noid": ("Tasks with no id",
             "Without `[an-id]` in the heading this task cannot be matched to itself next week: "
             "retitle it and the page will show one task leaving and another arriving."),
    "ledger": ("The question ledger", ""),
}


# ── one week ────────────────────────────────────────────────────────────────────
class Task(NamedTuple):
    tid: str                 # the id in brackets, "" when nobody wrote one
    domain: str              # slug
    title: str
    fields: dict             # every field, lowercased key -> verbatim value
    line: int

    def get(self, name: str) -> str:
        return self.fields.get(name, "").strip()

    @property
    def status(self) -> str:
        return self.get(STATUS).lower()

    @property
    def key(self) -> tuple:
        # An un-identified task still has to match itself while nothing about it changes, so it
        # is keyed by where it sits and what it is called. Retitle it and the page reports one
        # task gone and another arrived — two facts, which is the honest reading when the file
        # gives no evidence that they are the same work.
        return ("t", self.tid) if self.tid else ("t?", self.domain, self.title)


class Ask(NamedTuple):
    """One question in the ledger."""
    key: tuple
    text: str
    answer: str
    about: tuple = ()        # resolved scope, as (kind, name) pairs
    scoped: bool = True      # False when nobody said what it is about
    raw_about: str = ""      # exactly what was typed, so it carries forward untouched


class Week:
    def __init__(self, path: Path, iso: str) -> None:
        self.path = path
        self.iso = iso
        self.title = iso
        self.error = ""
        self.items: list[Item] = []
        self.domains: list[str] = []          # slugs, in file order
        self.names: dict[str, str] = {}       # slug -> the heading as it was typed
        self.tasks: dict[tuple, Task] = {}
        self.order: list[tuple] = []          # task keys, in file order
        self.asks: list[Ask] = []
        self.has_questions = False
        try:
            self.start, self.end = iso_span(iso)
        except ValueError:
            self.start = self.end = None

    @property
    def span(self) -> str:
        if not self.start:
            return ""
        return f"{self.start.isoformat()} .. {self.end.isoformat()}"

    def name(self, slug: str) -> str:
        return self.names.get(slug, slug)

    def where(self, key: tuple) -> str:
        t = self.tasks.get(key)
        if not t:
            return key[1] if len(key) > 1 else "?"
        return f"[{t.tid}] {t.title}" if t.tid else t.title

    def live_keys(self) -> list[tuple]:
        return [k for k in self.order if self.tasks[k].status not in CLOSED]


def iso_span(iso: str) -> tuple[datetime.date, datetime.date]:
    """`2026-W31` -> the Monday and the Sunday of that ISO week. Raises for a week that does not
    exist, which is the whole reason the week is computed rather than typed twice."""
    m = WEEK_RE.match(iso)
    if not m:
        raise ValueError(f"`{iso}` is not an ISO week — write it as YYYY-Www, e.g. 2026-W31")
    y, w = int(m.group(1)), int(m.group(2))
    start = datetime.date.fromisocalendar(y, w, 1)
    return start, start + datetime.timedelta(days=6)


def weeks_between(a: datetime.date, b: datetime.date) -> int:
    return (b - a).days // 7


def _slug(text: str) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return out or "unnamed"


def _norm_key(k: str) -> str:
    return " ".join(k.split()).lower()


# ── reading a week file ─────────────────────────────────────────────────────────
def parse_week(path: Path, iso: str) -> Week:
    w = Week(path, iso)
    try:
        raw = path.read_bytes()
    except OSError as e:
        w.error = f"could not be opened ({e.__class__.__name__})"
        return w
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        # Deliberately not falling back to a legacy codepage. A silent mis-decode turns a name
        # into mojibake that then reads as a different task for the rest of the history.
        w.error = (f"is not UTF-8 text (byte {e.start}) — open it and save it as UTF-8, or if it "
                   f"is not a report at all, move it out of {WEEKDIR}/")
        return w
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    domain = ""
    cur: dict | None = None          # the task being filled
    curfield = ""
    seen_ids: dict[str, int] = {}
    raw_asks: list[dict] = []
    strays: list[str] = []

    def close_task() -> None:
        nonlocal cur
        if cur is None:
            return
        if cur["domain"] == QUESTIONS:
            raw_asks.append(cur)
        else:
            t = Task(cur["id"], cur["domain"], cur["title"], cur["fields"], cur["line"])
            if t.key in w.tasks:
                w.items.append(Item("form", f"line {cur['line']}: `{cur['title']}` repeats a task "
                                            f"already on this form, so only the first one is "
                                            f"read. Two tasks need two ids."))
            else:
                w.tasks[t.key] = t
                w.order.append(t.key)
        cur = None

    for n, line in enumerate(lines, 1):
        bare = line.strip()
        if not bare:
            curfield = ""
            continue
        if bare.startswith(MANUAL_MARK):
            continue                                     # the manual printed on the form
        if line.startswith(TASK_MARK):
            close_task()
            curfield = ""
            head = line[len(TASK_MARK):].strip()
            m = ID_RE.match(head)
            tid, title = (m.group(1), m.group(2).strip()) if m else ("", head)
            if not title:
                title = tid or "(no title)"
            if not domain:
                w.items.append(Item("form", f"line {n}: `{title}` is written before any `## "
                                            f"domain` heading, so there is nothing to file it "
                                            f"under. It is read into a domain called `unfiled`."))
                domain = "unfiled"
                if domain not in w.domains:
                    w.domains.append(domain)
                    w.names[domain] = "unfiled"
            if tid:
                if tid in seen_ids:
                    w.items.append(Item("form", f"line {n}: the id `{tid}` is used twice on this "
                                                f"form (also at line {seen_ids[tid]}). An id has "
                                                f"to name one thing or it names nothing."))
                seen_ids.setdefault(tid, n)
            elif domain != QUESTIONS:
                w.items.append(Item("noid", f"`{title}` under `{w.name(domain)}` (line {n})"))
            else:
                w.items.append(Item("ledger", f"line {n}: the question `{_short(title)}` has no "
                                              f"id, so next week it cannot be recognised as the "
                                              f"same question."))
            cur = {"id": tid, "title": title, "domain": domain, "fields": {}, "line": n}
            continue
        if line.startswith(DOMAIN_MARK):
            close_task()
            curfield = ""
            head = line[len(DOMAIN_MARK):].strip()
            slug = _slug(head)
            if slug == QUESTIONS:
                w.has_questions = True
            domain = slug
            if slug not in w.domains:
                w.domains.append(slug)
                w.names[slug] = head
            continue
        if line.startswith(TITLE_MARK):
            close_task()
            curfield = ""
            said = [f"{a}-W{b}" for a, b in re.findall(r"(\d{4})-W(\d{2})", line)]
            if said and iso not in said:
                w.items.append(Item("form", f"the title line says `{said[0]}` but this file is "
                                            f"named for `{iso}`. The filename is the record, so "
                                            f"`{iso}` is what was used."))
            continue
        m = FIELD_RE.match(line)
        if m and not line[:1].isspace():
            key, val = _norm_key(m.group(1)), m.group(2).strip()
            if cur is None:
                strays.append(f"line {n}: `{_short(line)}`")
                continue
            known = ASK_FIELDS if cur["domain"] == QUESTIONS else TASK_FIELDS
            if key not in known:
                w.items.append(Item("form", f"line {n}: this tool does not read a field called "
                                            f"`{key}`. It is carried forward untouched and shown "
                                            f"with the task, but nothing is computed from it."))
            if key in cur["fields"]:
                w.items.append(Item("form", f"line {n}: `{key}` is written twice on the same "
                                            f"task, so only the first one is read."))
                curfield = ""
                continue
            cur["fields"][key] = val
            curfield = key
            continue
        if line[:1].isspace() and cur is not None and curfield:
            cur["fields"][curfield] = (cur["fields"][curfield] + "\n" + bare).strip("\n")
            continue
        strays.append(f"line {n}: `{_short(line)}`")
    close_task()

    for s in strays:
        w.items.append(Item("form", f"{s} — this line matches nothing in the form, so it was not "
                                    f"read. A field is written `- name: value` at the start of a "
                                    f"line; anything else belongs under one."))

    _resolve_asks(w, raw_asks, seen_ids)
    if not w.tasks and not w.asks:
        w.items.append(Item("form", "nobody filled this week in. There is not one task on the "
                                    "form, so this file records nothing about that week — which "
                                    "is not the same as a week in which nothing happened."))
    for slug in w.domains:
        if slug in PLACEHOLDER_DOMAINS:
            w.items.append(Item("form", f"`{slug}` is still the placeholder name the blank form "
                                        f"arrives with. Rename it to what the work actually is."))
    _check_tasks(w)
    return w


def _short(s: str, n: int = 60) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _resolve_asks(w: Week, raw_asks: list[dict], seen_ids: dict) -> None:
    """Turn the `## questions` section into Asks, resolving `about` against what is on the form.

    `about` obeys the same three answers as everything else: blank is nobody-said and is reported,
    `-` is somebody-looked-and-it-belongs-to-nothing, and a name is a name. Blank is never read as
    "the whole report", because that would be an empty cell becoming an answer."""
    known_tasks = {w.tasks[k].tid: w.where(k) for k in w.order if w.tasks[k].tid}
    for r in raw_asks:
        qid, text = r["id"], r["title"]
        raw_about = r["fields"].get(ABOUT, "").strip()
        answer = r["fields"].get(ANSWER, "").strip()
        scope: list[tuple[str, str]] = []
        scoped = True
        if not raw_about:
            scoped = False
            w.items.append(Item("ledger", f"question `{qid or _short(text)}` has an empty "
                                          f"`{ABOUT}` — nobody said what it is about. Name the "
                                          f"domains or task ids it touches, separated by "
                                          f"`{ABOUT_SEP}`, or write `-` if it belongs to none of "
                                          f"them."))
        elif raw_about in DASHES:
            pass                                    # about the report, not any one task
        else:
            for tok in [t.strip() for t in raw_about.split(ABOUT_SEP) if t.strip()]:
                hits = []
                if _slug(tok) in w.domains:
                    hits.append(("domain", _slug(tok)))
                if tok in known_tasks:
                    hits.append(("task", tok))
                if not hits:
                    w.items.append(Item("ledger", f"question `{qid or _short(text)}` says it is "
                                                  f"about `{tok}`, which is not a domain or a "
                                                  f"task id on this form."))
                elif len(hits) > 1:
                    w.items.append(Item("ledger", f"question `{qid or _short(text)}` says it is "
                                                  f"about `{tok}`, which is both a domain and a "
                                                  f"task id here. Nothing is guessed from it."))
                else:
                    scope.append(hits[0])
        key = ("q", qid) if qid else ("q?", text)
        if any(a.key == key for a in w.asks):
            w.items.append(Item("ledger", f"the question id `{qid}` is used twice on this form, "
                                          f"so only the first one is read."))
            continue
        w.asks.append(Ask(key, text, answer, tuple(scope), scoped, raw_about))


def _check_tasks(w: Week) -> None:
    """Everything that is true of one task and worth saying out loud."""
    for k in w.order:
        t = w.tasks[k]
        st, name = t.status, w.where(k)
        if not st:
            w.items.append(Item("nostatus", f"{name} — `{w.name(t.domain)}`"))
        elif st not in STATUSES:
            w.items.append(Item("badstatus", f"{name} says `{t.get(STATUS)}`"))
        if st in CLOSED:
            continue
        # Only where somebody has claimed something: `wip` says you are on it, `review` and
        # `blocked` say you are waiting and ought to say whether you checked. A `next` task is a
        # backlog line nobody claimed this week, and reporting every one of those every week
        # would bury the three that matter.
        if st in ("wip", "review", "blocked") and not t.get(DID):
            w.items.append(Item("silent", f"{name} — `{w.name(t.domain)}`, status "
                                          f"`{st or 'blank'}`"))
        if st == "wip" and not t.get(NEXT):
            w.items.append(Item("noplan", f"{name}"))
        if st == "blocked" and not t.get(BLOCKED):
            w.items.append(Item("noblock", f"{name}"))


# ── finding the week files ──────────────────────────────────────────────────────
SUFFIXES = (".md", ".markdown", ".txt")


def discover(who: str) -> tuple[list[tuple[str, Path]], list[str]]:
    """Every week file for one person, oldest first, plus anything worth saying about the folder
    itself. Sorted by the ISO week and then by filename, so two files claiming one week land in a
    stable order on every machine."""
    d = ROOT / WEEKDIR
    notes: list[str] = []
    if not d.is_dir():
        return [], [f"there is no `{WEEKDIR}/` folder next to this tool yet."]
    found, skipped = [], []
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.name.startswith("."):
            continue
        if p.suffix.lower() not in SUFFIXES:
            skipped.append(p.name)
            continue
        stem = p.stem
        if not stem.startswith(who + "-"):
            continue
        iso = stem[len(who) + 1:]
        try:
            iso_span(iso)
        except ValueError as e:
            notes.append(f"`{p.name}` is not named for a week that exists ({e}). It was not read.")
            continue
        found.append((iso, p))
    if skipped:
        notes.append("ignored, because a week file is Markdown: "
                     + ", ".join(f"`{s}`" for s in sorted(skipped)))
    found.sort(key=lambda x: (x[0], x[1].name))
    return found, notes


# ── comparing two weeks ─────────────────────────────────────────────────────────
class Change(NamedTuple):
    kind: str
    key: tuple
    where: str
    text: str


EMPTY_WEEK = Week(Path("(nothing)"), "0001-W01")


def _domain_rename(a: Week, b: Week) -> tuple | None:
    """A domain is only said to have been RENAMED on total evidence: exactly one left, exactly one
    arrived, and the same set of tasks moved across whole. Anything less is two facts."""
    lost = [d for d in a.domains if d not in b.domains and d != QUESTIONS]
    gained = [d for d in b.domains if d not in a.domains and d != QUESTIONS]
    if len(lost) != 1 or len(gained) != 1:
        return None
    ka = {k for k in a.order if a.tasks[k].domain == lost[0]}
    kb = {k for k in b.order if b.tasks[k].domain == gained[0]}
    if ka and ka == kb:
        return lost[0], gained[0], ka
    return None


def diff_pair(a: Week, b: Week) -> list[Change]:
    out: list[Change] = []
    # A week with nothing in it is not evidence about anything. Against the first week of a
    # history — or against a file nobody filled in — every domain is "new" and every question
    # section has "just appeared", which is noise dressed up as news.
    real = bool(a.tasks or a.asks)
    ren = _domain_rename(a, b) if real else None
    if not real:
        pass
    elif ren:
        out.append(Change("domain", (), b.name(ren[1]),
                          f"domain `{a.name(ren[0])}` is now called `{b.name(ren[1])}` — every "
                          f"one of its {len(ren[2])} tasks moved across together"))
    else:
        for d in b.domains:
            if d not in a.domains and d != QUESTIONS:
                out.append(Change("domain", (), b.name(d),
                                  f"a new domain `{b.name(d)}` appeared"))
        for d in a.domains:
            if d not in b.domains and d != QUESTIONS and a.tasks:
                out.append(Change("domain", (), a.name(d),
                                  f"domain `{a.name(d)}` is not on this week's report"))
    moved_by_rename = ren[2] if ren else set()

    for k in list(a.order) + [k for k in b.order if k not in a.tasks]:
        ta, tb = a.tasks.get(k), b.tasks.get(k)
        if ta and not tb:
            # Silence closes nothing: a week nobody filled in is not a week in which everything
            # was abandoned, so a file with no tasks at all reports itself and nothing else.
            if ta.status in CLOSED or not b.tasks:
                continue
            out.append(Change("gone", k, a.where(k),
                              f"{a.where(k)} left the board with no outcome recorded — it was "
                              f"`{ta.status or 'blank'}` last week and it is not on this one. "
                              f"Deleting a task is not the same as finishing it."))
            continue
        if tb and not ta:
            out.append(Change("new", k, b.where(k),
                              f"{b.where(k)} appeared under `{b.name(tb.domain)}`"))
        else:
            if ta.domain != tb.domain and k not in moved_by_rename:
                out.append(Change("moved", k, b.where(k),
                                  f"{b.where(k)} moved from `{a.name(ta.domain)}` to "
                                  f"`{b.name(tb.domain)}`"))
            if ta.title != tb.title and tb.tid:
                out.append(Change("reword", k, b.where(k),
                                  f"`{tb.tid}` was retitled: “{ta.title}” → “{tb.title}”"))
            sa, sb = ta.status, tb.status
            if sa != sb:
                kind = "finished" if sb == "done" else "dropped" if sb == "dropped" else "status"
                out.append(Change(kind, k, b.where(k),
                                  f"{b.where(k)}: {_say_status(sa)} → {_say_status(sb)}"))
            for f, word in ((NEXT, "the plan"), (BLOCKED, "what is blocking it")):
                va, vb = ta.get(f), tb.get(f)
                if va != vb:
                    out.append(Change(f, k, b.where(k), _field_line(b.where(k), word, va, vb)))
        did = tb.get(DID)
        if did and did not in DASHES:
            out.append(Change("worked", k, b.where(k), f"{b.where(k)}: {did}"))
    out.extend(_ask_changes(a, b))
    return out


def _say_status(s: str) -> str:
    if not s:
        return "blank (nobody said)"
    if s in STATUSES:
        return f"`{s}` ({STATUSES[s][0]})"
    return f"`{s}` (not a status this tool reads)"


def _field_line(where: str, word: str, va: str, vb: str) -> str:
    if va and not vb:
        return f"{where}: {word} was cleared — it said “{_short(va, 90)}”"
    if vb and not va:
        return f"{where}: {word} is now “{_short(vb, 90)}”"
    return f"{where}: {word} changed — “{_short(va, 70)}” → “{_short(vb, 70)}”"


def _ask_changes(a: Week, b: Week) -> list[Change]:
    """The ledger's own events. A week with no `## questions` section at all closes nothing: a
    section somebody stopped carrying is a filing accident, not a room full of settled questions."""
    out: list[Change] = []
    if not (a.has_questions and b.has_questions):
        if a.has_questions != b.has_questions and (a.asks or b.asks) and (a.tasks or a.asks):
            out.append(Change("ledger", (), "questions",
                              "the question section is on one of these two weeks and not the "
                              "other, so nothing in it was closed or dropped by this"))
        return out
    before = {x.key: x for x in a.asks}
    after = {x.key: x for x in b.asks}
    for k in list(before) + [x for x in after if x not in before]:
        qa, qb = before.get(k), after.get(k)
        name = f"`{k[1]}`" if k[0] == "q" else "a question"
        if qa and not qb:
            if not qa.answer:
                out.append(Change("q-dropped", k, name,
                                  f"{name} was dropped with no answer: “{_short(qa.text, 90)}”"))
            continue
        if qb and not qa:
            out.append(Change("q-raised", k, name, f"{name} was raised: “{qb.text}”"))
            if qb.answer:
                out.append(Change("q-answered", k, name,
                                  f"{name} was answered the same week: “{qb.answer}”"))
            continue
        if qa.text != qb.text and not (qa.answer and qa.answer == qb.answer):
            out.append(Change("q-reword", k, name,
                              f"{name} was reworded: “{qa.text}” → “{qb.text}”"))
        if qa.text != qb.text and qa.answer and qa.answer == qb.answer:
            # A new question typed beside a previous answer is refused rather than credited with
            # it. Letting that read as settled turns a typing shortcut into a closed question.
            out.append(Change("ledger", k, name,
                              f"{name} now asks something else — “{_short(qb.text, 70)}” — while "
                              f"still carrying the answer to “{_short(qa.text, 70)}”. Nothing was "
                              f"closed by this; give the new question its own id."))
        if qb.answer and not qa.answer:
            out.append(Change("q-answered", k, name,
                              f"{name} was answered: “{qb.answer}”"))
        elif qa.answer and qb.answer and qa.answer != qb.answer:
            out.append(Change("ledger", k, name,
                              f"{name}: the answer was rewritten — “{_short(qa.answer, 70)}” → "
                              f"“{_short(qb.answer, 70)}”"))
    return out


# ── the history, as runs ────────────────────────────────────────────────────────
def _shape(t: Task) -> tuple:
    """What has to change for a task to count as having moved. `did` is handled separately: it is
    a fact about one week, not a state that persists."""
    return (t.status, t.title, t.domain, t.get(NEXT), t.get(BLOCKED))


def task_log(live: list[Week]) -> dict:
    """key -> what the history says about one task: when it first appeared, when it last moved,
    when it left, and what it was doing at every week in between."""
    log: dict[tuple, dict] = {}
    for i, w in enumerate(live):
        for k in w.order:
            t = w.tasks[k]
            r = log.get(k)
            if r is None:
                r = log[k] = {"first": i, "last": i, "moved": i, "seen": {}, "left": None,
                              "status": t.status, "task": t, "statfrom": i}
            else:
                prev = r["task"]
                if _shape(prev) != _shape(t) or (t.get(DID) and t.get(DID) not in DASHES):
                    r["moved"] = i
                # Kept apart from `moved` on purpose: "blocked for four weeks" and "nothing about
                # it has changed for four weeks" are two different sentences, and a task that was
                # blocked only last week must not be reported as blocked since it appeared.
                if prev.status != t.status:
                    r["statfrom"] = i
                r["last"], r["status"], r["task"] = i, t.status, t
            r["seen"][i] = t
    for k, r in log.items():
        last = r["last"]
        # A task is only "gone" if a LATER week that actually has a board does not carry it.
        for j in range(last + 1, len(live)):
            if live[j].tasks:
                r["left"] = j
                break
    return log


def question_log(live: list[Week]) -> dict:
    """key -> the list of runs for one question. The same shape the sizing tool uses, because the
    lifecycle is the same one: raised, maybe reworded, then answered or dropped."""
    log: dict[tuple, list] = {}
    prev_closed: dict[tuple, dict] = {}
    weeks = [w for w in live if w.has_questions]
    for i, w in enumerate(weeks):
        here = {x.key: x for x in w.asks}
        for k, ask in here.items():
            runs = log.setdefault(k, [])
            run = runs[-1] if runs and not runs[-1]["closed"] else None
            if run is None:
                closed = prev_closed.get(k)
                if closed and closed["answer"] == ask.answer and closed["text"] == ask.text:
                    continue                       # still listed, already settled — not an event
                run = {"raised": i, "text": ask.text, "answer": "", "answered": None,
                       "closed": False, "dropped": False, "about": ask.about,
                       "scoped": ask.scoped, "last": i}
                runs.append(run)
            run["text"], run["about"], run["scoped"], run["last"] = (ask.text, ask.about,
                                                                     ask.scoped, i)
            if ask.answer:
                run["answer"], run["answered"], run["closed"] = ask.answer, i, True
                prev_closed[k] = {"answer": ask.answer, "text": ask.text}
        for k, runs in log.items():
            run = runs[-1]
            if not run["closed"] and k not in here:
                run["dropped"], run["closed"] = True, True
    for runs in log.values():
        for r in runs:
            r["raised_iso"] = weeks[r["raised"]].iso
            r["last_iso"] = weeks[r["last"]].iso
            r["answered_iso"] = weeks[r["answered"]].iso if r["answered"] is not None else ""
            r["span"] = weeks_between(weeks[r["raised"]].start,
                                      weeks[r["answered"] if r["answered"] is not None
                                            else r["last"]].start)
    return log


def waiting_questions(live: list[Week]) -> int:
    """One number, derived in one place. Two counts of the same thing disagree eventually."""
    return sum(1 for runs in question_log(live).values() for r in runs
               if not r["answer"] and not r["dropped"])


def gaps(live: list[Week]) -> list[str]:
    """Weeks with no file between two weeks that have one. A missing week is not an empty week and
    the difference matters when the page says how long something has been sitting."""
    out = []
    for a, b in zip(live, live[1:]):
        n = weeks_between(a.start, b.start)
        if n > 1:
            miss = [_iso_of(a.start + datetime.timedelta(days=7 * i)) for i in range(1, n)]
            out.append(f"no report between `{a.iso}` and `{b.iso}` — "
                       + ", ".join(f"`{m}`" for m in miss) + " "
                       + ("is" if len(miss) == 1 else "are") + " missing, so nothing on this page "
                       "records what happened in "
                       + ("that week" if len(miss) == 1 else "those weeks") + ".")
    return out


def _iso_of(d: datetime.date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


# ── effort, which is optional and never invented ────────────────────────────────
EFFORT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:[-–—]\s*(\d+(?:\.\d+)?)\s*)?(?:\((.*)\))?\s*$")


def effort_of(t: Task) -> tuple[str, float | None, str]:
    """-> (state, days, shown). state is one of TBD / none / days / verbatim.

    Blank is TBD: nobody wrote it down. It is never read as zero and never lands in a total."""
    raw = t.get(EFFORT)
    if not raw:
        return "TBD", None, "TBD"
    if raw in DASHES:
        return "none", None, "—"
    m = EFFORT_RE.match(raw)
    if not m:
        return "verbatim", None, raw
    lo = float(m.group(1))
    hi = float(m.group(2)) if m.group(2) else None
    mid = lo if hi is None else (lo + hi) / 2
    shown = _num(lo) if hi is None else f"{_num(lo)}–{_num(hi)}"
    if m.group(3):
        shown += f" ({m.group(3).strip()})"
    return "days", mid, shown


def _num(x: float) -> str:
    return str(int(x)) if x == int(x) else f"{x:g}"


def effort_total(week: Week, keys: list[tuple]) -> str:
    """A total that says out loud how much of itself is missing — the only honest way to add up a
    column somebody was never required to fill in."""
    days, tbd, none = 0.0, 0, 0
    for k in keys:
        state, d, _ = effort_of(week.tasks[k])
        if state == "days":
            days += d or 0
        elif state == "TBD":
            tbd += 1
        elif state == "none":
            none += 1
    parts = [f"{_num(days)}d counted"]
    if tbd:
        parts.append(f"{tbd} TBD")
    if none:
        parts.append(f"{none} not tracked")
    return ", ".join(parts)


# ── the page ────────────────────────────────────────────────────────────────────
def _h(s) -> str:
    return html.escape(str(s), quote=True)


def _t(s) -> str:
    """Prose as it belongs on the page: escaped, `backticks` become code, newlines survive."""
    out = _h(s)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    return out.replace("\n", "<br>")


CSS = """
:root{--red:#c8102e;--red-ink:#a30d24;--red-wash:#fdeef1;
 --ink:#17161b;--ink-2:#2b2a28;--ink-3:#57544e;--paper:#fff;--paper-2:#faf8f6;--paper-3:#f4f1ed;
 --line:#e3ded7;--line-2:#cdc6bc;
 --s-next:#57544e;--s-next-w:#f1eeea;--s-wip:#1a5c86;--s-wip-w:#e7f0f7;
 --s-review:#8a6100;--s-review-w:#fbf2d6;--s-blocked:#b30f28;--s-blocked-w:#fdeaee;
 --s-done:#1f5c3f;--s-done-w:#e5f2ea;--s-dropped:#8c877d;--s-dropped-w:#f1eeea;
 --s-none:#8c877d;--ask:#6d5310;--ask-wash:#fcf3d8}
*{box-sizing:border-box}
html,body{margin:0;padding:0;max-width:100%;overflow-x:hidden}
body{background:var(--paper);color:var(--ink-2);
 font:400 17.5px/1.55 ui-sans-serif,system-ui,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
code,.mono,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace}
h1,h2,h3,h4{margin:0;line-height:1.15;color:var(--ink);font-weight:750;letter-spacing:-.01em}
a{color:var(--red-ink)}
.wrap{max-width:1500px;margin:0 auto;padding:0 26px}
.topbar{height:10px;background:var(--red)}
header.head{border-bottom:3px solid var(--red);background:var(--paper)}
.head-in{padding:28px 0 20px;display:flex;flex-wrap:wrap;gap:24px;align-items:flex-end;
 justify-content:space-between}
.eyebrow{font-size:14.5px;font-weight:750;letter-spacing:.16em;text-transform:uppercase;
 color:var(--red);margin-bottom:9px}
h1{font-size:clamp(32px,4.2vw,50px)}
h1 .dim{color:var(--ink-3);font-weight:500}
.sub{margin-top:11px;font-size:18px;color:var(--ink-2);max-width:80ch}
.headmeta{font-size:15.5px;color:var(--ink-3);text-align:right;line-height:1.7}
.headmeta b{color:var(--ink);font-weight:700}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:2px;
 background:var(--line);border-top:1px solid var(--line);border-bottom:3px solid var(--red)}
.stat{background:var(--paper);padding:18px 16px 16px}
.stat .n{font-size:clamp(34px,4vw,52px);font-weight:800;line-height:.95;letter-spacing:-.035em;
 color:var(--ink)}
.stat.neg .n{color:var(--red)}
.stat .k{margin-top:8px;font-size:15px;font-weight:700;color:var(--ink-2)}
.stat .h{margin-top:4px;font-size:14.5px;color:var(--ink-3);line-height:1.4}
.tabs{display:flex;flex-wrap:wrap;border-bottom:2px solid var(--line);margin-top:24px}
.tab{appearance:none;border:0;background:transparent;font:inherit;font-size:17.5px;font-weight:700;
 color:var(--ink-3);padding:12px 20px;cursor:pointer;border-bottom:5px solid transparent;
 margin-bottom:-2px}
.tab:hover{color:var(--ink);background:var(--paper-2)}
.tab[aria-selected=true]{color:var(--red-ink);border-bottom-color:var(--red)}
.tab .c{font-size:14.5px;color:var(--ink-3);font-weight:600;margin-left:7px;
 font-variant-numeric:tabular-nums}
.tab[aria-selected=true] .c{color:var(--red-ink)}
.panel{display:none;padding:8px 0 60px}
.panel.on{display:block}
.secthead{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;margin:28px 0 12px;
 padding-bottom:9px;border-bottom:2px solid var(--red)}
.secthead h2{font-size:24px}
.secthead .note{font-size:15.5px;color:var(--ink-3);max-width:110ch}
.dom{margin:22px 0 0;border:2px solid var(--line-2);background:var(--paper)}
.dom>.dh{padding:11px 16px;background:var(--paper-3);border-bottom:2px solid var(--line-2);
 display:flex;justify-content:space-between;align-items:baseline;gap:14px;flex-wrap:wrap}
.dom>.dh h3{font-size:19px}
.dom>.dh .meta{font-size:14.5px;color:var(--ink-3);font-variant-numeric:tabular-nums}
.dom>.db{padding:6px 16px 14px}
.st{display:inline-block;font-size:13px;font-weight:850;letter-spacing:.05em;text-transform:
 uppercase;padding:2px 8px;border:2px solid;white-space:nowrap;font-variant-numeric:tabular-nums}
.st-next{color:var(--s-next);border-color:var(--s-next);background:var(--s-next-w)}
.st-wip{color:var(--s-wip);border-color:var(--s-wip);background:var(--s-wip-w)}
.st-review{color:var(--s-review);border-color:var(--s-review);background:var(--s-review-w)}
.st-blocked{color:var(--s-blocked);border-color:var(--s-blocked);background:var(--s-blocked-w)}
.st-done{color:var(--s-done);border-color:var(--s-done);background:var(--s-done-w)}
.st-dropped{color:var(--s-dropped);border-color:var(--s-dropped);background:var(--s-dropped-w)}
.st-none{color:var(--s-none);border-color:var(--s-none);border-style:dashed;background:var(--paper)}
.st-bad{color:var(--red-ink);border-color:var(--red-ink);background:var(--red-wash)}
.tk{padding:12px 0;border-bottom:1px solid var(--line)}
.tk:last-child{border-bottom:0}
.tk .tt{display:flex;gap:11px;align-items:baseline;flex-wrap:wrap}
.tk .tid{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:15px;font-weight:800;
 color:var(--ink-3)}
.tk .tn{font-size:17.5px;font-weight:750;color:var(--ink);overflow-wrap:anywhere}
.tk .ag{font-size:14px;color:var(--ink-3);font-variant-numeric:tabular-nums}
/* A hanging indent, not a first-line one. With `min-width` on the label, a value long enough to
   wrap put its second line back under the label and the column vanished exactly when it was
   needed most. padding + negative text-indent keeps the column for a value of any length. */
.tk .ln{margin-top:5px;font-size:16.5px;color:var(--ink-2);max-width:100ch;
 padding-left:82px;text-indent:-82px;overflow-wrap:anywhere}
.tk .ln .lb{display:inline-block;width:82px;text-indent:0;font-size:13px;font-weight:850;
 letter-spacing:.05em;text-transform:uppercase;color:var(--ink-3);vertical-align:top}
.tk .ln.did{color:var(--ink)}
.tk .ln.blk .lb{color:var(--s-blocked)}
.tk .ln.none{color:var(--ink-3);font-style:italic}
.quiet{font-size:15.5px;color:var(--ink-3);padding:10px 0}
.chgs{list-style:none;margin:0;padding:0}
.chgs li{padding:8px 0 8px 14px;border-left:5px solid var(--line-2);margin-bottom:7px;
 font-size:16.5px;overflow-wrap:anywhere}
.chgs li .k{display:inline-block;font-size:12.5px;font-weight:850;letter-spacing:.06em;
 text-transform:uppercase;border:2px solid var(--line-2);color:var(--ink-3);padding:0 6px;
 margin-right:9px;vertical-align:1px}
.chgs li.k-finished{border-left-color:var(--s-done)}
.chgs li.k-finished .k{border-color:var(--s-done);color:var(--s-done)}
.chgs li.k-gone,.chgs li.k-q-dropped{border-left-color:var(--red)}
.chgs li.k-gone .k,.chgs li.k-q-dropped .k{border-color:var(--red);color:var(--red-ink)}
.chgs li.k-status,.chgs li.k-new{border-left-color:var(--s-wip)}
.chgs li.k-status .k,.chgs li.k-new .k{border-color:var(--s-wip);color:var(--s-wip)}
.chgs li.k-q-raised,.chgs li.k-ledger{border-left-color:var(--ask)}
.chgs li.k-q-raised .k,.chgs li.k-ledger .k{border-color:var(--ask);color:var(--ask)}
.wk{margin:30px 0 0}
.wk .wh{display:flex;gap:13px;align-items:baseline;flex-wrap:wrap;margin-bottom:11px;
 padding-bottom:7px;border-bottom:2px solid var(--line-2)}
.wk .wh h3{font-size:20px}
.wk .wh .sp{font-size:14.5px;color:var(--ink-3);font-variant-numeric:tabular-nums}
.tblbox{border:2px solid var(--line-2);overflow:auto;max-width:100%;background:var(--paper);
 max-height:76vh}
/* The scrollbar of a wide table belongs on screen. Scrolling INSIDE the box keeps it there, and
   the first column stays put so you never lose which task a row is. */
.tl{border-collapse:collapse;font-size:15.5px}
.tl th,.tl td{border-bottom:1px solid var(--line);padding:6px 9px;white-space:nowrap}
.tl thead th{position:sticky;top:0;z-index:3;background:var(--red);color:#fff;font-size:13px;
 letter-spacing:.04em;text-transform:uppercase;font-weight:750}
.tl thead th.f{left:0;z-index:5}
.tl td.f{position:sticky;left:0;background:var(--paper);z-index:2;font-weight:750;
 max-width:36ch;overflow:hidden;text-overflow:ellipsis}
.tl tr:hover td{background:var(--paper-2)}
.tl tr:hover td.f{background:var(--paper-2)}
.tl tr.dm td{background:var(--paper-3);font-size:13px;font-weight:850;letter-spacing:.06em;
 text-transform:uppercase;color:var(--ink-2)}
.tl tr.dm td.f{background:var(--paper-3);position:sticky;left:0;z-index:2}
.tl td.c{text-align:center;font-size:12.5px;font-weight:800;letter-spacing:.03em}
.tl td.gapc{background:repeating-linear-gradient(45deg,var(--paper-3),var(--paper-3)5px,
 var(--paper)5px,var(--paper)10px)}
.tl td.miss{background:repeating-linear-gradient(135deg,var(--red-wash),var(--red-wash)6px,
 var(--paper)6px,var(--paper)12px)}
.tl thead th.miss{background:var(--ink-3);font-style:italic}
/* Every wide table gets a box that scrolls. Without one the table simply grows past the page and
   `overflow-x:hidden` on the body cuts the right of it off with no scrollbar to get it back. */
.tblwide{overflow-x:auto;max-width:100%}
.tbl{width:100%;border-collapse:collapse;font-size:16px}
.tbl th,.tbl td{border-bottom:1px solid var(--line);padding:9px 11px;text-align:left;
 vertical-align:top;overflow-wrap:break-word}
.tbl thead th{background:var(--paper-3);font-size:13px;letter-spacing:.05em;text-transform:
 uppercase;color:var(--ink-2);border-bottom:2px solid var(--line-2)}
.tbl td.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;font-weight:750}
.tbl tr:hover td{background:var(--paper-2)}
.kgrp{border:2px solid var(--line);margin:0 0 14px;background:var(--paper)}
.kgrp .kh{padding:9px 15px;background:var(--paper-3);font-size:13.5px;font-weight:850;
 letter-spacing:.05em;text-transform:uppercase;color:var(--ink-2);display:flex;
 justify-content:space-between;gap:12px;align-items:baseline}
.kgrp .kh .n{font-size:14px;font-variant-numeric:tabular-nums;color:var(--ink-3)}
.kgrp .kw{padding:9px 15px 0;font-size:15.5px;color:var(--ink-3);max-width:110ch}
.kgrp ul{margin:8px 0 12px;padding:0 15px 0 34px}
.kgrp li{margin:5px 0;font-size:16px;overflow-wrap:anywhere}
.qa{border:2px solid var(--line-2);margin:0 0 12px;background:var(--paper)}
.qa .qh{padding:10px 15px;display:flex;gap:12px;align-items:baseline;flex-wrap:wrap;
 background:var(--ask-wash);border-bottom:2px solid var(--line)}
.qa .qh .qid{font-family:ui-monospace,Menlo,Consolas,monospace;font-weight:800;color:var(--ask)}
.qa .qh .sc{font-size:14px;color:var(--ink-3)}
.qa .qb{padding:11px 15px}
.qa .qq{font-size:17px;color:var(--ink);overflow-wrap:anywhere}
.qa .qan{margin-top:8px;font-size:16.5px;color:var(--s-done);overflow-wrap:anywhere}
.qa .qan::before{content:"answered  ";font-size:12.5px;font-weight:850;letter-spacing:.06em;
 text-transform:uppercase;color:var(--ink-3)}
.qa .qwait{margin-top:8px;font-size:15.5px;color:var(--ask)}
details.fold{border:2px solid var(--line);background:var(--paper-2);margin:14px 0}
details.fold>summary{padding:11px 15px;cursor:pointer;font-weight:750;color:var(--ink-2)}
details.fold>div{padding:0 15px 12px}
details.wkf{border:2px solid var(--line-2);background:var(--paper);margin:11px 0}
details.wkf>summary{padding:10px 15px;cursor:pointer;background:var(--paper-3)}
details.wkf>summary:hover{background:var(--paper-2)}
details.wkf[open]>summary{border-bottom:2px solid var(--line-2)}
details.wkf>summary b{font-size:19px;color:var(--ink);font-weight:750;letter-spacing:-.01em;
 margin-right:13px}
details.wkf>summary .sp{font-size:14.5px;color:var(--ink-3);font-variant-numeric:tabular-nums}
details.wkf>.wkb{padding:12px 15px 6px}
/* pre-wrap, not pre: a paragraph somebody wrote as one long line was one 10,000px line here, and
   the block exists to be READ before it is copied. Soft wrapping is not copied, so what lands in
   the email is still the line that was typed. */
pre.copy{background:var(--paper-3);border:2px solid var(--line-2);padding:16px;overflow-x:auto;
 font-size:14.5px;line-height:1.5;white-space:pre-wrap;overflow-wrap:anywhere;color:var(--ink)}
.legend{margin-top:34px;border-top:2px solid var(--line);padding-top:16px;font-size:15.5px;
 color:var(--ink-3)}
.legend .legrow{margin:7px 0;display:flex;gap:12px;align-items:baseline;flex-wrap:wrap}
.legend .lb{min-width:11em;font-weight:800;color:var(--ink-2);font-size:14.5px}
footer{border-top:3px solid var(--red);margin-top:40px;padding:20px 0 46px;font-size:15px;
 color:var(--ink-3)}
/* A fold is a way of reading, never a way of leaving something out, so a printed copy carries
   every week whether or not it happened to be open on screen. */
@media print{.tabs{display:none}.panel{display:block!important}.tblbox{max-height:none}
 .tblwide{overflow:visible}
 details>.wkb,details.fold>div{display:block!important}
 details::details-content{content-visibility:visible!important;display:block!important}}
"""

SCRIPT = """
(function(){
 var tabs=[].slice.call(document.querySelectorAll('.tab'));
 function go(id){tabs.forEach(function(t){var on=t.dataset.p===id;t.setAttribute('aria-selected',
  on?'true':'false');var p=document.getElementById(t.dataset.p);if(p)p.classList.toggle('on',on);});}
 tabs.forEach(function(t){t.addEventListener('click',function(){go(t.dataset.p);});});
})();
"""


def _st_html(s: str) -> str:
    if not s:
        return '<span class="st st-none" title="nobody said">no status</span>'
    if s not in STATUSES:
        return f'<span class="st st-bad" title="not a status this tool reads">{_h(s)}</span>'
    return f'<span class="st st-{s}" title="{_h(STATUSES[s][1])}">{_h(s)}</span>'


def _task_block(w: Week, k: tuple, log: dict, extra: str = "") -> str:
    t = w.tasks[k]
    r = log.get(k, {})
    bits = [f'<div class="tk"><div class="tt"><span class="tid">'
            f'{_h("[" + t.tid + "]") if t.tid else "[no id]"}</span>'
            f'<span class="tn">{_h(t.title)}</span>{_st_html(t.status)}']
    if r:
        first, moved = r["first"], r["moved"]
        opened = weeks_between(WEEK_AT[first].start, w.start)
        still = weeks_between(WEEK_AT[moved].start, w.start)
        say = f"on the board {_weeks(opened)}"
        if still and t.status not in CLOSED:
            say += f" · nothing has changed for {_weeks(still)}"
        bits.append(f'<span class="ag">{_h(say)}</span>')
    bits.append("</div>")
    did = t.get(DID)
    if did in DASHES:
        bits.append('<div class="ln none"><span class="lb">did</span>deliberately not touched '
                    'this week</div>')
    elif did:
        bits.append(f'<div class="ln did"><span class="lb">did</span>{_t(did)}</div>')
    elif t.status not in CLOSED:
        bits.append('<div class="ln none"><span class="lb">did</span>nothing written down for '
                    'this week</div>')
    if t.get(BLOCKED):
        since = ""
        if r and t.status == "blocked":
            n = weeks_between(WEEK_AT[r["statfrom"]].start, w.start)
            since = f' <span class="ag">— blocked {_weeks(n)}</span>'
        bits.append(f'<div class="ln blk"><span class="lb">blocked</span>{_t(t.get(BLOCKED))}'
                    f'{since}</div>')
    if t.get(NEXT):
        bits.append(f'<div class="ln"><span class="lb">next</span>{_t(t.get(NEXT))}</div>')
    state, _, shown = effort_of(t)
    if state != "none":
        bits.append(f'<div class="ln{" none" if state == "TBD" else ""}">'
                    f'<span class="lb">effort</span>{_t(shown)}'
                    f'{" — nobody wrote it down" if state == "TBD" else ""}</div>')
    if t.get(LINK):
        bits.append(f'<div class="ln"><span class="lb">link</span>{_t(t.get(LINK))}</div>')
    for key, val in t.fields.items():
        if key not in TASK_FIELDS and val:
            bits.append(f'<div class="ln"><span class="lb">{_h(key)}</span>{_t(val)}'
                        f' <em>(carried through; nothing is computed from it)</em></div>')
    if extra:
        bits.append(extra)
    bits.append("</div>")
    return "".join(bits)


def _weeks(n: int) -> str:
    return "this week" if n == 0 else ("1 week" if n == 1 else f"{n} weeks")


WEEK_AT: list[Week] = []          # set once per render; the page never reads a clock


def render_week(live: list[Week], changes: list[Change], log: dict) -> str:
    """The newest week, written out the way it would be sent. This is the report."""
    w = live[-1]
    by_key: dict[tuple, list[Change]] = {}
    for c in changes:
        if c.key:
            by_key.setdefault(c.key, []).append(c)
    out = [f'<div class="secthead"><h2>{_h(w.iso)}</h2><div class="note">'
           f'{_h(w.span)} — everything below is either something you wrote in this week\'s file '
           f'or a comparison with the week before it. Nothing is estimated.</div></div>']
    gone = [c for c in changes if c.kind == "gone"]
    for slug in w.domains:
        if slug == QUESTIONS:
            continue
        keys = [k for k in w.order if w.tasks[k].domain == slug]
        if not keys:
            continue
        moved = [k for k in keys if by_key.get(k)]
        stillk = [k for k in keys if not by_key.get(k)]
        head = (f'<div class="dom"><div class="dh"><h3>{_h(w.name(slug))}</h3>'
                f'<div class="meta">{len(keys)} task{"" if len(keys) == 1 else "s"} · '
                f'{_h(effort_total(w, keys))}</div></div><div class="db">')
        body = []
        for k in moved:
            marks = []
            for c in by_key[k]:
                if c.kind in ("finished", "dropped", "new", "status", "moved", "reword",
                              NEXT, BLOCKED):
                    marks.append(f'<div class="ln"><span class="lb">{_h(_kindword(c.kind))}</span>'
                                 f'{_t(_without_lead(c))}</div>')
            body.append(_task_block(w, k, log, "".join(marks)))
        for k in stillk:
            body.append(_task_block(w, k, log))
        out.append(head + "".join(body) + "</div></div>")
    if gone:
        out.append('<div class="secthead"><h2>Left the board</h2><div class="note">These were on '
                   'last week\'s report and are not on this one, and none of them was marked '
                   '<code>done</code> or <code>dropped</code>. Deleting a task is not the same as '
                   'finishing it, so the page says so rather than letting it disappear.</div></div>'
                   '<ul class="chgs">'
                   + "".join(f'<li class="k-gone"><span class="k">gone</span>{_t(c.text)}</li>'
                             for c in gone) + "</ul>")
    out.append('<div class="secthead"><h2>Plain text</h2><div class="note">The same week with no '
               'styling, to paste into an email or a chat window.</div></div>'
               f'<pre class="copy">{_h(plain_report(live, changes, log))}</pre>')
    return "".join(out)


def _without_lead(c: Change) -> str:
    """Drop the task's own name off the front of a change sentence.

    In the week tab the name is the heading directly above the line, so leading with it again says
    it twice, and a long title buries the sentence underneath it. Movement keeps the full name,
    because there is no heading over it there and the sentence has to say what it is about."""
    t = c.text
    if c.where and t.startswith(c.where):
        t = t[len(c.where):]
        t = t[2:] if t.startswith(": ") else t.lstrip()
    return t


def _kindword(kind: str) -> str:
    return {"finished": "finished", "dropped": "dropped", "new": "new", "status": "status",
            "moved": "moved", "reword": "retitled", NEXT: "plan", BLOCKED: "blocker"}.get(kind,
                                                                                          kind)


def plain_report(live: list[Week], changes: list[Change], log: dict) -> str:
    """The week as text. Deterministic, no styling, nothing here that is not on the page."""
    w = live[-1]
    by_key: dict[tuple, list[Change]] = {}
    for c in changes:
        if c.key:
            by_key.setdefault(c.key, []).append(c)
    lines = [f"weekly report — {w.iso} ({w.span})", ""]
    for slug in w.domains:
        if slug == QUESTIONS:
            continue
        keys = [k for k in w.order if w.tasks[k].domain == slug]
        if not keys:
            continue
        lines.append(w.name(slug))
        quiet = []
        for k in keys:
            t = w.tasks[k]
            did = t.get(DID)
            events = [c for c in by_key.get(k, []) if c.kind != "worked"]
            if not did and not events:
                quiet.append(t.tid or t.title)
                continue
            tag = "DONE" if t.status == "done" else (t.status or "?").upper()
            lines.append(f"  {tag:<8}{('[' + t.tid + '] ') if t.tid else ''}{t.title}")
            if did and did not in DASHES:
                for part in did.split("\n"):
                    lines.append(f"          {part}")
            elif did in DASHES:
                lines.append("          (deliberately not touched this week)")
            if t.status == "blocked" and t.get(BLOCKED):
                r = log.get(k, {})
                since = weeks_between(WEEK_AT[r["statfrom"]].start, w.start) if r else 0
                lines.append(f"          blocked {_weeks(since)}: {_short(t.get(BLOCKED), 90)}")
        if quiet:
            lines.append(f"  no change: {', '.join(quiet)}")
        lines.append("")
    gone = [c for c in changes if c.kind == "gone"]
    if gone:
        lines.append("left the board with no outcome recorded")
        for c in gone:
            lines.append(f"  {c.where}")
        lines.append("")
    waiting = [(k, r) for k, runs in question_log(live).items() for r in runs
               if not r["answer"] and not r["dropped"]]
    if waiting:
        lines.append("open questions")
        for k, r in sorted(waiting, key=lambda x: (-x[1]["span"], str(x[0]))):
            tag = f"[{k[1]}] " if k[0] == "q" else ""
            lines.append(f"  {tag}{r['text']}  (open {_weeks(r['span'])})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_board(live: list[Week], log: dict) -> str:
    w = live[-1]
    out = ['<div class="secthead"><h2>The board</h2><div class="note">Every task still on the '
           'newest report. <b>On the board</b> counts calendar weeks since it first appeared; '
           '<b>still</b> counts weeks since anything about it last changed. No threshold is '
           'applied to either — the numbers are here and the judgement is yours.</div></div>']
    for slug in w.domains:
        if slug == QUESTIONS:
            continue
        keys = [k for k in w.order if w.tasks[k].domain == slug and
                w.tasks[k].status not in CLOSED]
        if not keys:
            continue
        rows = []
        for k in sorted(keys, key=lambda k: -weeks_between(WEEK_AT[log[k]["moved"]].start,
                                                           w.start)):
            t = w.tasks[k]
            r = log[k]
            opened = weeks_between(WEEK_AT[r["first"]].start, w.start)
            still = weeks_between(WEEK_AT[r["moved"]].start, w.start)
            _, _, eff = effort_of(t)
            rows.append(f"<tr><td class='mono'>{_h(t.tid or '—')}</td><td><b>{_h(t.title)}</b>"
                        f"{('<br><span class=ag>' + _t(t.get(NEXT)) + '</span>') if t.get(NEXT) else ''}"
                        f"</td><td>{_st_html(t.status)}</td>"
                        f"<td class='n'>{opened}</td><td class='n'>{still}</td>"
                        f"<td>{_t(t.get(BLOCKED)) or '—'}</td><td class='n'>{_h(eff)}</td></tr>")
        out.append(f'<div class="secthead" style="border-bottom-width:1px"><h2>{_h(w.name(slug))}'
                   f'</h2><div class="note">{_h(effort_total(w, keys))}</div></div>'
                   f'<div class="tblwide"><table class="tbl">'
                   f'<thead><tr><th>id</th><th>task</th><th>status</th>'
                   f'<th>on the board</th><th>still</th><th>blocked by</th><th>effort</th></tr>'
                   f'</thead><tbody>' + "".join(rows) + "</tbody></table></div>")
    if len(out) == 1:
        out.append('<p class="quiet">Nothing is on the board.</p>')
    return "".join(out)


MOVE_ORDER = ["gone", "finished", "dropped", "new", "status", "moved", "reword", "worked",
              NEXT, BLOCKED, "domain", "q-raised", "q-answered", "q-dropped", "q-reword",
              "ledger"]


def render_movement(live: list[Week], pairs: list) -> str:
    out = ['<div class="secthead"><h2>Movement</h2><div class="note">Week by week, newest first. '
           'Every line here is a difference between two files — nothing was typed into this page. '
           'The newest week is open; every earlier one is folded, with its week, its dates and how '
           'many differences it holds on the fold itself. Nothing is left out and no week is '
           'summarised: a fold is one click, and a year of reports is otherwise one scroll nobody '
           'finishes.</div></div>']
    for n, (a, b, chs) in enumerate(reversed(pairs)):
        cmp_ = (f"compared with {_h(a.iso)}" if a.tasks or a.asks
                else "the first week — everything here is new")
        if chs:
            chs = sorted(chs, key=lambda c: (MOVE_ORDER.index(c.kind)
                                             if c.kind in MOVE_ORDER else 99))
            body = ('<ul class="chgs">' + "".join(
                f'<li class="k-{_h(c.kind)}"><span class="k">{_h(_kindword(c.kind))}</span>'
                f'{_t(c.text)}</li>' for c in chs) + "</ul>")
            count = f'{len(chs)} difference{"" if len(chs) == 1 else "s"}'
        else:
            body = '<p class="quiet">No changes. The two files say the same thing.</p>'
            count = "no changes"
        if n == 0:
            out.append(f'<div class="wk"><div class="wh"><h3>{_h(b.iso)}</h3>'
                       f'<span class="sp">{_h(b.span)} · {cmp_}</span></div>{body}</div>')
        else:
            out.append(f'<details class="wkf"><summary><b>{_h(b.iso)}</b>'
                       f'<span class="sp">{_h(b.span)} · {cmp_} · {count}</span></summary>'
                       f'<div class="wkb">{body}</div></details>')
    if len(pairs) == 0:
        out.append('<p class="quiet">Only one week has been recorded, so there is nothing to '
                   'compare it with yet.</p>')
    return "".join(out)


def render_loose(live: list[Week], file_items: list[str], log: dict) -> str:
    w = live[-1]
    out = ['<div class="secthead"><h2>Loose ends</h2><div class="note">Everything the tool '
           'noticed on its own in the newest week. None of it is a judgement about the work — it '
           'is about what the file does and does not say.</div></div>']
    if file_items:
        out.append('<div class="kgrp"><div class="kh"><span>The folder</span>'
                   f'<span class="n">{len(file_items)}</span></div><ul>'
                   + "".join(f"<li>{_t(x)}</li>" for x in file_items) + "</ul></div>")
    groups: dict[str, list[Item]] = {}
    for it in w.items:
        groups.setdefault(it.kind, []).append(it)
    for kind, (title, why) in ITEM_KINDS.items():
        got = groups.get(kind)
        if not got:
            continue
        out.append(f'<div class="kgrp"><div class="kh"><span>{_h(title)}</span>'
                   f'<span class="n">{len(got)}</span></div>'
                   + (f'<div class="kw">{_t(why)}</div>' if why else "")
                   + "<ul>" + "".join(f"<li>{_t(i.text)}</li>" for i in got) + "</ul></div>")
    if not w.items and not file_items:
        out.append('<p class="quiet">Nothing. Every task on the newest report has a status, a '
                   'line about the week, and an id.</p>')
    live_keys = [k for k in w.order if w.tasks[k].status not in CLOSED]
    rows = sorted(((weeks_between(WEEK_AT[log[k]["moved"]].start, w.start), k)
                   for k in live_keys), key=lambda x: (-x[0], str(x[1])))
    if rows:
        out.append('<div class="secthead"><h2>Longest without a change</h2><div class="note">'
                   'Weeks since anything about the task changed — status, the plan, the blocker, '
                   'or a line under <code>did</code>. There is no threshold here on purpose: a '
                   'number the tool invented would be the only thing on this page nobody '
                   'wrote.</div></div><div class="tblwide"><table class="tbl">'
                   '<thead><tr><th>weeks</th><th>task</th>'
                   '<th>status</th><th>domain</th></tr></thead><tbody>'
                   + "".join(f"<tr><td class='n'>{n}</td><td>{_h(w.where(k))}</td>"
                             f"<td>{_st_html(w.tasks[k].status)}</td>"
                             f"<td>{_h(w.name(w.tasks[k].domain))}</td></tr>" for n, k in rows)
                   + "</tbody></table></div>")
    return "".join(out)


def render_questions(live: list[Week]) -> str:
    log = question_log(live)
    waiting, settled = [], []
    for k, runs in log.items():
        for r in runs:
            (settled if (r["answer"] or r["dropped"]) else waiting).append((k, r))
    out = ['<div class="secthead"><h2>Questions</h2><div class="note">A question that belongs to '
           'no single task, or to several. Oldest first, because the oldest one is the one that '
           'has been waiting longest for somebody to answer it.</div></div>']
    if not waiting and not settled:
        out.append('<p class="quiet">No week has a <code>## questions</code> section, so there is '
                   'nothing here. That is not the same as having no questions.</p>')
        return "".join(out)
    if waiting:
        for k, r in sorted(waiting, key=lambda x: (-x[1]["span"], str(x[0]))):
            out.append(_ask_html(k, r, live))
    else:
        out.append('<p class="quiet">Nothing is waiting for an answer.</p>')
    if settled:
        out.append(f'<details class="fold"><summary>{len(settled)} question'
                   f'{"" if len(settled) == 1 else "s"} already settled — the answer is kept with '
                   f'each one</summary><div>'
                   + "".join(_ask_html(k, r, live) for k, r in
                             sorted(settled, key=lambda x: str(x[0])))
                   + "</div></details>")
    return "".join(out)


def _ask_html(k: tuple, r: dict, live: list[Week]) -> str:
    scope = "about the report, not any one task" if r["scoped"] and not r["about"] else ""
    if r["about"]:
        scope = "about " + ", ".join(f"{n} ({t})" for t, n in r["about"])
    if not r["scoped"]:
        scope = "nobody said what this is about"
    qid = f'<span class="qid">[{_h(k[1])}]</span>' if k[0] == "q" else ""
    body = f'<div class="qq">{_t(r["text"])}</div>'
    if r["answer"]:
        body += (f'<div class="qan">{_t(r["answer"])} <span class="sc">— {_h(r["answered_iso"])}'
                 f', {_weeks(r["span"])} after it was asked</span></div>')
    elif r["dropped"]:
        body += ('<div class="qwait">dropped with no answer. Removing a question is not the same '
                 'as answering it.</div>')
    else:
        body += f'<div class="qwait">still waiting — open {_weeks(r["span"])}</div>'
    return (f'<div class="qa"><div class="qh">{qid}<span class="sc">{_h(scope)}</span>'
            f'<span class="sc">raised {_h(r["raised_iso"])}</span></div>'
            f'<div class="qb">{body}</div></div>')


def _columns(live: list[Week]) -> list[tuple[str, Week | None]]:
    """Every calendar week from the first report to the last, whether or not somebody wrote one.

    A week with no file has to be a COLUMN, not a footnote. Left out, four reports across two
    months draw the same picture as four reports across four weeks, and the picture is the whole
    reason to draw a timeline."""
    cols: list[tuple[str, Week | None]] = []
    have = {w.iso: w for w in live}
    d = live[0].start
    while d <= live[-1].start:
        iso = _iso_of(d)
        cols.append((iso, have.get(iso)))
        d += datetime.timedelta(days=7)
    for w in live:                      # two files claiming one week: both get a column
        if all(c[1] is not w for c in cols):
            cols.append((w.iso, w))
    return cols


def render_timeline(live: list[Week], log: dict) -> str:
    w = live[-1]
    cols = _columns(live)
    out = ['<div class="secthead"><h2>Timeline</h2><div class="note">Every task that has ever been '
           'on a report, across every week between the first report and the last. A run of the '
           'same word is a task that has not moved; a striped column is a week nobody reported at '
           'all. Each cell says the status in words, so nothing here depends on telling two '
           'colours apart.</div></div>']
    order: list[tuple] = []
    for x in live:
        for k in x.order:
            if k not in order:
                order.append(k)
    by_dom: dict[str, list[tuple]] = {}
    for k in order:
        last = log[k]["task"]
        by_dom.setdefault(last.domain, []).append(k)
    head = ("<tr><th class='f'>task</th>"
            + "".join(f"<th class='{'miss' if x is None else ''}'>"
                      f"{_h(i.replace('-W', ' W'))}</th>" for i, x in cols) + "</tr>")
    rows = []
    for dom, keys in by_dom.items():
        rows.append(f"<tr class='dm'><td class='f'>{_h(w.name(dom) if dom in w.names else dom)}"
                    f"</td>" + "".join("<td></td>" for _ in cols) + "</tr>")
        for k in keys:
            cells = []
            for iso, x in cols:
                if x is None:
                    cells.append(f"<td class='c miss' title='{_h(iso)}: no report at all'>"
                                 f"&nbsp;</td>")
                    continue
                t = x.tasks.get(k)
                if not t:
                    cells.append("<td class='c gapc' title='not on this week&#39;s report'>·</td>")
                    continue
                st = t.status
                cls = f"st-{st}" if st in STATUSES else ("st-none" if not st else "st-bad")
                did = t.get(DID)
                tip = f"{x.iso}: {st or 'no status'}"
                if did and did not in DASHES:
                    tip += f" — {_short(did, 70)}"
                cells.append(f"<td class='c'><span class='st {cls}' title='{_h(tip)}'>"
                             f"{_h(STATUS_SHORT.get(st, st or '?'))}</span></td>")
            name = log[k]["task"]
            label = f"[{name.tid}] {name.title}" if name.tid else name.title
            rows.append(f"<tr><td class='f' title='{_h(label)}'>{_h(label)}</td>"
                        + "".join(cells) + "</tr>")
    out.append('<div class="tblbox"><table class="tl"><thead>' + head + "</thead><tbody>"
               + "".join(rows) + "</tbody></table></div>")
    return "".join(out)


LEGEND = """
<div class="legend">
<div class="legrow"><span class="lb">blank <code>did</code></span><span>nothing was written down
 for that week. It is reported, because silence is the one thing a report cannot mean.</span></div>
<div class="legrow"><span class="lb"><code>-</code> in <code>did</code></span><span>somebody
 deliberately did not touch it that week. A real answer, and a different one.</span></div>
<div class="legrow"><span class="lb">blank <code>effort</code></span><span>shown as
 <b>TBD</b>. It is never read as zero and it lands in no total. Every total says how many of its
 cells are still TBD.</span></div>
<div class="legrow"><span class="lb">gone</span><span>a task that left the board without being
 marked <code>done</code> or <code>dropped</code>. The tool never reads a deletion as a
 finish.</span></div>
<div class="legrow"><span class="lb">still N weeks</span><span>calendar weeks since anything about
 the task changed. Weeks with no report at all are counted, and listed separately.</span></div>
<div class="legrow"><span class="lb">an id</span><span><code>[T7]</code> is what makes a task the
 same task next week. A task with no id is reported, and retitling one shows up as a departure
 and an arrival rather than as a guess.</span></div>
</div>
"""


def build_html(who: str, seq: list[Week], pairs: list, file_items: list[str]) -> str:
    global WEEK_AT
    live = [w for w in seq if not w.error]
    WEEK_AT = live
    log = task_log(live)
    newest = live[-1]
    changes = pairs[-1][2] if pairs else []
    board = [k for k in newest.order if newest.tasks[k].status not in CLOSED]
    finished = [c for c in changes if c.kind == "finished"]
    waiting = waiting_questions(live)
    loose = len(newest.items) + waiting + len(file_items)
    oldest = max((weeks_between(WEEK_AT[log[k]["moved"]].start, newest.start) for k in board),
                 default=0)
    broken = [w for w in seq if w.error]

    stats = [
        (len(live), "weeks recorded", f"{seq[0].iso} → {seq[-1].iso}"),
        (len(board), "tasks on the board", "everything not marked done or dropped"),
        (len(finished), "finished this week", "status moved to done"),
        (oldest, "weeks without a change", "the task that has sat still the longest"),
        (waiting, "questions waiting", "raised, and nobody has written an answer"),
        (loose, "loose ends", "things the tool noticed, not judgements about the work"),
    ]
    stat_html = "".join(
        f'<div class="stat{" neg" if k in ("loose ends", "weeks without a change") and n else ""}">'
        f'<div class="n">{n}</div><div class="k">{_h(k)}</div><div class="h">{_h(h)}</div></div>'
        for n, k, h in stats)

    tabs = [("p-week", "This week", len(board)),
            ("p-board", "Board", len(board)),
            ("p-move", "Movement", len(changes)),
            ("p-loose", "Loose ends", loose),
            ("p-q", "Questions", waiting),
            ("p-tl", "Timeline", len(live))]
    tab_html = "".join(
        f'<button class="tab" role="tab" data-p="{i}" aria-selected="{"true" if n == 0 else "false"}">'
        f'{_h(t)}<span class="c">{c}</span></button>' for n, (i, t, c) in enumerate(tabs))

    panels = [
        ("p-week", render_week(live, changes, log)),
        ("p-board", render_board(live, log)),
        ("p-move", render_movement(live, pairs)),
        ("p-loose", render_loose(live, file_items, log)),
        ("p-q", render_questions(live)),
        ("p-tl", render_timeline(live, log)),
    ]
    panel_html = "".join(f'<section class="panel{" on" if n == 0 else ""}" id="{i}" role="tabpanel">'
                         f'{b}</section>' for n, (i, b) in enumerate(panels))

    bad = ""
    if broken:
        bad = ('<div class="prov" style="margin-top:14px">'
               + "".join(f"<div><b>{_h(w.path.name)}</b> {_t(w.error)}</div>" for w in broken)
               + "</div>")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_h(who)} — weekly report</title>
<style>{CSS}</style></head><body>
<div class="topbar"></div>
<header class="head"><div class="wrap"><div class="head-in">
<div><div class="eyebrow">weekly report</div>
<h1>{_h(who)} <span class="dim">— {_h(newest.iso)}</span></h1>
<div class="sub">One file per week, kept forever. What you see below is the difference between
those files, which is the only thing that says what actually moved.</div>{bad}</div>
<div class="headmeta"><b>{_h(newest.span)}</b><br>{len(live)} week{"" if len(live) == 1 else "s"}
 read<br>rebuilt from <code>{_h(WEEKDIR)}/</code>, never edited by hand</div></div>
<div class="tabs" role="tablist">{tab_html}</div></div></header>
<main class="wrap">{panel_html}{LEGEND}</main>
<footer><div class="wrap">Generated by <code>week.py</code> from the files in
<code>{_h(WEEKDIR)}/</code>. Deterministic: the same files produce the same page on any machine.
Never edit this file — run <code>{_h(INVOKE)} {_h(who)}</code> again.</div></footer>
<script>{SCRIPT}</script></body></html>
"""


# ── writing a week file ─────────────────────────────────────────────────────────
def _form_text(who: str, iso: str, domains: list, asks: list, nextid: str) -> str:
    start, end = iso_span(iso)
    out = [f"{MANUAL_MARK} " + line.format(invoke=INVOKE, who=who, questions=QUESTIONS,
                                           nextid=nextid).rstrip()
           for line in MANUAL]
    out.append("")
    out.append(f"# {who} — {iso} ({start.isoformat()} .. {end.isoformat()})")
    for name, tasks in domains:
        out.append("")
        out.append(f"{DOMAIN_MARK}{name}")
        for tid, title, fields in tasks:
            out.append("")
            out.append(f"{TASK_MARK}[{tid}] {title}" if tid else f"{TASK_MARK}{title}")
            for key, val in fields:
                out.extend(_field_lines(key, val))
    out.append("")
    out.append(f"{DOMAIN_MARK}{QUESTIONS}")
    for qid, text, fields in asks:
        out.append("")
        out.append(f"{TASK_MARK}[{qid}] {text}" if qid else f"{TASK_MARK}{text}")
        for key, val in fields:
            out.extend(_field_lines(key, val))
    out.append("")
    return "\n".join(out)


def _field_lines(key: str, val: str) -> list[str]:
    parts = (val or "").split("\n")
    out = [f"- {key}: {parts[0]}".rstrip()]
    out.extend(f"  {p}" for p in parts[1:])
    return out


def _next_id(seq: list[Week]) -> str:
    """The next free id in the T-series, so nobody has to go looking for the highest one. Only a
    suggestion printed in the manual: ids are typed by people and never assigned by this tool."""
    n = 0
    for w in seq:
        for k in w.order:
            m = re.fullmatch(r"[Tt](\d+)", w.tasks[k].tid or "")
            if m:
                n = max(n, int(m.group(1)))
        for a in w.asks:
            m = re.fullmatch(r"[Tt](\d+)", a.key[1] if a.key[0] == "q" else "")
            if m:
                n = max(n, int(m.group(1)))
    return f"T{n + 1}"


def cmd_new_week(who: str, iso: str, sample: bool) -> Path:
    out = ROOT / WEEKDIR / f"{who}-{iso}.md"
    if out.exists():
        sys.exit(f"{out.relative_to(ROOT)} already exists. A week that has been written is a "
                 f"record — nothing here will overwrite it. Delete it yourself if it really is a "
                 f"mistake.")
    found, _ = discover(who)
    seq = [parse_week(p, i) for i, p in found]
    live = [w for w in seq if not w.error]
    if sample and live:
        sys.exit(f"--sample writes a FIRST week filled with an example, and {who} already has "
                 f"{len(live)}. Run `{INVOKE} --new-week {who} {iso}` to carry the real board "
                 f"forward instead.")
    domains: list = []
    asks: list = []
    if sample:
        domains = [(d, [(tid, title, list(fs)) for tid, title, fs in ts]) for d, ts in SAMPLE]
        asks = [(qid, text, list(fs)) for qid, text, fs in SAMPLE_ASKS]
    elif live:
        prev = live[-1]
        carried: dict[str, list] = {}
        for k in prev.order:
            t = prev.tasks[k]
            if t.status in CLOSED:
                continue                # finished: its record lives in that week's file forever
            fields = []
            for key in TASK_FIELDS:
                if key in WEEKLY_FIELDS:
                    # THE rule of this tool. `did` and `effort` describe one week. Copying either
                    # into the next file would write down work that nobody did.
                    fields.append((key, ""))
                elif key in t.fields or key in (STATUS, NEXT, BLOCKED):
                    fields.append((key, t.fields.get(key, "")))
            for key, val in t.fields.items():
                if key not in TASK_FIELDS:
                    fields.append((key, val))
            carried.setdefault(t.domain, []).append((t.tid, t.title, fields))
        domains = [(prev.name(d), carried[d]) for d in prev.domains if d in carried]
        for a in prev.asks:
            if a.answer:
                continue                # settled: it stays in the week that settled it
            asks.append((a.key[1] if a.key[0] == "q" else "", a.text,
                         [(ABOUT, a.raw_about), (ANSWER, "")]))
    else:
        domains = [(d, []) for d in PLACEHOLDER_DOMAINS]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_form_text(who, iso, domains, asks, _next_id(seq)), encoding="utf-8")
    n = sum(len(t) for _, t in domains)
    how = ("filled with an illustrative example — overwrite every line of it" if sample else
           (f"carrying {n} task{'' if n == 1 else 's'} forward from {live[-1].iso}, with every "
            f"`{DID}` and `{EFFORT}` blank" if live else
            "a blank first week — rename the placeholder domains and add your tasks"))
    print(f"wrote {out.relative_to(ROOT)} — {how}")
    return out


# ── looking inside a file ───────────────────────────────────────────────────────
def cmd_dump(path: Path) -> None:
    if not path.exists():
        sys.exit(f"no such file: {path}")
    iso = ""
    m = re.search(r"(\d{4}-W\d{2})$", path.stem)
    if m:
        iso = m.group(1)
    w = parse_week(path, iso or "2000-W01")
    print(f"{path}")
    if not iso:
        print("  the filename does not end in -YYYY-Www, so this file would not be read as a "
              "week at all.")
    if w.error:
        print(f"  {w.error}")
        return
    for slug in w.domains:
        print(f"\n  ## {w.name(slug)}" + ("   (the question ledger)" if slug == QUESTIONS else ""))
        if slug == QUESTIONS:
            for a in w.asks:
                print(f"    [{a.key[1] if a.key[0] == 'q' else '(no id)'}] {a.text}")
                print(f"        about  : {a.raw_about or '(blank — nobody said)'}")
                print(f"        answer : {a.answer or '(blank)'}")
            continue
        for k in w.order:
            t = w.tasks[k]
            if t.domain != slug:
                continue
            print(f"    [{t.tid or 'no id'}] {t.title}   (line {t.line})")
            for key in list(TASK_FIELDS) + [x for x in t.fields if x not in TASK_FIELDS]:
                val = t.fields.get(key, "")
                mark = "" if key in TASK_FIELDS else "   <- not a field this tool reads"
                head, *rest = (val or "(blank)").split("\n")
                print(f"        {key:<7}: {head}{mark}")
                for line in rest:
                    print(f"                 {line}")
    if w.items:
        print(f"\n  {len(w.items)} thing{'' if len(w.items) == 1 else 's'} worth saying about "
              f"this file:")
        for kind, (title, _why) in ITEM_KINDS.items():
            got = [i for i in w.items if i.kind == kind]
            if got:
                print(f"    {title}:")
                for i in got:
                    print(f"      - {i.text}")
    print("\n  Nothing was written and nothing was decided by this command.")


# ── the render ──────────────────────────────────────────────────────────────────
def cmd_report(who: str) -> tuple[Path, int, int]:
    found, notes = discover(who)
    if not found:
        sys.exit(f"no week files: looked for {WEEKDIR}/{who}-YYYY-Www.md — run: "
                 f"{INVOKE} --new-week {who} --sample")
    isos = [i for i, _ in found]
    seq = []
    for i, p in found:
        w = parse_week(p, i)
        if isos.count(i) > 1:
            w.title = f"{i} · {p.name}"
        seq.append(w)
    live = [w for w in seq if not w.error]
    if not live:
        sys.exit(f"none of the {len(seq)} file(s) for {who} could be read. Run "
                 f"`{INVOKE} --dump {seq[0].path}` to see why.")
    file_items = list(notes) + gaps(live)
    for w in seq:
        if w.error:
            file_items.append(f"`{w.path.name}` {w.error} — the weeks around it are still compared "
                              f"with each other, but nothing on this page records that week.")
    pairs = [(EMPTY_WEEK, live[0], diff_pair(EMPTY_WEEK, live[0]))]
    pairs += [(live[i - 1], live[i], diff_pair(live[i - 1], live[i])) for i in range(1, len(live))]
    out = ROOT / f"{who}-weekly.html"
    out.write_text(build_html(who, live, pairs, file_items), encoding="utf-8")

    newest = live[-1]
    log = task_log(live)
    board = [k for k in newest.order if newest.tasks[k].status not in CLOSED]
    fin = len([c for c in pairs[-1][2] if c.kind == "finished"])
    loose = len(newest.items) + waiting_questions(live) + len(file_items)
    span = f"{live[0].iso} -> {live[-1].iso}" if len(live) > 1 else live[0].iso
    print(f"wrote {out.relative_to(ROOT)} — {len(live)} week{'' if len(live) == 1 else 's'} "
          f"({span}), {len(board)} task{'' if len(board) == 1 else 's'} on the board, "
          f"{fin} finished this week, {loose} loose end{'' if loose == 1 else 's'}")
    return out, len(board), loose


def main() -> None:
    # Several lines this program prints carry an em dash, and a console on a legacy codepage
    # cannot encode it. Without this the tool dies with a traceback AFTER writing its file.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        sys.exit(__doc__)
    if a[0] == "--new-week":
        rest = [x for x in a[1:] if x != "--sample"]
        for x in rest:
            if x.startswith("-"):
                sys.exit(f"unknown option `{x}`. Usage: {INVOKE} --new-week <who> [YYYY-Www] "
                         f"[--sample]")
        if not rest or len(rest) > 2:
            sys.exit(f"usage: {INVOKE} --new-week <who> [YYYY-Www] [--sample]")
        who = rest[0]
        if len(rest) > 1:
            iso = rest[1]
        else:
            # The only clock in this file, and it only picks a filename. Rendering never reads it:
            # the same week files must produce the same page on any machine, on any day.
            y, w, _ = datetime.date.today().isocalendar()
            iso = f"{y}-W{w:02d}"
        try:
            iso_span(iso)
        except ValueError as e:
            sys.exit(str(e))
        cmd_new_week(who, iso, "--sample" in a[1:])
        return
    if a[0] == "--dump":
        if len(a) < 2:
            sys.exit(f"usage: {INVOKE} --dump <file.md>")
        cmd_dump(Path(a[1]))
        return
    if a[0].startswith("-"):
        sys.exit(f"unknown option `{a[0]}` — run `{INVOKE} --help` for the four commands.")
    cmd_report(a[0])


if __name__ == "__main__":
    main()
