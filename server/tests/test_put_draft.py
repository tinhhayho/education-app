"""Saving a week over HTTP: the five steps of an accepted write, and the six refusals.

An accepted write is one sequence and it is asserted here end to end — audit row, bytes, git
commit, the commit hash back onto the row, cache rewarm — because that sequence is the difference
between a record and a file somebody once had open.

The two things this file is most careful about:

  * **The server never repairs bytes.** A BOM, CRLF line endings, a trailing space and no final
    newline all survive the round trip into the git history unchanged. What was uploaded is what is
    stored, and the git blob is checked as well as the file, because `core.autocrlf` is a setting
    that would quietly rewrite one and not the other.
  * **Nothing is written until every check has passed.** Each refusal is asserted with the file's
    bytes and the commit log taken before and after: "nothing was written" is in almost every
    sentence errors.py says, and it has to be true.

Everything here goes through the real application. The rules are tested at the seam elsewhere; what
is added by coming through the door is the status code, the header and the raw body.
"""
from __future__ import annotations

import sqlite3
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import audit, auth, cli, errors, services, weekfs

from .conftest import WHO, git_subjects, other_client, signed_in

WEDNESDAY_W32 = "2026-08-05T09:00:00"
MONDAY_W33 = "2026-08-10T09:00:00"
W32, W33 = "2026-W32", "2026-W33"


@pytest.fixture
def api(client: TestClient, conn: sqlite3.Connection, reporter, seeded_dir) -> TestClient:
    """`nora`, signed in with a bearer token, on a directory holding 2026-W28..W32."""
    return signed_in(client, conn, reporter)


def draft_path(data_dir):
    return data_dir / "weeks" / f"{WHO}-{W32}.md"


def etag(response) -> str:
    return response.headers["ETag"].strip('"')


def git_blob(data_dir, relpath: str) -> bytes:
    """The bytes git has, which are not necessarily the bytes on disk — that is the point."""
    return subprocess.run(
        ["git", "-C", str(data_dir), "cat-file", "blob", f"HEAD:{relpath}"],
        capture_output=True, check=True,
    ).stdout


def git_object_id(data_dir, relpath: str) -> str:
    return subprocess.run(
        ["git", "-C", str(data_dir), "rev-parse", f"HEAD:{relpath}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def hash_object(data_dir, content: bytes) -> str:
    return subprocess.run(
        ["git", "-C", str(data_dir), "hash-object", "--stdin"],
        input=content, capture_output=True, check=True,
    ).stdout.decode().strip()


def newest_body(data_dir) -> str:
    return subprocess.run(
        ["git", "-C", str(data_dir), "log", "-1", "--format=%B"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def audit_rows(conn, action=None):
    sql = "SELECT * FROM audit"
    args: tuple = ()
    if action:
        sql += " WHERE action = ?"
        args = (action,)
    return conn.execute(sql + " ORDER BY id", args).fetchall()


# --- the accepted write ---------------------------------------------------------------------------


def test_a_save_lands_as_bytes_a_commit_an_audit_row_and_a_rewarmed_page(api, conn, seeded_dir,
                                                                         fake_now):
    """One PUT, and all five steps checked afterwards.

    The cache is the last of them and the easiest to get wrong: the page is rebuilt by the WRITE,
    so the next person to open the report sees the new text without anybody re-rendering anything.
    The cache directory is read before any GET, so what is asserted really is the rewarm.
    """
    fake_now(WEDNESDAY_W32)
    read = api.get(f"/api/draft/{WHO}/{W32}")
    before = draft_path(seeded_dir).read_bytes()
    assert read.json()["revision"] == services.revision_of(before)

    new = before.replace(b"- did: read the schematic", b"- did: MOVED THE BUS; read the schematic")
    assert new != before

    response = api.put(f"/api/draft/{WHO}/{W32}", content=new,
                       headers={"If-Match": read.headers["ETag"]})
    assert response.status_code == 200
    body = response.json()

    # 1. the bytes
    assert draft_path(seeded_dir).read_bytes() == new
    assert body["revision"] == services.revision_of(new) == etag(response)
    assert body["filename"] == f"{WHO}-{W32}.md"
    assert body["unchanged"] is False and body["state"] == "open"

    # 2. the commit, authored by the person whose record it is
    assert git_subjects(seeded_dir)[0] == f"week: draft {WHO} {W32}"
    assert newest_body(seeded_dir).endswith(
        f"bytes={len(new)} sha256={services.revision_of(new)[:12]} via=token reopened=no"
    )
    assert git_blob(seeded_dir, f"weeks/{WHO}-{W32}.md") == new

    # 3. the audit row, with the hash of that commit on it
    row = audit_rows(conn, audit.DRAFT_WRITE)[-1]
    assert (row["action"], row["subject"], row["via"]) == (audit.DRAFT_WRITE, f"{WHO}/{W32}", "token")
    assert row["actor_name"] == WHO
    assert row["git_commit"] and row["git_commit"].startswith(body["commit"])
    assert '"unchanged":false' in row["detail"] and '"reopened":false' in row["detail"]

    # 4. the cache, rewarmed by the write itself and not by the read below
    cached = sorted((seeded_dir / "cache" / "render" / WHO).iterdir())
    assert [p.stem for p in cached] == [weekfs.manifest(seeded_dir)[:16]]
    assert "MOVED THE BUS" in cached[0].read_text(encoding="utf-8")

    # 5. …so the page a client asks for next carries the new text immediately
    page = api.get(f"/api/report/{WHO}")
    assert page.status_code == 200 and "MOVED THE BUS" in page.text


def test_a_save_that_creates_the_file_says_new_and_is_committed(api, conn, seeded_dir, fake_now):
    """Somebody who wrote their week in an editor and pasted it in has not done anything wrong."""
    fake_now(MONDAY_W33)
    content = (
        "# nora — 2026-W33\n\n## lsio-driver\n\n### [T9] the new thing\n- status: wip\n- did: began\n"
    ).encode("utf-8")

    response = api.put(f"/api/draft/{WHO}/{W33}", content=content, headers={"If-Match": "new"})
    assert response.status_code == 200
    assert (seeded_dir / "weeks" / f"{WHO}-{W33}.md").read_bytes() == content
    assert git_subjects(seeded_dir)[0] == f"week: draft {WHO} {W33}"
    assert audit_rows(conn, audit.DRAFT_WRITE)[-1]["git_commit"]
    assert '"created":true' in audit_rows(conn, audit.DRAFT_WRITE)[-1]["detail"]


# --- the precondition -------------------------------------------------------------------------------


def test_a_save_with_no_if_match_at_all_is_428_and_writes_nothing(api, seeded_dir, fake_now):
    """428 exists for exactly this. Neither default is acceptable: "overwrite" loses somebody's
    text and "new" fails on every real save."""
    fake_now(WEDNESDAY_W32)
    before = draft_path(seeded_dir).read_bytes()
    subjects = git_subjects(seeded_dir)

    response = api.put(f"/api/draft/{WHO}/{W32}", content=b"# mine now\n")

    assert response.status_code == 428
    assert response.json() == {
        "error": "if_match_required",
        "message": (
            'Save with an If-Match header: the revision you read, or "new" for a first file. '
            "Without it a save can overwrite somebody's newer text."
        ),
    }
    assert draft_path(seeded_dir).read_bytes() == before
    assert git_subjects(seeded_dir) == subjects


def test_a_stale_revision_is_412_with_the_sentence_and_nothing_is_written(api, conn, seeded_dir,
                                                                          fake_now):
    """Over HTTP a failed precondition is a 412; everywhere else the same refusal is a 409. One
    sentence, one code in the body — the person is told the same thing whichever door they used."""
    fake_now(WEDNESDAY_W32)
    before = draft_path(seeded_dir).read_bytes()
    subjects = git_subjects(seeded_dir)
    rows = len(audit_rows(conn, audit.DRAFT_WRITE))

    response = api.put(f"/api/draft/{WHO}/{W32}", content=b"# mine now\n",
                       headers={"If-Match": "a1b2c3d4"})

    assert response.status_code == 412
    assert response.json() == {
        "error": "revision_mismatch",
        "message": (
            f"Your draft is based on revision a1b2c3d4, but the file is now at revision "
            f"{services.revision_of(before)} — something saved after you read it. Nothing was "
            f"written. Read the draft again, carry your changes into that text, and save with the "
            f"new revision."
        ),
        "detail": {"based_on": "a1b2c3d4", "current": services.revision_of(before)},
    }
    assert draft_path(seeded_dir).read_bytes() == before
    assert git_subjects(seeded_dir) == subjects
    assert len(audit_rows(conn, audit.DRAFT_WRITE)) == rows


def test_new_on_a_week_that_already_has_a_file_is_409(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    before = draft_path(seeded_dir).read_bytes()

    response = api.put(f"/api/draft/{WHO}/{W32}", content=b"# mine now\n",
                       headers={"If-Match": "new"})

    assert response.status_code == 409
    assert response.json()["error"] == "already_exists"
    assert response.json()["message"] == (
        f'A file for {WHO} {W32} already exists (revision {services.revision_of(before)}). "new" '
        f"only creates a missing file. Nothing was written. Read the draft and save against its "
        f"revision."
    )
    assert draft_path(seeded_dir).read_bytes() == before


# --- byte fidelity ------------------------------------------------------------------------------------


def test_a_bom_crlf_a_trailing_space_and_no_final_newline_all_survive_exactly(api, seeded_dir,
                                                                              fake_now):
    """An editor on another machine re-saved the file. It did not break it, and nothing here
    "tidies" it: the file, the git blob and the revision all describe the same bytes.

    The GET is checked too, and it is the one place a byte is not returned: the JSON `content` is
    decoded with `utf-8-sig`, so a client is not handed a BOM to display. The FILE still has it and
    the revision is still the hash of the bytes on disk — see `services.read_draft`.
    """
    fake_now(WEDNESDAY_W32)
    before = draft_path(seeded_dir).read_bytes()
    resaved = b"\xef\xbb\xbf" + before.replace(b"\n", b"\r\n")
    assert resaved.endswith(b"\r\n")
    resaved = resaved[:-2] + b"  "        # a trailing space, and no final newline

    response = api.put(f"/api/draft/{WHO}/{W32}", content=resaved,
                       headers={"If-Match": services.revision_of(before)})
    assert response.status_code == 200

    stored = draft_path(seeded_dir).read_bytes()
    assert stored == resaved
    assert stored.startswith(b"\xef\xbb\xbf") and b"\r\n" in stored
    assert not stored.endswith(b"\n") and stored.endswith(b"  ")

    # git has the same bytes, and the blob is the hash of them — `core.autocrlf` is off for this
    # repository on purpose, and this is what would catch it being on.
    relpath = f"weeks/{WHO}-{W32}.md"
    assert git_blob(seeded_dir, relpath) == resaved
    assert git_object_id(seeded_dir, relpath) == hash_object(seeded_dir, resaved)

    # And the revision the client is handed back identifies exactly those bytes.
    read = api.get(f"/api/draft/{WHO}/{W32}")
    assert read.json()["revision"] == services.revision_of(resaved) == etag(read)
    assert read.json()["bytes"] == len(resaved)
    assert read.json()["content"] == resaved.decode("utf-8-sig")
    assert read.json()["content"].encode("utf-8") == resaved[3:]     # everything but the BOM


def test_an_upload_that_is_not_utf8_is_422_with_the_offset_and_nothing_is_written(api, seeded_dir,
                                                                                  fake_now):
    """An em dash from a legacy codepage. week.py refuses to guess which one and so does this: a
    silent mis-decode turns a name into mojibake that reads as a different task for ever after."""
    fake_now(WEDNESDAY_W32)
    before = draft_path(seeded_dir).read_bytes()
    subjects = git_subjects(seeded_dir)

    response = api.put(f"/api/draft/{WHO}/{W32}", content=b"# nora \x97 2026-W32\n",
                       headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 422
    assert response.json() == {
        "error": "not_utf8",
        "message": (
            "The upload is not UTF-8 text (first undecodable byte at offset 7). Nothing was "
            "written. Save the file as UTF-8 and try again."
        ),
        "detail": {"offset": 7},
    }
    assert draft_path(seeded_dir).read_bytes() == before
    assert git_subjects(seeded_dir) == subjects


def test_an_upload_over_the_limit_is_413(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    before = draft_path(seeded_dir).read_bytes()
    limit = api.app.state.cfg.max_draft_bytes
    huge = b"x" * (limit + 1)

    response = api.put(f"/api/draft/{WHO}/{W32}", content=huge,
                       headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 413
    assert response.json()["message"] == (
        f"The draft is {limit + 1} bytes; the limit is {limit} bytes. Nothing was written. A week "
        f"file is normally a few kilobytes — this is probably not a week file."
    )
    assert draft_path(seeded_dir).read_bytes() == before


# --- one week is one file ------------------------------------------------------------------------------


def test_a_legacy_txt_week_is_saved_under_its_own_name_and_no_second_file_appears(
    client: TestClient, app: FastAPI, conn: sqlite3.Connection, boot, manager, scratch, fake_now,
    capsys,
):
    """A week imported from an older tool as `.txt` IS that week's file, for ever.

    Imported through the CLI's own import (`cli._import`, the code `import-weeks` runs once it has
    the directory open), because how the file got there is part of what is being tested: nothing
    renamed it on the way in either.

    A save that wrote `tinh2-2026-W32.md` instead would leave the person with two files for one
    week and a page that shows the week twice.
    """
    fake_now(WEDNESDAY_W32)
    user = auth.create_user(conn, "tinh2", "tinh2-password", role="reporter",
                            display_name="Tinh Two", created_by=int(manager["id"]))
    legacy = b"# tinh2 - 2026-W32\r\n\r\n## sensors\r\n\r\n### [L1] the old thing\r\n- status: wip\r\n"
    source = scratch / "legacy-export"
    source.mkdir()
    (source / f"tinh2-{W32}.txt").write_bytes(legacy)
    assert cli._import(conn, boot, user, "tinh2", source) == 0
    capsys.readouterr()

    tinh2 = signed_in(client, conn, user)
    read = tinh2.get(f"/api/draft/tinh2/{W32}")
    assert read.status_code == 200 and read.json()["filename"] == f"tinh2-{W32}.txt"

    edited = legacy.replace(b"the old thing", b"the same old thing")
    saved = tinh2.put(f"/api/draft/tinh2/{W32}", content=edited,
                      headers={"If-Match": read.headers["ETag"]})

    assert saved.status_code == 200
    assert saved.json()["filename"] == f"tinh2-{W32}.txt"
    assert (boot.data_dir / "weeks" / f"tinh2-{W32}.txt").read_bytes() == edited
    assert [p.name for p in sorted((boot.data_dir / "weeks").iterdir())] == [f"tinh2-{W32}.txt"]
    assert git_subjects(boot.data_dir)[0] == f"week: draft tinh2 {W32}"


# --- the three states a save can be refused in ------------------------------------------------------------


def test_saving_a_week_that_has_not_started_is_422(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    response = api.put(f"/api/draft/{WHO}/2026-W40", content=b"# next month\n",
                       headers={"If-Match": "new"})

    assert response.status_code == 422
    assert response.json()["error"] == "future_week"
    assert response.json()["message"] == (
        "2026-W40 has not started — today is Wednesday 5 August 2026, week 2026-W32. A report is "
        "written in its own week; a past week needs a manager reopen, a future week needs patience."
    )
    assert not (seeded_dir / "weeks" / f"{WHO}-2026-W40.md").exists()


def test_saving_a_week_that_has_ended_is_423_and_names_the_sunday_and_the_reopen(api, seeded_dir,
                                                                                 fake_now):
    fake_now(MONDAY_W33)
    before = draft_path(seeded_dir).read_bytes()
    subjects = git_subjects(seeded_dir)

    response = api.put(f"/api/draft/{WHO}/{W32}", content=before + b"\n> late\n",
                       headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 423
    assert response.json()["message"] == (
        "2026-W32 is locked: the week ended on Sunday 2026-08-09 and a past week is a record. "
        "Nothing was written. If this file really must change, ask your manager to reopen "
        "2026-W32 — a reopen is logged and nothing more."
    )
    assert response.json()["detail"]["sunday"] == "2026-08-09"
    # The week is not locked for a while; it is locked because it ended.
    assert "retry-after" not in {k.lower() for k in response.headers}
    assert draft_path(seeded_dir).read_bytes() == before
    assert git_subjects(seeded_dir) == subjects


def test_a_reopened_week_is_saved_by_its_owner_and_every_record_says_reopened(api, app, conn,
                                                                             manager, seeded_dir,
                                                                             fake_now):
    fake_now(MONDAY_W33)
    boss_api = other_client(app, conn, manager)
    before = draft_path(seeded_dir).read_bytes()

    opened = boss_api.post("/api/admin/reopen",
                           json={"username": WHO, "iso": W32, "note": "the effort figures"})
    assert opened.status_code == 200

    response = api.put(f"/api/draft/{WHO}/{W32}", content=before + b"\n> corrected afterwards\n",
                       headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 200
    assert response.json()["state"] == "reopened"
    # The commit says it in git's words and the audit row says it in JSON's. Both, because they
    # are two different trails and only one of them survives losing the database.
    assert newest_body(seeded_dir).endswith("reopened=yes")
    assert '"reopened":true' in audit_rows(conn, audit.DRAFT_WRITE)[-1]["detail"]


def test_a_manager_may_not_write_the_week_they_reopened(api, app, conn, manager, seeded_dir,
                                                        fake_now):
    """A manager opens the hole in law 7; the OWNER writes. Nobody edits another person's report."""
    fake_now(MONDAY_W33)
    boss_api = other_client(app, conn, manager)
    before = draft_path(seeded_dir).read_bytes()
    boss_api.post("/api/admin/reopen", json={"username": WHO, "iso": W32, "note": ""})

    response = boss_api.put(f"/api/draft/{WHO}/{W32}", content=b"# mine now\n",
                            headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 403
    assert response.json() == {
        "error": "not_your_report",
        "message": (
            "Reports are personal: boss can only write boss's file. Nobody edits another person's "
            "report — a manager can reopen a week, not rewrite it."
        ),
        "detail": {"actor": "boss"},
    }
    assert draft_path(seeded_dir).read_bytes() == before


def test_a_save_of_the_same_bytes_makes_no_commit_and_says_so(api, conn, seeded_dir, fake_now):
    """`git commit` refuses an empty change and it is right to. The save still happened, the row
    still says who did it, and `unchanged` is what stops the missing hash reading as a failure."""
    fake_now(WEDNESDAY_W32)
    before = draft_path(seeded_dir).read_bytes()
    subjects = git_subjects(seeded_dir)

    response = api.put(f"/api/draft/{WHO}/{W32}", content=before,
                       headers={"If-Match": services.revision_of(before)})

    assert response.status_code == 200
    assert response.json()["unchanged"] is True and response.json()["commit"] is None
    assert git_subjects(seeded_dir) == subjects
    row = audit_rows(conn, audit.DRAFT_WRITE)[-1]
    assert row["git_commit"] is None and '"unchanged":true' in row["detail"]


def test_a_week_that_is_not_a_week_is_week_pys_own_sentence(api, fake_now):
    fake_now(WEDNESDAY_W32)
    response = api.put(f"/api/draft/{WHO}/2025-W53", content=b"# x\n", headers={"If-Match": "new"})
    assert response.status_code == 422
    assert response.json()["error"] == "bad_iso"
    with pytest.raises(ValueError) as raised:
        api.app.state.week.mod.iso_span("2025-W53")
    assert response.json()["message"] == str(raised.value)


def test_every_refusal_here_is_one_errors_py_wrote(api, seeded_dir, fake_now):
    """A route may translate a refusal into a status code and nothing else. If a message ever gets
    written at the transport, this is the test that stops it: every one of these bodies is the text
    of the factory it names, character for character."""
    fake_now(MONDAY_W33)
    before = draft_path(seeded_dir).read_bytes()
    cases = [
        (api.put(f"/api/draft/{WHO}/{W32}", content=b"x\n",
                 headers={"If-Match": services.revision_of(before)}),
         errors.locked(W32, "2026-08-09", file_exists=True)),
        (api.put(f"/api/draft/{WHO}/{W32}", content=b"x\n"), errors.if_match_required()),
        (api.put(f"/api/draft/hoa/{W32}", content=b"x\n", headers={"If-Match": "new"}),
         errors.not_your_report(WHO)),
    ]
    for response, expected in cases:
        assert response.status_code == expected.http_status
        assert response.json()["error"] == expected.code
        assert response.json()["message"] == expected.text
