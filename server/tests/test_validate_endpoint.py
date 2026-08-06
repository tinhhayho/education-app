"""`POST /api/validate/{who}/{iso}` — what week.py makes of text that is not a file yet.

The Validate button, and the only way to ask that question without first making a record in order
to check it. Four things are true of it and each one is a test below.

  * **The answer is week.py's, verbatim.** Not a summary of it, not a subset of it, not re-worded:
    the findings are compared field for field against `findings_for_content` on the same bytes, and
    the ORDER is week.py's too, because the order is how a page groups them under one heading.
  * **It is a verdict about nothing.** An unknown status and a task with no id are reported and
    carried through exactly as typed — laws 2 and 3 — and the endpoint has no way to refuse a
    draft over either. What it can refuse is bytes that could not be a week file at all: too big,
    or not UTF-8.
  * **Nothing is written, at all.** Not the file, not a commit, not an audit row, not a cache
    entry keyed to a draft nobody saved. `weeks/` has one manifest before and after.
  * **Only your own.** It takes a draft — text somebody is about to put in their own file — and it
    has no meaning as a question about anybody else's, so a manager is refused like everybody else.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import errors, weekfs

from .conftest import WHO, git_subjects, grant_view, sign_in_web

W32 = "2026-W32"

# One unknown status and one task with no id, which are the two findings a person is most likely to
# be looking at Validate to see. Neither is refused and neither is repaired.
MESSY = (
    "# nora — 2026-W32\n"
    "\n"
    "## lsio-driver\n"
    "\n"
    "### [T1] a task whose status is a word this tool does not know\n"
    "- status: nearly\n"
    "- did: most of it\n"
    "\n"
    "### a task nobody gave an id\n"
    "- status: wip\n"
    "- did: some of it\n"
    "- next: finish it\n"
).encode("utf-8")


def validate(client: TestClient, content: bytes, who: str = WHO, iso: str = W32):
    return client.post(
        f"/api/validate/{who}/{iso}", content=content, headers={"X-WR-CSRF": client.wr_csrf}
    )


# --- the answer is week.py's ----------------------------------------------------------------------


def test_the_findings_are_week_pys_own_findings_for_these_exact_bytes(web: TestClient, ctx):
    """Field for field and in week.py's order. A second reading of the same text would be a second
    answer to what is wrong with somebody's week."""
    answer = validate(web, MESSY)
    assert answer.status_code == 200

    theirs = ctx.week.findings_for_content(WHO, W32, MESSY)
    assert answer.json() == {"who": WHO, "iso": W32, **theirs}
    assert answer.json()["error"] == ""


def test_an_unknown_status_and_a_missing_id_are_reported_and_never_bent(web: TestClient, ctx):
    """Laws 2 and 3, seen from the editor. The word is carried through exactly as typed."""
    findings = validate(web, MESSY).json()["findings"]
    kinds = [f["kind"] for f in findings]
    assert "badstatus" in kinds
    assert "noid" in kinds

    bad = next(f for f in findings if f["kind"] == "badstatus")
    assert "nearly" in bad["text"]
    assert bad["heading"] == ctx.mod.ITEM_KINDS["badstatus"][0]

    noid = next(f for f in findings if f["kind"] == "noid")
    assert "a task nobody gave an id" in noid["text"]
    # Reported — and that is the whole of it. There is no field in the answer that could refuse
    # this draft, because the decision is the writer's and this endpoint does not make decisions.
    assert set(validate(web, MESSY).json()) == {"who", "iso", "error", "findings"}


def test_a_form_nobody_filled_in_is_reported_and_is_not_an_error(web: TestClient):
    """The blank form is not a failure and never becomes one. It opens, and this says what it is."""
    empty = "> a form nobody filled in\n\n# nora — 2026-W32\n\n## domain-1\n\n## questions\n"
    answer = validate(web, empty.encode())
    assert answer.status_code == 200
    assert answer.json()["error"] == ""
    assert "form" in {f["kind"] for f in answer.json()["findings"]}


# --- nothing is written ---------------------------------------------------------------------------


def test_validating_writes_nothing_anywhere(
    web: TestClient, seeded_dir: Path, conn: sqlite3.Connection
):
    """Not the file, not a commit, not an audit row. The one thing this endpoint promises."""
    before_manifest = weekfs.manifest(seeded_dir)
    before_file = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    before_commits = git_subjects(seeded_dir)
    before_rows = conn.execute("SELECT count(*) FROM audit").fetchone()[0]

    for content in (MESSY, b"# whatever\n", b""):
        assert validate(web, content).status_code == 200

    assert weekfs.manifest(seeded_dir) == before_manifest
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == before_file
    assert git_subjects(seeded_dir) == before_commits
    assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == before_rows


def test_validating_a_week_that_has_no_file_still_writes_no_file(
    web: TestClient, seeded_dir: Path
):
    """The interesting half of "nothing is written": a week with nothing on disk is asked about,
    and the answer must not be the creation of the thing being asked about."""
    before = weekfs.manifest(seeded_dir)
    answer = validate(web, MESSY, iso="2026-W20")
    assert answer.status_code == 200
    assert answer.json()["iso"] == "2026-W20"
    assert not (seeded_dir / "weeks" / f"{WHO}-2026-W20.md").exists()
    assert weekfs.manifest(seeded_dir) == before


def test_the_scratch_it_parses_in_is_gone_before_the_answer_comes_back(
    web: TestClient, seeded_dir: Path
):
    """Parsing bytes needs a file on disk somewhere, and `tmp/` is where. A draft left behind
    there is somebody's unsaved text living in the data directory."""
    assert validate(web, MESSY).status_code == 200
    assert list((seeded_dir / "tmp").iterdir()) == []


# --- what could not be a week file at all ----------------------------------------------------------


def test_bytes_that_are_not_utf8_are_refused_with_the_offset(web: TestClient):
    """"Not UTF-8" alone sends somebody scrolling through a file by eye."""
    content = b"# nora \xff\xfe 2026-W32\n"
    answer = validate(web, content)
    assert answer.status_code == 422

    with pytest.raises(UnicodeDecodeError) as raised:
        content.decode("utf-8-sig")
    assert answer.json() == {
        "error": "not_utf8",
        "message": errors.not_utf8(raised.value.start).text,
        "detail": {"offset": raised.value.start},
    }


def test_a_draft_over_the_limit_is_refused_before_it_is_decoded(web: TestClient, cfg):
    """Size first, then UTF-8: decoding a 40 MB upload to find out it is a video is work nobody
    asked for. So an over-sized upload that is ALSO not UTF-8 is told it is too big."""
    over = b"\xff" * (cfg.max_draft_bytes + 1)
    answer = validate(web, over)
    assert answer.status_code == 413
    assert answer.json()["error"] == "too_large"
    assert answer.json()["message"] == errors.too_large(len(over), cfg.max_draft_bytes).text

    # And one byte under the limit is decoded, and refused for what is actually wrong with it.
    assert validate(web, b"\xff" * cfg.max_draft_bytes).json()["error"] == "not_utf8"


def test_a_week_that_does_not_exist_is_week_pys_own_refusal(web: TestClient, ctx):
    """`2026-W53` exists and `2025-W53` does not, and only week.py gets to say which."""
    with pytest.raises(ValueError) as raised:
        ctx.mod.iso_span("2025-W53")
    answer = validate(web, MESSY, iso="2025-W53")
    assert answer.status_code == 422
    assert answer.json()["message"] == errors.bad_iso("2025-W53", str(raised.value)).text

    assert validate(web, MESSY, iso="2026-W53").status_code == 200


# --- only your own --------------------------------------------------------------------------------


def test_a_manager_cannot_validate_somebody_elses_draft(
    web: TestClient, conn: sqlite3.Connection, manager
):
    """A manager reads every report and writes none of them. This takes a draft, so it is a write's
    question even though it writes nothing."""
    web.cookies.clear()
    web.wr_csrf = sign_in_web(web, conn, manager)  # type: ignore[attr-defined]

    answer = validate(web, MESSY)
    assert answer.status_code == 403
    assert answer.json() == {
        "error": "not_your_report",
        "message": errors.not_your_report("boss").text,
        "detail": {"actor": "boss"},
    }


def test_a_grant_to_read_is_not_a_grant_to_validate(
    web: TestClient, conn: sqlite3.Connection, reporter, colleague, manager
):
    """Reading somebody's weeks and asking what week.py makes of text for their file are two
    different questions, and a view grant answers only the first."""
    grant_view(conn, colleague, reporter, manager)
    web.cookies.clear()
    web.wr_csrf = sign_in_web(web, conn, colleague)  # type: ignore[attr-defined]

    assert web.get(f"/api/weeks/{WHO}").status_code == 200  # the grant works
    answer = validate(web, MESSY)
    assert answer.status_code == 403
    assert answer.json()["error"] == "not_your_report"


def test_the_refusal_stays_json_even_for_a_caller_that_asked_for_html(
    web: TestClient, conn: sqlite3.Connection, manager
):
    """The editor calls this with `fetch` from a page, so the browser's Accept header can arrive on
    it by accident. `/api` answers JSON whatever it is asked for — a client that got a document
    back would have no `message` to show and would show nothing at all."""
    web.cookies.clear()
    web.wr_csrf = sign_in_web(web, conn, manager)  # type: ignore[attr-defined]
    answer = web.post(
        f"/api/validate/{WHO}/{W32}", content=MESSY,
        headers={"X-WR-CSRF": web.wr_csrf, "Accept": "text/html"},
    )
    assert answer.status_code == 403
    assert answer.headers["content-type"].startswith("application/json")
    assert answer.json()["message"] == errors.not_your_report("boss").text
