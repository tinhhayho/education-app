"""One week, everybody's, grouped by the domain heading exactly as it was typed.

Everything in this file exists to hold one line: **the key is the heading, never the slug.**
`week.py` slugs a heading to key it internally, and `LSIO Driver` and `lsio-driver` slug the same.
A page that grouped by the slug would merge two people's domains on the strength of a spelling
rule and look exactly like a page that had not — which is the failure nobody would ever notice.
So two spellings are two groups, the collision is REPORTED, and nothing here merges anything.

The rest is the standard ugly set from CLAUDE.md, asked of this page rather than of week.py: a week
nobody filled in, a field written `Status:`, a file with a BOM and CRLF, a bullet list inside `did`,
two identical weeks, a file that will not decode, two files claiming one week, a task that vanished,
a duplicate id, a task with no id, a missing week in the middle of a history, `2026-W53` against
`2025-W53`, and the same page under another timezone and locale.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import aggregate, errors, services, weekfs

from .conftest import BROWSER, WHO, flat, shown

W28, W29, W31, W32 = "2026-W28", "2026-W29", "2026-W31", "2026-W32"


# --- writing the ugly files ------------------------------------------------------------------------


def put(data_dir: Path, name: str, text: str | bytes) -> Path:
    """One week file into `weeks/`, through the same call every accepted write goes through."""
    content = text.encode("utf-8") if isinstance(text, str) else text
    return weekfs.atomic_write(data_dir, Path("weeks") / name, content)


def week(title: str, *blocks: str) -> str:
    return f"# {title}\n\n" + "\n".join(blocks)


def task(tid: str, name: str, **fields: str) -> str:
    head = f"### [{tid}] {name}\n" if tid else f"### {name}\n"
    return head + "".join(f"- {key}: {value}\n" for key, value in fields.items()) + "\n"


def domain(heading: str, *tasks: str) -> str:
    return f"## {heading}\n\n" + "".join(tasks)


def model(ctx: services.Ctx, boss, iso: str | None = None) -> dict:
    return services.aggregate_model(ctx, boss, iso)


def groups(m: dict) -> dict[str, list[str]]:
    """heading -> the people under it, which is the whole question this page answers."""
    return {g["domain"]: [p["who"] for p in g["people"]] for g in m["domains"]}


def rows_for(m: dict, heading: str, who: str) -> list[dict]:
    return [
        p for g in m["domains"] if g["domain"] == heading for p in g["people"] if p["who"] == who
    ]


def one_row(m: dict, heading: str, who: str) -> dict:
    found = rows_for(m, heading, who)
    assert len(found) == 1, f"{who} appears {len(found)} times under {heading!r}"
    return found[0]


def person(m: dict, who: str) -> dict:
    found = [p for p in m["people"] if p["who"] == who]
    assert len(found) == 1, f"{who} has {len(found)} entries in `people`"
    return found[0]


# --- the law ---------------------------------------------------------------------------------------


def test_the_same_heading_from_two_people_is_one_group(team, boss, data_dir):
    """Byte-for-byte the same heading is the same domain, and that is the ONLY thing that is."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("lsio-driver", task("H1", "review !231", status="review", did="read it")),
    ))
    m = model(team, boss)

    assert groups(m)["lsio-driver"] == ["hoa", WHO], "one group, two people, sorted by username"
    assert m["near_duplicates"] == [], "identical spellings are not a near-duplicate of anything"


def test_two_spellings_of_one_heading_are_two_groups_and_a_finding(team, boss, data_dir):
    """THE test in this file. `_slug` maps both to `lsio-driver`; the page must not."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("LSIO Driver", task("H1", "pinmux table", status="wip", did="regenerated it")),
    ))
    m = model(team, boss)

    assert team.mod._slug("LSIO Driver") == team.mod._slug("lsio-driver") == "lsio-driver", (
        "if this ever stops colliding, this test is no longer testing anything"
    )
    assert groups(m)["LSIO Driver"] == ["hoa"]
    assert groups(m)["lsio-driver"] == [WHO]
    assert m["near_duplicates"] == [
        '"LSIO Driver" (hoa) and "lsio-driver" (nora) differ only in case, spacing or punctuation. '
        "They are grouped separately; if they are the same domain, align the spelling in next "
        "week's files."
    ]
    assert m["footer"]["near_dup"] == 1


def test_the_finding_names_every_spelling_in_one_sentence(team, boss, conn, data_dir):
    """Three variants is one sentence, not three. Each spelling carries the people who wrote it."""
    from server import auth
    auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    put(data_dir, f"hoa-{W32}.md", week(f"hoa — {W32}", domain("LSIO Driver", task("H1", "a"))))
    put(data_dir, f"moc-{W32}.md", week(f"moc — {W32}", domain("lsio  driver", task("M1", "b"))))
    m = model(team, boss)

    # Ordered by casefold and then by the string itself, which puts the double space first — a
    # total order, so the sentence is the same on every machine.
    assert m["near_duplicates"] == [
        '"lsio  driver" (moc), "LSIO Driver" (hoa) and "lsio-driver" (nora) differ only in case, '
        "spacing or punctuation. They are grouped separately; if they are the same domain, align "
        "the spelling in next week's files."
    ]
    assert sorted(groups(m)) == ["LSIO Driver", "ci", "lsio  driver", "lsio-driver", "zephyr-port"]


def test_the_finding_merges_nothing(team, boss, data_dir):
    """Reporting a collision is not fixing one. Both groups keep their tasks and their people."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux table", status="wip")),
    ))
    m = model(team, boss)

    assert [t["id_or_none"] for t in one_row(m, "LSIO Driver", "hoa")["tasks"]] == ["H1"]
    assert [t["id_or_none"] for t in one_row(m, "lsio-driver", WHO)["tasks"]] == ["T1", "T5"]


def test_week_py_itself_folds_two_spellings_inside_one_file(team, boss, data_dir):
    """A fact about the tool, not about this page, and the reason a variant has to come from
    another FILE to be visible at all: `parse_week` keys a domain by its slug, so the second
    spelling in one file lands under the first one's heading and never has a heading of its own.
    Nothing here can undo that, and nothing here pretends to."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("lsio-driver", task("H1", "first")),
        domain("LSIO Driver", task("H2", "second")),
    ))
    m = model(team, boss)

    assert "LSIO Driver" not in groups(m)
    assert [t["id_or_none"] for t in one_row(m, "lsio-driver", "hoa")["tasks"]] == ["H1", "H2"]
    assert m["near_duplicates"] == []


# --- what a task says ---------------------------------------------------------------------------------


def test_a_status_this_tool_does_not_read_is_carried_through_and_said_so(team, boss, data_dir):
    """Law 2. `waiting` is not bent onto `blocked`, and the page says which it is in week.py's
    own words rather than in a second wording kept here."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("hoa-work", task("H1", "pinmux", status="waiting")),
    ))
    t = one_row(model(team, boss), "hoa-work", "hoa")["tasks"][0]

    assert t["status_verbatim"] == "waiting"
    assert t["status_known"] is False
    assert t["status_said"] == "`waiting` (not a status this tool reads)"
    assert t["status_said"] == team.mod._say_status("waiting"), "week.py's phrase, not ours"


def test_blank_dash_and_prose_are_three_answers_in_did(team, boss, data_dir):
    """Law 5. Three answers, three values, and nothing tidies one into another."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("hoa-work",
               task("H1", "nothing said", status="wip"),
               task("H2", "parked", status="wip", did="-"),
               task("H3", "worked on", status="wip", did="rewrote the ring")),
    ))
    tasks = one_row(model(team, boss), "hoa-work", "hoa")["tasks"]

    assert [t["did_kind"] for t in tasks] == ["blank", "dash", "prose"]
    assert [t["did_text"] for t in tasks] == ["", "-", "rewrote the ring"]


def test_a_blank_effort_is_kept_blank_and_is_added_to_nothing(team, boss, data_dir):
    """Law 6. It is TBD on the page and it is "" in the model; it never becomes a zero."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("lsio-driver",
               task("H1", "a", status="wip", effort=""),
               task("H2", "b", status="wip", effort="2"),
               task("H3", "c", status="wip", effort="-")),
    ))
    m = model(team, boss)
    assert [t["effort_verbatim"] for t in one_row(m, "lsio-driver", "hoa")["tasks"]] == ["", "2", "-"]


def test_there_is_no_effort_total_anywhere_in_the_model(team, boss, data_dir):
    """No cross-person total, no per-domain total, no total at all. Searched over the whole
    document rather than asserted about one place, because the thing being prevented is somebody
    adding one later in a corner nobody looks at."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("lsio-driver", task("H1", "a", status="wip", effort="3")),
    ))
    body = json.dumps(model(team, boss))

    for word in ("total", "sum", "average", "score", "percent", "days counted", "behind", "late"):
        assert word not in body.lower(), word


def test_a_task_with_no_id_is_shown_without_one(team, boss):
    """nora's `review the vendor BSP patch set, v2` has no id. It is not given one, and the page
    says `[no id]` rather than quietly matching it to something."""
    m = model(team, boss)
    ci = one_row(m, "ci", WHO)
    assert [t["id_or_none"] for t in ci["tasks"]] == [None]


# --- the sentences are week.py's ------------------------------------------------------------------------


def test_the_change_sentences_are_diff_pairs_own_text(team, boss):
    """Not a paraphrase and not a re-derivation: the same call, the same strings."""
    m = model(team, boss)
    seq = [w for w in team.week.sequence(WHO) if not w.error]
    live = {w.iso: w for w in seq}
    said = set(c.text for c in team.mod.diff_pair(live[W31], live[W32]))

    on_page = {s for g in m["domains"] for p in g["people"] if p["who"] == WHO for s in p["moved"]}
    on_page |= set(person(m, WHO)["ledger_changes"])
    assert on_page <= said
    # And every task sentence made it onto the page. The ledger's own events sit with the person.
    task_said = {c.text for c in team.mod.diff_pair(live[W31], live[W32]) if c.key[:1] != ("q",)}
    assert task_said <= on_page


def test_a_task_that_vanished_is_reported_under_the_domain_it_was_in(team, boss):
    """Law 4. nora's [T4] was under `ci` in W31 and is not on W32 — the sentence belongs to `ci`,
    which is the heading as it was typed in the week the task was last seen."""
    m = model(team, boss)
    gone = [s for s in one_row(m, "ci", WHO)["moved"] if "left the board" in s]
    assert gone == [
        "[T4] nightly build for the zephyr target left the board with no outcome recorded — it was "
        "`wip` last week and it is not on this one. Deleting a task is not the same as finishing it."
    ]


def test_a_renamed_domain_is_said_under_both_names(team, boss, data_dir):
    """Total evidence, week.py's rule: one domain left, one arrived, the same tasks moved across.
    A reader standing on either heading has to be told where the other half went."""
    put(data_dir, f"hoa-{W31}.md", week(
        f"hoa — {W31}", domain("old name", task("H1", "a", status="wip")),
    ))
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("new name", task("H1", "a", status="wip")),
    ))
    m = model(team, boss)

    sentence = (
        "domain `old name` is now called `new name` — every one of its 1 tasks moved across together"
    )
    assert sentence in one_row(m, "new name", "hoa")["moved"]
    assert sentence in one_row(m, "old name", "hoa")["moved"]
    assert one_row(m, "old name", "hoa")["tasks"] == [], "the old name has no tasks this week"


# --- the question ledger ---------------------------------------------------------------------------------


def test_a_question_lands_under_the_domain_or_the_task_it_names(team, boss, data_dir):
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("hoa-work", task("H1", "pinmux", status="wip")),
        domain("other", task("H2", "something else", status="wip")),
        "## questions\n\n"
        "### [Q9] who owns the table?\n- about: hoa-work\n- answer:\n\n"
        "### [Q8] and this one?\n- about: H2\n- answer: yes\n",
    ))
    m = model(team, boss)

    assert [q["id_or_text"] for q in one_row(m, "hoa-work", "hoa")["questions"]] == ["Q9"]
    assert one_row(m, "hoa-work", "hoa")["questions"][0]["open"] is True
    assert [q["id_or_text"] for q in one_row(m, "other", "hoa")["questions"]] == ["Q8"]
    assert one_row(m, "other", "hoa")["questions"][0]["open"] is False


def test_a_question_named_twice_for_one_group_is_listed_once(team, boss, data_dir):
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("hoa-work", task("H1", "pinmux", status="wip")),
        "## questions\n\n### [Q9] both\n- about: hoa-work + H1\n- answer:\n",
    ))
    assert len(one_row(model(team, boss), "hoa-work", "hoa")["questions"]) == 1


def test_the_three_answers_to_about_are_three_buckets(team, boss, data_dir):
    """A dash is somebody saying it belongs to no domain; blank is nobody saying anything; a name
    that is not on the form is a third thing again. None of them is read as either of the others,
    and the explanation is week.py's own ledger finding rather than a sentence invented here."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("hoa-work", task("H1", "pinmux", status="wip")),
        "## questions\n\n"
        "### [Q1] whole report\n- about: -\n- answer:\n\n"
        "### [Q2] nobody said\n- about:\n- answer:\n\n"
        "### [Q3] names nothing here\n- about: no-such-domain\n- answer:\n",
    ))
    hoa = person(model(team, boss), "hoa")

    assert [q["id_or_text"] for q in hoa["whole_report_questions"]] == ["Q1"]
    assert [q["id_or_text"] for q in hoa["unscoped_questions"]] == ["Q2"]
    assert [q["id_or_text"] for q in hoa["unplaced_questions"]] == ["Q3"]
    assert hoa["unplaced_questions"][0]["raw_about"] == "no-such-domain"
    assert hoa["ledger_findings"] == [
        "question `Q2` has an empty `about` — nobody said what it is about. Name the domains or "
        "task ids it touches, separated by `+`, or write `-` if it belongs to none of them.",
        "question `Q3` says it is about `no-such-domain`, which is not a domain or a task id on "
        "this form.",
    ]


# --- the ugly set --------------------------------------------------------------------------------------


def test_a_week_nobody_filled_in_closes_nothing_and_says_so(team, boss, data_dir):
    """Law 4. An empty form is a file that records nothing, which is not a week in which nothing
    happened — and it is week.py's sentence that says it."""
    put(data_dir, f"hoa-{W31}.md", week(f"hoa — {W31}", domain("hoa-work", task("H1", "a", status="wip"))))
    put(data_dir, f"hoa-{W32}.md", f"# hoa — {W32}\n")
    m = model(team, boss)

    # [H1] is NOT reported as having left the board, because a file with no tasks at all reports
    # itself and nothing else. What is said is that the domain is not on this week's report.
    hoa_work = one_row(m, "hoa-work", "hoa")
    assert hoa_work["tasks"] == []
    assert hoa_work["moved"] == ["domain `hoa-work` is not on this week's report"]
    assert not any("left the board" in s for s in hoa_work["moved"])
    assert person(m, "hoa")["file_facts"] == [
        "nobody filled this week in. There is not one task on the form, so this file records "
        "nothing about that week — which is not the same as a week in which nothing happened."
    ]
    assert m["footer"]["filed"] == ["hoa", WHO], "the file is there and it was read"
    # boss is an account with no weeks of their own, which is a different fact again.
    assert m["footer"]["not_filed_active"] == ["boss"]


def test_a_field_written_Status_or_with_a_space_before_the_colon_is_read(team, boss, data_dir):
    put(data_dir, f"hoa-{W32}.md", (
        f"# hoa — {W32}\n\n## hoa-work\n\n### [H1] pinmux\n"
        "- Status: wip\n"
        "- next : wire the pinmux\n"
        "- EFFORT:  2\n"
    ))
    t = one_row(model(team, boss), "hoa-work", "hoa")["tasks"][0]

    assert t["status_verbatim"] == "wip" and t["status_known"] is True
    assert t["effort_verbatim"] == "2"


def test_a_file_with_a_byte_order_mark_and_crlf_endings_is_read(team, boss, data_dir):
    text = f"# hoa — {W32}\r\n\r\n## hoa-work\r\n\r\n### [H1] pinmux\r\n- status: wip\r\n- did: went\r\n"
    put(data_dir, f"hoa-{W32}.md", b"\xef\xbb\xbf" + text.encode("utf-8"))
    t = one_row(model(team, boss), "hoa-work", "hoa")["tasks"][0]

    assert t["title"] == "pinmux"
    assert t["did_text"] == "went"
    assert model(team, boss)["unreadable"] == []


def test_a_bullet_list_inside_did_survives_whole(team, boss, data_dir):
    put(data_dir, f"hoa-{W32}.md", (
        f"# hoa — {W32}\n\n## hoa-work\n\n### [H1] pinmux\n- status: wip\n"
        "- did: three things\n"
        "  - rewrote the ring\n"
        "  - fixed the barrier\n"
        "- next: run it\n"
    ))
    t = one_row(model(team, boss), "hoa-work", "hoa")["tasks"][0]

    assert t["did_text"] == "three things\n- rewrote the ring\n- fixed the barrier"
    assert t["did_kind"] == "prose"


def test_two_identical_weeks_in_a_row_report_no_movement(team, boss, data_dir):
    body = domain("hoa-work", task("H1", "pinmux", status="wip", did="rewrote the ring", next="run it"))
    put(data_dir, f"hoa-{W31}.md", week(f"hoa — {W31}", body))
    put(data_dir, f"hoa-{W32}.md", week(f"hoa — {W32}", body))
    moved = one_row(model(team, boss), "hoa-work", "hoa")["moved"]

    # `did` is a fact about ONE week and is restated every week it is written; nothing else moved.
    assert moved == ["[H1] pinmux: rewrote the ring"]


def test_a_file_that_will_not_decode_is_a_fact_and_not_an_absence(team, boss, data_dir):
    put(data_dir, f"hoa-{W32}.md", b"# hoa\n\n## hoa-work\n\n### [H1] caf\xe9\n- status: wip\n")
    m = model(team, boss)

    assert m["unreadable"] == [{
        "who": "hoa",
        "display_name": "Hoa",
        "is_active": True,
        "filename": f"hoa-{W32}.md",
        "error": (
            "is not UTF-8 text (byte 32) — open it and save it as UTF-8, or if it is not a report "
            "at all, move it out of weeks/"
        ),
    }]
    assert m["footer"]["unreadable"] == 1
    assert "hoa" not in m["footer"]["filed"], "nothing of theirs could be read"
    assert m["footer"]["not_filed_active"] == ["boss"], (
        "a file that is there is not a missing one — only boss, who has no file at all, is here"
    )


def test_two_files_claiming_one_week_are_two_entries_and_neither_is_picked(team, boss, data_dir):
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("hoa-work", task("H1", "from the md", status="wip")),
    ))
    put(data_dir, f"hoa-{W32}.txt", week(
        f"hoa — {W32}", domain("hoa-work", task("H2", "from the txt", status="wip")),
    ))
    m = model(team, boss)
    rows = rows_for(m, "hoa-work", "hoa")

    assert [r["title"] for r in rows] == [f"{W32} · hoa-{W32}.md", f"{W32} · hoa-{W32}.txt"]
    assert [r["filename"] for r in rows] == [f"hoa-{W32}.md", f"hoa-{W32}.txt"]
    assert [[t["id_or_none"] for t in r["tasks"]] for r in rows] == [["H1"], ["H2"]]
    assert m["footer"]["dup_iso"] == 1
    # Their own page pairs the second file with the first, and so does this: same sequence, same
    # pairing, same sentences.
    assert [r["compared_with"] for r in rows] == [None, W32]


def test_a_duplicate_id_is_reported_and_only_the_first_task_is_read(team, boss, data_dir):
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}",
        domain("hoa-work",
               task("H1", "first", status="wip"),
               task("H1", "second", status="wip")),
    ))
    m = model(team, boss)

    assert [t["title"] for t in one_row(m, "hoa-work", "hoa")["tasks"]] == ["first"]
    assert person(m, "hoa")["file_facts"] == [
        "line 8: the id `H1` is used twice on this form (also at line 5). An id has to name one "
        "thing or it names nothing.",
        "line 8: `second` repeats a task already on this form, so only the first one is read. Two "
        "tasks need two ids.",
    ]


def test_a_week_nobody_reported_is_named_by_the_pairing_and_not_skipped(team, boss):
    """`weeks/` here has W28, W29, W31, W32 — there is no W30. nora's W31 is compared with W29,
    which is exactly what their own page does, so the two never disagree about a hole."""
    assert person(model(team, boss, W31), WHO)["compared_with"] == W29
    assert person(model(team, boss, W29), WHO)["compared_with"] == W28
    assert person(model(team, boss, W28), WHO)["compared_with"] is None


def test_2026_W53_exists_and_2025_W53_does_not(team, boss, data_dir):
    """Only week.py gets to say which weeks exist, and only in its own words."""
    m = model(team, boss, "2026-W53")
    assert m["target"] == "2026-W53"
    assert m["domains"] == []
    assert m["footer"]["not_filed_active"] == ["boss", "hoa", WHO]

    with pytest.raises(errors.WrError) as caught:
        model(team, boss, "2025-W53")
    assert caught.value.code == "bad_iso"
    assert caught.value.http_status == 422


def test_a_file_named_for_a_week_that_does_not_exist_is_not_offered(team, boss, data_dir):
    """It is not read by week.py either — `discover` reports it and moves on — so offering it in
    the picker would offer a view that refuses itself."""
    put(data_dir, f"hoa-2025-W53.md", week("hoa", domain("hoa-work", task("H1", "a"))))
    m = model(team, boss)
    assert "2025-W53" not in m["available_isos"]
    assert m["available_isos"] == [W28, W29, W31, W32]


def test_the_page_is_the_same_bytes_under_another_timezone_and_locale(
    team, boss, monkeypatch, data_dir
):
    """Law 10, on this page. Nothing in it formats a date and nothing in it reads a clock, so the
    only way the bytes could move is if something did."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux", status="wip", did="went")),
    ))
    first = services.aggregate_html(team, boss, W32)

    for tz, locale in (("UTC", "C"), ("America/New_York", "fr_FR.UTF-8"), ("Pacific/Kiritimati", "de_DE.UTF-8")):
        monkeypatch.setenv("TZ", tz)
        monkeypatch.setenv("LC_ALL", locale)
        weekfs.rmtree_quiet(team.data_dir / "cache" / "aggregate")
        assert services.aggregate_html(team, boss, W32) == first, (tz, locale)


# --- who is on the page, and who is not ------------------------------------------------------------------


def test_a_deactivated_account_keeps_its_weeks_on_the_page(team, boss, ctx, data_dir):
    """Facts do not retire. The account cannot sign in; the week it filed is still the team's week."""
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("lsio-driver", task("H1", "a", status="wip")),
    ))
    services.deactivate_user(ctx, boss, "hoa")
    m = model(team, boss)

    assert groups(m)["lsio-driver"] == ["hoa", WHO]
    assert one_row(m, "lsio-driver", "hoa")["is_active"] is False
    assert m["footer"]["filed"] == ["hoa", WHO]


def test_a_missing_week_is_two_lists_and_never_one(team, boss, ctx, conn):
    """A deactivated account with no file is not a person who has not filed. Two facts, two lists,
    and nothing can average them together."""
    services.deactivate_user(ctx, boss, "hoa")
    m = model(team, boss)

    assert m["footer"]["not_filed_active"] == ["boss"]
    assert m["footer"]["not_filed_deactivated"] == ["hoa"]
    assert [r["never_filed"] for r in m["not_filed_active"]] == [True]
    assert [r["display_name"] for r in m["not_filed_deactivated"]] == ["Hoa"]


def test_a_file_no_account_owns_is_counted_and_shown_nowhere(team, boss, data_dir):
    """Nothing knows whose week it is, and guessing an owner out of a filename that does not carry
    one is the same guess this page refuses to make about a heading. The dashboard names them."""
    put(data_dir, f"ghost-{W32}.md", week("ghost", domain("secret", task("G1", "a", status="wip"))))
    put(data_dir, "notes.md", "# not a week file at all\n")
    m = model(team, boss)

    assert m["footer"]["stray_files"] == 2
    assert "secret" not in groups(m)
    assert json.dumps(m).count("ghost") == 0


def test_the_default_week_is_the_newest_one_that_has_started(team, boss, data_dir, fake_now):
    """A week nobody has reached yet is not a default view. Asked for explicitly it is a fine
    answer; arrived at by opening the page it would be an empty screen every time."""
    put(data_dir, f"hoa-2026-W40.md", week("hoa", domain("hoa-work", task("H1", "a"))))
    assert model(team, boss)["target"] == W32
    assert "2026-W40" in model(team, boss)["available_isos"]

    fake_now("2026-10-07T09:00:00")  # 2026-W41
    assert model(team, boss)["target"] == "2026-W40"


def test_when_every_week_on_record_is_in_the_future_the_newest_of_them_is_shown(
    ctx, boss, manager, reporter, data_dir, fake_now
):
    """Only reachable with imported files. A page about a week with no files at all would be less
    use than one with them, so the fallback shows what there is."""
    fake_now("2026-08-05T09:00:00")
    put(data_dir, f"{WHO}-2026-W40.md", week("nora", domain("a", task("T9", "x"))))
    put(data_dir, f"{WHO}-2026-W41.md", week("nora", domain("a", task("T9", "x"))))
    assert services.aggregate_model(ctx, boss)["target"] == "2026-W41"


def test_with_no_files_at_all_the_page_is_this_week_and_everybody_is_missing(
    ctx, boss, manager, reporter, colleague, fake_now
):
    fake_now("2026-08-05T09:00:00")
    m = services.aggregate_model(ctx, boss)

    assert m["target"] == W32
    assert m["available_isos"] == []
    assert m["domains"] == []
    assert m["footer"]["not_filed_active"] == ["boss", "hoa", WHO]
    assert all(r["never_filed"] for r in m["not_filed_active"])


# --- the door ---------------------------------------------------------------------------------------------


def test_only_a_manager_may_ask(team, nora, boss):
    for call in (services.aggregate_model, services.aggregate_html):
        with pytest.raises(errors.WrError) as caught:
            call(team, nora)
        assert caught.value.code == "not_a_manager"
        assert caught.value.http_status == 403
    assert services.aggregate_model(team, boss)["target"] == W32


def test_the_page_and_the_json_are_refused_the_same_way_through_http(client, conn, reporter, seeded_dir):
    from .conftest import signed_in, sign_in_web
    api = signed_in(client, conn, reporter)
    assert api.get("/api/aggregate").status_code == 403
    assert api.get("/api/aggregate").json()["error"] == "not_a_manager"

    api.headers.pop("Authorization")
    sign_in_web(api, conn, reporter)
    page = api.get("/aggregate", headers=BROWSER)
    assert page.status_code == 403
    assert "who is not a manager" in shown(page)


# --- the cache ---------------------------------------------------------------------------------------------


def cached_names(ctx: services.Ctx) -> list[str]:
    return sorted(p.name for p in (ctx.data_dir / "cache" / "aggregate").iterdir())


def cache_key(ctx: services.Ctx) -> str:
    """What this body is a function of, besides the week: `weeks/`, the accounts, and the
    template it is rendered with.

    Spelled out here rather than imported from `services`, so that a change to any of the three
    has to be made twice — once in the server and once in what a test expects the server to do.
    """
    template = Path(services.__file__).resolve().parent / "templates" / "_aggregate_body.html"
    return (
        f"{weekfs.manifest(ctx.data_dir)[:16]}-{aggregate.accounts_digest(ctx)[:16]}"
        f"-{weekfs.sha256_bytes(template.read_bytes())[:8]}"
    )


def test_the_body_is_cached_by_the_week_and_the_state_of_weeks(team, boss, data_dir):
    first = services.aggregate_html(team, boss, W32)
    assert len(cached_names(team)) == 1
    key = cached_names(team)[0]
    assert key.startswith(f"{W32}-") and key.endswith(".html")
    assert key == f"{W32}-{cache_key(team)}.html"

    assert services.aggregate_html(team, boss, W32) == first, "a second read is the same bytes"
    assert cached_names(team) == [key], "and wrote nothing new"

    services.aggregate_html(team, boss, W31)
    assert len(cached_names(team)) == 2, "another week is another entry, not a replacement"


def test_a_write_invalidates_it_and_the_stale_entry_for_that_week_is_pruned(team, boss, data_dir):
    before = services.aggregate_html(team, boss, W32)
    services.aggregate_html(team, boss, W31)
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("lsio-driver", task("H1", "new work", status="wip")),
    ))

    after = services.aggregate_html(team, boss, W32)
    assert after != before
    assert b"new work" in after
    names = cached_names(team)
    assert len([n for n in names if n.startswith(f"{W32}-")]) == 1, "the stale one is gone"
    assert len([n for n in names if n.startswith(f"{W31}-")]) == 1, "another week's is untouched"


def test_the_cached_body_carries_nothing_about_the_person_reading_it(team, boss, conn, data_dir):
    """The whole reason the bar is not in it. A cache keyed by the week and by `weeks/` must not
    hold a name or a session's CSRF token, or the second manager gets the first one's."""
    body = services.aggregate_html(team, boss, W32).decode("utf-8")
    tokens = [str(r["csrf"]) for r in conn.execute("SELECT csrf FROM sessions").fetchall()]

    assert "csrf" not in body
    assert "/logout" not in body
    assert '<header class="bar">' not in body
    for token in tokens:
        assert token not in body


# --- the page a manager actually reads --------------------------------------------------------------------


def test_the_page_is_the_bar_and_the_cached_body(boss_web: TestClient, data_dir):
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux", status="waiting")),
    ))
    page = boss_web.get("/aggregate")
    text = shown(page)

    assert page.status_code == 200
    assert '<header class="bar">' in text, "the bar is drawn per request, around the cached body"
    assert f'value="{boss_web.wr_csrf}"' in page.text, "and it carries THIS session's token"
    assert "<h1>2026-W32 — the team by domain</h1>" in text
    assert "`waiting` (not a status this tool reads)" in text
    assert "differ only in case, spacing or punctuation" in text


def test_a_week_file_cannot_put_markup_on_the_page(boss_web: TestClient, data_dir):
    """The body is spliced into the page with `|safe`, so this is the assertion that keeps that
    honest: everything in the body came out of a week file through an autoescaping template, and a
    heading, a title or a `did` line is TEXT wherever it ends up."""
    put(data_dir, f"hoa-{W32}.md", (
        f"# hoa — {W32}\n\n## <script>alert(1)</script>\n\n"
        "### [H1] a <b>bold</b> task\n- status: wip\n- did: <img src=x onerror=alert(2)>\n"
    ))
    page = boss_web.get("/aggregate").text

    assert "<script>alert(1)</script>" not in page
    assert "<h2>&lt;script&gt;alert(1)&lt;/script&gt;</h2>" in page
    assert "<b>bold</b>" not in page
    assert "&lt;img src=x onerror=alert(2)&gt;" in page
    # And it is the same text a reader sees, so nothing was dropped on the way through.
    assert "<script>alert(1)</script>" in shown(boss_web.get("/aggregate"))


def test_the_week_picker_is_a_plain_get_form_that_navigates(boss_web: TestClient, data_dir):
    put(data_dir, f"hoa-{W31}.md", week(
        f"hoa — {W31}", domain("hoa-work", task("H1", "a", status="wip")),
    ))
    page = shown(boss_web.get("/aggregate"))
    assert '<form class="row" method="get" action="/aggregate">' in page
    assert '<option value="2026-W31">2026-W31</option>' in page
    assert '<option value="2026-W32" selected>2026-W32</option>' in page

    other = shown(boss_web.get("/aggregate", params={"week": W31}))
    assert "<h1>2026-W31 — the team by domain</h1>" in other
    assert '<option value="2026-W31" selected>2026-W31</option>' in other
    assert "[H1] a" in other


def test_a_week_nobody_filed_is_a_page_and_not_a_refusal(boss_web: TestClient):
    page = boss_web.get("/aggregate", params={"week": "2026-W20"})
    assert page.status_code == 200
    text = shown(page)
    assert "Who has no file for 2026-W20" in text
    assert '<option value="2026-W20" selected>2026-W20 — no files</option>' in text


def test_a_week_that_does_not_exist_is_refused_in_week_pys_own_words(boss_web: TestClient):
    page = boss_web.get("/aggregate", params={"week": "2025-W53"}, headers=BROWSER)
    assert page.status_code == 422
    assert "Invalid week: 53" in shown(page)


def test_the_json_mirrors_the_page(boss_api: TestClient, boss_web: TestClient, data_dir):
    put(data_dir, f"hoa-{W32}.md", week(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux", status="waiting")),
    ))
    body = boss_api.get("/api/aggregate").json()
    page = shown(boss_web.get("/aggregate"))

    assert body["target"] == W32
    assert [g["domain"] for g in body["domains"]] == ["ci", "LSIO Driver", "lsio-driver", "zephyr-port"]
    for sentence in body["near_duplicates"]:
        assert flat(sentence) in flat(page)
    for group in body["domains"]:
        assert f"<h2>{group['domain']}</h2>" in page


def test_the_json_takes_the_same_week_parameter(boss_api: TestClient):
    assert boss_api.get("/api/aggregate", params={"week": W29}).json()["target"] == W29
    assert boss_api.get("/api/aggregate", params={"week": "nonsense"}).status_code == 422


# --- the helper this page leans on -------------------------------------------------------------------------


def test_the_sequence_helper_is_the_render_pipelines_own(team):
    """`weekmod.sequence` is the first half of `_assemble`, factored out rather than rewritten. If
    the two ever disagree, this page and the owner's page disagree about somebody's week."""
    seq = team.week.sequence(WHO)
    assert [w.iso for w in seq] == [W28, W29, W31, W32]
    assert [w.title for w in seq] == [W28, W29, W31, W32], "no duplicates, so no disambiguation"
    assert team.week.render_bundle(WHO)["weeks"] == len([w for w in seq if not w.error])
