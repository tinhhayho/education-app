"""`_discover_with_substitute` and the preview it exists for.

The whole value of a preview is that it is a preview of what will happen. That holds only while
the substituting discovery returns exactly what week.py's own `discover` returns when nothing is
substituted — same tuples, same notes, same order. Every case below asserts that equality first
and the preview second.
"""
from __future__ import annotations

import shutil

import pytest

from server import weekfs

from .conftest import WHO

NEWEST = "2026-W32"

# A week nobody has written yet: valid, minimal, and not in weeks/.
DRAFT = (
    b"# nora - 2026-W33\n"
    b"\n"
    b"## lsio-driver\n"
    b"\n"
    b"### [T5] I2C: move the PMIC bus off the shared segment\n"
    b"- status: wip\n"
    b"- did: wrote it up for the design review\n"
    b"- next: walk the reviewers through the erratum\n"
    b"- blocked:\n"
    b"- effort:\n"
    b"- link:\n"
)


def assert_same_as_discover(week, who: str = WHO) -> tuple[list, list[str]]:
    """With no substitute the two must agree tuple for tuple, note for note."""
    mine = week._discover_with_substitute(who, None, None)
    theirs = week.mod.discover(who)
    assert mine[0] == theirs[0], f"found differs:\n  mine   {mine[0]}\n  week.py {theirs[0]}"
    assert mine[1] == theirs[1], f"notes differ:\n  mine   {mine[1]}\n  week.py {theirs[1]}"
    assert mine == theirs
    return theirs


# --- the substituting discovery, with nothing substituted -----------------------------------------


def test_same_as_discover_on_a_seeded_folder(week, seeded_dir):
    found, notes = assert_same_as_discover(week)
    assert [iso for iso, _ in found] == ["2026-W28", "2026-W29", "2026-W31", "2026-W32"]
    assert notes == []


def test_same_as_discover_with_a_stray_notes_txt(week, seeded_dir):
    """`.txt` is a suffix week.py reads, so `notes.txt` is not "ignored" — it simply belongs to
    nobody, and both implementations have to pass over it in the same silence."""
    weekfs.atomic_write(seeded_dir, "weeks/notes.txt", b"a stray file\n")
    found, notes = assert_same_as_discover(week)
    assert len(found) == 4
    assert notes == []


def test_same_as_discover_with_a_stray_file_that_is_not_markdown(week, seeded_dir):
    """The other stray: a suffix week.py does not read, which becomes a note on the page."""
    weekfs.atomic_write(seeded_dir, "weeks/notes.rst", b"a stray file\n")
    found, notes = assert_same_as_discover(week)
    assert len(found) == 4
    assert notes == ["ignored, because a week file is Markdown: `notes.rst`"]


def test_same_as_discover_with_a_badly_named_file(week, seeded_dir):
    weekfs.atomic_write(seeded_dir, f"weeks/{WHO}-nonsense.md", b"# not a week\n")
    found, notes = assert_same_as_discover(week)
    assert len(found) == 4
    assert len(notes) == 1
    assert notes[0].startswith(f"`{WHO}-nonsense.md` is not named for a week that exists (")
    assert notes[0].endswith("). It was not read.")


def test_same_as_discover_on_an_empty_weeks_folder(week, seeded_dir):
    for p in (seeded_dir / "weeks").iterdir():
        p.unlink()
    found, notes = assert_same_as_discover(week)
    assert (found, notes) == ([], [])


def test_same_as_discover_when_there_is_no_weeks_folder_at_all(week, seeded_dir):
    """The note is word for word week.py's, because it is the one a person reads on the page."""
    shutil.rmtree(seeded_dir / "weeks")
    found, notes = assert_same_as_discover(week)
    assert found == []
    assert notes == ["there is no `weeks/` folder next to this tool yet."]


def test_same_as_discover_for_somebody_who_has_no_weeks(week, seeded_dir):
    found, notes = assert_same_as_discover(week, who="anna")
    assert found == []
    assert notes == []


# --- the preview ----------------------------------------------------------------------------------


def test_a_preview_of_the_file_that_is_already_there_is_the_page_that_is_already_there(
    week, seeded_dir
):
    content = (seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md").read_bytes()
    preview = week.render_preview(WHO, NEWEST, content)
    assert preview.encode("utf-8") == week.render_bundle(WHO)["html"].encode("utf-8")


def test_a_preview_of_a_changed_line_shows_the_change(week, seeded_dir):
    original = (seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md").read_bytes()
    changed = original.replace(
        b"read the schematic and the erratum",
        b"walked the bus with a scope on Thursday",
    )
    assert changed != original, "the fixture text moved; fix the test, not the module"

    preview = week.render_preview(WHO, NEWEST, changed)
    assert preview != week.render_bundle(WHO)["html"]
    assert "walked the bus with a scope on Thursday" in preview
    assert "read the schematic and the erratum" not in preview


def test_a_preview_of_a_week_nobody_has_written_yet_touches_nothing(week, seeded_dir):
    before_manifest = weekfs.manifest(seeded_dir)
    before_files = sorted(p.name for p in (seeded_dir / "weeks").iterdir())

    preview = week.render_preview(WHO, "2026-W33", DRAFT)

    assert "2026-W33" in preview
    assert "walk the reviewers through the erratum" in preview
    assert weekfs.manifest(seeded_dir) == before_manifest
    assert sorted(p.name for p in (seeded_dir / "weeks").iterdir()) == before_files
    # A preview is not a page anybody asked to keep.
    assert list((seeded_dir / "cache" / "render").rglob("*.html")) == []
    assert list((seeded_dir / "tmp").iterdir()) == []


def test_a_preview_replaces_the_file_a_save_would_write_and_only_that_one(week, seeded_dir):
    """Two files for one week — the P1 open question, decided.

    Nothing in a data directory is deleted to make room, so a legacy import can leave both a
    `.txt` and a `.md` claiming 2026-W32. A save writes the canonical `.md`; substituting by WEEK
    would have put the draft into both entries and previewed a folder no save could produce.
    """
    canonical = seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md"
    original = canonical.read_bytes()
    weekfs.atomic_write(seeded_dir, f"weeks/{WHO}-{NEWEST}.txt", original)

    changed = original.replace(b"read the schematic and the erratum", b"PREVIEWED LINE")
    preview = week.render_preview(WHO, NEWEST, changed)

    # The week is on the page twice, and only one of the two shows the draft: the other file is
    # still in the sequence, still saying what it said.
    assert "PREVIEWED LINE" in preview
    assert "read the schematic and the erratum" in preview

    # And it is the same page a real save produces. Write it and compare.
    weekfs.atomic_write(seeded_dir, f"weeks/{WHO}-{NEWEST}.md", changed)
    try:
        assert week.render_bundle(WHO)["html"] == preview
    finally:
        weekfs.atomic_write(seeded_dir, f"weeks/{WHO}-{NEWEST}.md", original)


def test_a_preview_of_a_week_whose_only_file_is_a_txt_keeps_that_name(week, seeded_dir):
    """One week is one file, whatever it is called. A save would write the `.txt`, so the preview
    replaces the `.txt` — it does not invent a second file under the canonical name."""
    original = (seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md").read_bytes()
    (seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md").unlink()
    weekfs.atomic_write(seeded_dir, f"weeks/{WHO}-{NEWEST}.txt", original)

    changed = original.replace(b"read the schematic and the erratum", b"PREVIEWED LINE")
    preview = week.render_preview(WHO, NEWEST, changed)
    assert "PREVIEWED LINE" in preview
    assert "read the schematic and the erratum" not in preview

    # One week in the sequence, not two: the `.txt` was replaced, not joined by an invented `.md`.
    weekfs.atomic_write(seeded_dir, f"weeks/{WHO}-{NEWEST}.txt", changed)
    assert week.render_bundle(WHO)["html"] == preview


def test_a_preview_never_leaves_its_scratch_directory_behind(week, seeded_dir):
    content = (seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md").read_bytes()
    for _ in range(3):
        week.render_preview(WHO, NEWEST, content)
    assert list((seeded_dir / "tmp").iterdir()) == []


def test_a_preview_that_cannot_be_read_is_still_a_page_and_still_not_a_write(week, seeded_dir):
    """Law 2 and law 4 in one: nothing is repaired, nothing is refused into a 500, and the file
    that is really in weeks/ is untouched."""
    before = weekfs.manifest(seeded_dir)
    preview = week.render_preview(WHO, NEWEST, b"caf\xe9 not utf-8\n")
    assert "is not UTF-8 text" in preview
    assert weekfs.manifest(seeded_dir) == before
    assert (seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md").read_bytes().startswith(b"> weekly report")


def test_a_preview_of_a_path_dressed_up_as_a_week_is_refused(week, seeded_dir):
    """Law 7 broken by a string: an `iso` of `../../weeks/...` would put a draft into the record.
    Refused before either half becomes part of a path."""
    content = (seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md").read_bytes()
    for bad_iso in ("../../weeks/nora-2026-W32", "2026-W32/../..", "2026-W3", "", "2026-w32"):
        with pytest.raises(ValueError):
            week.render_preview(WHO, bad_iso, content)
    for bad_who in ("../nora", "nora/../..", "Tinh", ""):
        with pytest.raises(ValueError):
            week.render_preview(bad_who, NEWEST, content)
    assert list((seeded_dir / "tmp").iterdir()) == []
