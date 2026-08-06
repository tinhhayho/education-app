"""The cached half of `/aggregate`: what is in it, what moves it, and what it must never hold.

The page is two halves and the seam is the whole design. The BODY — findings, groups, lists,
footer — is a function of the week being read, of every byte in `weeks/`, of the ACCOUNTS, and of
the template it is rendered with, and of nothing else, so it is cached under
`cache/aggregate/{week}-{manifest}-{accounts}-{template}.html` and handed to whoever asks. The BAR carries the reader's name and their session's CSRF token, so it is
drawn per request. Bake the bar into the cache and the second manager is handed the first one's
token, and their sign-out is then refused by our own CSRF check.

Four things are asserted here that nothing else asserts:

  * **A second read renders nothing.** Counted, by watching the model builder — not inferred from
    two responses being equal, which they would be either way.
  * **Any write by anybody moves the key.** The manifest is every byte in `weeks/`, so a save by
    one person invalidates the page for the whole team. Deliberately coarse: a page that is wrong
    about somebody's week for a week is worse than a render that costs milliseconds too often.
  * **So does any change to an account**, and this is the half that leaves no mark in `weeks/`.
    Deactivating somebody, creating an account, renaming one — each changes who is on "who has no
    file for this week", which of the two not-filed lists they are on, and which rows are tagged
    deactivated. On the manifest alone the page went on saying the old thing until somebody
    happened to save a week, while `/api/aggregate` said the new one.
  * **The bytes do not depend on the machine** (law 10). Same folder, same page — from the cache
    or from a render, and under any timezone, with `tzset()` called so the process really is in it.

The write here is a real `put_draft` and not a file dropped into the folder, because "a save moves
the key" is a claim about the write path and has to be tested through it. The account changes go
through `services` for the same reason.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import aggregate, auth, db, services, weekfs

from .conftest import WHO, flat, shown, web_client

from .test_aggregate import domain, put, task
from .test_aggregate import week as week_file

W31, W32 = "2026-W31", "2026-W32"


@pytest.fixture
def renders(monkeypatch) -> list[str | None]:
    """Every model build, in order, so "one render" is counted rather than assumed.

    `aggregate.build_model` is the exact proxy for a render: `services.aggregate_html` calls it
    once, on the far side of the cache lookup and nowhere else, and the template render is the
    line after it.
    """
    calls: list[str | None] = []
    real = aggregate.build_model

    def spy(ctx, iso=None):
        calls.append(iso)
        return real(ctx, iso)

    monkeypatch.setattr(aggregate, "build_model", spy)
    return calls


def cache_dir_of(data_dir: Path) -> Path:
    return Path(data_dir) / "cache" / "aggregate"


def cache_dir(ctx: services.Ctx) -> Path:
    return cache_dir_of(ctx.data_dir)


def cached_names(ctx: services.Ctx) -> list[str]:
    return sorted(p.name for p in cache_dir(ctx).iterdir()) if cache_dir(ctx).is_dir() else []


def cache_key(ctx: services.Ctx) -> str:
    """Everything the body is a function of, besides the week: `weeks/`, the accounts, and the
    template the body is rendered with.

    Written out here rather than imported from `services`, so that a change to any of the three
    has to be made twice — once in the server and once in what a test expects the server to do.
    """
    template = Path(services.__file__).resolve().parent / "templates" / "_aggregate_body.html"
    return (
        f"{weekfs.manifest(ctx.data_dir)[:16]}-{aggregate.accounts_digest(ctx)[:16]}"
        f"-{weekfs.sha256_bytes(template.read_bytes())[:8]}"
    )


def save(ctx: services.Ctx, principal, who: str, iso: str, content: bytes) -> dict:
    """One real save through the write path — atomic write, git commit, audit row and all."""
    path = ctx.data_dir / "weeks" / f"{who}-{iso}.md"
    return services.put_draft(
        ctx, principal, who, iso, content, services.revision_of(path.read_bytes())
    )


# --- one render per state of the folder ---------------------------------------------------------------


def test_a_second_read_of_one_week_renders_nothing(team, boss, renders):
    """The whole point of the cache, said as a count. Two reads, one build, same bytes."""
    first = services.aggregate_html(team, boss, W32)
    second = services.aggregate_html(team, boss, W32)

    assert renders == [W32], "the second read came out of the cache"
    assert second == first
    assert cached_names(team) == [f"{W32}-{cache_key(team)}.html"]


def test_two_visits_to_the_page_render_it_once(boss_web: TestClient, renders):
    """The same, through the door a manager comes through. The bar is redrawn per request; the
    body under it is not rebuilt.

    The default view builds the week it RESOLVED and not the empty string it was asked for: the
    clock is read once, before the key is made, so the body in a key can only ever be about the
    week that key names.
    """
    first = boss_web.get("/aggregate")
    second = boss_web.get("/aggregate")

    assert first.status_code == second.status_code == 200
    assert renders == [W32], "one build, for the week the default resolved to"
    assert second.content == first.content, "and the same bytes both times"


def test_the_cache_file_is_named_for_the_week_the_folder_and_the_accounts(team, boss):
    """`{week}-{manifest}-{accounts}-{template}.html`, under `cache/aggregate/`. Every part
    matters: the week because two weeks are two pages, the manifest because a page is only good
    for the folder it was built from, the accounts because who exists and who is still active is
    on the page and is nowhere in the folder, and the template because the body is made with it."""
    body = services.aggregate_html(team, boss, W32)
    expected = Path("cache") / "aggregate" / f"{W32}-{cache_key(team)}.html"

    assert (team.data_dir / expected).is_file()
    assert (team.data_dir / expected).read_bytes() == body
    assert len(expected.name) == len(f"{W32}-") + 16 + 1 + 16 + 1 + 8 + len(".html")

    services.aggregate_html(team, boss, W31)
    assert len(cached_names(team)) == 2, "another week is another entry, not a replacement"


# --- what moves the key --------------------------------------------------------------------------------


def test_a_save_by_anybody_moves_the_key_and_the_next_read_rebuilds(team, boss, nora, renders):
    """One person saves their own week; the page about the whole team is stale, and knows it. The
    old entry for that week is pruned — it describes a folder that no longer exists — and another
    week's page is left alone, because last week's page is still last week's page."""
    before = services.aggregate_html(team, boss, W32)
    services.aggregate_html(team, boss, W31)
    was = weekfs.manifest(team.data_dir)
    stale = cached_names(team)

    path = team.data_dir / "weeks" / f"{WHO}-{W32}.md"
    save(team, nora, WHO, W32, path.read_bytes().replace(
        b"## questions",
        b"## Radio Stack\n\n### [T9] a new task\n- status: wip\n- did: started it\n\n## questions",
    ))

    assert weekfs.manifest(team.data_dir) != was
    after = services.aggregate_html(team, boss, W32)
    assert after != before
    assert b"a new task" in after
    assert renders == [W32, W31, W32], "the write rewarmed nothing; the next reader rebuilt it"

    names = cached_names(team)
    assert [n for n in names if n.startswith(f"{W32}-")] == [f"{W32}-{cache_key(team)}.html"]
    ((was_cached,),) = ([n for n in stale if n.startswith(f"{W32}-")],)
    assert was_cached not in names, "the entry for the folder that is gone was pruned"
    assert [n for n in names if n.startswith(f"{W31}-")] == [
        n for n in stale if n.startswith(f"{W31}-")
    ], "another week's page was not touched"


def test_a_file_appearing_for_somebody_else_moves_it_too(team, boss, renders, data_dir):
    """The manifest is every byte in `weeks/` and not one person's files, which is what makes this
    page right about a team rather than about whoever saved last."""
    services.aggregate_html(team, boss, W32)
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("Radio Stack", task("H1", "ranging", status="wip", did="paired it")),
    ))
    after = services.aggregate_html(team, boss, W32)

    assert renders == [W32, W32]
    assert b"Radio Stack" in after
    assert cached_names(team) == [f"{W32}-{cache_key(team)}.html"]


def test_a_new_template_is_a_new_key_and_the_old_body_is_never_served(
    team, boss, renders, monkeypatch
):
    """An upgrade that restyles the body must not keep serving the body it replaced.

    That is the third part of the key: the template's fingerprint. It is monkeypatched here rather
    than the file edited, because the template on disk is the repo's — what is being asserted is
    the wiring, that a different fingerprint is a different key and a rebuild, with the same bytes
    out the other side because nothing about the week or the folder moved.
    """
    before = services.aggregate_html(team, boss, W32)
    assert renders == [W32]

    monkeypatch.setattr(services, "_aggregate_template_digest", lambda: "f" * 64)
    after = services.aggregate_html(team, boss, W32)

    assert renders == [W32, W32], "a changed template is a cache miss, never a hit"
    assert after == before, "same folder, same accounts — only the key moved"
    assert any(name.endswith(f"-{'f' * 8}.html") for name in cached_names(team))


# --- and what moves it with nothing written into weeks/ ------------------------------------------------


def test_deactivating_somebody_moves_the_key_and_the_page_stops_calling_them_active(
    team, boss, ctx, renders, data_dir
):
    """The half of the key that leaves no mark in `weeks/`.

    hoa has filed nothing, so she is on "who has no file for this week" as an ACTIVE account. Her
    account is then turned off — which writes into the database and not into the folder — and the
    page has to move her to the other list, the one it says is never counted with the first. Keyed
    on the folder alone the manifest never moved, so the page went on naming a deactivated account
    as somebody who has not filed yet, for as long as nobody happened to save a week.
    """
    before = services.aggregate_html(team, boss, W32).decode("utf-8")
    assert "Deactivated accounts with no file" not in before
    assert flat(before).count(f"Who has no file for {W32}") == 1
    was = cached_names(team)

    services.deactivate_user(ctx, boss, "hoa")
    after = services.aggregate_html(team, boss, W32).decode("utf-8")

    assert renders == [W32, W32], "the account change did not come out of the cache"
    assert cached_names(team) != was, "and it is filed under a different key"
    assert "Deactivated accounts with no file for 2026-W32" in after
    assert "<li>no file, active <b>1</b></li>" in after, "the boss, and no longer hoa"
    assert "<li>no file, deactivated <b>1</b></li>" in after


def test_a_deactivated_account_that_did_file_is_marked_on_the_page_it_is_on(
    team, boss, ctx, data_dir
):
    """Facts do not retire, and the tag is a fact about the account rather than about the week. The
    page is read once BEFORE, so the assertion is that the cache let the tag through."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("lsio-driver", task("H1", "pinmux", status="wip", did="went")),
    ))
    before = services.aggregate_html(team, boss, W32).decode("utf-8")
    assert '<span class="tag">deactivated</span>' not in before

    services.deactivate_user(ctx, boss, "hoa")
    after = services.aggregate_html(team, boss, W32).decode("utf-8")

    assert after.count('<span class="tag">deactivated</span>') == 1
    assert "pinmux" in after, "her week is still on the page"


def test_a_new_account_appears_without_anybody_writing_a_week(team, boss, ctx, conn, renders):
    """An account created after the page was first read. Nothing in `weeks/` changed and nothing
    needs to have: a person who exists and has filed nothing is a fact this page states."""
    before = services.aggregate_html(team, boss, W32).decode("utf-8")
    assert "moc" not in before
    assert "<li>no file, active <b>2</b></li>" in before, "the boss and hoa"

    auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    after = services.aggregate_html(team, boss, W32).decode("utf-8")

    assert renders == [W32, W32]
    assert "Moc" in after and "moc" in after
    assert "<li>no file, active <b>3</b></li>" in after, "and now the account just made"


def test_reactivating_moves_it_back(team, boss, ctx, renders):
    """Both directions, because a key that only moved one way would leave the page saying somebody
    is deactivated after they were let back in."""
    services.deactivate_user(ctx, boss, "hoa")
    off = services.aggregate_html(team, boss, W32).decode("utf-8")
    services.reactivate_user(ctx, boss, "hoa")
    on = services.aggregate_html(team, boss, W32).decode("utf-8")

    assert renders == [W32, W32]
    assert "Deactivated accounts with no file" in off
    assert "Deactivated accounts with no file" not in on
    assert "<li>no file, active <b>2</b></li>" in on


def test_the_display_name_is_in_the_key(team, boss):
    """It is printed on the page, in the list of who has not filed, and it comes out of the
    database. Nothing renames an account today; the key covers the column anyway, because the day
    something does, a page that could not see it would show the name somebody just corrected."""
    before = aggregate.accounts_digest(team)
    with db.writing(team.conn):
        team.conn.execute("UPDATE users SET display_name = ? WHERE username = ?", ("Hoa N", "hoa"))

    assert aggregate.accounts_digest(team) != before


def test_the_page_and_the_json_agree_after_an_account_changes(boss_web: TestClient, ctx, boss):
    """The symptom the stale key produced, said as the thing it broke: `/api/aggregate` is not
    cached and `/aggregate` is, so a fact only one of them could see made the server give two
    answers to one question."""
    boss_web.get("/aggregate")
    services.deactivate_user(ctx, boss, "hoa")

    m = boss_web.get("/api/aggregate").json()
    page = shown(boss_web.get("/aggregate"))

    assert m["footer"]["not_filed_deactivated"] == ["hoa"]
    assert m["footer"]["not_filed_active"] == ["boss"]
    assert f"<li>no file, deactivated <b>{len(m['footer']['not_filed_deactivated'])}</b></li>" in page
    assert f"<li>no file, active <b>{len(m['footer']['not_filed_active'])}</b></li>" in page
    assert "Deactivated accounts with no file" in page


# --- the same bytes, wherever they came from -------------------------------------------------------------


def test_the_bytes_are_the_same_from_the_cache_and_from_a_render(team, boss, renders):
    """Law 10 across the one boundary this page has. The cached copy is not a variant of the page;
    it is the page."""
    rendered = services.aggregate_html(team, boss, W32)
    from_cache = services.aggregate_html(team, boss, W32)
    weekfs.rmtree_quiet(cache_dir(team))
    rendered_again = services.aggregate_html(team, boss, W32)

    assert from_cache == rendered == rendered_again
    assert renders == [W32, W32], "twice built, and the second one landed on the same bytes"


def test_the_page_is_the_same_bytes_through_http_across_the_cache_boundary(
    boss_web: TestClient, data_dir
):
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux", status="waiting", did="x")),
    ))
    first = boss_web.get("/aggregate").content
    second = boss_web.get("/aggregate").content
    weekfs.rmtree_quiet(Path(data_dir) / "cache" / "aggregate")
    third = boss_web.get("/aggregate").content

    assert first == second == third


def test_the_bytes_are_the_same_under_another_timezone(team, boss):
    """Not just another `TZ` in the environment — `tzset()` too, so the process really is in that
    zone. Nothing on this page formats a date and nothing on it reads a clock, and this is what
    says so on a machine that is not the one it was written on."""
    first = services.aggregate_html(team, boss, W32)
    was = os.environ.get("TZ")
    try:
        for tz in ("UTC", "America/New_York", "Pacific/Kiritimati"):
            os.environ["TZ"] = tz
            time.tzset()
            weekfs.rmtree_quiet(cache_dir(team))
            assert services.aggregate_html(team, boss, W32) == first, tz
    finally:
        if was is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = was
        time.tzset()


# --- one model, two renderings -----------------------------------------------------------------------------


def test_the_json_and_the_page_are_the_same_model(boss_web: TestClient, data_dir):
    """`/api/aggregate` returns the model the page is rendered from — the same call, not a second
    implementation of the same idea. Spot-checked at the four places the two could drift apart."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux", status="waiting", did="x")),
    ))
    m = boss_web.get("/api/aggregate").json()
    page = shown(boss_web.get("/aggregate"))

    assert f"<h1>{m['target']} — the team by domain</h1>" in page
    assert [g["domain"] for g in m["domains"]] == [
        "ci", "LSIO Driver", "lsio-driver", "zephyr-port",
    ]
    for group in m["domains"]:
        assert f"<h2>{group['domain']}</h2>" in page
    said = [
        t["status_said"] for g in m["domains"] for p in g["people"] for t in p["tasks"]
        if t["status_known"] is False
    ]
    assert said == ["`waiting` (not a status this tool reads)"]
    assert said[0] in page
    assert f"<li>filed <b>{len(m['footer']['filed'])}</b></li>" in page


def test_two_managers_share_the_body_and_never_the_bar(
    boss_web: TestClient, app, conn, manager, data_dir
):
    """The reason the cache holds the body and not the page.

    The shared half is read off DISK — the cache file itself — rather than sliced out of the two
    responses, because the claim is about what was cached and not about where the two pages happen
    to diverge. It appears whole in both of them, it carries no name and no token, and each bar is
    drawn around it with the reader's own.
    """
    second = auth.create_user(conn, "chi", "chi-password", role="manager", display_name="Chi")
    chi = web_client(app, conn, second)

    mine = boss_web.get("/aggregate").text
    theirs = chi.get("/aggregate").text
    ((cached,),) = ([p for p in cache_dir_of(data_dir).iterdir()],)
    body = cached.read_text(encoding="utf-8")

    assert mine.count(body) == 1 and theirs.count(body) == 1, "one cached body, twice served"
    # Their NAMES are in it, and belong there: both are accounts with no file for this week, which
    # is a fact about the week. What must not be in it is the bar — the markup that says who is
    # READING, and the token that lets them write.
    for forbidden in ("csrf", '<header class="bar">', "/logout", "<b>The Boss</b>", "<b>Chi</b>"):
        assert forbidden not in body, f"{forbidden!r} is in a cache two managers share"
    assert "<b>The Boss</b>" in mine.replace(body, "") and "<b>Chi</b>" in theirs.replace(body, "")
    assert boss_web.wr_csrf != chi.wr_csrf
    assert boss_web.wr_csrf not in theirs and chi.wr_csrf not in mine
    assert boss_web.wr_csrf not in body and chi.wr_csrf not in body
