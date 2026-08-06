"""The page a manager actually reads: what is on it, in what order, and what is never on it.

`test_aggregate_model.py` settles the facts. This settles the presentation of them, and it is not
decoration — three of the things below are laws with a rendering:

  * **The finding comes first.** Two headings that differ only in case or spacing are two groups,
    and the block naming them sits above every group, because a reader who scrolls past it will
    read the second group as somebody else's domain. When there is no collision the block is not
    there at all — an empty findings box trains people to ignore a full one.
  * **A blank effort is TBD and is added to nothing** (law 6). The count of TBDs on the page is
    checked against the model, so the page cannot show fewer of them than there are.
  * **Nothing on this page judges anybody.** No "late", no "behind", no score, no threshold. The
    only occurrences of any of those words are the two sentences that say the page does not do it,
    and they are asserted present as well as alone — a denial that quietly disappeared would leave
    this test passing and the page saying nothing.

The door is here too: this is one week of everybody's work, so a reporter is refused with the
sentence `errors.py` wrote and a stranger is sent to sign in.
"""
from __future__ import annotations

import re

from fastapi.testclient import TestClient

from server import errors

from .conftest import BROWSER, WHO, flat, refusal_on, shown, sign_in_web, signed_in

from .test_aggregate import domain, put, task
from .test_aggregate import week as week_file

W31, W32 = "2026-W31", "2026-W32"

OPTION_RE = re.compile(r'<option value="([^"]+)"( selected)?>([^<]*)</option>')
SECTION_RE = re.compile(r'<section class="dom">\s*<h2>(.*?)</h2>(.*?)</section>', re.S)
ROW_RE = re.compile(r"<tr>(.*?)</tr>", re.S)
ID_RE = re.compile(r'<span class="mono">\[([^\]]+)\]</span>')
CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)

# The two sentences on this page that contain a word from the list below. Both are denials — the
# page saying it does not do the thing — and they are the ONLY places any of those words may
# appear. Quoted whole so that a rewrite of either one fails here and is looked at.
DENIALS = (
    "Facts from the files and nothing else: no totals across people, no scores, and no judgement "
    "about anybody's week.",
    "There is no file for 2026-W32 under these names. That is what it says and all it says: the "
    "week may still be open, and nothing here is late.",
)

# Words that would make this page a report card. `at risk`, `on track` and `behind` are the ones a
# dashboard grows on its own; the rest are what somebody would add on the way to a colour.
VERDICTS = (
    r"\blate\b", r"\boverdue\b", r"\bbehind\b", r"\bscores?\b", r"\bstalled\b", r"\bslipping\b",
    r"\bat risk\b", r"\bon track\b", r"\bunderperform", r"\bblame\b", r"\bfailing\b",
    r"\bshould have\b", r"\bnot enough\b", r"\btoo few\b", r"\bpercent\b", r"\btotal\b",
)


def options_on(page: str) -> list[tuple[str, bool, str]]:
    """Every `<option>` in the week picker, in the order a reader sees them."""
    return [(value, bool(sel), label) for value, sel, label in OPTION_RE.findall(page)]


def sections_on(page: str) -> dict[str, str]:
    """heading -> the whole of the group drawn under it, so a task can be asked which group it is
    in rather than merely whether it is on the page somewhere."""
    return dict(SECTION_RE.findall(page))


def task_rows(page: str) -> dict[str, str]:
    """task id -> the `<tr>` it is drawn in. The id and the title are two lines apart in the
    markup, so a row has to be found by the id and read whole rather than sliced out by hand."""
    rows = {}
    for row in ROW_RE.findall(page):
        found = ID_RE.search(row)
        if found is not None:
            rows[found.group(1)] = row
    return rows


def cells(row: str) -> dict[str, str]:
    """One task row, by column name. The header says task, status, did, blocked, effort, and a
    test that sliced the row by hand would pass while the page put an answer in the wrong one."""
    found = [cell.strip() for cell in CELL_RE.findall(row)]
    assert len(found) == 5, f"a task row has five cells, this one has {len(found)}"
    return dict(zip(("task", "status", "did", "blocked", "effort"), found, strict=True))


def model_of(client: TestClient) -> dict:
    """The same page as JSON, from the same session — one model, asked for twice."""
    return client.get("/api/aggregate").json()


# --- the finding block ------------------------------------------------------------------------------


def test_there_is_no_findings_block_when_there_is_nothing_to_find(boss_web: TestClient):
    """An empty box that is always there is a box nobody reads."""
    page = boss_web.get("/aggregate")

    assert page.status_code == 200
    assert 'id="near-duplicates"' not in page.text
    assert "differ only in case" not in shown(page)
    assert model_of(boss_web)["near_duplicates"] == []


def test_the_findings_block_is_above_every_domain_on_the_page(boss_web: TestClient, data_dir):
    """Above the groups, because it is about the groups: a reader who meets `LSIO Driver` before
    being told `lsio-driver` exists has already read it as somebody else's domain."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "pinmux", status="wip", did="regenerated")),
    ))
    page = boss_web.get("/aggregate").text
    text = shown(boss_web.get("/aggregate"))

    heading = page.index("<h1>")
    finding = page.index('id="near-duplicates"')
    first_group = page.index('<section class="dom">')
    assert heading < finding < first_group

    for sentence in model_of(boss_web)["near_duplicates"]:
        assert flat(sentence) in flat(text)
    assert "Nothing was merged." in flat(text), "and the page says so in as many words"

    # And nothing was: the two spellings are two sections, each holding the tasks of the person who
    # typed it. A page that named both headings and put everybody's work under one of them would
    # have merged them where it counts.
    groups = sections_on(text)
    assert "LSIO Driver" in groups and "lsio-driver" in groups
    assert "[H1]" in groups["LSIO Driver"] and "[T1]" not in groups["LSIO Driver"]
    assert "[T1]" in groups["lsio-driver"] and "[H1]" not in groups["lsio-driver"]
    assert "hoa" in groups["LSIO Driver"] and WHO not in groups["LSIO Driver"]


# --- the week picker ----------------------------------------------------------------------------------


def test_the_picker_lists_every_week_newest_first_with_the_target_selected(
    boss_web: TestClient, data_dir
):
    """Newest first because the newest is what a manager wants nine times out of ten, and the
    order is the model's `available_isos` reversed — which is ordered by the Monday of each week
    and never by the string."""
    put(data_dir, f"hoa-{W31}.md", week_file(
        f"hoa — {W31}", domain("hoa-work", task("H1", "a", status="wip", did="x")),
    ))
    m = model_of(boss_web)
    shown_options = options_on(shown(boss_web.get("/aggregate")))

    assert [value for value, _sel, _label in shown_options] == list(reversed(m["available_isos"]))
    assert [value for value, sel, _label in shown_options if sel] == [m["target"]]
    assert [label for _v, _s, label in shown_options] == list(reversed(m["available_isos"])), (
        "each option is named for the week it selects and nothing else"
    )


def test_a_week_nobody_filed_is_offered_as_itself_and_says_so(boss_web: TestClient):
    """The target is always in the picker, even when it is in no file — otherwise the box a
    manager just used would show somebody else's week back to them."""
    page = shown(boss_web.get("/aggregate", params={"week": "2026-W20"}))

    assert options_on(page)[0] == ("2026-W20", True, "2026-W20 — no files")
    assert "<h1>2026-W20 — the team by domain</h1>" in page
    assert '<form class="row" method="get" action="/aggregate">' in page


def test_the_picker_navigates_and_the_page_changes_with_it(boss_web: TestClient, data_dir):
    put(data_dir, f"hoa-{W31}.md", week_file(
        f"hoa — {W31}", domain("hoa-work", task("H1", "from last week", status="wip", did="x")),
    ))
    page = shown(boss_web.get("/aggregate", params={"week": W31}))

    assert "<h1>2026-W31 — the team by domain</h1>" in page
    assert ("2026-W31", True, "2026-W31") in options_on(page)
    assert ("2026-W32", False, "2026-W32") in options_on(page)
    assert "[H1] from last week" in page


# --- the three answers, on the page --------------------------------------------------------------------


def test_a_blank_effort_is_TBD_and_there_is_one_of_them_per_blank(boss_web: TestClient, data_dir):
    """Law 6 rendered. TBD is what a blank looks like; it is not a zero, it is not a guess, and the
    count on the page is the count in the model, so no blank can be quietly dropped."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("hoa-work",
               task("H1", "nobody wrote it down", status="wip", did="x", effort=""),
               task("H2", "not tracked that way", status="wip", did="x", effort="-"),
               task("H3", "two days", status="wip", did="x", effort="2")),
    ))
    page = shown(boss_web.get("/aggregate"))
    m = model_of(boss_web)
    blanks = [
        t for g in m["domains"] for p in g["people"] for t in p["tasks"] if t["effort_verbatim"] == ""
    ]
    rows = task_rows(page)

    assert len(blanks) >= 3, "nora's weeks carry some too, and every one of them has to show"
    assert page.count('<span class="tbd">TBD</span>') == len(blanks)
    assert cells(rows["H1"])["effort"] == '<span class="tbd">TBD</span>'
    assert cells(rows["H2"])["effort"] == "-", "a dash is what somebody typed, not a missing number"
    assert cells(rows["H3"])["effort"] == "2"
    assert "TBD" not in rows["H2"] and "TBD" not in rows["H3"]


def test_did_reads_as_three_different_answers_on_the_page(boss_web: TestClient, data_dir):
    """Law 5 rendered. Blank says nobody wrote it down, a dash says somebody decided not to touch
    it, and prose is what happened. Three cells, three sentences, and none of them is empty."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("hoa-work",
               task("H1", "blank", status="wip", effort="1"),
               task("H2", "dash", status="wip", did="-", effort="1"),
               task("H3", "prose", status="wip", did="rewrote the ring", effort="1")),
    ))
    rows = task_rows(shown(boss_web.get("/aggregate")))
    said = {tid: cells(row)["did"] for tid, row in rows.items() if tid in ("H1", "H2", "H3")}

    assert said == {
        "H1": '<span class="quiet">nothing written down for this week</span>',
        "H2": '<span class="quiet">deliberately not touched this week</span>',
        "H3": "rewrote the ring",
    }
    assert len(set(said.values())) == 3, "three answers, three cells, no two of them alike"
    # The em dash the empty `blocked` cell carries is that column's, and it never stands in for a
    # `did` nobody wrote: an empty-looking cell is what law 5 exists to prevent.
    assert cells(rows["H1"])["blocked"] == '<span class="quiet">—</span>'


# --- nothing on this page judges anybody -----------------------------------------------------------------


def test_no_word_on_this_page_is_a_verdict_about_anybody(boss_web: TestClient, data_dir):
    """The whole served document — bar, body, footer — with the two denial sentences taken out
    first. Both denials are asserted present, so this cannot pass by them having been deleted."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}",
        domain("LSIO Driver", task("H1", "pinmux", status="blocked", did="", effort="")),
    ))
    text = flat(shown(boss_web.get("/aggregate")))

    for denial in DENIALS:
        assert denial in text, f"the page stopped saying: {denial}"
        text = text.replace(denial, " ")
    for pattern in VERDICTS:
        found = re.findall(pattern + r".{0,80}", text, re.I)
        assert not found, f"{pattern} on the aggregate page: {found}"


def test_a_person_with_no_file_is_listed_without_a_word_about_it(boss_web: TestClient):
    """"There is no file" is the whole of what the page is allowed to say about a missing week.
    The paragraph under the list says the week may still be open, and that is where it stops."""
    text = flat(shown(boss_web.get("/aggregate")))

    assert "Who has no file for 2026-W32" in text
    assert "the week may still be open, and nothing here is late." in text
    assert "hoa" in text and "Hoa" in text


def test_the_footer_counts_files_and_never_measures_a_week(boss_web: TestClient, data_dir):
    """Every number under "What this page is counted from" is a count of files, people or
    findings, and the page says out loud that it carries no timestamp — law 10, in prose."""
    put(data_dir, f"hoa-{W32}.md", week_file(
        f"hoa — {W32}", domain("LSIO Driver", task("H1", "a", status="wip", did="x")),
    ))
    text = flat(shown(boss_web.get("/aggregate")))
    m = model_of(boss_web)

    for label, value in (
        ("week", m["footer"]["target"]),
        ("filed", len(m["footer"]["filed"])),
        ("no file, active", len(m["footer"]["not_filed_active"])),
        ("unreadable files", m["footer"]["unreadable"]),
        ("near-duplicate headings", m["footer"]["near_dup"]),
        ("files no account owns", m["footer"]["stray_files"]),
        ("weeks on record", len(m["footer"]["available_isos"])),
    ):
        assert f"<li>{label} <b>{value}</b></li>" in text, label
    assert "Built from the week files as they stand" in text
    assert "there is no timestamp on this page" in text


# --- the door ---------------------------------------------------------------------------------------------


def test_a_reporter_is_refused_with_the_sentence_errors_py_wrote(
    client: TestClient, conn, reporter, seeded_dir
):
    """One week of everybody's work is a manager's view, so the refusal names the jobs that are a
    manager's rather than saying no. Word for word what `errors.not_a_manager` says."""
    sign_in_web(client, conn, reporter)
    page = client.get("/aggregate", headers=BROWSER)

    assert page.status_code == 403
    assert refusal_on(page) == errors.not_a_manager(WHO).text
    assert refusal_on(page) == (
        "You are signed in as nora, who is not a manager. Creating users, granting access and "
        "reopening a week are a manager's job."
    )
    assert "the team by domain" not in shown(page), "and none of the page came with the refusal"


def test_a_reporter_is_refused_the_json_the_same_way(client: TestClient, conn, reporter, seeded_dir):
    api = signed_in(client, conn, reporter)
    body = api.get("/api/aggregate")

    assert body.status_code == 403
    assert body.json()["error"] == "not_a_manager"
    assert body.json()["message"] == errors.not_a_manager(WHO).text


def test_a_stranger_is_sent_to_sign_in(client: TestClient, seeded_dir):
    """Not a 403: nobody said who they are yet, so the answer is the sign-in page and not a
    sentence about what managers do."""
    response = client.get("/aggregate", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_the_aggregate_link_is_on_the_managers_bar(boss_web: TestClient):
    """Reachable, and reachable from where a manager lands. The dashboard and this page are the
    two ways of reading one folder — one person at a time, or one week across everybody."""
    dashboard = boss_web.get("/dashboard").text
    bar = dashboard[dashboard.index('<header class="bar">'):dashboard.index("</header>")]

    assert '<a class="btn" href="/aggregate">Aggregate</a>' in bar
    assert boss_web.get("/aggregate").status_code == 200
    on_page = boss_web.get("/aggregate").text
    assert '<a class="btn on" href="/aggregate">Aggregate</a>' in on_page, "and it lights up"


def test_a_reporter_is_never_shown_the_link(web: TestClient):
    """Absent, not disabled. A button that refuses when pressed is a worse answer than no button."""
    assert 'href="/aggregate"' not in web.get("/me").text
