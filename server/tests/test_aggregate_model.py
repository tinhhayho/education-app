"""The aggregate model, asked the questions the page cannot ask itself.

`test_aggregate.py` holds the shape of this page. This module holds the model underneath it, and
everything in it is one of two questions.

  * **Is the key the heading?** Not the slug, not a casefold of it, not a tidied version. `week.py`
    keys a domain by `_slug`, which lowercases and collapses everything that is not a letter or a
    digit — so `LSIO Driver`, `lsio-driver` and `lsio  driver` are one key inside a Week and three
    different strings on this page. Grouping by the slug would merge two people's domains on the
    strength of a spelling rule and produce a group indistinguishable from a real one, which is
    law 2 broken where nobody would ever see it. So: two spellings, two groups, one finding, and
    the finding merges nothing.
  * **Is every sentence somebody else's?** The change sentences are `diff_pair`'s, the status
    phrase is `_say_status`'s, the ledger findings are `parse_week`'s, and the week titles are
    `cmd_report`'s. This module recomputes several of them from `mod` directly and asserts string
    equality, because a paraphrase is a second answer to a question that already had one.

The week files are crafted through `weekfs.atomic_write`, the call every accepted byte goes
through, using the same four helpers `test_aggregate.py` writes them with — imported rather than
copied, so there is one spelling of "a week file" in this suite and not five.
"""
from __future__ import annotations

import json
from typing import Any

from server import auth, services

from .conftest import WHO

from .test_aggregate import domain, put, task
from .test_aggregate import week as week_file

W29, W30, W31, W32 = "2026-W29", "2026-W30", "2026-W31", "2026-W32"


# --- reading the model ----------------------------------------------------------------------------


def model(ctx: services.Ctx, boss, iso: str | None = None) -> dict:
    return services.aggregate_model(ctx, boss, iso)


def groups(m: dict) -> dict[str, list[str]]:
    """heading -> who is under it. The whole question this page answers, in one dict."""
    return {g["domain"]: [p["who"] for p in g["people"]] for g in m["domains"]}


def rows_for(m: dict, heading: str, who: str) -> list[dict]:
    """Every entry this person has under this heading — two when two files claim one week."""
    return [
        p for g in m["domains"] if g["domain"] == heading for p in g["people"] if p["who"] == who
    ]


def one_row(m: dict, heading: str, who: str) -> dict:
    found = rows_for(m, heading, who)
    assert len(found) == 1, f"{who} appears {len(found)} times under {heading!r}"
    return found[0]


def entries(m: dict, who: str) -> list[dict]:
    return [p for p in m["people"] if p["who"] == who]


def person(m: dict, who: str) -> dict:
    found = entries(m, who)
    assert len(found) == 1, f"{who} has {len(found)} entries in `people`"
    return found[0]


def parsed(ctx: services.Ctx, who: str) -> dict[str, Any]:
    """This person's weeks, keyed by ISO, exactly as the render pipeline reads them."""
    return {w.iso: w for w in ctx.week.sequence(who) if not w.error}


def leaves(obj: Any, path: tuple = ()) -> list[tuple[tuple, Any]]:
    """Every scalar in the document, with the path it sits at. The model is walked rather than
    spot-checked wherever the thing being prevented is somebody adding a field later."""
    if isinstance(obj, dict):
        return [pair for k, v in obj.items() for pair in leaves(v, path + (k,))]
    if isinstance(obj, list):
        return [pair for i, v in enumerate(obj) for pair in leaves(v, path + (i,))]
    return [(path, obj)]


def moved_under(mod: Any, a: Any, b: Any, heading: str) -> list[str]:
    """`diff_pair(a, b)`, filtered to one heading — worked out here from scratch.

    A task's sentence belongs to the domain it is in on week B; when the task is not on week B at
    all, which is what `gone` means, it belongs to the domain it was in on week A, under the
    heading as it was typed THERE. A second opinion on `aggregate._attribute`, deliberately written
    out rather than imported: asking the same function twice proves nothing about it.

    No rename is handled, because every test that uses this is built so there is not one — a
    renamed domain is its own test below.
    """
    out: list[str] = []
    for change in mod.diff_pair(a, b):
        if change.key and change.key[0] in ("t", "t?"):
            here = b.tasks.get(change.key)
            name = b.name(here.domain) if here is not None else None
            if name is None:
                there = a.tasks.get(change.key)
                name = a.name(there.domain) if there is not None else None
            if name == heading:
                out.append(change.text)
        elif change.kind == "domain" and change.where == heading:
            out.append(change.text)
    return out


# --- the key is the heading, exactly as it was typed -------------------------------------------------


def test_two_people_who_typed_the_same_heading_are_one_group(team, boss, conn, data_dir):
    """Byte for byte the same string is the same domain, and that is the only thing that is."""
    auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("Radio Stack", task("H1", "ranging", status="wip", did="paired it")),
    ))
    put(data_dir, f"moc-{W32}.md", week_file(
        f"moc — {W32}", domain("Radio Stack", task("M1", "power table", status="review", did="sent")),
    ))
    m = model(team, boss)

    assert groups(m)["Radio Stack"] == ["hoa", "moc"], "one group, both of them, by username"
    assert m["near_duplicates"] == [], "one spelling collides with nothing"
    assert [t["id_or_none"] for t in one_row(m, "Radio Stack", "hoa")["tasks"]] == ["H1"]
    assert [t["id_or_none"] for t in one_row(m, "Radio Stack", "moc")["tasks"]] == ["M1"]


def test_one_capital_letter_makes_a_second_group(team, boss, data_dir):
    """`Zephyr-Port` and `zephyr-port` are one key inside week.py and two groups here. Nothing is
    folded together and nothing is folded apart: the two rows keep their own tasks."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("Zephyr-Port", task("H1", "console UART", status="wip", did="wired")),
    ))
    m = model(team, boss)

    assert team.mod._slug("Zephyr-Port") == team.mod._slug("zephyr-port")
    assert groups(m)["Zephyr-Port"] == ["hoa"]
    assert groups(m)["zephyr-port"] == [WHO]
    assert [t["id_or_none"] for t in one_row(m, "Zephyr-Port", "hoa")["tasks"]] == ["H1"]
    assert [t["id_or_none"] for t in one_row(m, "zephyr-port", WHO)["tasks"]] == ["T3"]


def test_the_finding_for_two_spellings_is_exactly_this_sentence(team, boss, data_dir):
    """Word for word, because it is the one sentence on this page that this page wrote. It names
    both spellings, names who typed each, says nothing was merged, and says where the decision
    belongs — next week's files, written by the people whose weeks they are."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux", status="wip", did="regenerated")),
    ))
    m = model(team, boss)

    assert m["near_duplicates"] == [
        '"LSIO Driver" (hoa) and "lsio-driver" (nora) differ only in case, spacing or punctuation. '
        "They are grouped separately; if they are the same domain, align the spelling in next "
        "week's files."
    ]
    assert m["footer"]["near_dup"] == 1


def test_the_finding_for_three_spellings_is_still_one_sentence(team, boss, conn, data_dir):
    """Five spellings would be one sentence too. Each is quoted with everybody who wrote it, in an
    order that is total — casefold first so the near-identical ones sit together, then the raw
    string, so the sentence is the same on every machine."""
    auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "a", status="wip")),
    ))
    put(data_dir, f"moc-{W32}.md", week_file(
        f"moc — {W32}", domain("lsio  driver", task("M1", "b", status="wip")),
    ))
    m = model(team, boss)

    assert m["near_duplicates"] == [
        '"lsio  driver" (moc), "LSIO Driver" (hoa) and "lsio-driver" (nora) differ only in case, '
        "spacing or punctuation. They are grouped separately; if they are the same domain, align "
        "the spelling in next week's files."
    ]
    assert groups(m)["lsio  driver"] == ["moc"]
    assert groups(m)["LSIO Driver"] == ["hoa"]
    assert groups(m)["lsio-driver"] == [WHO]


def test_two_headings_that_collide_only_through_punctuation_are_two_groups(team, boss, conn, data_dir):
    """`SPI + DMA` and `spi dma` share not one character of punctuation and slug identically —
    `_slug` turns every run of non-alphanumerics into one dash. This is the collision that looks
    least like one to a reader, and it is the one a slug-keyed page would merge in silence."""
    auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("SPI + DMA", task("H1", "descriptor ring", status="wip", did="ran")),
    ))
    put(data_dir, f"moc-{W32}.md", week_file(
        f"moc — {W32}", domain("spi dma", task("M1", "erratum 3.14", status="review", did="sent")),
    ))
    m = model(team, boss)

    assert team.mod._slug("SPI + DMA") == team.mod._slug("spi dma") == "spi-dma"
    assert groups(m)["SPI + DMA"] == ["hoa"]
    assert groups(m)["spi dma"] == ["moc"]
    assert m["near_duplicates"] == [
        '"SPI + DMA" (hoa) and "spi dma" (moc) differ only in case, spacing or punctuation. They '
        "are grouped separately; if they are the same domain, align the spelling in next week's "
        "files."
    ]


def test_the_slug_is_not_a_key_anywhere_in_the_document(team, boss, data_dir):
    """The strongest form of the rule: a slug of a heading that is not also the heading appears
    NOWHERE in the model. Searched over the serialised document rather than over `domains`,
    because a slug leaking into any other field would be the same wrong answer somewhere quieter."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("Boot ROM (v2)", task("H1", "signing", status="wip", did="read the spec")),
        domain("SPI + DMA", task("H2", "ring", status="wip", did="ran it")),
    ))
    m = model(team, boss)
    body = json.dumps(m, ensure_ascii=False)

    assert groups(m)["Boot ROM (v2)"] == ["hoa"]
    assert groups(m)["SPI + DMA"] == ["hoa"]
    for heading in ("Boot ROM (v2)", "SPI + DMA"):
        slug = team.mod._slug(heading)
        assert slug != heading, "if these ever match, this test is asserting nothing"
        assert slug not in body, f"{slug!r} — the slug of {heading!r} — is in the model"


# --- what one task says ----------------------------------------------------------------------------


def test_a_word_outside_the_status_set_is_carried_through_and_named_as_one(team, boss, data_dir):
    """Law 2 and law 3, in three rows of one file. A known word, a word this tool does not read,
    and a blank are three answers; `status_said` is week.py's own phrase for each of them and not a
    second wording kept on this page."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("hoa-work",
               task("H1", "known", status="wip", did="x"),
               task("H2", "not a word here", status="waiting on Hoa", did="x"),
               task("H3", "nobody said", status="", did="x")),
    ))
    tasks = one_row(model(team, boss), "hoa-work", "hoa")["tasks"]

    assert [t["status_verbatim"] for t in tasks] == ["wip", "waiting on Hoa", ""]
    assert [t["status_known"] for t in tasks] == [True, False, False]
    assert [t["status_said"] for t in tasks] == [
        "`wip` (in progress)",
        "`waiting on hoa` (not a status this tool reads)",
        "blank (nobody said)",
    ]
    for t in tasks:
        assert t["status_said"] == team.mod._say_status(t["status_verbatim"].lower()), (
            "week.py's phrase, asked of week.py"
        )


def test_did_holds_three_different_answers_and_they_stay_three(team, boss, data_dir):
    """Law 5, from ONE file so that nothing about the three depends on which week they are in.
    Blank is nobody wrote it down, a dash is I deliberately did not touch it, prose is what
    happened — and all three dashes week.py reads are dashes."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("hoa-work",
               task("H1", "empty field", status="wip", did=""),
               task("H2", "no field at all", status="wip"),
               task("H3", "hyphen", status="wip", did="-"),
               task("H4", "en dash", status="wip", did="–"),
               task("H5", "em dash", status="wip", did="—"),
               task("H6", "prose", status="wip", did="rewrote the ring")),
    ))
    tasks = one_row(model(team, boss), "hoa-work", "hoa")["tasks"]

    assert [t["did_kind"] for t in tasks] == [
        "blank", "blank", "dash", "dash", "dash", "prose",
    ]
    assert [t["did_text"] for t in tasks] == ["", "", "-", "–", "—", "rewrote the ring"]
    assert tuple(team.mod.DASHES) == ("-", "–", "—"), "the three the tool reads, and no others"


def test_effort_keeps_a_blank_a_dash_and_a_number_apart(team, boss, data_dir):
    """Law 5 again, and law 6 in the same file: nobody wrote it down, not tracked that way, and
    this many days are three answers. Verbatim, including the shape week.py's own `effort_of`
    parses — nothing here reads a number out of it, so nothing here can round one."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("hoa-work",
               task("H1", "blank", status="wip", did="x", effort=""),
               task("H2", "no field", status="wip", did="x"),
               task("H3", "dash", status="wip", did="x", effort="-"),
               task("H4", "a number", status="wip", did="x", effort="2"),
               task("H5", "a range", status="wip", did="x", effort="1-2 (guess)")),
    ))
    tasks = one_row(model(team, boss), "hoa-work", "hoa")["tasks"]

    assert [t["effort_verbatim"] for t in tasks] == ["", "", "-", "2", "1-2 (guess)"]
    assert tasks[0]["effort_verbatim"] != tasks[2]["effort_verbatim"], "blank is not a dash"


def test_no_number_in_the_model_was_worked_out_from_an_effort(team, boss, conn, data_dir):
    """Law 6. Two people type 2 and 3 under one heading; 5 is nowhere in this document, and neither
    is any other number that is not a count of files, people or findings.

    Every numeric leaf is walked and its path checked, rather than one place being looked at,
    because what is being prevented is a total appearing later in a corner nobody reads.
    """
    auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("Radio Stack", task("H1", "a", status="wip", did="x", effort="2")),
    ))
    put(data_dir, f"moc-{W32}.md", week_file(
        f"moc — {W32}", domain("Radio Stack", task("M1", "b", status="wip", did="y", effort="3")),
    ))
    m = model(team, boss)

    numbers = [
        (path, value) for path, value in leaves(m)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    assert {path[-1] for path, _v in numbers} == {
        # A line in a file, and four counts of files and findings. Not one of them is a measure of
        # anybody's week.
        "line", "unreadable", "dup_iso", "near_dup", "stray_files",
    }
    counted = [value for path, value in numbers if path[-1] != "line"]
    assert 5 not in counted, f"2 + 3 is not a fact about this team: {counted}"
    assert '"5"' not in json.dumps(m), "and it is not a string either"

    # `line` is the only number that is not a count, and it is a fact about the FILE: where the
    # task heading sits in it. Checked against the bytes so that everything else in `numbers` can
    # be read as a count and nothing can hide a measurement in there.
    lines = (data_dir / "weeks" / f"hoa-{W32}.md").read_text(encoding="utf-8").splitlines()
    at = one_row(m, "Radio Stack", "hoa")["tasks"][0]["line"]
    assert lines[at - 1] == "### [H1] a"
    assert [t["effort_verbatim"] for t in one_row(m, "Radio Stack", "hoa")["tasks"]] == ["2"]
    assert [t["effort_verbatim"] for t in one_row(m, "Radio Stack", "moc")["tasks"]] == ["3"]


def test_no_field_anywhere_in_the_model_is_named_like_a_verdict(team, boss, data_dir):
    """The names as well as the values. A key called `total`, `score` or `days` would be a place
    for one of those to arrive next, and this page has nowhere to put one."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("hoa-work", task("H1", "a", status="blocked", did="x", effort="2")),
    ))
    keys = {str(path[-1]) for path, _v in leaves(model(team, boss)) if isinstance(path[-1], str)}

    for word in ("total", "sum", "avg", "average", "score", "rank", "percent", "days",
                 "late", "overdue", "behind", "risk"):
        assert not [k for k in keys if word in k], f"a key contains {word!r}: {sorted(keys)}"


# --- every sentence about movement is week.py's --------------------------------------------------------


def test_the_moved_list_is_diff_pairs_own_sentences_filtered_to_the_domain(team, boss, data_dir):
    """String equality against a filter written out by hand above, over a week with a status
    change, a cleared plan, a task that vanished, a task that arrived, and two domains — so that
    the filtering is doing work and the equality is not two empty lists."""
    put(data_dir, f"hoa-{W31}.md", week_file(
        f"hoa — {W31}",
        domain("alpha",
               task("H1", "ring buffer", status="wip", did="rewrote it", next="bisect the hang"),
               task("H2", "pinmux", status="review", did="sent !214")),
        domain("beta", task("H3", "docs", status="wip", did="outlined", next="write it")),
    ))
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("alpha",
               task("H1", "ring buffer", status="done", did="merged", next=""),
               task("H4", "i2c", status="next")),
        domain("beta", task("H3", "docs", status="wip", did="wrote it", next="write it")),
    ))
    m = model(team, boss)
    weeks = parsed(team, "hoa")
    a, b = weeks[W31], weeks[W32]

    alpha = one_row(m, "alpha", "hoa")["moved"]
    beta = one_row(m, "beta", "hoa")["moved"]
    assert alpha == moved_under(team.mod, a, b, "alpha")
    assert beta == moved_under(team.mod, a, b, "beta")
    assert len(alpha) >= 4 and len(beta) == 1, (alpha, beta)

    # And nothing was dropped on the way in or said twice: every sentence `diff_pair` produced is
    # on this page exactly once, under a domain or with the person.
    said = sorted(c.text for c in team.mod.diff_pair(a, b))
    on_page = sorted(alpha + beta + person(m, "hoa")["ledger_changes"])
    assert on_page == said


def test_a_task_that_left_the_board_is_filed_under_last_weeks_heading(team, boss, data_dir):
    """Law 4, and the attribution that makes it readable. `[H1]` is not on this week at all, so
    the only heading it has is the one it was typed under LAST week — and that heading has no
    tasks this week, so a page that attributed through this week would have dropped the sentence
    on the floor."""
    put(data_dir, f"hoa-{W31}.md", week_file(
        f"hoa — {W31}",
        domain("Beta Work", task("H1", "erratum sweep", status="wip", did="started")),
        domain("alpha", task("H2", "ring", status="wip", did="ran it")),
    ))
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("alpha", task("H2", "ring", status="wip", did="ran it again")),
    ))
    m = model(team, boss)
    row = one_row(m, "Beta Work", "hoa")

    assert row["tasks"] == [], "the heading is on the page for what left it, not for what is on it"
    assert row["moved"] == [
        "domain `Beta Work` is not on this week's report",
        "[H1] erratum sweep left the board with no outcome recorded — it was `wip` last week and "
        "it is not on this one. Deleting a task is not the same as finishing it.",
    ]
    weeks = parsed(team, "hoa")
    assert row["moved"] == moved_under(team.mod, weeks[W31], weeks[W32], "Beta Work")


def test_a_renamed_domain_says_the_one_sentence_under_both_names(team, boss, data_dir):
    """week.py calls it a rename only on total evidence — one domain left, one arrived, the same
    tasks moved across whole — and says so once. A reader standing on either heading has to be
    told where the other half of it went, so the one sentence is filed under both."""
    put(data_dir, f"hoa-{W31}.md", week_file(
        f"hoa — {W31}",
        domain("Old Name",
               task("H1", "a", status="wip", did="x"),
               task("H2", "b", status="wip", did="y")),
    ))
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("new name",
               task("H1", "a", status="wip", did="x2"),
               task("H2", "b", status="wip", did="y2")),
    ))
    m = model(team, boss)
    sentence = (
        "domain `Old Name` is now called `new name` — every one of its 2 tasks moved across together"
    )

    assert sentence in one_row(m, "Old Name", "hoa")["moved"]
    assert sentence in one_row(m, "new name", "hoa")["moved"]
    assert [c.text for c in team.mod.diff_pair(*[parsed(team, "hoa")[i] for i in (W31, W32)])
            if c.kind == "domain"] == [sentence], "one sentence, said once by week.py"
    assert one_row(m, "Old Name", "hoa")["tasks"] == [], "the old heading has no tasks this week"
    assert [t["id_or_none"] for t in one_row(m, "new name", "hoa")["tasks"]] == ["H1", "H2"]


# --- the question ledger ----------------------------------------------------------------------------


def test_a_question_about_a_task_id_is_filed_under_that_tasks_domain(team, boss, data_dir):
    """`Ask.about` is resolved by week.py into ("task", the id); the domain comes from the task on
    the same form. Nothing here re-reads the `about` line."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("alpha", task("H1", "ring", status="wip", did="x")),
        domain("beta", task("H2", "docs", status="wip", did="y")),
        "## questions\n\n### [Q1] who owns the table?\n- about: H2\n- answer:\n",
    ))
    m = model(team, boss)

    assert one_row(m, "alpha", "hoa")["questions"] == []
    assert one_row(m, "beta", "hoa")["questions"] == [{
        "id_or_text": "Q1",
        "text": "who owns the table?",
        "answer": "",
        "open": True,
        "raw_about": "H2",
    }]


def test_a_question_about_a_domain_name_is_filed_there_and_an_answer_closes_it(team, boss, data_dir):
    """`open` is "there is no answer written down" and nothing cleverer — not overdue, not stale."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("Radio Stack", task("H1", "ranging", status="wip", did="x")),
        "## questions\n\n"
        "### [Q1] which board?\n- about: Radio Stack\n- answer: the v2\n\n"
        "### [Q2] and the antenna?\n- about: radio stack\n- answer:\n",
    ))
    asked = one_row(model(team, boss), "Radio Stack", "hoa")["questions"]

    # Both resolve through week.py's slug, and both land under the heading as it was typed.
    assert [q["id_or_text"] for q in asked] == ["Q1", "Q2"]
    assert [q["open"] for q in asked] == [False, True]
    assert [q["answer"] for q in asked] == ["the v2", ""]


def test_a_dash_about_is_the_whole_report_and_a_blank_one_is_nobody_saying(team, boss, data_dir):
    """The three answers again, in the ledger. A dash is somebody looking and deciding it belongs
    to no domain; a blank is nobody saying anything, and it is never read as the dash. The sentence
    that explains the blank is week.py's own, out of `w.items`, and is not written here."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("alpha", task("H1", "ring", status="wip", did="x")),
        "## questions\n\n"
        "### [Q1] about the report\n- about: -\n- answer:\n\n"
        "### [Q2] nobody said\n- about:\n- answer:\n\n"
        "### [Q3] names nothing on this form\n- about: no-such-thing\n- answer:\n",
    ))
    m = model(team, boss)
    hoa = person(m, "hoa")

    assert one_row(m, "alpha", "hoa")["questions"] == [], "none of the three is about a domain"
    assert [q["id_or_text"] for q in hoa["whole_report_questions"]] == ["Q1"]
    assert [q["id_or_text"] for q in hoa["unscoped_questions"]] == ["Q2"]
    assert [q["id_or_text"] for q in hoa["unplaced_questions"]] == ["Q3"]
    assert hoa["unscoped_questions"][0]["raw_about"] == "", "the blank is carried, not filled in"
    assert hoa["ledger_findings"] == [
        "question `Q2` has an empty `about` — nobody said what it is about. Name the domains or "
        "task ids it touches, separated by `+`, or write `-` if it belongs to none of them.",
        "question `Q3` says it is about `no-such-thing`, which is not a domain or a task id on "
        "this form.",
    ]
    weeks = parsed(team, "hoa")
    assert hoa["ledger_findings"] == [
        i.text for i in weeks[W32].items if i.kind == "ledger"
    ], "week.py's wording, out of week.py"


# --- a first week, and a week with two files -----------------------------------------------------------


def test_a_first_week_is_compared_with_nothing_and_all_of_it_is_new(team, boss, data_dir):
    """`EMPTY_WEEK` anchors a first week here exactly as it does on the owner's own page: every
    task appeared, nothing left, and `compared_with` is None rather than a week that was invented
    to have something to compare with."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("Radio Stack",
               task("H1", "ranging", status="wip", did="paired it"),
               task("H2", "power table", status="next")),
    ))
    m = model(team, boss)
    row = one_row(m, "Radio Stack", "hoa")

    assert row["compared_with"] is None
    assert person(m, "hoa")["compared_with"] is None
    assert row["moved"] == [
        "[H1] ranging appeared under `Radio Stack`",
        "[H1] ranging: paired it",
        "[H2] power table appeared under `Radio Stack`",
    ]
    week = parsed(team, "hoa")[W32]
    assert row["moved"] == [c.text for c in team.mod.diff_pair(team.mod.EMPTY_WEEK, week)]
    kinds = {c.kind for c in team.mod.diff_pair(team.mod.EMPTY_WEEK, week)}
    assert kinds == {"new", "worked"}, "nothing left a board that did not exist"


def test_two_files_claiming_one_week_are_two_entries_wearing_week_pys_titles(team, boss, data_dir):
    """Law 7: nothing is deleted to make room, and this page does not pick. Both files are read,
    both are shown, and the title on each is `cmd_report`'s own disambiguation — so the entry a
    manager reads here is named the same thing as the entry on the owner's page."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("alpha", task("H1", "from the md", status="wip", did="x")),
    ))
    put(data_dir, f"hoa-{W32}.txt", week_file(
        f"hoa — {W32}", domain("alpha", task("H2", "from the txt", status="wip", did="y")),
    ))
    m = model(team, boss)
    rows = rows_for(m, "alpha", "hoa")

    assert [r["title"] for r in rows] == [f"{W32} · hoa-{W32}.md", f"{W32} · hoa-{W32}.txt"]
    assert [r["title"] for r in rows] == [w.title for w in team.week.sequence("hoa")]
    assert [r["filename"] for r in rows] == [f"hoa-{W32}.md", f"hoa-{W32}.txt"]
    assert [r["iso"] for r in rows] == [W32, W32]
    assert [[t["id_or_none"] for t in r["tasks"]] for r in rows] == [["H1"], ["H2"]]
    assert [p["title"] for p in entries(m, "hoa")] == [r["title"] for r in rows]
    assert m["footer"]["dup_iso"] == 1
    assert m["footer"]["filed"].count("hoa") == 1, "one person, however many files they have"

    # The second file is paired with the first, here and on their own page, so the sentences are
    # the same sentences — including the one nobody enjoys reading.
    assert [r["compared_with"] for r in rows] == [None, W32]
    assert any("left the board with no outcome recorded" in s for s in rows[1]["moved"])
