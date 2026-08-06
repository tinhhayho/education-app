"""The page a save WOULD make. Nothing is written, in any state, ever.

A preview is reading, not writing. It answers one question — "what will my report look like if I
save this?" — and the only way that answer is worth anything is if it is the page the save really
produces. So the two things asserted here are that nothing lands (no bytes in `weeks/`, no commit,
no cached page, no scratch left in `tmp/`) and that what comes back is the folder as it would then
be, including the awkward folder nobody wants: two files claiming one week.

That last one is the decision this file exists to pin down. A legacy import can leave
`tinh3-2026-W18.txt` beside `tinh3-2026-W18.md`, and nothing in a data directory is ever deleted to
make room. A save writes ONE of them — the canonical `.md` — so the preview substitutes that one
and leaves the other exactly where it is. The week then appears twice on the previewed page, which
is what week.py renders for that folder and what the save produces. Substituting both would show a
page that no save could ever make.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from server import auth, errors, services, weekfs

from .conftest import WHO, git_subjects, principal_of, signed_in

WEDNESDAY_W32 = "2026-08-05T09:00:00"
MONDAY_W33 = "2026-08-10T09:00:00"
W18, W32 = "2026-W18", "2026-W32"

CANONICAL = (
    "# tinh3 — 2026-W18\n\n## radios\n\n### [R1] LoRa range test\n"
    "- status: wip\n- did: CANONICAL MARKER\n- next: repeat it outdoors\n"
)
LEGACY = CANONICAL.replace("CANONICAL MARKER", "LEGACY MARKER")


def draft_path(data_dir):
    return data_dir / "weeks" / f"{WHO}-{W32}.md"


@pytest.fixture
def tinh3(conn: sqlite3.Connection, manager) -> sqlite3.Row:
    """A third reporter, whose weeks came out of an older tool and are named twice over."""
    return auth.create_user(conn, "tinh3", "tinh3-password", role="reporter",
                            display_name="Tinh Three", created_by=int(manager["id"]))


# --- nothing is written ------------------------------------------------------------------------------


def test_a_preview_leaves_the_folder_the_commits_and_the_cache_exactly_as_they_were(
    seeded_ctx, nora, fake_now
):
    fake_now(WEDNESDAY_W32)
    data_dir = seeded_ctx.data_dir
    before_files = {p.name: p.read_bytes() for p in (data_dir / "weeks").iterdir()}
    before_manifest = weekfs.manifest(data_dir)
    before_commits = git_subjects(data_dir)

    edited = draft_path(data_dir).read_bytes().replace(b"read the schematic", b"PREVIEW ONLY")
    html = services.preview(seeded_ctx, nora, WHO, W32, edited)

    assert "PREVIEW ONLY" in html
    assert {p.name: p.read_bytes() for p in (data_dir / "weeks").iterdir()} == before_files
    assert weekfs.manifest(data_dir) == before_manifest
    assert git_subjects(data_dir) == before_commits
    assert not (data_dir / "cache" / "render" / WHO).exists()
    assert list((data_dir / "tmp").iterdir()) == []


def test_a_preview_shows_the_change_and_the_saved_file_still_shows_the_old_text(seeded_ctx, nora,
                                                                                fake_now):
    """The point of the thing: it differs from the page that is there now, in the way the draft
    differs from the file."""
    fake_now(WEDNESDAY_W32)
    saved_page = seeded_ctx.week.render_bundle(WHO)["html"]
    edited = draft_path(seeded_ctx.data_dir).read_bytes().replace(
        b"- did: read the schematic and the erratum; the bus is shared with the NTC sensor today",
        b"- did: MOVED IT to its own segment and re-ran the bus scan",
    )

    html = services.preview(seeded_ctx, nora, WHO, W32, edited)

    assert html != saved_page
    assert "MOVED IT to its own segment" in html
    assert "MOVED IT to its own segment" not in saved_page
    assert "read the schematic and the erratum" in saved_page
    # …and the file on disk is still the one that says the old thing.
    assert b"read the schematic and the erratum" in draft_path(seeded_ctx.data_dir).read_bytes()


def test_a_preview_of_a_week_that_has_ended_is_allowed(seeded_ctx, nora, fake_now):
    """Refusing it would mean somebody could not look at what they were about to ask a manager to
    reopen. It produces a page and no file, which is what it does in every other state too."""
    fake_now(MONDAY_W33)
    before = draft_path(seeded_ctx.data_dir).read_bytes()
    commits = git_subjects(seeded_ctx.data_dir)

    html = services.preview(seeded_ctx, nora, WHO, W32, before.replace(b"effort: 1", b"effort: 3"))

    assert "<html" in html.lower()
    assert draft_path(seeded_ctx.data_dir).read_bytes() == before
    assert git_subjects(seeded_ctx.data_dir) == commits


def test_a_preview_over_http_is_html_and_writes_nothing(client: TestClient, conn, reporter,
                                                        seeded_dir, fake_now):
    fake_now(WEDNESDAY_W32)
    api = signed_in(client, conn, reporter)
    before = weekfs.manifest(seeded_dir)
    draft = api.get(f"/api/draft/{WHO}/{W32}").json()["content"]

    response = api.post(f"/api/preview/{WHO}/{W32}",
                        content=draft.replace("read the schematic", "PREVIEW ONLY").encode())

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "PREVIEW ONLY" in response.text
    assert weekfs.manifest(seeded_dir) == before


def test_nobody_previews_somebody_elses_week(seeded_ctx, boss, fake_now):
    """A preview renders a person's whole page from their draft. It is theirs."""
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.preview(seeded_ctx, boss, WHO, W32, b"# not mine\n")
    assert raised.value.code == "not_your_report"


# --- two files, one week ------------------------------------------------------------------------------


def test_a_duplicated_week_previews_the_canonical_file_and_leaves_the_other_one_alone(
    ctx, conn, tinh3, fake_now
):
    """The substitution is by FILENAME, not by week.

    `tinh3-2026-W18.md` and `tinh3-2026-W18.txt` both claim 2026-W18. A save writes the canonical
    `.md`, so the preview replaces that entry and the `.txt` keeps its place, its name and its
    bytes. The week is therefore on the page twice, with the filenames in the titles, which is
    week.py's own truthful rendering of a folder in this state.

    Matching on the week instead would replace both entries with the draft and show the same text
    twice — a page no save could produce.
    """
    fake_now(WEDNESDAY_W32)
    weekfs.atomic_write(ctx.data_dir, f"weeks/tinh3-{W18}.md", CANONICAL.encode("utf-8"))
    weekfs.atomic_write(ctx.data_dir, f"weeks/tinh3-{W18}.txt", LEGACY.encode("utf-8"))
    who = principal_of(tinh3)
    draft = CANONICAL.replace("CANONICAL MARKER", "PREVIEW MARKER").encode("utf-8")

    html = services.preview(ctx, who, "tinh3", W18, draft)

    # Two files claim the week, and both are in the sequence the page is built from.
    assert [i for i, _p in ctx.week.index("tinh3")["found"]] == [W18, W18]
    # The draft stands in for the canonical file…
    assert "PREVIEW MARKER" in html
    assert "CANONICAL MARKER" not in html
    # …and the other file is still there, with its own bytes. The two sections are told apart by
    # what is in them: week.py computes a `{iso} · {filename}` title for a duplicated week and its
    # renderer prints `Week.iso`, never that title. Asserting a filename on the page would be
    # asserting something week.py does not do.
    assert "LEGACY MARKER" in html
    assert f"tinh3-{W18}" not in html

    # A save would write the file the preview substituted, and nothing here wrote anything.
    assert weekfs.week_file(ctx.data_dir, "tinh3", W18).name == f"tinh3-{W18}.md"
    assert (ctx.data_dir / "weeks" / f"tinh3-{W18}.md").read_bytes() == CANONICAL.encode("utf-8")
    assert (ctx.data_dir / "weeks" / f"tinh3-{W18}.txt").read_bytes() == LEGACY.encode("utf-8")
    assert list((ctx.data_dir / "tmp").iterdir()) == []


def test_the_page_the_preview_promised_is_the_page_the_save_makes(ctx, conn, tinh3, boss, fake_now):
    """The only way to check a promise like that is to keep it.

    2026-W18 has ended, so this goes the whole way round: the manager reopens it, the owner saves
    the very bytes that were previewed, and the folder is rendered again. Byte for byte the same
    page — on the awkward folder, which is where a preview would go wrong if it were going to.
    """
    fake_now(WEDNESDAY_W32)
    weekfs.atomic_write(ctx.data_dir, f"weeks/tinh3-{W18}.md", CANONICAL.encode("utf-8"))
    weekfs.atomic_write(ctx.data_dir, f"weeks/tinh3-{W18}.txt", LEGACY.encode("utf-8"))
    who = principal_of(tinh3)
    draft = CANONICAL.replace("CANONICAL MARKER", "PREVIEW MARKER").encode("utf-8")

    promised = services.preview(ctx, who, "tinh3", W18, draft)

    services.reopen(ctx, boss, "tinh3", W18, "the range figures were the wrong ones")
    saved = services.put_draft(ctx, who, "tinh3", W18, draft,
                               services.revision_of(CANONICAL.encode("utf-8")))

    assert saved["filename"] == f"tinh3-{W18}.md"
    assert ctx.week.render_bundle("tinh3")["html"] == promised
    # …and the other file was not touched by the save either.
    assert (ctx.data_dir / "weeks" / f"tinh3-{W18}.txt").read_bytes() == LEGACY.encode("utf-8")


def test_a_week_that_only_has_a_legacy_file_previews_that_file_and_appears_once(ctx, conn, tinh3,
                                                                                fake_now):
    """One week is one file whatever it is called. With no canonical `.md` there, the `.txt` IS the
    week — a save writes it, so the preview substitutes it and the page shows the week once."""
    fake_now(WEDNESDAY_W32)
    weekfs.atomic_write(ctx.data_dir, f"weeks/tinh3-{W18}.txt", LEGACY.encode("utf-8"))
    who = principal_of(tinh3)

    html = services.preview(ctx, who, "tinh3", W18,
                            LEGACY.replace("LEGACY MARKER", "PREVIEW MARKER").encode("utf-8"))

    assert [i for i, _p in ctx.week.index("tinh3")["found"]] == [W18]
    assert "PREVIEW MARKER" in html
    assert "LEGACY MARKER" not in html
    assert (ctx.data_dir / "weeks" / f"tinh3-{W18}.txt").read_bytes() == LEGACY.encode("utf-8")


def test_a_preview_of_a_week_with_no_file_at_all_shows_it_joining_the_sequence(ctx, conn, tinh3,
                                                                               fake_now):
    """Nothing to substitute, so the draft is appended — which is what a save into a week that has
    no file would produce."""
    fake_now(WEDNESDAY_W32)
    weekfs.atomic_write(ctx.data_dir, f"weeks/tinh3-{W18}.md", CANONICAL.encode("utf-8"))
    who = principal_of(tinh3)
    later = CANONICAL.replace(W18, "2026-W19").replace("CANONICAL MARKER", "NEXT WEEK MARKER")

    html = services.preview(ctx, who, "tinh3", "2026-W19", later.encode("utf-8"))

    assert "NEXT WEEK MARKER" in html and "CANONICAL MARKER" in html
    assert sorted(p.name for p in (ctx.data_dir / "weeks").iterdir()) == [f"tinh3-{W18}.md"]


# --- what a preview still refuses -----------------------------------------------------------------------


def test_bytes_that_could_not_be_a_week_file_are_refused_before_anything_is_rendered(seeded_ctx,
                                                                                     nora,
                                                                                     fake_now):
    """Size and UTF-8 are questions about whether these bytes can be a week file at all, and they
    are asked here too — everything else about the state of the week is not."""
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.preview(seeded_ctx, nora, WHO, W32, b"# nora \x97 2026-W32\n")
    assert (raised.value.code, raised.value.http_status) == ("not_utf8", 422)
    assert raised.value.extra["offset"] == 7

    limit = seeded_ctx.cfg.max_draft_bytes
    with pytest.raises(errors.WrError) as raised:
        services.preview(seeded_ctx, nora, WHO, W32, b"x" * (limit + 1))
    assert (raised.value.code, raised.value.http_status) == ("too_large", 413)
    assert raised.value.extra == {"size": limit + 1, "limit": limit}

    assert list((seeded_ctx.data_dir / "tmp").iterdir()) == []


def test_a_week_that_is_not_a_week_never_reaches_the_renderer(seeded_ctx, nora, fake_now):
    fake_now(WEDNESDAY_W32)
    with pytest.raises(errors.WrError) as raised:
        services.preview(seeded_ctx, nora, WHO, "2025-W53", b"# x\n")
    assert raised.value.code == "bad_iso"
    assert list((seeded_ctx.data_dir / "tmp").iterdir()) == []
