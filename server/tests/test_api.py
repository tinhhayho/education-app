"""The JSON API over HTTP: statuses, headers, and the bytes that go in and come out.

The rules are tested at the seam in test_write_path.py. What is tested here is the transport —
that `If-Match` is required and means what HTTP says it means, that a raw body arrives as the bytes
that were sent, that an ETag is the revision, and that a refusal leaves as the sentence errors.py
wrote at the status it carries.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from server import auth, errors, services, weekfs

from .conftest import WHO, grant_view

WEDNESDAY_W32 = "2026-08-05T09:00:00"
MONDAY_W33 = "2026-08-10T09:00:00"
W32, W33 = "2026-W32", "2026-W33"


@pytest.fixture
def api(client: TestClient, conn: sqlite3.Connection, reporter, manager, seeded_dir) -> TestClient:
    """A client signed in as `nora` with a bearer token — the API's own door."""
    secret, _id = auth.create_token(conn, int(reporter["id"]), "tests")
    client.headers["Authorization"] = f"Bearer {secret}"
    return client


@pytest.fixture
def boss_api(api: TestClient, conn: sqlite3.Connection, manager) -> TestClient:
    """A SECOND client over the same app, signed in as the manager.

    Its own client and not a swapped header on the first one: half of what the reopen tests are
    about is that two different people do the two halves, and a fixture that quietly turned the
    reporter into the manager would pass whether or not that was true.

    No `with`: the lifespan has already run for `api`, and running it twice on one app would open
    a second database connection over the first.
    """
    secret, _id = auth.create_token(conn, int(manager["id"]), "tests")
    second = TestClient(api.app)
    second.headers["Authorization"] = f"Bearer {secret}"
    return second


def etag(response) -> str:
    return response.headers["ETag"].strip('"')


# --- who am I ------------------------------------------------------------------------------------


def test_me(api, fake_now):
    fake_now(WEDNESDAY_W32)
    body = api.get("/api/me").json()
    assert body["username"] == WHO and body["role"] == "reporter" and body["via"] == "token"
    assert body["current_week"] == W32
    assert [u["username"] for u in body["visible"]] == [WHO]


def test_nothing_answers_without_a_credential(client, seeded_dir):
    for method, url in (
        ("get", "/api/me"), ("get", f"/api/weeks/{WHO}"), ("get", f"/api/draft/{WHO}/{W32}"),
        ("put", f"/api/draft/{WHO}/{W32}"), ("post", f"/api/weeks/{WHO}/{W33}"),
        ("get", f"/api/report/{WHO}"), ("post", "/api/admin/reopen"),
    ):
        response = getattr(client, method)(url)
        assert response.status_code == 401, url
        assert response.json()["error"] == "not_authenticated"


# --- reading a week -------------------------------------------------------------------------------


def test_get_draft_carries_the_revision_as_an_etag(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    response = api.get(f"/api/draft/{WHO}/{W32}")
    assert response.status_code == 200
    body = response.json()
    on_disk = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    assert body["content"] == on_disk.decode("utf-8")
    assert body["revision"] == services.revision_of(on_disk) == etag(response)
    assert body["state"] == "open"
    assert body["locks_at"] == "2026-08-10T00:00:00+07:00"


def test_get_draft_for_a_week_with_no_file_is_a_404_that_names_the_span(api, fake_now):
    fake_now(WEDNESDAY_W32)
    response = api.get(f"/api/draft/{WHO}/2026-W30")
    assert response.status_code == 404
    assert response.json() == {
        "error": "no_file",
        "message": "nora has no file for 2026-W30. Weeks on record: 2026-W28..2026-W32.",
        "detail": {"who": WHO, "iso": "2026-W30", "first": "2026-W28", "last": "2026-W32"},
    }


def test_list_weeks(api, fake_now):
    fake_now(WEDNESDAY_W32)
    body = api.get(f"/api/weeks/{WHO}").json()
    assert [w["iso"] for w in body["weeks"]] == ["2026-W28", "2026-W29", "2026-W31", W32]
    assert body["weeks"][-1]["state"] == "open"
    assert len(body["gaps"]) == 1


# --- saving ----------------------------------------------------------------------------------------


def test_a_save_without_if_match_is_a_428_and_writes_nothing(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    before = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()

    response = api.put(f"/api/draft/{WHO}/{W32}", content=b"# mine now\n")
    assert response.status_code == 428
    assert response.json() == {
        "error": "if_match_required",
        "message": errors.if_match_required().text,
    }
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == before


def test_a_stale_if_match_is_a_412_with_the_same_sentence(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    before = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()

    response = api.put(
        f"/api/draft/{WHO}/{W32}", content=b"# mine now\n", headers={"If-Match": "a1b2c3d4"}
    )
    assert response.status_code == 412
    body = response.json()
    assert body["error"] == "revision_mismatch"
    assert body["message"] == errors.revision_mismatch("a1b2c3d4", services.revision_of(before)).text
    assert body["detail"]["current"] == services.revision_of(before)
    assert (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes() == before


def test_a_save_with_the_right_revision_lands_with_findings_and_warnings(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    path = seeded_dir / "weeks" / f"{WHO}-{W32}.md"
    before = path.read_bytes()
    new = before.replace(b"- did: -\n", b"- did:\n")   # [T3]: a deliberate dash becoming a blank

    response = api.put(
        f"/api/draft/{WHO}/{W32}", content=new,
        headers={"If-Match": f'"{services.revision_of(before)}"'},
    )
    assert response.status_code == 200
    body = response.json()
    assert path.read_bytes() == new
    assert body["revision"] == services.revision_of(new) == etag(response)
    assert body["warnings"] == [
        'did of [T3] changed from "-" to blank in this save. Blank means nobody said; "-" means '
        "deliberately not touched. Only the person doing the work chooses — confirm they did."
    ]
    assert isinstance(body["findings"], list)


def test_a_quoted_etag_from_a_browser_is_the_same_revision(api, seeded_dir, fake_now):
    """`curl --etag-compare` and every browser quote it. A human at a terminal does not."""
    fake_now(WEDNESDAY_W32)
    for spelling in ('"{}"', "{}", 'W/"{}"'):
        read = api.get(f"/api/draft/{WHO}/{W32}")
        content = read.json()["content"].encode() + b"> another line\n"
        response = api.put(f"/api/draft/{WHO}/{W32}", content=content,
                           headers={"If-Match": spelling.format(etag(read))})
        assert response.status_code == 200, spelling


def test_the_raw_body_is_stored_byte_for_byte(api, seeded_dir, fake_now):
    """A BOM and CRLF from an editor that re-saved the file. Nothing here repairs bytes."""
    fake_now(WEDNESDAY_W32)
    path = seeded_dir / "weeks" / f"{WHO}-{W32}.md"
    before = path.read_bytes()
    resaved = b"\xef\xbb\xbf" + before.replace(b"\n", b"\r\n")

    response = api.put(f"/api/draft/{WHO}/{W32}", content=resaved,
                       headers={"If-Match": services.revision_of(before)})
    assert response.status_code == 200
    assert path.read_bytes() == resaved


def test_an_upload_that_is_not_utf8_is_422_with_the_offset(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    before = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    response = api.put(f"/api/draft/{WHO}/{W32}", content=b"# nora \x97 2026-W32\n",
                       headers={"If-Match": services.revision_of(before)})
    assert response.status_code == 422
    assert response.json()["detail"]["offset"] == 7


def test_saving_a_locked_week_is_423(api, seeded_dir, fake_now):
    fake_now(MONDAY_W33)
    before = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    response = api.put(f"/api/draft/{WHO}/{W32}", content=b"# rewritten\n",
                       headers={"If-Match": services.revision_of(before)})
    assert response.status_code == 423
    assert "the week ended on Sunday 2026-08-09" in response.json()["message"]
    assert "retry-after" not in {k.lower() for k in response.headers}


def test_nobody_saves_somebody_elses_week_over_http(api, conn, colleague, fake_now):
    fake_now(WEDNESDAY_W32)
    response = api.put(f"/api/draft/hoa/{W32}", content=b"# not mine\n",
                       headers={"If-Match": "new"})
    assert response.status_code == 403
    assert response.json()["error"] == "not_your_report"


# --- creating -------------------------------------------------------------------------------------


def test_create_is_201_with_the_tool_output_and_the_content(api, seeded_dir, fake_now):
    fake_now(MONDAY_W33)
    response = api.post(f"/api/weeks/{WHO}/{W33}")
    assert response.status_code == 201
    body = response.json()
    assert body["created"] is True
    assert body["tool_output"].startswith("wrote weeks/nora-2026-W33.md — carrying 3 tasks forward")
    assert (seeded_dir / "weeks" / f"{WHO}-{W33}.md").read_bytes().decode() == body["content"]
    assert etag(response) == body["revision"]


def test_create_twice_is_a_409_that_says_the_week_is_a_record(api, fake_now):
    fake_now(MONDAY_W33)
    assert api.post(f"/api/weeks/{WHO}/{W33}").status_code == 201
    response = api.post(f"/api/weeks/{WHO}/{W33}")
    assert response.status_code == 409
    body = response.json()
    assert body["error"] == "create_exists"
    assert body["message"] == (
        "weeks/nora-2026-W33.md already exists. A week that has been written is a record — "
        "nothing here will overwrite it."
    )
    # The revision, so a client can go straight on editing the file that is there.
    assert body["detail"]["revision"] == api.get(f"/api/draft/{WHO}/{W33}").json()["revision"]


def test_create_with_sample_when_there_are_weeks_already(api, fake_now):
    fake_now(MONDAY_W33)
    response = api.post(f"/api/weeks/{WHO}/{W33}", json={"sample": True})
    assert response.status_code == 409
    assert response.json()["error"] == "sample_not_first"


def test_create_for_a_future_week_is_422(api, fake_now):
    fake_now(WEDNESDAY_W32)
    response = api.post(f"/api/weeks/{WHO}/2026-W40")
    assert response.status_code == 422
    assert response.json()["error"] == "future_week"


# --- preview and findings -----------------------------------------------------------------------------


def test_preview_returns_html_and_writes_nothing(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    before = weekfs.manifest(seeded_dir)
    draft = api.get(f"/api/draft/{WHO}/{W32}").json()["content"]
    body = draft.replace("read the schematic", "PREVIEW ONLY").encode()

    response = api.post(f"/api/preview/{WHO}/{W32}", content=body)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "PREVIEW ONLY" in response.text
    assert weekfs.manifest(seeded_dir) == before


def test_findings_are_week_pys_own(api, fake_now):
    fake_now(WEDNESDAY_W32)
    body = api.get(f"/api/findings/{WHO}/{W32}").json()
    assert body["error"] == ""
    assert all(set(f) == {"kind", "heading", "text"} for f in body["findings"])


# --- the page -----------------------------------------------------------------------------------------


def test_the_report_is_html_with_the_manifest_as_its_etag(api, seeded_dir):
    response = api.get(f"/api/report/{WHO}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert etag(response) == weekfs.manifest(seeded_dir)[:16]
    assert "<title>nora — weekly report</title>" in response.text


def test_an_unchanged_folder_answers_304(api, seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    first = api.get(f"/api/report/{WHO}")
    again = api.get(f"/api/report/{WHO}", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["ETag"] == first.headers["ETag"]

    # A save moves the folder, so the old validator stops matching.
    before = (seeded_dir / "weeks" / f"{WHO}-{W32}.md").read_bytes()
    api.put(f"/api/draft/{WHO}/{W32}", content=before + b"\n> a note\n",
            headers={"If-Match": services.revision_of(before)})
    third = api.get(f"/api/report/{WHO}", headers={"If-None-Match": first.headers["ETag"]})
    assert third.status_code == 200
    assert third.headers["ETag"] != first.headers["ETag"]


def test_the_email_block_is_plain_text(api):
    response = api.get(f"/api/report/{WHO}/email")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text.startswith("weekly report — 2026-W32")
    assert "<div" not in response.text


def test_a_report_for_somebody_with_no_weeks_is_404_in_week_pys_words(api, conn, colleague):
    response = api.get("/api/report/hoa")
    # nora has no grant to read hoa at all: the permission check comes first.
    assert response.status_code == 403

    grant_view(conn, conn.execute("SELECT * FROM users WHERE username = ?", (WHO,)).fetchone(),
               colleague, conn.execute("SELECT * FROM users WHERE username='boss'").fetchone())
    response = api.get("/api/report/hoa")
    assert response.status_code == 404
    assert response.json()["message"] == (
        "no week files: looked for weeks/hoa-YYYY-Www.md — run: python3 week.py --new-week hoa "
        "--sample"
    )


# --- a manager's two buttons ---------------------------------------------------------------------------


def test_reopen_then_save_then_relock(api, boss_api, seeded_dir, fake_now):
    fake_now(MONDAY_W33)
    path = seeded_dir / "weeks" / f"{WHO}-{W32}.md"
    before = path.read_bytes()

    # Locked to start with.
    assert api.put(f"/api/draft/{WHO}/{W32}", content=before + b"\n> late\n",
                   headers={"If-Match": services.revision_of(before)}).status_code == 423

    opened = boss_api.post(
        "/api/admin/reopen",
        json={"username": WHO, "iso": W32, "note": "the effort figures were wrong"},
    )
    assert opened.status_code == 200 and opened.json()["state"] == "reopened"

    # And now the OWNER — not the manager — can write it.
    saved = api.put(f"/api/draft/{WHO}/{W32}", content=before + b"\n> late\n",
                    headers={"If-Match": services.revision_of(before)})
    assert saved.status_code == 200 and saved.json()["state"] == "reopened"

    assert boss_api.post(
        "/api/admin/relock", json={"username": WHO, "iso": W32}
    ).status_code == 200
    assert api.put(f"/api/draft/{WHO}/{W32}", content=b"# again\n",
                   headers={"If-Match": saved.json()["revision"]}).status_code == 423


def test_a_reporter_cannot_reopen_anything(api, fake_now):
    fake_now(MONDAY_W33)
    response = api.post("/api/admin/reopen", json={"username": WHO, "iso": W32, "note": ""})
    assert response.status_code == 403
    assert response.json()["error"] == "not_a_manager"


def test_relocking_a_week_that_is_not_open_is_404(boss_api, fake_now):
    fake_now(MONDAY_W33)
    response = boss_api.post("/api/admin/relock", json={"username": WHO, "iso": "2026-W28"})
    assert response.status_code == 404
    assert response.json()["error"] == "no_reopen"
