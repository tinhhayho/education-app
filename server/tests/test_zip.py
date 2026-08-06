"""`/me/history.zip` — your weeks and the tool that reads them, as one file you can keep.

The point of it is that it RUNS. Unzip it anywhere with Python and `python3 week.py <who>` rebuilds
the page from the files, with no server, no network and no account — which is the thing week.py is
one file for. An export of the Markdown alone would be a folder somebody has to be told how to read.

Three properties, and each of them is a promise that fails silently if it is not checked.

  * **It is byte-identical for the same files, on any machine, on any day.** Every member's
    timestamp is pinned to the oldest instant a zip can express and nothing is compressed, so two
    downloads of an unchanged history `cmp` equal. A backup that changed every time it was taken
    would be a backup nobody can diff.
  * **It holds this person's weeks and nobody else's.** The folder is shared; the export is not.
  * **The `week.py` inside it is the one the pages were rendered with**, checksum for checksum. A
    copy of the tool that was not the one reading the records would produce a different page from
    the same files, which is the one thing an export like this exists to rule out.
"""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from server import audit, services, weekfs

from .conftest import WHO, clean_env, grant_view, repo_week_files

W29, W32 = "2026-W29", "2026-W32"


def zip_of(client: TestClient) -> zipfile.ZipFile:
    response = client.get("/me/history.zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{WHO}-weekly-history.zip"'
    )
    return zipfile.ZipFile(io.BytesIO(response.content))


# --- what is in it ---------------------------------------------------------------------------------


def test_it_holds_this_persons_weeks_oldest_first_and_the_tool(
    web: TestClient, seeded_dir: Path
):
    """The order is the folder's order, which is the order the page reads them in."""
    with zip_of(web) as zf:
        names = zf.namelist()

    assert names == [f"weeks/{p.name}" for p in repo_week_files()] + ["week.py"]
    # Oldest first, and `weeks/` is the name week.py itself looks for.
    isos = [name.removeprefix(f"weeks/{WHO}-").removesuffix(".md") for name in names[:-1]]
    assert isos == sorted(isos) == ["2026-W28", "2026-W29", "2026-W31", "2026-W32"]


def test_a_legacy_suffix_keeps_its_name_and_its_place(web: TestClient, seeded_dir: Path):
    """One week is one file, whatever it is called. A `.txt` week imported years ago is still that
    person's week and is exported in the week's place, not appended at the end."""
    weekfs.atomic_write(seeded_dir, Path("weeks") / f"{WHO}-2026-W30.txt", b"# nora\n\n## d\n")
    with zip_of(web) as zf:
        names = zf.namelist()
    assert names[2] == f"weeks/{WHO}-2026-W30.txt"
    assert names[-1] == "week.py"


def test_every_member_carries_the_bytes_that_are_on_disk(web: TestClient, seeded_dir: Path):
    with zip_of(web) as zf:
        for iso, path in weekfs.week_files(seeded_dir, WHO):
            assert zf.read(f"weeks/{path.name}") == path.read_bytes(), iso


def test_the_week_py_inside_is_the_copy_the_records_are_read_with(
    web: TestClient, seeded_dir: Path, boot
):
    """Not this repository's copy and not "a" week.py: the one in the data directory, which is
    what `ROOT` is anchored on and what every page this server serves was rendered by."""
    with zip_of(web) as zf:
        packed = zf.read("week.py")
    on_disk = (seeded_dir / weekfs.WEEKPY).read_bytes()
    assert packed == on_disk
    assert weekfs.sha256_bytes(packed) == weekfs.sha256_bytes(on_disk) == boot.weekpy_sha


# --- the same bytes every time -----------------------------------------------------------------------


def test_every_timestamp_is_pinned_so_two_downloads_are_one_file(web: TestClient):
    """A zip records the mtime of everything in it. Left alone, an export taken twice would differ
    in every member's header and `cmp` would say two identical histories are different."""
    with zip_of(web) as zf:
        for info in zf.infolist():
            assert info.date_time == services.ZIP_EPOCH, info.filename
            assert info.compress_type == zipfile.ZIP_STORED, info.filename
            assert info.external_attr >> 16 == 0o644, info.filename
            assert info.create_system == 3, info.filename


def test_two_downloads_of_an_unchanged_history_are_the_same_bytes(web: TestClient):
    first = web.get("/me/history.zip").content
    second = web.get("/me/history.zip").content
    assert first == second


def test_a_changed_week_changes_the_download_and_nothing_else_does(
    web: TestClient, seeded_dir: Path
):
    """The other half of "byte-identical": identical when nothing moved, different when something
    did. A backup that did not notice a save would be worse than one that changed every time."""
    before = web.get("/me/history.zip").content
    draft = web.get(f"/api/draft/{WHO}/{W32}").json()
    saved = web.put(
        f"/api/draft/{WHO}/{W32}", content=(draft["content"] + "> a line\n").encode(),
        headers={"If-Match": draft["revision"], "X-WR-CSRF": web.wr_csrf},
    )
    assert saved.status_code == 200
    assert web.get("/me/history.zip").content != before


# --- and nobody else's -------------------------------------------------------------------------------


def test_a_second_persons_week_is_never_in_it(
    web: TestClient, seeded_dir: Path, conn: sqlite3.Connection, colleague, reporter, manager
):
    """The folder is shared and the export is not — not even for somebody who is allowed to READ
    the other person's weeks, because this is a download of your own record."""
    weekfs.atomic_write(
        seeded_dir, Path("weeks") / f"hoa-{W29}.md", b"# hoa\n\n## d\n\n### [H1] t\n- status: wip\n"
    )
    grant_view(conn, reporter, colleague, manager)
    assert web.get("/api/weeks/hoa").status_code == 200  # nora may read hoa

    with zip_of(web) as zf:
        names = zf.namelist()
    assert not any("hoa" in name for name in names), names
    assert len(names) == 5


def test_the_download_is_recorded_as_an_export(web: TestClient, conn: sqlite3.Connection):
    """Somebody took a copy of a record out of this system. That is a fact worth a row."""
    web.get("/me/history.zip")
    row = conn.execute(
        "SELECT * FROM audit WHERE action = ? ORDER BY id DESC", (audit.EXPORT,)
    ).fetchone()
    assert (row["actor_name"], row["via"], row["subject"]) == (WHO, "web", WHO)

    detail = json.loads(row["detail"])
    assert detail["files"] == 4
    assert detail["bytes"] > 0


# --- it runs on its own --------------------------------------------------------------------------------


def test_the_download_rebuilds_the_page_with_no_server_at_all(web: TestClient, scratch: Path):
    """The whole promise of week.py being one file: unzip it anywhere and the page comes back."""
    out = scratch / "unzipped"
    with zip_of(web) as zf:
        zf.extractall(out)

    proc = subprocess.run(
        [sys.executable, "week.py", WHO], cwd=out, capture_output=True, text=True,
        timeout=120, env=clean_env(),
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith(f"wrote {WHO}-weekly.html — 4 weeks (2026-W28 -> {W32})")

    # And it is deterministic in the place a person would actually notice: run it twice, cmp.
    first = (out / f"{WHO}-weekly.html").read_bytes()
    assert subprocess.run(
        [sys.executable, "week.py", WHO], cwd=out, capture_output=True, text=True,
        timeout=120, env=clean_env(),
    ).returncode == 0
    assert (out / f"{WHO}-weekly.html").read_bytes() == first

    shutil.rmtree(out, ignore_errors=True)
