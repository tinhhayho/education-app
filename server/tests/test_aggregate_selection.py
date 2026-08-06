"""Which week this page is about, and who is on it once that is settled.

Two decisions live here and neither is obvious from the code that makes them.

  * **The default is the newest week that has STARTED and has a file.** Not simply the newest week
    on record: an imported file dated ahead would then open the page on an empty screen every time
    anybody visited it. So the default walks back to the newest available week whose Monday has
    passed, and the future week stays offered in the picker and reachable by asking for it.
  * **A week nobody filed is an ANSWER.** `2026-W20` is refused by nothing — the page renders, and
    everybody is on the "no file" list. Only a week that does not exist is refused, and only in
    week.py's own sentence, because week.py is the one that decides which weeks there are.

The rest is who appears: a deactivated account keeps the weeks it filed, a missing week from a
deactivated account is a different fact from a missing week from an active one, and a file that
cannot be read is neither of those — it is a file that is there, named with week.py's own sentence
about it.

Most of these need a folder whose contents are exactly what the test put in it, so they build on
`ctx` (an opened data directory with no weeks at all) rather than on the seeded fixtures. Nothing
here deletes a week file to make a case: law 7 binds a test's data directory like anybody's.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server import errors, services

from .conftest import BROWSER, WEDNESDAY_W32, WHO, shown

from .test_aggregate import domain, put, task
from .test_aggregate import week as week_file

W28, W29, W31, W32, W40 = "2026-W28", "2026-W29", "2026-W31", "2026-W32", "2026-W40"


@pytest.fixture
def bare(ctx, manager, reporter, colleague, fake_now) -> services.Ctx:
    """boss, nora and hoa on a data directory with not one week file in it, on Wednesday of W32.

    The seeded fixtures are four files somebody else chose; every test below is about which weeks
    exist, so the weeks have to be the test's own.
    """
    fake_now(WEDNESDAY_W32)
    return ctx


def a_week(who: str, iso: str, tid: str = "X1") -> str:
    return week_file(f"{who} — {iso}", domain("alpha", task(tid, "a task", status="wip", did="x")))


def model(ctx: services.Ctx, boss, iso: str | None = None) -> dict:
    return services.aggregate_model(ctx, boss, iso)


def groups(m: dict) -> dict[str, list[str]]:
    return {g["domain"]: [p["who"] for p in g["people"]] for g in m["domains"]}


# --- the default week -------------------------------------------------------------------------------


def test_the_default_is_this_week_once_somebody_has_filed_it(bare, boss, data_dir, fake_now):
    """Wednesday of W32: the week is open, and the moment there is a file for it that is the page."""
    put(data_dir, f"{WHO}-{W32}.md", a_week(WHO, W32, "T1"))
    m = model(bare, boss)

    assert m["target"] == W32
    assert m["available_isos"] == [W32]
    assert m["footer"]["filed"] == [WHO]


def test_the_default_walks_back_when_nobody_has_filed_this_week_yet(bare, boss, data_dir):
    """The same Wednesday with only last week on record. W32 is open and empty, and a page about
    it would be the right answer to a question nobody asked — so the default is W31, the newest
    week that has both started and been filed."""
    put(data_dir, f"{WHO}-{W31}.md", a_week(WHO, W31, "T1"))
    m = model(bare, boss)

    assert m["target"] == W31
    assert m["available_isos"] == [W31]
    assert groups(m)["alpha"] == [WHO]

    # And it moves forward the moment this week arrives. Same clock, same folder plus one file.
    put(data_dir, f"{WHO}-{W32}.md", a_week(WHO, W32, "T1"))
    assert model(bare, boss)["target"] == W32
    assert model(bare, boss)["available_isos"] == [W31, W32], "oldest first, by Monday"


def test_a_week_from_the_future_is_offered_and_reachable_but_is_never_the_default(
    bare, boss, data_dir
):
    """Only an import can put one there. It is a real week with real files, so it is in the picker
    and asking for it works — it is simply not what the page opens on."""
    put(data_dir, f"{WHO}-{W32}.md", a_week(WHO, W32, "T1"))
    put(data_dir, f"hoa-{W40}.md", week_file(
        f"hoa — {W40}", domain("imported", task("H1", "from a backfill", status="next")),
    ))
    m = model(bare, boss)

    assert m["target"] == W32
    assert W40 in m["available_isos"]
    assert m["available_isos"] == [W32, W40], "ordered by the Monday of the week, not by the string"
    assert "imported" not in groups(m), "nothing from a future week leaks onto this week's page"

    asked = model(bare, boss, W40)
    assert asked["target"] == W40
    assert groups(asked)["imported"] == ["hoa"]
    assert asked["footer"]["not_filed_active"] == ["boss", WHO]


def test_the_week_a_file_is_named_for_has_to_be_a_week_that_exists(bare, boss, data_dir):
    """`2025-W53` does not exist. week.py's `discover` reports such a file on the owner's page and
    reads nothing from it, so offering it here would offer a view that refuses itself."""
    put(data_dir, f"{WHO}-{W32}.md", a_week(WHO, W32, "T1"))
    put(data_dir, f"hoa-2025-W53.md", a_week("hoa", "2025-W53", "H1"))

    assert model(bare, boss)["available_isos"] == [W32]


# --- a week that does not exist, and a week nobody filed -----------------------------------------------


@pytest.mark.parametrize("iso", ["2026-W99", "2025-W53", "2026-W00", "nonsense"])
def test_a_week_that_does_not_exist_is_refused_in_week_pys_own_words(team, boss, iso):
    """The sentence is `iso_span`'s ValueError and the whole of it. Recomputed here rather than
    quoted, because the point is that nothing between week.py and the reader rewrote it."""
    with pytest.raises(ValueError) as from_weekpy:
        team.mod.iso_span(iso)

    with pytest.raises(errors.WrError) as caught:
        services.aggregate_model(team, boss, iso)
    assert caught.value.code == "bad_iso"
    assert caught.value.http_status == 422
    assert caught.value.text == str(from_weekpy.value)


def test_the_same_refusal_arrives_through_the_page_and_through_the_json(boss_web: TestClient, team):
    """422 both ways, and the words a person reads are the words a script is handed."""
    said = "Invalid week: 99"
    with pytest.raises(ValueError) as from_weekpy:
        team.mod.iso_span("2026-W99")
    assert str(from_weekpy.value) == said

    page = boss_web.get("/aggregate", params={"week": "2026-W99"}, headers=BROWSER)
    assert page.status_code == 422
    assert said in shown(page)

    body = boss_web.get("/api/aggregate", params={"week": "2026-W99"})
    assert body.status_code == 422
    assert body.json() == {
        "error": "bad_iso", "message": said, "detail": {"iso": "2026-W99"}
    }


def test_a_week_nobody_filed_is_a_page_of_facts_and_not_a_refusal(team, boss, boss_web: TestClient):
    """"Nobody filed 2026-W20" is one of the more useful things a manager can ask, and it is an
    answer rather than an error. Everybody is on the no-file list; nobody is judged for it."""
    m = model(team, boss, "2026-W20")

    assert m["target"] == "2026-W20"
    assert m["domains"] == []
    assert m["people"] == []
    assert m["footer"]["filed"] == []
    assert [r["who"] for r in m["not_filed_active"]] == ["boss", "hoa", WHO]
    assert [r["never_filed"] for r in m["not_filed_active"]] == [True, True, False], (
        "nora has four weeks and none of them is this one — a different fact from having none"
    )
    assert m["available_isos"] == [W28, W29, W31, W32], "the weeks on record are still on record"

    page = boss_web.get("/aggregate", params={"week": "2026-W20"})
    assert page.status_code == 200
    assert "Who has no file for 2026-W20" in shown(page)


# --- who is on the page ---------------------------------------------------------------------------------


def test_a_deactivated_account_still_contributes_the_week_it_filed(team, boss, data_dir):
    """Facts do not retire. The account cannot sign in; the week it filed is still the team's week,
    and every row that carries it says which kind of account it came from."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("Radio Stack", task("H1", "ranging", status="wip", did="paired it")),
    ))
    services.deactivate_user(team, boss, "hoa")
    m = model(team, boss)

    ((row,),) = [g["people"] for g in m["domains"] if g["domain"] == "Radio Stack"]
    assert row["who"] == "hoa"
    assert row["is_active"] is False
    assert [t["id_or_none"] for t in row["tasks"]] == ["H1"]
    assert [p["is_active"] for p in m["people"] if p["who"] == "hoa"] == [False]
    assert m["footer"]["filed"] == ["hoa", WHO], "filed is about files, not about accounts"
    assert m["footer"]["not_filed_deactivated"] == [], "they filed; there is nothing missing"


def test_a_missing_week_is_two_lists_and_never_one(team, boss):
    """An account that was turned off is not a person who has not filed. Two facts, two lists, and
    nothing on this page can average them together."""
    services.deactivate_user(team, boss, "hoa")
    m = model(team, boss)

    assert m["footer"]["not_filed_active"] == ["boss"]
    assert m["footer"]["not_filed_deactivated"] == ["hoa"]
    assert [r["who"] for r in m["not_filed_active"]] == ["boss"]
    assert [r["display_name"] for r in m["not_filed_deactivated"]] == ["Hoa"]
    assert [r["never_filed"] for r in m["not_filed_deactivated"]] == [True]
    assert set(m["footer"]["not_filed_active"]) & set(m["footer"]["not_filed_deactivated"]) == set()


def test_a_file_that_cannot_be_read_is_listed_with_week_pys_sentence(team, boss, data_dir):
    """Not a missing week and not an empty one: a file that is there and cannot be read. The
    sentence names the two ways out of it and it is week.py's, to the byte — including the offset
    of the byte that stopped it."""
    path = put(data_dir, f"hoa-{W32}.md", b"# hoa\n\n## a\n\n### [H1] caf\xe9\n- status: wip\n")
    m = model(team, boss)

    assert m["unreadable"] == [{
        "who": "hoa",
        "display_name": "Hoa",
        "is_active": True,
        "filename": f"hoa-{W32}.md",
        "error": (
            "is not UTF-8 text (byte 25) — open it and save it as UTF-8, or if it is not a report "
            "at all, move it out of weeks/"
        ),
    }]
    assert m["unreadable"][0]["error"] == team.mod.parse_week(path, W32).error
    assert m["footer"]["unreadable"] == 1
    assert "hoa" not in m["footer"]["filed"], "nothing of theirs could be read"
    assert "hoa" not in m["footer"]["not_filed_active"], "and the file is there, so it is not missing"
    assert "hoa" not in m["footer"]["not_filed_deactivated"]


def test_an_unreadable_file_from_a_deactivated_account_says_which_it_is(team, boss, data_dir):
    """Two facts about one row, and the page shows both: the file cannot be read, and the account
    it belongs to was turned off. Neither is used to explain the other."""
    put(data_dir, f"hoa-{W32}.md", b"# hoa\n\n## a\n\n### [H1] caf\xe9\n- status: wip\n")
    services.deactivate_user(team, boss, "hoa")
    m = model(team, boss)

    assert [(r["who"], r["is_active"]) for r in m["unreadable"]] == [("hoa", False)]
    assert m["footer"]["not_filed_deactivated"] == [], "they have a file; it just cannot be read"
