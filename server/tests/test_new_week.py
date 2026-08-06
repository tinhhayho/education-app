"""`--new-week`, run against a snapshot: R2, and the reason it is not run against `weeks/`.

Two properties are the whole point of this file.

  * **The real `weeks/` is never touched by the tool.** week.py's `cmd_new_week` writes its own
    file, and the server has to be able to refuse the result. So it runs somewhere else.
  * **A backfill never sees the future.** The snapshot holds only weeks strictly older than the one
    being written, which is what stops today's board being carried into a week that ended a month
    ago — law 1, with a date on it.
"""
from __future__ import annotations

import pytest

from server import weekfs

from .conftest import WHO, run_weekpy


def form(boot, iso, sample=False, who=WHO):
    content, out, err, code = weekfs.staged_new_week(boot, who, iso, sample=sample)
    assert code == 0, f"week.py exited {code}: {err}"
    assert content is not None
    return content.decode("utf-8"), out.strip(), err


def tmp_is_empty(data_dir) -> bool:
    return list((data_dir / "tmp").iterdir()) == []


# --- what comes back ------------------------------------------------------------------------------


def test_the_first_week_of_a_person_with_none_is_the_blank_form(boot, data_dir):
    text, printed, _err = form(boot, "2026-W32")
    assert "## domain-1" in text and "## domain-2" in text
    assert printed == (
        "wrote weeks/nora-2026-W32.md — a blank first week — rename the placeholder domains and "
        "add your tasks"
    )
    # Nothing landed in the record, and the snapshot took itself away.
    assert list((data_dir / "weeks").iterdir()) == []
    assert tmp_is_empty(data_dir)


def test_the_sample_is_the_illustrative_one_and_only_for_a_first_week(boot, data_dir):
    text, printed, _err = form(boot, "2026-W32", sample=True)
    assert "[T1] SPI driver: DMA descriptor path" in text
    assert printed.endswith("filled with an illustrative example — overwrite every line of it")
    assert list((data_dir / "weeks").iterdir()) == []


def test_a_carry_forward_blanks_did_and_effort_and_leaves_the_closed_tasks_behind(boot, seeded_dir):
    """Law 1, in the bytes. `[T1]` was `done` in 2026-W32, so it does not come forward at all;
    everything that does comes with an empty `did` and an empty `effort`."""
    text, printed, _err = form(boot, "2026-W33")
    assert printed == (
        "wrote weeks/nora-2026-W33.md — carrying 3 tasks forward from 2026-W32, with every `did` "
        "and `effort` blank"
    )
    assert "[T1]" not in text                      # done in W32; its record stays in that file
    assert "[T5] I2C: move the PMIC bus off the shared segment" in text
    for line in text.splitlines():
        if line.startswith("- did:") or line.startswith("- effort:"):
            assert line in ("- did:", "- effort:"), line
    # The dash that WAS in W32's [T3] did is not carried either: a `did` describes one week.
    assert "- did: -" not in text


def test_the_next_free_id_is_the_one_week_py_computes(boot, seeded_dir):
    text, _printed, _err = form(boot, "2026-W33")
    assert "> 9. The next free id is T6." in text


# --- R2: the snapshot only holds older weeks -----------------------------------------------------------


def test_a_backfill_carries_from_the_week_before_it_and_not_from_the_newest(boot, seeded_dir):
    """The property this whole mechanism exists for.

    `weeks/` holds W28, W29, W31 and W32. Writing W30 late must carry W29's board — the board as it
    stood when that week began — and must contain nothing from W31 or W32. Run in the real folder,
    `--new-week` would have carried W32 and written work nobody had done yet into a past week.
    """
    text, printed, _err = form(boot, "2026-W30")
    assert "carrying" in printed and "from 2026-W29" in printed

    # [T5] is first seen in W31. A backfill of W30 that knew about it would be describing the
    # future, and this is the assertion that catches it.
    assert "[T5]" not in text
    assert "[T4]" in text  # dropped in W31, still live in W29 — so it belongs on W30's form
    assert "2026-W30" in text


def test_a_backfill_before_everything_is_a_blank_first_week(boot, seeded_dir):
    text, printed, _err = form(boot, "2026-W20")
    assert printed.endswith("a blank first week — rename the placeholder domains and add your tasks")
    assert "[T1]" not in text


def test_sample_for_a_backfill_before_everything_is_allowed(boot, seeded_dir):
    """The snapshot for 2026-W20 is empty, so as far as week.py can see this IS a first week — and
    it is: nothing older exists. The refusal below is about weeks that come BEFORE, not after."""
    text, _printed, _err = form(boot, "2026-W20", sample=True)
    assert "[T1] SPI driver: DMA descriptor path" in text


def test_sample_when_the_person_already_has_older_weeks_is_week_pys_own_refusal(boot, seeded_dir):
    content, _out, err, code = weekfs.staged_new_week(boot, WHO, "2026-W33", sample=True)
    assert code != 0 and content is None
    assert err.strip() == (
        "--sample writes a FIRST week filled with an example, and nora already has 4. Run "
        "`python3 week.py --new-week nora 2026-W33` to carry the real board forward instead."
    )


# --- what it does not touch --------------------------------------------------------------------------


def test_nothing_is_written_into_the_real_weeks_folder_and_no_scratch_is_left(boot, seeded_dir):
    before = sorted(p.name for p in (seeded_dir / "weeks").iterdir())
    digests = {p.name: p.read_bytes() for p in (seeded_dir / "weeks").iterdir()}

    form(boot, "2026-W33")
    form(boot, "2026-W30")
    weekfs.staged_new_week(boot, WHO, "2026-W33", sample=True)  # the refusal path

    assert sorted(p.name for p in (seeded_dir / "weeks").iterdir()) == before
    assert {p.name: p.read_bytes() for p in (seeded_dir / "weeks").iterdir()} == digests
    assert tmp_is_empty(seeded_dir)


def test_only_this_persons_files_are_in_the_snapshot(boot, seeded_dir):
    """A colleague's weeks are not part of anybody else's carry-forward, and a file whose name is
    not a week file is not part of anything."""
    weekfs.atomic_write(seeded_dir, "weeks/hoa-2026-W31.md", b"# hoa\n\n## other\n\n### [H9] hers\n")
    weekfs.atomic_write(seeded_dir, "weeks/notes.md", b"not a week file\n")

    text, _printed, _err = form(boot, "2026-W33")
    assert "[H9]" not in text
    assert "not a week file" not in text


def test_a_file_named_for_a_week_that_does_not_exist_is_left_out(boot, seeded_dir):
    """`2025-W53` is not a week. It cannot be ordered against anything, week.py would not read it
    either, and it must not stop a create — the person still has to be able to write this week."""
    weekfs.atomic_write(seeded_dir, "weeks/nora-2025-W53.md", b"# nora\n\n## x\n\n### [Z1] t\n")
    text, printed, _err = form(boot, "2026-W33")
    assert "[Z1]" not in text
    assert "from 2026-W32" in printed


def test_the_produced_bytes_are_what_the_command_would_have_written(boot, seeded_dir, scratch):
    """The same form, from the same board, as `python3 week.py --new-week` run by hand.

    Byte for byte. If this server ever started building the form itself, this is the test that
    would say so.
    """
    content, _out, _err, code = weekfs.staged_new_week(boot, WHO, "2026-W33")
    assert code == 0 and content is not None

    proc = run_weekpy(seeded_dir, "--new-week", WHO, "2026-W33")
    assert proc.returncode == 0, proc.stderr
    written = seeded_dir / "weeks" / f"{WHO}-2026-W33.md"
    try:
        assert written.read_bytes() == content
    finally:
        # A test does not leave a week in the record. week.py wrote it; law 7 is about files the
        # tool refuses to overwrite, not about a fixture directory a test made three lines ago.
        written.unlink()


@pytest.mark.parametrize("iso", ["2025-W53", "2026-W9", "nonsense", "../etc"])
def test_a_week_that_is_not_a_week_never_reaches_the_subprocess(boot, seeded_dir, iso):
    with pytest.raises(ValueError):
        weekfs.staged_new_week(boot, WHO, iso)
    assert tmp_is_empty(seeded_dir)
