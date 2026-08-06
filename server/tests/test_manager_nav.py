"""Where a manager lands, and whether every door on the page they land on opens.

Small module, one job: the manager surface is reachable and joined up. Three things it settles.

  * **`/` is a fork and not a page.** A manager goes to the team; everybody else goes to their own
    week; a stranger goes to sign in. Nothing here is a landing page with links on it, so there is
    no place for the two audiences to be shown each other's buttons.
  * **The placeholder is gone.** `/dashboard` used to be a page saying the manager surface was not
    built yet. It is asserted absent both ways — no such template on disk, and none of its words on
    the page — because a placeholder that came back would still return 200 to everything else here.
  * **Every link resolves.** The links are read OFF the rendered pages rather than typed out, so a
    button added to the toolbar later is tested by these the day it appears, and a dead one fails
    with its own address in the message.

A manager is also a person who files reports, so `/me` is on their bar — and it is followed here,
because a manager with no weeks of their own is exactly the case where that link would have broken.

`/aggregate` is on the bar and in `MANAGER_PAGES` for the same reason as the rest: the page is only
reachable if somebody can get to it, and the half of it that comes out of a cache is not an excuse
for the bar around it to be missing a button. `/search` is there on the same terms, and it is the
one page on this list that a reporter can reach too — what it searches is what the caller may read,
so the manager's bar is drawn around it here and the reporter's is drawn around it there.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import auth, services, weekfs

from .conftest import BROWSER, WHO, shown

MANAGER_PAGES = ["/dashboard", "/aggregate", "/search", "/admin/users", "/admin/grants", "/audit"]

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

HREF_RE = re.compile(r'<a\b[^>]*\bhref="([^"]+)"')
BAR_RE = re.compile(r"<header class=\"bar\">(.*?)</header>", re.S)


def links_on(response) -> list[str]:
    """Every `<a href>` on the page, in the order they are drawn, without duplicates."""
    seen: list[str] = []
    for href in HREF_RE.findall(response.text):
        if href not in seen:
            seen.append(href)
    return seen


def bar_of(response) -> str:
    match = BAR_RE.search(response.text)
    assert match is not None, "this page has no toolbar"
    return match.group(1)


# --- where the front door leads ------------------------------------------------------------------


def test_the_front_door_sends_a_manager_to_the_team(boss_web: TestClient):
    response = boss_web.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"


def test_the_front_door_sends_a_reporter_to_their_own_week(web: TestClient):
    response = web.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/me"


def test_the_front_door_sends_a_stranger_to_sign_in(client: TestClient, seeded_dir):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_signing_in_as_a_manager_ends_up_on_the_team(
    boss_web: TestClient, app, conn, manager
):
    """Following the redirect the login hands back is what a browser does, and it is the whole of
    what "a manager lands on the dashboard" means."""
    landed = TestClient(app).post(
        "/login", data={"username": "boss", "password": "boss-password"}, follow_redirects=True
    )
    assert landed.status_code == 200
    assert str(landed.url).endswith("/dashboard")
    assert "The team" in shown(landed)


# --- the placeholder is gone ------------------------------------------------------------------------


def test_there_is_no_placeholder_template_left_on_disk(boss_web: TestClient):
    assert not (TEMPLATES / "placeholder.html").exists()
    assert sorted(p.name for p in TEMPLATES.glob("*.html")) == [
        "_adminbar.html", "_aggregate_body.html", "_toolbar.html", "aggregate.html", "audit.html",
        "base.html", "dashboard.html", "edit.html", "grants.html", "login.html", "manual.html",
        "message.html", "onboarding.html", "search.html", "shell.html", "tokens.html", "users.html",
    ]


# Prose, not attributes: `placeholder=` is on two inputs of the reopen form and is markup. What is
# being looked for is a page telling a manager that the thing in front of them does not work yet.
@pytest.mark.parametrize("phrase", [
    "not built", "is a placeholder", "coming soon", "not implemented", "in a later phase",
    "use the command line", "for now",
])
def test_no_manager_page_says_it_is_unfinished(boss_web: TestClient, phrase):
    """The page that used to stand here said grants and reopens were API calls and the CLI's job.
    They are buttons now, and a page still saying otherwise would send a manager to a terminal."""
    for url in MANAGER_PAGES:
        assert phrase not in shown(boss_web.get(url)).lower(), url


def test_the_dashboard_is_the_board_and_not_a_notice(boss_web: TestClient):
    page = shown(boss_web.get("/dashboard"))
    assert "<h1>The team</h1>" in page
    assert "2026-W32 filed" in page
    assert 'action="/admin/reopen"' in page, "the reopen a notice used to describe is a form"


# --- the toolbar --------------------------------------------------------------------------------------


@pytest.mark.parametrize("url", MANAGER_PAGES)
def test_every_link_in_the_managers_toolbar_opens(boss_web: TestClient, url):
    """Followed, not merely present. `/me` in particular: a manager with no weeks of their own is
    the case where their own report link would have been a 404 nobody tried."""
    bar = bar_of(boss_web.get(url))
    hrefs = HREF_RE.findall(bar)
    assert set(hrefs) == {
        "/dashboard", "/aggregate", "/search", "/admin/users", "/admin/grants", "/audit", "/me",
        "/manual",
    }

    for href in hrefs:
        response = boss_web.get(href, headers=BROWSER, follow_redirects=True)
        assert response.status_code == 200, f"{href} from {url}"


@pytest.mark.parametrize(
    "url,here",
    list(zip(
        MANAGER_PAGES,
        ["dashboard", "aggregate", "search", "users", "grants", "audit"],
        strict=True,
    )),
)
def test_the_bar_marks_the_page_being_looked_at(boss_web: TestClient, url, here):
    """Exactly one button is lit, it points at the page you are on, and it is the one whose name
    matches the `here` the route passed. So nobody has to work out where they are from the address
    bar, and a page that passed the wrong `here` lights up somebody else's button."""
    ((href, label),) = re.findall(r'<a class="btn on" href="([^"]+)">([^<]+)</a>', bar_of(
        boss_web.get(url)
    ))
    assert href == url
    assert label.lower() == here


def test_the_bar_says_who_is_looking_and_that_they_are_a_manager(boss_web: TestClient):
    bar = bar_of(boss_web.get("/dashboard"))
    assert "<b>The Boss</b>" in bar
    assert '<span class="tag">manager</span>' in bar


def test_the_bar_carries_the_only_form_that_writes_and_it_is_sign_out(boss_web: TestClient):
    bar = bar_of(boss_web.get("/dashboard"))
    assert re.findall(r'<form[^>]*method="post"[^>]*action="([^"]*)"', bar) == ["/logout"]
    assert f'value="{boss_web.wr_csrf}"' in bar, "and it carries this session's token"


def test_a_reporter_never_sees_the_managers_bar(web: TestClient):
    """Not disabled — absent. A button that refuses when pressed is a worse answer than no button."""
    page = web.get("/me").text
    for href in ("/dashboard", "/admin/users", "/admin/grants", "/audit"):
        assert f'href="{href}"' not in page, href
    assert '<span class="tag">manager</span>' not in page


# --- everything else the pages point at -----------------------------------------------------------------


@pytest.mark.parametrize("url", MANAGER_PAGES)
def test_no_link_anywhere_on_a_manager_page_is_dead(boss_web: TestClient, ctx, boss, url):
    """Read off the page, so a link added later is covered by this the day it is added. The board
    is given something in every list first, because the rows are where the links are."""
    services.reopen(ctx, boss, WHO, "2026-W29", "mislabelled")
    services.deactivate_user(ctx, boss, "hoa")

    for href in links_on(boss_web.get(url)):
        response = boss_web.get(href, headers=BROWSER, follow_redirects=True)
        assert response.status_code == 200, f"{href} from {url}"


def test_the_board_links_to_each_persons_report_including_a_deactivated_one(
    boss_web: TestClient, ctx, boss
):
    """A deactivated person's weeks are still on record and still readable — the account was turned
    off, the record was not — so their row has the same way in as anybody's."""
    services.deactivate_user(ctx, boss, "hoa")
    page = boss_web.get("/dashboard")

    assert f"/u/{WHO}" in links_on(page)
    assert "/u/hoa" in links_on(page)
    assert boss_web.get(f"/u/{WHO}").status_code == 200
    assert boss_web.get("/u/hoa").status_code == 200


def test_a_managers_own_link_lands_on_their_own_week(boss_web: TestClient):
    """`/u/boss` is the manager reading themselves, which is `/me` — and `/me` for somebody with no
    weeks is the three choices, not a refusal."""
    assert boss_web.get("/u/boss", follow_redirects=False).headers["location"] == "/me"
    mine = boss_web.get("/me")
    assert mine.status_code == 200
    assert "Start this week" in shown(mine) or "first week" in shown(mine).lower()


def test_the_manager_is_offered_everybody_in_the_colleague_picker(
    boss_web: TestClient, conn, data_dir
):
    """A manager reads everybody — that is what the role is — so the picker on their own page holds
    the whole team, and a deactivated account stays on it with its state said out loud.

    The manager is given a week of their own first, because `/me` for somebody with no files is the
    onboarding page and has no toolbar to put a picker on — which is the right page for that person
    and the wrong one for this question.
    """
    weekfs.atomic_write(
        data_dir, "weeks/boss-2026-W32.md",
        b"# boss - 2026-W32\n\n## the team\n\n### [B1] hiring\n- status: wip\n",
    )
    boss_web.post("/admin/users/hoa/deactivate", data={"csrf": boss_web.wr_csrf})
    page = shown(boss_web.get("/me"))

    for who in ("boss", "hoa", WHO):
        assert f'<option value="{who}"' in page, who
    assert "— deactivated" in page
    assert auth.user_by_name(conn, "hoa")["is_active"] == 0
