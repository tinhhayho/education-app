"""Law 3: `build_html` rebinds the module global `WEEK_AT`, so every render holds one RENDER_LOCK.

This is the one law of the extension that a single-threaded test suite cannot see. Every other test
here would pass with the `with RENDER_LOCK:` lines deleted, and the failure it lets in is the worst
one this system has: a page handed to one person describing another person's weeks.

So the test comes in two halves, and the second half is the important one. The first hammers the
real code and demands that every page is the page a quiet render produces. The second replaces the
lock with a no-op and demands that the SAME hammer breaks — because a positive result on its own
proves nothing about a machine fast enough to finish each render inside one thread slice.
"""
from __future__ import annotations

import sys
import threading

from server import weekfs, weekmod

# The two people are deliberately unlike each other: different numbers of weeks, so an interleaved
# WEEK_AT is an index error, and different text, so an interleaved one that does not crash is a
# page with the wrong name on it.
PEOPLE = {
    "nora": ["2026-W10", "2026-W11", "2026-W12"],
    "hoa": ["2025-W02", "2025-W03", "2025-W04", "2025-W05"],
}
ROUNDS = 40
HAMMERS = 8


def week_file(who: str, iso: str, tasks: int) -> bytes:
    body = "".join(
        f"### [T{i}] {who} task {i}\n"
        f"- status: wip\n"
        f"- did: {who} did {i} in {iso}\n"
        f"- next: keep going\n"
        f"- blocked:\n"
        f"- effort: {i}\n"
        f"- link:\n\n"
        for i in range(1, tasks + 1)
    )
    return f"# {who} - {iso}\n\n## {who}-domain\n\n{body}".encode("utf-8")


def two_people(data_dir) -> None:
    for tasks, (who, isos) in enumerate(PEOPLE.items(), start=3):
        for iso in isos:
            weekfs.atomic_write(data_dir, f"weeks/{who}-{iso}.md", week_file(who, iso, tasks))


def hammer(week, reference: dict[str, str], rounds: int = ROUNDS) -> list[str]:
    """Render both people from many threads at once; return what came back wrong."""
    wrong: list[str] = []
    guard = threading.Lock()

    def run(who: str) -> None:
        for _ in range(rounds):
            try:
                page = week.render_bundle(who)["html"]
            except Exception as exc:  # an interleaved WEEK_AT is an IndexError
                with guard:
                    wrong.append(f"{who}: {type(exc).__name__}: {exc}")
                continue
            if page != reference[who]:
                with guard:
                    wrong.append(f"{who}: a page that is not {who}'s page")

    names = list(PEOPLE)
    threads = [threading.Thread(target=run, args=(names[i % len(names)],)) for i in range(HAMMERS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return wrong


def test_two_people_rendering_at_once_never_see_each_others_weeks(boot, data_dir):
    two_people(data_dir)
    week = weekmod.load(boot)
    reference = {who: week.render_bundle(who)["html"] for who in PEOPLE}
    assert "hoa did" not in reference["nora"] and "nora did" not in reference["hoa"]

    # A render takes well under a millisecond and the default switch interval is five, so threads
    # would mostly run to completion one at a time and the window would go untested. Forced small
    # and put back whatever the outcome, because it is interpreter-wide state.
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        wrong = hammer(week, reference)
    finally:
        sys.setswitchinterval(before)

    assert wrong == [], f"{len(wrong)} of {ROUNDS * HAMMERS} renders came back wrong: {wrong[:3]}"


def test_without_the_lock_the_same_hammer_breaks(boot, data_dir, monkeypatch):
    """The control. If this ever stops failing, the test above has stopped proving anything."""
    two_people(data_dir)
    week = weekmod.load(boot)
    reference = {who: week.render_bundle(who)["html"] for who in PEOPLE}

    class NoLock:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(weekmod, "RENDER_LOCK", NoLock())
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        wrong: list[str] = []
        for _ in range(3):  # three chances; one interleaving is enough to make the point
            wrong = hammer(week, reference)
            if wrong:
                break
    finally:
        sys.setswitchinterval(before)

    assert wrong, (
        "renders that do not hold RENDER_LOCK came back correct anyway. Either week.py stopped "
        "keeping WEEK_AT in a module global — in which case law 3 has changed and this file should "
        "say so — or the test above is now passing for a reason that is not the lock."
    )
