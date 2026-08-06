"""`week.py`, loaded from the data directory and driven in-process.

Three rules shape everything below, and each of them is a bug the first time it is broken.

  * **The copy that gets imported is the data directory's.** week.py resolves `ROOT` against its
    own file location, so importing this repository's copy would read this repository's `weeks/`.
  * **`build_html` rebinds the module global `WEEK_AT`**, and `plain_report` reads it. Two renders
    at once would interleave and produce a page describing another person's weeks, so every render
    holds one process-wide RENDER_LOCK.
  * **`cmd_report` is the recipe, and it is mirrored exactly** — the same duplicate-week titles,
    the same notes, the same pairing, the same wording when a file cannot be read. A page this
    server hands out has to be the page `python3 week.py <who>` writes, or the two disagree about
    somebody's week and neither of them says which is right.

Nothing here writes into `weeks/`. Validation and preview go through a scratch directory under
`tmp/` that is deleted before the call returns.
"""
from __future__ import annotations

import importlib.util
import secrets
import sys
import threading
from pathlib import Path
from typing import Any

from . import weekfs
from .weekfs import Bootstrap

MODULE_NAME = "wr_week"

# One lock for every render in this process. See the module docstring: WEEK_AT is a module global.
RENDER_LOCK = threading.Lock()


class NoWeeks(Exception):
    """There is nothing to render for this person — week.py's own two refusals, as an exception.

    The message is week.py's, word for word, because it names the command that fixes it. A caller
    turns this into a fact on a page ("no weeks recorded yet"), not into a 500.
    """


def load(boot: Bootstrap) -> "WeekPy":
    """Import the data directory's week.py and check that it anchored itself where we think."""
    path = boot.data_dir / weekfs.WEEKPY
    spec = importlib.util.spec_from_file_location(MODULE_NAME, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path} as a Python module.")
    mod = importlib.util.module_from_spec(spec)
    # Registered before execution, which is what importlib asks of anybody doing this by hand.
    sys.modules[MODULE_NAME] = mod
    spec.loader.exec_module(mod)

    root = Path(mod.ROOT)
    if root != boot.data_dir:
        # week.py treats a directory called `tools` as "I live in a repo, my root is one up", so a
        # data directory with that name would point the whole tool at its parent.
        raise RuntimeError(
            f"{path} anchored itself at {root}, not at the data directory {boot.data_dir}. "
            f"It would read the wrong weeks/. A data directory must not be named 'tools'."
        )
    return WeekPy(mod=mod, boot=boot, data_dir=boot.data_dir)


class WeekPy:
    """The loaded tool plus the directory it is pointed at. One per process."""

    def __init__(self, mod: Any, boot: Bootstrap, data_dir: Path) -> None:
        self.mod = mod
        self.boot = boot
        self.data_dir = data_dir

    # --- rendering -----------------------------------------------------------------------------

    def render_bundle(self, who: str) -> dict[str, Any]:
        """Everything one `python3 week.py <who>` produces, without writing a file.

        Returns the page, the plain-text block that goes in an email, the summary line the command
        prints, and the four numbers in it.
        """
        self._names(who)
        with RENDER_LOCK:
            found, notes = self.mod.discover(who)
            return self._assemble(who, found, notes)

    def render_cached(self, who: str) -> tuple[bytes, str]:
        """The page for `who`, from cache when weeks/ has not changed. Returns (bytes, key).

        The key is a manifest of the whole `weeks/` folder, so any change to anybody's file misses
        the cache. That is deliberately coarse: a page can be wrong in a way nobody notices for a
        week, and re-rendering costs milliseconds.
        """
        self._names(who)
        key = weekfs.manifest(self.data_dir)[:16]
        rel = Path("cache") / "render" / who / f"{key}.html"
        cached = self.data_dir / rel
        try:
            return cached.read_bytes(), key
        except OSError:
            pass

        html = self.render_bundle(who)["html"].encode("utf-8")
        weekfs.atomic_write(self.data_dir, rel, html)
        self._prune_cache(cached)
        return html, key

    def render_preview(self, who: str, iso: str, content: bytes) -> str:
        """The page as it WOULD be if `content` were saved as this person's file for `iso`.

        The draft is never in `weeks/`; it lives in a scratch directory for the length of the call.
        It takes THE NAME OF THE FILE A SAVE WOULD WRITE — `weekfs.week_file`, the same answer
        `services.resolve_week_file` gives — because the page quotes filenames and a preview that
        says `draft-tmp8f2c.md` is a preview of a different thing.

        That is also what decides the ugly case: two files claiming one week, which a legacy import
        can leave behind and which nothing here deletes to make room. A save writes ONE of them —
        the canonical `{who}-{iso}.md` if it is there, otherwise whichever file that week has — so
        the preview replaces that one and leaves the other in the sequence untouched. The week then
        appears twice on the previewed page, which is exactly what week.py renders for that folder
        and exactly what the save produces. Substituting both would show a page that no save could
        ever make.
        """
        self._names(who, iso)
        target = weekfs.week_file(self.data_dir, who, iso)
        scratch = self._scratch("preview")
        try:
            path = scratch / (target.name if target is not None else f"{who}-{iso}.md")
            path.write_bytes(content)
            with RENDER_LOCK:
                found, notes = self._discover_with_substitute(who, iso, path)
                return self._assemble(who, found, notes)["html"]
        finally:
            weekfs.rmtree_quiet(scratch)

    # --- reading one file without keeping it -----------------------------------------------------

    def week_from_content(self, who: str, iso: str, content: bytes) -> Any:
        """week.py's `Week` for some bytes that are not (yet) a file in `weeks/`.

        The scratch file it is parsed from is gone before this returns, so the `Week.path` on the
        object points at a name that no longer exists. Nothing may read it: what comes back is the
        tasks, the fields and the findings, which is what a draft is being asked about.
        """
        self._names(who, iso)
        scratch = self._scratch("validate")
        try:
            path = scratch / f"{who}-{iso}.md"
            path.write_bytes(content)
            return self.mod.parse_week(path, iso)
        finally:
            weekfs.rmtree_quiet(scratch)

    def findings_for_content(self, who: str, iso: str, content: bytes) -> dict[str, Any]:
        """What week.py makes of `content` — the file-level error, and every finding it reported.

        Findings only. Nothing here decides whether a draft may be submitted: week.py reports what
        it cannot read and never repairs it, and so does this.
        """
        w = self.week_from_content(who, iso, content)
        return {
            "error": w.error,
            "findings": [
                {
                    "kind": item.kind,
                    "heading": self.mod.ITEM_KINDS.get(item.kind, (item.kind, ""))[0],
                    "text": item.text,
                }
                for item in w.items
            ],
        }

    def manual(self, who: str, iso: str) -> str:
        """The `>` block week.py would print at the top of THIS person's next form, as it prints it.

        Built by asking week.py for the form and keeping the manual off the top of it, rather than
        by formatting `MANUAL` here. The difference matters in one place and it is the useful one:
        line 9 is "The next free id is {nextid}", and `_next_id` counts the T-series across every
        week this person has — including the ids in the question ledger, which anybody re-deriving
        it would forget. The same call also settles `{invoke}`, `{who}` and `{questions}`.

        RENDER_LOCK because `discover` and `parse_week` are week.py's and a render is already
        allowed to be running; nothing here writes, and nothing here reads `weeks/` twice.
        """
        self._names(who, iso)
        mod = self.mod
        with RENDER_LOCK:
            found, _notes = mod.discover(who)
            seq = [mod.parse_week(p, i) for i, p in found]
            # Private on purpose in week.py, and used anyway: a second implementation of the form's
            # own text is a second answer to what the form says, which is the thing this server is
            # not allowed to have. Empty domains and asks — only the manual is being asked for.
            form = mod._form_text(who, iso, [], [], mod._next_id(seq))
        lines = []
        for line in form.splitlines():
            if not line.startswith(mod.MANUAL_MARK):
                break
            lines.append(line)
        return "\n".join(lines)

    # --- the folder, as week.py sees it -----------------------------------------------------------

    def sequence(self, who: str) -> list[Any]:
        """Every week file this person has, parsed, in week.py's order and wearing week.py's titles.

        The first half of `_assemble` on its own, for a caller that wants the WEEKS rather than a
        rendered page — the aggregate model is the one that does. Factored out rather than written
        a second time: the duplicate-week title (`2026-W31 · nora-2026-W31.txt`) is a decision
        week.py's own `cmd_report` makes, and a page that titled those two weeks differently from
        the owner's page would be a second answer to "which file is this".

        Errored weeks are IN the list, with `w.error` set and nothing else read. Callers that need
        the live sequence filter them out the way `_assemble` does — a file that cannot be read is
        a fact about that week, not a week that is missing.

        No RENDER_LOCK: `discover` and `parse_week` never touch `WEEK_AT`, which is what the lock
        is for. `index` above reads the same folder the same way.
        """
        self._names(who)
        found, _notes = self.mod.discover(who)
        return self._sequence(found)

    def index(self, who: str) -> dict[str, Any]:
        """This person's weeks and everything week.py would say about the folder they are in.

        `found` is `discover`'s own list of (iso, path) — its sort, its prefix rule, its notes about
        names that are not weeks and files that are not Markdown. `gaps` is `mod.gaps` over the
        weeks that could be read, so the wording of a missing week is week.py's and not a second
        version of it. `errors` names the files that could not be read at all.

        Every file is parsed to answer this, which is what the page does anyway. No RENDER_LOCK:
        nothing here touches `WEEK_AT`.
        """
        self._names(who)
        mod = self.mod
        found, notes = mod.discover(who)
        seq = [(i, p, mod.parse_week(p, i)) for i, p in found]
        live = [w for _i, _p, w in seq if not w.error]
        return {
            "found": [(i, p) for i, p, _w in seq],
            "notes": list(notes),
            "gaps": mod.gaps(live),
            "errors": {p.name: w.error for _i, p, w in seq if w.error},
        }

    # --- the recipe ------------------------------------------------------------------------------

    def _assemble(self, who: str, found: list, notes: list[str]) -> dict[str, Any]:
        """cmd_report, line for line, with the file write and the print replaced by a return.

        Callers hold RENDER_LOCK.
        """
        mod = self.mod
        if not found:
            raise NoWeeks(
                f"no week files: looked for {mod.WEEKDIR}/{who}-YYYY-Www.md — run: "
                f"{mod.INVOKE} --new-week {who} --sample"
            )
        seq = self._sequence(found)
        live = [w for w in seq if not w.error]
        if not live:
            raise NoWeeks(
                f"none of the {len(seq)} file(s) for {who} could be read. Run "
                f"`{mod.INVOKE} --dump {seq[0].path}` to see why."
            )
        file_items = list(notes) + mod.gaps(live)
        for w in seq:
            if w.error:
                file_items.append(
                    f"`{w.path.name}` {w.error} — the weeks around it are still compared "
                    f"with each other, but nothing on this page records that week."
                )
        pairs = [(mod.EMPTY_WEEK, live[0], mod.diff_pair(mod.EMPTY_WEEK, live[0]))]
        pairs += [
            (live[i - 1], live[i], mod.diff_pair(live[i - 1], live[i])) for i in range(1, len(live))
        ]

        html = mod.build_html(who, live, pairs, file_items)
        # build_html has just bound it to the same list; set again so the dependency is stated
        # here rather than left as a side effect somebody could move.
        mod.WEEK_AT = live
        log = mod.task_log(live)
        plain_text = mod.plain_report(live, pairs[-1][2], log)

        newest = live[-1]
        board = [k for k in newest.order if newest.tasks[k].status not in mod.CLOSED]
        finished = len([c for c in pairs[-1][2] if c.kind == "finished"])
        loose = len(newest.items) + mod.waiting_questions(live) + len(file_items)
        span = f"{live[0].iso} -> {live[-1].iso}" if len(live) > 1 else live[0].iso
        summary_line = (
            f"{len(live)} week{'' if len(live) == 1 else 's'} ({span}), "
            f"{len(board)} task{'' if len(board) == 1 else 's'} on the board, "
            f"{finished} finished this week, {loose} loose end{'' if loose == 1 else 's'}"
        )
        return {
            "html": html,
            "plain_text": plain_text,
            "summary_line": summary_line,
            "weeks": len(live),
            "board": len(board),
            "finished": finished,
            "loose": loose,
        }

    def _sequence(self, found: list[tuple[str, Path]]) -> list[Any]:
        """`cmd_report`'s parse loop, exactly: one Week per file, and week.py's own disambiguation.

        Two files claiming one week both stay, each titled `{iso} · {filename}`, because week.py
        reports the fact and does not pick. Callers hold no lock; see `sequence`.
        """
        mod = self.mod
        isos = [i for i, _ in found]
        seq = []
        for i, p in found:
            w = mod.parse_week(p, i)
            if isos.count(i) > 1:
                w.title = f"{i} · {p.name}"
            seq.append(w)
        return seq

    def _discover_with_substitute(
        self, who: str, substitute_iso: str | None = None, substitute_path: Path | None = None
    ) -> tuple[list[tuple[str, Path]], list[str]]:
        """week.py's `discover`, re-implemented so one FILE can come from somewhere else.

        With no substitute it must return exactly what `mod.discover(who)` returns — same tuples,
        same notes, same order. It is kept faithful line by line rather than made clever, because
        the moment the two disagree the preview stops being a preview of what will happen.

        The substitution is by FILENAME and not by week, and that is the whole of the duplicate-week
        decision: `substitute_path` replaces the entry with its own name, so a second file claiming
        the same week keeps its place and its bytes. Matching on the week instead would replace both
        entries with the draft and show it twice. The sort key is `(iso, name)` and the name is
        preserved, so the order is the real folder's order.
        """
        mod = self.mod
        d = self.data_dir / mod.WEEKDIR
        notes: list[str] = []
        if not d.is_dir():
            return [], [f"there is no `{mod.WEEKDIR}/` folder next to this tool yet."]
        found, skipped = [], []
        for p in sorted(d.iterdir()):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.suffix.lower() not in mod.SUFFIXES:
                skipped.append(p.name)
                continue
            stem = p.stem
            if not stem.startswith(who + "-"):
                continue
            iso = stem[len(who) + 1:]
            try:
                mod.iso_span(iso)
            except ValueError as e:
                notes.append(f"`{p.name}` is not named for a week that exists ({e}). It was not read.")
                continue
            replace = substitute_path is not None and p.name == substitute_path.name
            found.append((iso, substitute_path if replace else p))
        if skipped:
            notes.append("ignored, because a week file is Markdown: "
                         + ", ".join(f"`{s}`" for s in sorted(skipped)))
        if substitute_path is not None and not any(p is substitute_path for _i, p in found):
            found.append((substitute_iso, substitute_path))
        found.sort(key=lambda x: (x[0], x[1].name))
        return found, notes

    # --- scratch ---------------------------------------------------------------------------------

    @staticmethod
    def _names(who: str, iso: str | None = None) -> None:
        """Refuse a username or a week that is not one, BEFORE either becomes part of a path.

        Both arrive from a request. `iso` of `../../weeks/nora-2026-W32` would otherwise put a
        draft into the record, which is law 7 broken by a string. Checked here rather than trusted
        from the caller, because "nothing here touches weeks/" has to be true of a hostile call
        and not only of a well-behaved one.
        """
        if not weekfs.WHO_RE.match(who):
            raise ValueError(f"{who!r} is not a username: lowercase letters, digits and _ only.")
        if iso is not None and not weekfs.ISO_RE.match(iso):
            raise ValueError(f"{iso!r} is not an ISO week: write it as YYYY-Www, e.g. 2026-W31.")

    def _scratch(self, what: str) -> Path:
        d = self.data_dir / "tmp" / f"{what}-{secrets.token_hex(6)}"
        d.mkdir(parents=True)
        return d

    @staticmethod
    def _prune_cache(keep: Path) -> None:
        """One page per person in the cache. The old key is worthless the moment weeks/ changes."""
        for other in keep.parent.iterdir():
            if other.is_file() and other.name != keep.name:
                other.unlink(missing_ok=True)
