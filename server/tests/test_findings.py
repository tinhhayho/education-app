"""`findings_for_content`: what week.py makes of some bytes, without those bytes becoming a record.

Findings only. Nothing here decides whether a draft may be submitted, nothing is repaired, and
nothing is written into `weeks/` — the scratch file lives under `tmp/` for the length of the call
and the folder is empty again when it returns.

On the shape of the answer: `error` is week.py's `Week.error`, which is the EMPTY STRING when the
file itself was readable, not None. A caller tests it for truth; these tests assert the exact value
so that a change from `""` to `None` cannot slip through as "still falsy".
"""
from __future__ import annotations

import pytest

from server import weekfs

from .conftest import REPO_WEEKS, WHO

NEWEST = "2026-W32"

BAD_STATUS = (
    "# nora - 2026-W32\n"
    "\n"
    "## lsio-driver\n"
    "\n"
    "### [T1] SPI driver: DMA descriptor path\n"
    "- status: nearly-there\n"
    "- did: soaked it for four nights\n"
    "- next: merge it\n"
    "- blocked:\n"
    "- effort:\n"
    "- link:\n"
).encode("utf-8")


def tmp_is_empty(data_dir) -> bool:
    return list((data_dir / "tmp").iterdir()) == []


# --- a file that reads --------------------------------------------------------------------------


def test_a_real_week_file_has_no_file_level_error(week, seeded_dir):
    content = (REPO_WEEKS / f"{WHO}-{NEWEST}.md").read_bytes()
    result = week.findings_for_content(WHO, NEWEST, content)

    assert result["error"] == ""
    # The findings are whatever week.py reported. Only the shape is this module's promise.
    assert isinstance(result["findings"], list)
    for finding in result["findings"]:
        assert set(finding) == {"kind", "heading", "text"}
        assert isinstance(finding["text"], str) and finding["text"]
        assert finding["heading"] == week.mod.ITEM_KINDS[finding["kind"]][0]
    assert tmp_is_empty(seeded_dir)


def test_a_file_saved_with_a_bom_and_crlf_still_reads(week, seeded_dir):
    """An editor re-saving a week file is not a broken week file."""
    content = (REPO_WEEKS / f"{WHO}-{NEWEST}.md").read_bytes()
    resaved = b"\xef\xbb\xbf" + content.replace(b"\n", b"\r\n")
    result = week.findings_for_content(WHO, NEWEST, resaved)

    assert result["error"] == ""
    plain = week.findings_for_content(WHO, NEWEST, content)
    assert result["findings"] == plain["findings"]
    assert tmp_is_empty(seeded_dir)


def test_a_task_with_no_id_is_reported_and_not_given_one(week, seeded_dir):
    content = (REPO_WEEKS / f"{WHO}-{NEWEST}.md").read_bytes()
    kinds = {f["kind"] for f in week.findings_for_content(WHO, NEWEST, content)["findings"]}
    assert "noid" in kinds, "the fixture's id-less task stopped being reported"


# --- a file that does not read --------------------------------------------------------------------


def test_bytes_that_are_not_utf8_are_reported_as_that_and_not_decoded_anyway(week, seeded_dir):
    result = week.findings_for_content(WHO, NEWEST, b"caf\xe9")

    assert "not UTF-8" in result["error"]
    assert "byte 3" in result["error"]
    assert f"move it out of {week.mod.WEEKDIR}/" in result["error"]
    # A file that could not be decoded has nothing to report about its content, and nothing was
    # guessed from a legacy codepage to make some up.
    assert result["findings"] == []
    assert tmp_is_empty(seeded_dir)


# --- a word this tool does not read as a status ----------------------------------------------------


def test_an_unknown_status_word_is_carried_through_exactly_as_typed(week, seeded_dir):
    """Law 2. `nearly-there` is not bent onto `review`, and the word on the page is the word the
    person typed."""
    result = week.findings_for_content(WHO, NEWEST, BAD_STATUS)

    assert result["error"] == ""
    bad = [f for f in result["findings"] if f["kind"] == "badstatus"]
    assert len(bad) == 1, result["findings"]
    assert "nearly-there" in bad[0]["text"]
    assert bad[0]["text"] == "[T1] SPI driver: DMA descriptor path says `nearly-there`"
    assert bad[0]["heading"] == "Words this tool does not read as a status"
    # Not nudged towards anything in the closed set.
    for real_status in week.mod.STATUSES:
        assert f"`{real_status}`" not in bad[0]["text"]
    assert tmp_is_empty(seeded_dir)


def test_a_blank_status_is_a_different_finding_from_a_wrong_one(week, seeded_dir):
    """Blank means nobody said. It is never read as `next` and never as `wip`."""
    blank = BAD_STATUS.replace(b"- status: nearly-there", b"- status:")
    kinds = [f["kind"] for f in week.findings_for_content(WHO, NEWEST, blank)["findings"]]
    assert "nostatus" in kinds
    assert "badstatus" not in kinds
    assert tmp_is_empty(seeded_dir)


# --- what it never does ----------------------------------------------------------------------------


def test_validating_a_draft_writes_nothing_into_weeks(week, seeded_dir):
    before = weekfs.manifest(seeded_dir)
    week.findings_for_content(WHO, NEWEST, BAD_STATUS)
    week.findings_for_content(WHO, "2026-W33", b"")
    week.findings_for_content(WHO, NEWEST, b"caf\xe9")

    assert weekfs.manifest(seeded_dir) == before
    assert tmp_is_empty(seeded_dir)


def test_a_who_or_an_iso_that_is_not_one_is_refused_before_it_becomes_a_path(week, seeded_dir):
    with pytest.raises(ValueError):
        week.findings_for_content("../nora", NEWEST, b"")
    with pytest.raises(ValueError):
        week.findings_for_content(WHO, "../../weeks/nora-2026-W32", b"")
    assert tmp_is_empty(seeded_dir)
