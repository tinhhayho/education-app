"""One week, everybody's, grouped by the domain heading exactly as it was typed.

This is the only page in this system that puts two people's work next to each other, and the whole
of its design is one rule:

  **GROUP BY THE HEADING, NEVER BY THE SLUG.**

`week.py` slugs a domain heading to key it internally — `_slug` lowercases and collapses anything
that is not a letter or a digit — so `LSIO Driver` and `lsio-driver` are the same slug and are NOT
the same string. Grouping by the slug would silently merge two people's domains on the strength of
a spelling rule, which is law 2 (never guess a value) broken at the one place nobody would notice:
the merged group looks exactly like a real one. So the key here is `Week.names[slug]`, the heading
as the person typed it, and two spellings are two groups. When two of them collide under `_slug`
that is REPORTED as a finding and left alone — see `near_duplicates`. Aligning them is a decision
about what the work is, and the people who filed the weeks are the only ones who can make it.

Everything else follows from the same place:

  * **No cross-person anything.** No effort total, no score, no ranking, no threshold, no "behind".
    Effort is optional, typed by a human, and blank means nobody wrote it down (law 6) — adding two
    people's optional numbers would invent the only figure on the page nobody typed.
  * **Two files claiming one week are two entries**, titled the way week.py titles them
    (`2026-W31 · nora-2026-W31.txt`). The page reports the fact; it never picks one.
  * **A file that cannot be read is a fact, not an absence.** It is named, with week.py's own
    sentence, and it is never counted as "did not file".
  * **Deactivated is not missing.** Somebody whose account was turned off still has weeks on
    record, and their missing week is a different fact from an active person's. Two lists.
  * **Every sentence about what moved is `diff_pair`'s own.** Nothing here re-words a change, and
    nothing here decides that a task progressed.

Pure: no HTTP, no principal, no clock beyond "which week is it now" for the default view, and no
`now()` anywhere in what it returns. `services.aggregate_model` gates it on a manager;
`services.aggregate_html` renders and caches it.
"""
from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

from . import clock, errors, weekfs

if TYPE_CHECKING:  # pragma: no cover - types only
    from .services import Ctx

# What the footer says instead of a timestamp. The page is a function of the files and nothing
# else — law 10 — so it carries no "generated at", which would make two identical renders differ.
GENERATED_FROM = "the week files as they stand"

# The three answers `did` can hold, kept apart for ever (law 5). Blank is nobody wrote it down, a
# dash is "I deliberately did not touch it", and prose is what happened. Named here as three words
# so the page can show three things and never tidy one into another.
BLANK, DASH, PROSE = "blank", "dash", "prose"


# --- which week ---------------------------------------------------------------------------------


def available_isos(ctx: "Ctx", accounts: list[dict[str, Any]] | None = None) -> list[str]:
    """Every week any ACCOUNT has a file for, oldest first, once each.

    Active and deactivated alike: a deactivated account's weeks are still in `weeks/`, still on
    their own page, and still part of what the team did that week. Facts do not retire.

    Files whose name says a week that does not exist (`2025-W53`) are left out — `week.py` does not
    read them either, it reports them on the owner's page, and offering one in a week picker would
    offer a view that refuses itself. Files no account owns are left out too; the dashboard lists
    those as strays and the footer here counts them.

    Ordered by the Monday of the week and never by the string, which is the rule everywhere in this
    server: the strings sort correctly only while they are zero-padded.
    """
    seen: set[str] = set()
    for account in (_accounts(ctx) if accounts is None else accounts):
        for iso, _path in account["files"]:
            if iso in seen:
                continue
            try:
                ctx.mod.iso_span(iso)
            except ValueError:
                continue
            seen.add(iso)
    return sorted(seen, key=weekfs.iso_start)


def resolve_target(ctx: "Ctx", iso: str | None = None) -> str:
    """The week this page is about. Split out so a cache lookup can have it without a model.

    Asked for one: it is checked against `week.py`, and a week that does not exist is refused in
    week.py's own words. A week nobody filed is NOT refused — "nobody filed 2026-W30" is an answer
    a manager is allowed to ask for and one of the more useful ones.

    Asked for nothing: the newest week that has started. A week nobody has reached yet is not a
    default view — it would open on an empty page every time somebody imported a file dated ahead —
    so the default walks back to the newest available week that began on or before this one. If
    every available week is in the future (only possible with imported files) the newest of them is
    the answer, because a page about a week with no files at all would be less use than one with
    them. With no files anywhere it is simply this week.
    """
    return _target(ctx, iso, available_isos(ctx))


def _target(ctx: "Ctx", iso: str | None, available: list[str]) -> str:
    """`resolve_target` with the week list already in hand, so `build_model` scans `weeks/` once."""
    if iso:
        # `services.check_iso` says this in the same two lines; it is here rather than imported
        # because services imports this module and not the other way round.
        try:
            ctx.mod.iso_span(iso)
        except ValueError as exc:
            raise errors.bad_iso(iso, str(exc)) from exc
        return iso

    current = clock.current_iso(ctx.cfg)
    if not available:
        return current
    started = weekfs.iso_start(current)
    begun = [i for i in available if weekfs.iso_start(i) <= started]
    return begun[-1] if begun else available[-1]


# --- the model -----------------------------------------------------------------------------------


def build_model(ctx: "Ctx", iso: str | None = None) -> dict[str, Any]:
    """Everything the aggregate page says, as data. See the module docstring for the one rule.

    The shape is in `server/README.md`; the short version is: `domains` is the page, `people`
    carries what belongs to a person's file rather than to any one domain, `near_duplicates` is
    the finding block at the top, and `footer` is the counted facts.
    """
    mod = ctx.mod
    accounts = _accounts(ctx)
    available = available_isos(ctx, accounts)
    target = _target(ctx, iso, available)

    # heading (verbatim) -> the people contributing to it, in the order accounts are read
    domains: dict[str, list[dict[str, Any]]] = {}
    people: list[dict[str, Any]] = []
    unreadable: list[dict[str, Any]] = []
    not_filed_active: list[dict[str, Any]] = []
    not_filed_deactivated: list[dict[str, Any]] = []
    filed: list[str] = []
    dup_iso = 0

    for account in accounts:
        who = str(account["who"])
        seq = ctx.week.sequence(who) if account["files"] else []
        at_target = [w for w in seq if w.iso == target]
        if len(at_target) > 1:
            # Two files claiming one week. Both are read and both are shown; the count is a footer
            # fact so that a manager reading two entries for one person knows it is the folder and
            # not the page. Nothing here deletes one to make room — law 7.
            dup_iso += 1

        for w in at_target:
            if w.error:
                unreadable.append({
                    "who": who,
                    "display_name": str(account["display_name"]),
                    "is_active": bool(account["is_active"]),
                    "filename": w.path.name,
                    # week.py's sentence, word for word. It names the two ways out of it.
                    "error": w.error,
                })

        live = [w for w in seq if not w.error]
        contributed = False
        for i, w in enumerate(live):
            if w.iso != target:
                continue
            # Their own page's pairing, exactly: each live week is compared with the live week
            # before it, and the first one with EMPTY_WEEK. A person whose 2026-W30 is missing has
            # their 2026-W31 compared with 2026-W29, on their page and here, and the sentences are
            # the same sentences because they come from the same call.
            prev = live[i - 1] if i > 0 else mod.EMPTY_WEEK
            contributed = True
            _contribute(ctx, account, w, prev, domains, people)
        if contributed:
            filed.append(who)

        if not at_target:
            row = {
                "who": who,
                "display_name": str(account["display_name"]),
                # Not the same fact as "no file this week", and the dashboard's word for it.
                "never_filed": not account["files"],
            }
            (not_filed_active if account["is_active"] else not_filed_deactivated).append(row)

    near = near_duplicates(mod, domains)
    strays = _stray_files(ctx, {str(a["who"]) for a in accounts})

    return {
        "target": target,
        "available_isos": available,
        "domains": [
            # Casefold first so `CI` and `ci` sit next to each other on the page instead of at
            # opposite ends of it — they are two groups and the reader has to be able to see both
            # at once. The raw string breaks the tie, so the order is total and stable.
            {"domain": heading, "people": sorted(rows, key=lambda r: (r["who"], r["filename"]))}
            for heading, rows in sorted(domains.items(), key=lambda kv: (kv[0].casefold(), kv[0]))
        ],
        "near_duplicates": near,
        "people": people,
        "not_filed_active": not_filed_active,
        "not_filed_deactivated": not_filed_deactivated,
        "unreadable": unreadable,
        "footer": {
            "target": target,
            "available_isos": available,
            "filed": filed,
            "not_filed_active": [r["who"] for r in not_filed_active],
            "not_filed_deactivated": [r["who"] for r in not_filed_deactivated],
            "unreadable": len(unreadable),
            "dup_iso": dup_iso,
            "near_dup": len(near),
            "stray_files": strays,
            "generated_from": GENERATED_FROM,
        },
    }


# --- one person's week -----------------------------------------------------------------------------


def _contribute(
    ctx: "Ctx",
    account: dict[str, Any],
    w: Any,
    prev: Any,
    domains: dict[str, list[dict[str, Any]]],
    people: list[dict[str, Any]],
) -> None:
    """Fold one week into the model: its tasks and change sentences under their headings, and
    everything that belongs to the file rather than to a domain into `people`."""
    mod = ctx.mod
    changes = mod.diff_pair(prev, w)

    tasks: dict[str, list[dict[str, Any]]] = {}
    ids: dict[str, set[str]] = {}
    for key in w.order:
        t = w.tasks[key]
        heading = w.name(t.domain)
        tasks.setdefault(heading, []).append(_task(mod, t))
        if t.tid:
            ids.setdefault(heading, set()).add(t.tid)

    moved: dict[str, list[str]] = {}
    ledger_sentences: list[str] = []
    # `diff_pair` only looks for a rename when the earlier week has something in it; mirrored here
    # so the two agree about whether a `domain` change is a rename or an appearance.
    renamed = mod._domain_rename(prev, w) if (prev.tasks or prev.asks) else None
    for change in changes:
        headings = _attribute(change, prev, w, renamed)
        if not headings:
            ledger_sentences.append(change.text)
        for heading in headings:
            moved.setdefault(heading, []).append(change.text)

    questions: dict[str, list[dict[str, Any]]] = {}
    whole_report: list[dict[str, Any]] = []
    unscoped: list[dict[str, Any]] = []
    unplaced: list[dict[str, Any]] = []
    for ask in w.asks:
        item = _question(ask)
        if not ask.scoped:
            # Blank `about`: nobody said what it is about. Never read as "the whole report" — that
            # would be an empty cell becoming an answer. week.py's own finding is carried below.
            unscoped.append(item)
            continue
        if ask.raw_about.strip() in mod.DASHES:
            whole_report.append(item)
            continue
        placed = False
        for kind, name in ask.about:
            for heading in _named_headings(w, kind, name, ids):
                placed = True
                # `about: lsio-driver + T1` with T1 inside lsio-driver names one group twice. It
                # is one question and it is listed once.
                here = questions.setdefault(heading, [])
                if item not in here:
                    here.append(item)
        if not placed:
            # It named something, and nothing on the form has that name. week.py said so in the
            # ledger findings; the question itself would otherwise vanish off this page.
            unplaced.append(item)

    person = {
        "who": str(account["who"]),
        "display_name": str(account["display_name"]),
        "is_active": bool(account["is_active"]),
        # week.py's own title for the week, which is `2026-W31 · nora-2026-W31.txt` when two files
        # claim it and the bare week otherwise.
        "title": w.title,
        "filename": w.path.name,
        "iso": w.iso,
        # Which week these sentences are a comparison with. None means this is their first week on
        # record and it was compared with nothing.
        "compared_with": None if prev is mod.EMPTY_WEEK else prev.iso,
    }
    people.append(person | {
        # True when this file said something that belongs to no one domain. A derived fact about
        # the same file, kept here rather than re-derived by every reader of the model.
        "has_notes": bool(
            whole_report or unscoped or unplaced or ledger_sentences
            or any(i.kind in ("ledger", "form") for i in w.items)
        ),
        "whole_report_questions": whole_report,
        "unscoped_questions": unscoped,
        "unplaced_questions": unplaced,
        # week.py's wording for every ledger finding on this file, verbatim. This page does not
        # explain a blank `about` in its own words; there is already a sentence for it.
        "ledger_findings": [i.text for i in w.items if i.kind == "ledger"],
        "file_facts": [i.text for i in w.items if i.kind == "form"],
        # The ledger's own events from `diff_pair` — a question raised, answered, dropped. They
        # belong to no domain, so they sit with the person rather than being thrown away.
        "ledger_changes": ledger_sentences,
    })

    for heading in _headings_of(tasks, moved, questions):
        domains.setdefault(heading, []).append(person | {
            "tasks": tasks.get(heading, []),
            "moved": moved.get(heading, []),
            "questions": questions.get(heading, []),
        })


def _task(mod: Any, t: Any) -> dict[str, Any]:
    """One task, as it is written. Nothing is normalised, filled in or judged.

    `status_said` is week.py's own phrase for a status — `` `wip` (in progress) ``, `blank (nobody
    said)`, `` `waiting` (not a status this tool reads) `` — rather than a second wording of the
    closed set kept here. A word outside the set is carried through exactly as typed and bent onto
    nothing (law 2), and this is the sentence that says so.
    """
    status = t.get(mod.STATUS)
    did = t.get(mod.DID)
    return {
        "id_or_none": t.tid or None,
        "title": t.title,
        "status_verbatim": status,
        "status_known": status.lower() in mod.STATUSES,
        "status_said": mod._say_status(status.lower()),
        # Three answers, never merged: nobody wrote it down / deliberately not touched / this is
        # what happened.
        "did_kind": BLANK if not did else DASH if did in mod.DASHES else PROSE,
        "did_text": did,
        "blocked_text": t.get(mod.BLOCKED),
        # Verbatim, blank included. The template shows a blank one as TBD; nothing here estimates
        # it and nothing anywhere adds two of them together (law 6).
        "effort_verbatim": t.get(mod.EFFORT),
        "line": t.line,
    }


def _question(ask: Any) -> dict[str, Any]:
    """One entry in the question ledger. `open` is "there is no answer written", nothing cleverer."""
    return {
        "id_or_text": ask.key[1],
        "text": ask.text,
        "answer": ask.answer,
        "open": not ask.answer,
        # What was typed in `about`, so a question this page could not place still shows why.
        "raw_about": ask.raw_about,
    }


def _attribute(change: Any, a: Any, b: Any, renamed: tuple | None) -> list[str]:
    """Which domain headings a change sentence belongs under. Empty means "nobody's domain".

    A task's change belongs to the domain it is in THIS week; when it is not on this week at all —
    which is what `gone` means — it belongs to the domain it was in last week, under the heading as
    it was typed there. A renamed domain's one sentence goes under BOTH spellings, because a reader
    looking at either one has to be told that the other is where the rest of it went.

    The ledger's own events (a question raised, answered, dropped) belong to no domain and come
    back empty; the caller keeps them with the person.
    """
    key = change.key
    if key and key[0] in ("t", "t?"):
        task = b.tasks.get(key)
        if task is not None:
            return [b.name(task.domain)]
        task = a.tasks.get(key)
        return [a.name(task.domain)] if task is not None else []
    if change.kind == "domain":
        if renamed is not None:
            both = [a.name(renamed[0]), b.name(renamed[1])]
            return both if both[0] != both[1] else both[:1]
        return [change.where]
    return []


def _named_headings(w: Any, kind: str, name: str, ids: dict[str, set[str]]) -> list[str]:
    """The heading(s) an `about` token resolved to. `Ask.about` is already resolved by week.py:
    ("domain", slug) or ("task", the task id), both checked against this same form."""
    if kind == "domain":
        return [w.name(name)] if name in w.domains else []
    return [heading for heading, tids in ids.items() if name in tids]


def _headings_of(*buckets: dict[str, list]) -> list[str]:
    """Every heading any of these buckets mentions, once, in the order they were first seen."""
    out: list[str] = []
    for bucket in buckets:
        for heading in bucket:
            if heading not in out:
                out.append(heading)
    return out


# --- the one finding this page makes ----------------------------------------------------------------


def near_duplicates(mod: Any, domains: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Headings that `week.py` would slug to the same thing, said out loud and left alone.

    This is the finding that exists because of the rule at the top of this file. `LSIO Driver` and
    `lsio-driver` are two groups here and will stay two groups: whether they are the same domain is
    a question about the work, and the only people who can answer it are the ones who typed the
    headings. So the page names both spellings, names who wrote each, and says what to do about it
    NEXT week — in `weeks/`, by the owner, which is the only place a week is ever written.

    One sentence per collision, whether there are two spellings or five.
    """
    by_slug: dict[str, dict[str, list[str]]] = {}
    for heading, rows in domains.items():
        spellings = by_slug.setdefault(mod._slug(heading), {})
        spellings[heading] = sorted({str(row["who"]) for row in rows})

    out: list[str] = []
    for slug in sorted(by_slug):
        spellings = by_slug[slug]
        if len(spellings) < 2:
            continue
        parts = [
            f'"{heading}" ({", ".join(spellings[heading])})'
            for heading in sorted(spellings, key=lambda h: (h.casefold(), h))
        ]
        out.append(
            f"{', '.join(parts[:-1])} and {parts[-1]} differ only in case, spacing or "
            f"punctuation. They are grouped separately; if they are the same domain, align the "
            f"spelling in next week's files."
        )
    return out


# --- the accounts, and the files nobody owns ----------------------------------------------------------


ACCOUNT_COLUMNS = "SELECT username, display_name, is_active FROM users ORDER BY username"


def accounts_digest(ctx: "Ctx") -> str:
    """One hash standing for every account fact this page states. Half of the cache key.

    This page is a function of `weeks/` AND of the accounts, and only the first half of that is in
    `weekfs.manifest`. Who exists, what they are called and whether they can still sign in decide
    who is on "Who has no file for this week", which of the two not-filed lists they land in, and
    which rows are tagged `deactivated` — and none of it leaves a mark in `weeks/`. Keyed on the
    folder alone, a page went on saying that a deactivated account was an active one with no file,
    for as long as nobody wrote a week, while `/api/aggregate` (which is not cached) said the true
    thing. Two answers to one question is the one thing this server may not have.

    The same SELECT `_accounts` reads, in the same order, so the digest and the model can never
    disagree about what was in the table. Shaped like `weekfs.manifest`: NUL between the fields of
    a row and a newline between rows, so two different tables cannot hash alike.
    """
    h = hashlib.sha256()
    for row in ctx.conn.execute(ACCOUNT_COLUMNS).fetchall():
        h.update(
            f"{row['username']}\0{row['display_name'] or ''}\0{int(bool(row['is_active']))}\n"
            .encode()
        )
    return h.hexdigest()


def _accounts(ctx: "Ctx") -> list[dict[str, Any]]:
    """Every account, by username, with whether it is active and which files in `weeks/` are theirs.

    Deactivated accounts are in the list on purpose: their weeks are still on record and still part
    of the week being read. What their state changes is which list a missing week lands in.

    Ownership is `weekfs.week_files` — the server's own rule, from the filename — and not week.py's
    `discover`, which prefix-matches because it is a renderer. An owner must never be a guess.

    `accounts_digest` above hashes this same query, and the two must stay one query: a column that
    reaches the page without reaching the digest is a page that caches a fact it can never revise.
    """
    rows = ctx.conn.execute(ACCOUNT_COLUMNS).fetchall()
    return [
        {
            "who": str(row["username"]),
            "display_name": str(row["display_name"] or ""),
            "is_active": bool(row["is_active"]),
            "files": weekfs.week_files(ctx.data_dir, str(row["username"])),
        }
        for row in rows
    ]


def _stray_files(ctx: "Ctx", accounts: set[str]) -> int:
    """How many files in `weeks/` belong to no account. The dashboard lists them; this counts them.

    They are OUT of everything above — nothing knows whose week they are, and guessing an owner
    from a filename that does not carry one is the same guess this page refuses to make about a
    domain. The count is in the footer so that a manager reading a thin week knows whether some of
    it is sitting in a file nobody can account for.
    """
    weeks = ctx.data_dir / "weeks"
    if not weeks.is_dir():
        return 0
    strays = 0
    for path in sorted(weeks.iterdir()):
        # Dotfiles are skipped because week.py's `discover` skips them: an editor's swap file is
        # not a record of anything.
        if not path.is_file() or path.name.startswith("."):
            continue
        parsed = weekfs.classify(path.name)
        owner = parsed[0] if parsed is not None else ""
        if not owner or owner not in accounts:
            strays += 1
    return strays
