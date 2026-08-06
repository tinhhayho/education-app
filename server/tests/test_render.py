"""The page this server hands out is the page `python3 week.py <who>` writes.

Not "equivalent", not "the same content": the same bytes. Anything less and the server and the
command disagree about somebody's week, and neither of them says which is right. Every test in
this file that can be checked against the command is checked against the command.
"""
from __future__ import annotations

import filecmp

import pytest

from server import services, weekfs, weekmod

from .conftest import WHO, run_weekpy

NEWEST = "2026-W32"
WEDNESDAY_W32 = "2026-08-05T09:00:00"   # inside 2026-W32


def cli_render(data_dir) -> tuple[bytes, str]:
    """Run the data directory's own week.py and take away its page and its printed line.

    The page is removed afterwards. `week.py` writes `<who>-weekly.html` into ROOT, which is the
    data directory, and a test must leave that directory as the server expects to find it.
    """
    proc = run_weekpy(data_dir, WHO)
    assert proc.returncode == 0, f"week.py failed: {proc.stderr}"
    out = data_dir / f"{WHO}-weekly.html"
    try:
        html = out.read_bytes()
    finally:
        out.unlink(missing_ok=True)
    assert not out.exists()
    return html, proc.stdout.strip()


# --- the page ------------------------------------------------------------------------------------


def test_render_bundle_is_byte_identical_to_the_command(week, seeded_dir, scratch):
    server_html = scratch / "server-render.html"
    server_html.write_bytes(week.render_bundle(WHO)["html"].encode("utf-8"))

    cli_html, _ = cli_render(seeded_dir)
    cli_file = scratch / "cli-render.html"
    cli_file.write_bytes(cli_html)

    assert filecmp.cmp(cli_file, server_html, shallow=False), (
        f"the server render differs from `week.py {WHO}` "
        f"({server_html.stat().st_size} bytes vs {cli_file.stat().st_size})"
    )
    assert cli_html == server_html.read_bytes()


def test_the_ugly_folder_renders_byte_identically_too(boot, seeded_dir):
    """The standard ugly set, checked against the reference implementation rather than by eye.

    Two files claiming one week, a file that will not decode, a week nobody reported in the middle,
    a file nobody filled in, a name that is not a week, and a stray file that is not Markdown. All
    six show up on the page as notes, titles or findings, and the only way to know the recipe was
    mirrored exactly is that the bytes match.
    """
    weekfs.atomic_write(seeded_dir, "weeks/nora-2026-W29.txt", b"# nora - 2026-W29 (the other one)\n")
    weekfs.atomic_write(seeded_dir, "weeks/nora-2026-W30.md", b"caf\xe9 not utf-8\n")
    weekfs.atomic_write(seeded_dir, "weeks/nora-2026-W33.md", b"")
    weekfs.atomic_write(seeded_dir, "weeks/nora-nonsense.md", b"# not a week\n")
    weekfs.atomic_write(seeded_dir, "weeks/notes.rst", b"a stray file\n")

    week = weekmod.load(boot)
    found, notes = week.mod.discover(WHO)
    assert [(iso, p.name) for iso, p in found].count(("2026-W29", f"{WHO}-2026-W29.txt")) == 1
    assert [iso for iso, _ in found].count("2026-W29") == 2, "the duplicate week was not set up"
    assert notes[-1] == "ignored, because a week file is Markdown: `notes.rst`"
    assert any(f"`{WHO}-nonsense.md` is not named for a week that exists" in n for n in notes)

    server_html = week.render_bundle(WHO)["html"].encode("utf-8")
    cli_html, line = cli_render(seeded_dir)

    assert server_html == cli_html
    assert line == (
        f"wrote {WHO}-weekly.html — 6 weeks (2026-W28 -> 2026-W33), "
        f"0 tasks on the board, 0 finished this week, 6 loose ends"
    )
    # And the findings really are on the page, so that "identical" is not two empty renders.
    page = server_html.decode("utf-8")
    assert "is not UTF-8 text" in page      # the file that will not decode
    assert "nora-2026-W30.md" in page       # named, and the weeks around it still compared
    assert "nora-nonsense.md" in page       # not named for a week that exists
    assert "notes.rst" in page              # ignored, because a week file is Markdown
    # Two files claiming one week are two weeks on the page, in a stable order. The disambiguated
    # `Week.title` the recipe sets is not what the renderer prints — it prints the ISO week — so
    # the fact to assert here is that neither file was dropped.
    assert page.count("<summary><b>2026-W29</b>") == 2


def test_a_week_that_arrived_with_a_bom_and_crlf_renders_byte_identically_too(
    seeded_ctx, nora, fake_now
):
    """The whole of the ugly case that starts at an editor on another machine.

    A BOM in front and CRLF throughout, through the write path, stored unrepaired — and then the
    page. `test_the_ugly_folder_renders_byte_identically_too` above puts its files straight into
    `weeks/`; this one goes through the save a person actually makes, because the byte the server
    is most likely to lose is one it was handed rather than one it found.

    Three claims, in the order they have to hold: the bytes on disk are the bytes that arrived,
    week.py can read the file (a render of an unreadable file would match a render of an unreadable
    file and prove nothing), and the page is `python3 week.py nora`'s page to the byte.
    """
    fake_now(WEDNESDAY_W32)
    path = seeded_ctx.data_dir / "weeks" / f"{WHO}-{NEWEST}.md"
    before = path.read_bytes()
    resaved = b"\xef\xbb\xbf" + before.replace(b"\n", b"\r\n")
    assert resaved != before

    saved = services.put_draft(seeded_ctx, nora, WHO, NEWEST, resaved,
                               services.revision_of(before))

    assert saved["error"] == ""
    assert path.read_bytes() == resaved, "the save repaired the bytes it was handed"
    assert seeded_ctx.week.index(WHO)["errors"] == {}, "week.py could not read the re-saved file"

    bundle = seeded_ctx.week.render_bundle(WHO)
    cli_html, line = cli_render(seeded_ctx.data_dir)

    assert bundle["html"].encode("utf-8") == cli_html
    assert line == f"wrote {WHO}-weekly.html — {bundle['summary_line']}"
    assert bundle["weeks"] == 4, "the re-saved week left the folder"


def test_rendering_twice_gives_the_same_bytes(week):
    """The determinism self-check, in the server. No `now`, no randomness, no dict order."""
    first = week.render_bundle(WHO)
    second = week.render_bundle(WHO)
    assert first["html"].encode("utf-8") == second["html"].encode("utf-8")
    assert first["plain_text"] == second["plain_text"]
    assert first["summary_line"] == second["summary_line"]


# --- the cache -----------------------------------------------------------------------------------


def test_render_cached_renders_once_and_keeps_the_page_under_the_manifest_name(
    week, seeded_dir, monkeypatch
):
    calls: list[str] = []
    real = week.render_bundle

    def counted(who: str):
        calls.append(who)
        return real(who)

    monkeypatch.setattr(week, "render_bundle", counted)

    html, key = week.render_cached(WHO)
    again, key_again = week.render_cached(WHO)

    assert calls == [WHO], f"expected one render, got {len(calls)}"
    assert again == html
    assert key_again == key
    assert key == weekfs.manifest(seeded_dir)[:16]
    cached = seeded_dir / "cache" / "render" / WHO / f"{key}.html"
    assert cached.is_file()
    assert cached.read_bytes() == html


def test_changing_a_week_file_changes_the_manifest_and_re_renders(week, seeded_dir, monkeypatch):
    """A fixture directory, not somebody's record: the point is that a byte that changed under the
    server — however it changed — must miss the cache."""
    _, first_key = week.render_cached(WHO)
    before = weekfs.manifest(seeded_dir)

    target = seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md"
    weekfs.atomic_write(
        seeded_dir,
        f"weeks/{WHO}-{NEWEST}.md",
        target.read_bytes().replace(b"the soak has run four nights", b"the soak has run five nights"),
    )
    assert weekfs.manifest(seeded_dir) != before

    calls: list[str] = []
    real = week.render_bundle

    def counted(who: str):
        calls.append(who)
        return real(who)

    monkeypatch.setattr(week, "render_bundle", counted)

    html, key = week.render_cached(WHO)
    assert key != first_key
    assert calls == [WHO]
    assert b"five nights" in html
    # One page per person: the key that no longer describes weeks/ is worthless.
    kept = sorted(p.name for p in (seeded_dir / "cache" / "render" / WHO).iterdir())
    assert kept == [f"{key}.html"]


def test_a_stray_file_in_weeks_changes_the_manifest_too(week, seeded_dir):
    """`notes.txt` is not a week file, and the page says so. A note that appears is a page that
    changed, so the key has to change with it."""
    _, first_key = week.render_cached(WHO)
    before = weekfs.manifest(seeded_dir)

    weekfs.atomic_write(seeded_dir, "weeks/notes.txt", b"a stray file\n")
    after = weekfs.manifest(seeded_dir)
    assert after != before

    _, second_key = week.render_cached(WHO)
    assert second_key != first_key
    assert second_key == after[:16]


def test_the_manifest_notices_a_rename_that_kept_every_byte(seeded_dir):
    """The filename is where the week comes from, so identical bytes under another name are a
    different folder."""
    before = weekfs.manifest(seeded_dir)
    src = seeded_dir / "weeks" / f"{WHO}-{NEWEST}.md"
    weekfs.atomic_write(seeded_dir, f"weeks/{WHO}-2026-W40.md", src.read_bytes())
    src.unlink()
    assert weekfs.manifest(seeded_dir) != before


# --- the printed line and the plain text ----------------------------------------------------------


def test_summary_line_is_what_the_command_prints(week, seeded_dir):
    bundle = week.render_bundle(WHO)
    _, line = cli_render(seeded_dir)

    assert " — " in line, f"the command's line changed shape: {line!r}"
    assert line.startswith(f"wrote {WHO}-weekly.html — ")
    assert bundle["summary_line"] == line.split(" — ", 1)[1]

    # The four numbers in it, from the bundle rather than from the sentence.
    assert bundle["summary_line"] == (
        f"{bundle['weeks']} weeks (2026-W28 -> {NEWEST}), "
        f"{bundle['board']} tasks on the board, "
        f"{bundle['finished']} finished this week, "
        f"{bundle['loose']} loose ends"
    )
    assert bundle["weeks"] == 4


def test_plain_text_is_the_week_with_no_styling(week):
    bundle = week.render_bundle(WHO)
    text = bundle["plain_text"]
    assert text.strip()
    assert NEWEST in text
    assert "<" not in text and "&nbsp;" not in text
    # It is the newest week, not the whole history.
    assert "2026-W28" not in text


# --- nothing to render -----------------------------------------------------------------------------


def test_no_weeks_at_all_raises_noweeks_with_weekpys_own_words(boot, data_dir):
    week = weekmod.load(boot)
    with pytest.raises(weekmod.NoWeeks) as exc:
        week.render_bundle(WHO)
    message = str(exc.value)
    assert message.startswith(f"no week files: looked for weeks/{WHO}-YYYY-Www.md")
    assert f"--new-week {WHO} --sample" in message


def test_a_username_that_is_not_one_is_refused_before_it_becomes_a_path(week):
    for bad in ("../nora", "nora/../..", "Tinh", "", "nora-2026"):
        with pytest.raises(ValueError):
            week.render_bundle(bad)
