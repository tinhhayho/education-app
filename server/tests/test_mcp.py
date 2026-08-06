"""The MCP surface: the same weeks and the same rules, through a different door.

Every test here goes over the wire — `POST /mcp`, JSON-RPC, the real transport — rather than
calling the tool functions directly. Half of what this phase is are things that only exist on the
wire: the bearer check happens in ASGI middleware before the transport parses anything, the session
manager has to have been started by the application's lifespan, and a refusal has to arrive as a
tool error carrying `[code] text` and not as an exception.

`allowed_hosts` is overridden for the whole module because `TestClient` sends `Host: testserver`,
and the transport's DNS-rebinding protection refuses a Host it was not told about. That refusal is
tested too — it is the one an agent on the LAN hits first when nobody set the list.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import weekfs
from server.config import Config
from server.mcp import content as texts
from server.mcp.resources import RESOURCE_URIS, SAMPLE_ISO
from server.mcp.tools import TOOL_NAMES

from .conftest import TIMEZONE, WEDNESDAY_W32, signed_in
from .mcpwire import ACCEPT, call, config_for, ok, read_resource, refused, rpc  # noqa: F401


@pytest.fixture
def cfg(scratch: Path) -> Config:
    """The module's Config: the shared one plus the Host `TestClient` actually sends.

    Overrides the fixture in conftest.py for this file only. Without it every request in here
    would be answered 421 by the transport, correctly, and no test would reach a tool.
    """
    return config_for(scratch)


@pytest.fixture
def agent(client: TestClient, conn, reporter, colleague, seeded_dir, fake_now) -> TestClient:
    """`nora`, holding a bearer token — the only door this surface has.

    `hoa` exists too and has nothing filed, because "you may not read that person" and "there is no
    such person" are two different refusals and a test that only had one name cannot tell them
    apart.
    """
    fake_now(WEDNESDAY_W32)
    return signed_in(client, conn, reporter)


@pytest.fixture
def boss_agent(client: TestClient, conn, manager, reporter, colleague, seeded_dir, fake_now):
    """The manager, holding a token. Reads everybody; still writes only their own report."""
    fake_now(WEDNESDAY_W32)
    return signed_in(client, conn, manager)


# --- the door -------------------------------------------------------------------------------------


def test_no_token_is_401_before_the_transport_sees_anything(client, seeded_dir, fake_now):
    """The refusal is errors.py's, and it names both doors. Nothing is parsed and no tool runs."""
    fake_now(WEDNESDAY_W32)
    response = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": ACCEPT},
    )
    assert response.status_code == 401
    body = response.json()
    assert body["error"] == "not_authenticated"
    assert "Authorization: Bearer" in body["message"]
    assert response.headers["www-authenticate"] == "Bearer"


def test_a_bad_token_is_401_and_says_the_same_thing(client, conn, reporter, seeded_dir, fake_now):
    """A revoked, mistyped or invented token are one answer. See auth.lookup_token."""
    fake_now(WEDNESDAY_W32)
    client.headers["Authorization"] = "Bearer wr_0000000000000000000000000000000000000000000000"
    response = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "whoami", "arguments": {}}},
        headers={"Accept": ACCEPT},
    )
    assert response.status_code == 401
    assert response.json()["error"] == "not_authenticated"


def test_the_401_is_the_same_BYTES_as_the_api_doors(client, seeded_dir, fake_now):
    """One sentence, one encoding. Compared as bytes, because `.json()` cannot see the difference.

    This door writes its own body — it answers before the transport, so there is no `JSONResponse`
    doing it — and `json.dumps` escapes non-ASCII by default while Starlette's does not. Parse both
    and they are equal; put them on the wire and one says `\\u2014` where the other says an em dash.
    That escape is not cosmetic here: the stdio bridge quotes this body into the error it hands an
    agent, verbatim and unparsed, so it is what somebody with a bad token gets read back to them.
    """
    fake_now(WEDNESDAY_W32)
    headers = {"Authorization": "Bearer wr_000000000000000000000000000000000000000000000"}
    mcp = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**headers, "Accept": ACCEPT},
    )
    api = client.get("/api/me", headers=headers)

    assert mcp.status_code == api.status_code == 401
    assert mcp.json() == api.json()
    said = json.loads(mcp.content)["message"].encode("utf-8")
    assert said in mcp.content, "the sentence goes out as UTF-8, not as \\uXXXX escapes"
    assert said in api.content
    assert b"\\u" not in mcp.content


def test_a_host_that_is_not_on_the_list_is_refused_by_the_transport(agent):
    """DNS-rebinding protection, which is why `allowed_hosts` exists. 421, and no tool runs."""
    response = agent.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": ACCEPT, "Host": "somebody-elses-name.example"},
    )
    assert response.status_code == 421


def test_a_session_cookie_does_not_open_this_door(client, conn, reporter, seeded_dir, fake_now):
    """Ambient authority stops at `/mcp`: the credential has to be the one the caller chose."""
    from .conftest import sign_in_web

    fake_now(WEDNESDAY_W32)
    sign_in_web(client, conn, reporter)
    client.headers.pop("Authorization", None)
    response = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": ACCEPT},
    )
    assert response.status_code == 401


# --- what is registered ---------------------------------------------------------------------------


def test_initialize_names_the_server_and_carries_the_instructions(agent):
    result = rpc(agent, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "tests", "version": "1"},
    })["result"]
    assert result["serverInfo"]["name"] == "weekly-report"
    assert "saving is filing" in result["instructions"]
    assert "wr://laws" in result["instructions"]


def test_the_wire_lists_exactly_the_fourteen_tools(agent):
    names = [t["name"] for t in rpc(agent, "tools/list")["result"]["tools"]]
    assert names == list(TOOL_NAMES)
    assert len(names) == 14


def test_there_is_no_submit_tool_and_no_admin_tool(agent):
    """Two absences that are the design, not an omission. See `whoami`'s capabilities."""
    names = {t["name"] for t in rpc(agent, "tools/list")["result"]["tools"]}
    assert not [n for n in names if "submit" in n or "file_it" in n]
    assert not [n for n in names if "admin" in n or "reopen" in n or "relock" in n]
    assert not [n for n in names if "user" in n and n != "list_visible_users"]
    assert not [n for n in names if "grant" in n or "token" in n]


def test_every_tool_describes_itself(agent):
    """A tool with no description is a tool an assistant has to guess at."""
    for tool in rpc(agent, "tools/list")["result"]["tools"]:
        assert tool["description"].strip(), tool["name"]
        assert tool["inputSchema"]["type"] == "object"


def test_write_draft_carries_the_law_in_its_own_description(agent):
    """The one tool that changes a record says the first two laws where they will be read."""
    tools = {t["name"]: t["description"] for t in rpc(agent, "tools/list")["result"]["tools"]}
    said = tools["write_draft"]
    assert "NEVER carry a `did` or an `effort` line from one week into another" in said
    assert "SAVING IS FILING" in said


# --- who you are ----------------------------------------------------------------------------------


def test_whoami_says_the_week_the_lock_and_the_doctrine(agent):
    me = ok(agent, "whoami")
    assert me["who"] == "nora"
    assert me["role"] == "reporter"
    assert me["current_iso"] == "2026-W32"
    assert me["week_span"] == "2026-08-03 .. 2026-08-09"
    assert me["locks_at"].startswith("2026-08-10T00:00:00")
    assert me["timezone"] == TIMEZONE
    assert me["have_weeks"] is True
    assert me["can_read"] == ["nora"]
    assert me["capabilities"] == texts.CAPABILITIES
    assert "There is no submit tool" in me["capabilities"]


def test_a_manager_reads_everybody_and_the_relation_says_why(boss_agent):
    users = ok(boss_agent, "list_visible_users")["users"]
    by_who = {u["who"]: u["relation"] for u in users}
    assert by_who == {"boss": "self", "hoa": "manager-all", "nora": "manager-all"}


def test_get_started_differs_on_somebodys_first_day(agent, client, conn, manager):
    from server import auth as server_auth

    with_weeks = ok(agent, "get_started")
    assert with_weeks["have_weeks"] is True
    assert "start_week()" in with_weeks["next_steps"][0]
    assert with_weeks["manual_resource"] == "wr://manual"

    newcomer = server_auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    second = TestClient(client.app)
    signed_in(second, conn, newcomer)
    fresh = ok(second, "get_started")
    assert fresh["have_weeks"] is False
    assert "sample=true" in fresh["next_steps"][0]


# --- reading --------------------------------------------------------------------------------------


def test_read_draft_hands_back_the_file_and_the_revision_that_saves_it(agent, seeded_dir):
    draft = ok(agent, "read_draft")
    on_disk = (seeded_dir / "weeks" / "nora-2026-W32.md").read_bytes()
    assert draft["content"] == on_disk.decode("utf-8")
    assert draft["revision"] == weekfs.sha256_bytes(on_disk)
    assert draft["state"] == "open"
    assert draft["carries"] == []
    assert draft["readable"] is True


def test_read_week_is_permission_gated_and_says_so_in_errors_words(agent):
    said = refused(agent, "read_week", iso="2026-W28", who="hoa")
    assert said.startswith("[permission_denied] You are signed in as nora.")


def test_a_name_that_is_not_an_account_is_a_different_refusal(agent):
    """`unknown_who` and `permission_denied` are two facts and are never blurred into one."""
    said = refused(agent, "read_week", iso="2026-W28", who="nobody")
    assert said.startswith('[unknown_who] No user named "nobody".')


def test_a_manager_can_read_somebody_elses_week(boss_agent, seeded_dir):
    week = ok(boss_agent, "read_week", iso="2026-W28", who="nora")
    assert week["who"] == "nora"
    assert week["content"] == (seeded_dir / "weeks" / "nora-2026-W28.md").read_text("utf-8")


def test_list_weeks_carries_week_pys_own_notes_and_gaps(agent):
    """The fixture history has a hole at 2026-W30, and week.py's sentence about it comes through."""
    listed = ok(agent, "list_weeks")
    assert [w["iso"] for w in listed["weeks"]] == [
        "2026-W28", "2026-W29", "2026-W31", "2026-W32"
    ]
    assert listed["current_week"] == "2026-W32"
    assert [w["state"] for w in listed["weeks"]] == ["locked", "locked", "locked", "open"]
    assert listed["notes"] == []
    assert len(listed["gaps"]) == 1 and "2026-W30" in listed["gaps"][0]


def test_a_week_that_does_not_exist_and_a_week_nobody_wrote_are_different_refusals(agent):
    assert refused(agent, "read_draft", iso="2025-W53").startswith("[bad_iso] ")
    assert refused(agent, "read_draft", iso="2026-W53").startswith("[no_file] ")


# --- searching ------------------------------------------------------------------------------------


def test_search_is_literal_and_never_a_pattern(agent):
    """`.` is a dot. A search that quietly compiled a regex would answer a different question."""
    assert ok(agent, "search_weeks", query="pinmux")["matches"]
    assert ok(agent, "search_weeks", query="p.nmux")["matches"] == []


def test_search_reports_the_whole_line_verbatim_with_its_number(agent, seeded_dir):
    found = ok(agent, "search_weeks", query="pinmux")
    first = found["matches"][0]
    lines = (seeded_dir / "weeks" / first["filename"]).read_text("utf-8").splitlines()
    assert lines[first["line_no"] - 1] == first["line"]
    assert found["searched"] == ["nora"]
    assert found["truncated"] is False


def test_search_is_case_insensitive_unless_asked(agent):
    assert ok(agent, "search_weeks", query="PINMUX")["matches"]
    assert ok(agent, "search_weeks", query="PINMUX", case_sensitive=True)["matches"] == []


def test_search_caps_and_says_that_it_capped(agent):
    everything = ok(agent, "search_weeks", query="")
    assert len(everything["matches"]) == everything["cap"] == 200
    assert everything["truncated"] is True


def test_a_file_that_will_not_decode_is_named_and_not_skipped(agent, seeded_dir):
    """The one wrong answer for a search is a silent "no" about a file it could not read."""
    weekfs.atomic_write(
        seeded_dir, Path("weeks") / "nora-2026-W27.md",
        "# nora\n\n## radio\n\n### [T1] caf\xe9 pinmux\n".encode("latin-1"),
    )
    found = ok(agent, "search_weeks", query="pinmux")
    assert [u["filename"] for u in found["unsearchable"]] == ["nora-2026-W27.md"]
    assert "is not UTF-8 text (byte" in found["unsearchable"][0]["error"]
    assert all(m["filename"] != "nora-2026-W27.md" for m in found["matches"])


def test_reading_a_file_that_will_not_decode_says_so(agent, seeded_dir):
    """Otherwise an assistant hands the lossy text back and this server repairs somebody's file."""
    weekfs.atomic_write(
        seeded_dir, Path("weeks") / "nora-2026-W27.md",
        "# nora\n\n## radio\n\n### [T1] caf\xe9\n".encode("latin-1"),
    )
    week = ok(agent, "read_week", iso="2026-W27")
    assert week["readable"] is False
    assert "is not UTF-8 text (byte" in week["unreadable"]
    # A whole sentence, not week.py's fragment: the file is named at the front of it, and this
    # server's half — the one that stops the lossy text being handed back — is on the end.
    assert week["unreadable"].startswith("nora-2026-W27.md is not UTF-8 text (byte")
    assert week["unreadable"].endswith(
        "Nothing here will save over it: what the editor shows is what could be decoded, not what "
        "is in the file."
    )
    assert "�" in week["content"]


# --- the lifecycle --------------------------------------------------------------------------------


def test_start_week_on_a_week_that_exists_is_a_normal_answer_carrying_the_draft(agent, seeded_dir):
    """week.py's refusal to overwrite, answered as the fact it is: here is the draft, carry on."""
    started = ok(agent, "start_week")
    assert started["created"] is False
    assert started["filename"] == "nora-2026-W32.md"
    assert started["tool_output"].startswith("weeks/nora-2026-W32.md already exists.")
    assert started["hint"] == (
        "That file IS this week's draft — read it and continue; do not make room."
    )
    assert started["content"] == (seeded_dir / "weeks" / "nora-2026-W32.md").read_text("utf-8")
    assert started["revision"] == ok(agent, "read_draft")["revision"]


def test_start_week_writes_the_form_when_there_is_none(client, conn, manager, seeded_dir, fake_now):
    from server import auth as server_auth

    fake_now(WEDNESDAY_W32)
    newcomer = server_auth.create_user(conn, "moc", "moc-password", display_name="Moc")
    agent = signed_in(client, conn, newcomer)
    started = ok(agent, "start_week", sample=True)
    assert started["created"] is True
    assert started["filename"] == "moc-2026-W32.md"
    assert "T1" in started["content"] and "SPI driver" in started["content"]
    assert (seeded_dir / "weeks" / "moc-2026-W32.md").exists()


def test_a_past_week_and_a_future_week_are_refused_in_errors_words(agent):
    assert refused(
        agent, "write_draft", content="x", if_match="new", iso="2026-W28"
    ).startswith("[locked] 2026-W28 is locked:")
    assert refused(
        agent, "write_draft", content="x", if_match="new", iso="2026-W40"
    ).startswith("[future_week] 2026-W40 has not started")


def test_a_stale_revision_is_refused_with_the_exact_bracketed_sentence(agent):
    current = ok(agent, "read_draft")["revision"]
    said = refused(agent, "write_draft", content="anything", if_match="0" * 64)
    assert said.startswith("[revision_mismatch] Your draft is based on revision " + "0" * 64)
    assert current in said
    assert "Nothing was written." in said


def test_what_is_sent_is_what_is_stored_bom_crlf_bullets_and_odd_spellings(agent, seeded_dir):
    """The bytes are the record. A textarea cannot give a BOM back; this door can, so it must."""
    text = (
        "﻿> manual\r\n\r\n# nora - 2026-W32 (2026-08-03 .. 2026-08-09)\r\n\r\n"
        "## lsio-driver\r\n\r\n### [T9] a task\r\n- Status: WIP\r\n"
        "- did: three things\r\n  - one\r\n  - two\r\n- next : keep going\r\n- effort: -\r\n"
    )
    before = ok(agent, "read_draft")["revision"]
    saved = ok(agent, "write_draft", content=text, if_match=before)
    assert saved["unchanged"] is False
    stored = (seeded_dir / "weeks" / "nora-2026-W32.md").read_bytes()
    assert stored == text.encode("utf-8")
    assert saved["revision"] == weekfs.sha256_bytes(stored)

    back = ok(agent, "read_draft")
    assert back["carries"] == ["bom", "crlf"]
    # The BOM is the one thing the decoded text cannot carry, which is what `carries` is for.
    assert "﻿" + back["content"] == stored.decode("utf-8")
    assert "  - one\r\n" in back["content"]
    assert "- Status: WIP" in back["content"]
    assert "- next : keep going" in back["content"]


def test_a_save_reports_and_never_blocks(agent):
    """Warnings inform. A draft that dropped three tasks is saved, and said out loud."""
    before = ok(agent, "read_draft")["revision"]
    saved = ok(agent, "write_draft", content="# nora\n\n## lsio-driver\n", if_match=before)
    assert saved["unchanged"] is False
    assert saved["warnings"], "dropping the whole board is exactly what a warning is for"
    assert any("left this draft without an outcome recorded" in w for w in saved["warnings"])


def test_saving_the_same_bytes_again_is_a_write_that_changed_nothing(agent):
    draft = ok(agent, "read_draft")
    saved = ok(agent, "write_draft", content=draft["content"], if_match=draft["revision"])
    assert saved["unchanged"] is True
    assert saved["commit"] is None


# --- asking without writing -----------------------------------------------------------------------


def test_validate_draft_reads_the_saved_file_when_no_content_is_given(agent, seeded_dir):
    checked = ok(agent, "validate_draft")
    assert checked["checked"] == "saved file"
    assert checked["note"] == "week.py's own findings, verbatim; nothing was written."
    assert isinstance(checked["counts_by_kind"], dict)


def test_validate_draft_writes_nothing_at_all(agent, seeded_dir):
    """`fnished` is reported as a word this tool does not read, and bent onto nothing — law 2.

    The second task is what `silent` is for: `wip` with an empty `did` says nothing about the
    week. `fnished` does NOT raise it, because week.py only asks that of a task somebody claimed —
    which is week.py's judgement and not this server's to widen.
    """
    before = (seeded_dir / "weeks" / "nora-2026-W32.md").read_bytes()
    checked = ok(
        agent, "validate_draft",
        content=(
            "## d\n\n### [T1] x\n- status: fnished\n- did:\n"
            "\n### [T2] y\n- status: wip\n- did:\n"
        ),
    )
    assert checked["checked"] == "the text you sent"
    assert checked["counts_by_kind"] == {"badstatus": 1, "silent": 1, "noplan": 1}
    assert any("fnished" in f["text"] for f in checked["findings"])
    assert (seeded_dir / "weeks" / "nora-2026-W32.md").read_bytes() == before


def test_preview_gives_the_email_block_and_a_link_and_never_the_html(agent, cfg):
    shown = ok(agent, "preview")
    assert shown["html_url"] == f"{cfg.base_url}/report/nora"
    assert shown["plain_text"].startswith("weekly report — 2026-W32")
    assert "2026-W32" in shown["summary_line"]
    assert "<html" not in json.dumps(shown).lower()


def test_get_report_reads_somebody_else_when_it_may(boss_agent):
    report = ok(boss_agent, "get_report", who="nora")
    assert report["who"] == "nora"
    assert report["weeks"] == 4
    assert report["summary_line"].startswith("4 weeks (2026-W28 -> 2026-W32)")
    assert refused(boss_agent, "get_report", who="hoa").startswith("[no_weeks] ")


def test_get_form_manual_is_week_pys_own_text_for_this_person(agent):
    manual = ok(agent, "get_form_manual")
    assert manual["who"] == "nora" and manual["iso"] == "2026-W32"
    assert manual["manual"].startswith("> weekly report — YOUR work")
    assert "The next free id is" in manual["manual"]
    assert [s["word"] for s in manual["statuses"]] == [
        "next", "wip", "review", "blocked", "done", "dropped"
    ]
    assert manual["closed"] == ["done", "dropped"]
    assert manual["fields"]["never_carried_forward"] == ["did", "effort"]
    assert set(manual["three_answers"]) == {"did", "effort", "about"}


def test_get_current_week_counts_the_days_including_today(agent):
    week = ok(agent, "get_current_week")
    assert week["iso"] == "2026-W32"
    assert week["start"] == "2026-08-03" and week["end"] == "2026-08-09"
    assert week["today"] == "2026-08-05"
    # Wednesday, Thursday, Friday, Saturday, Sunday.
    assert week["days_until_lock"] == 5
    assert week["file_exists"] is True and week["state"] == "open"


# --- the documents --------------------------------------------------------------------------------


def test_the_resources_are_the_four_named_plus_one_template(agent):
    listed = [r["uri"] for r in rpc(agent, "resources/list")["result"]["resources"]]
    assert listed == list(RESOURCE_URIS)
    templates = [
        t["uriTemplate"] for t in rpc(agent, "resources/templates/list")["result"]["resourceTemplates"]
    ]
    assert templates == ["wr://playbooks/{name}"]


def test_the_laws_are_the_laws(agent):
    laws = read_resource(agent, "wr://laws")
    assert laws["mimeType"] == "text/markdown"
    assert laws["text"] == texts.LAWS
    assert "**Never carry `did` or `effort` forward.**" in laws["text"]
    assert "start_week()" in laws["text"], "the commands become tool names; the wording does not"
    assert "# Never" in laws["text"]


def test_the_manual_resource_is_the_template_and_says_where_the_filled_one_is(agent):
    manual = read_resource(agent, "wr://manual")["text"]
    assert "get_form_manual()" in manual.splitlines()[0]
    assert "{nextid}" in manual and "{invoke}" in manual


def test_the_sample_week_is_the_same_bytes_every_time(agent):
    once = read_resource(agent, "wr://sample-week")["text"]
    twice = read_resource(agent, "wr://sample-week")["text"]
    assert once == twice
    assert SAMPLE_ISO in once
    assert "[T1] SPI driver: DMA descriptor path" in once
    assert "The next free id is T1." in once


def test_the_status_vocabulary_is_json_and_comes_out_of_week_py(agent):
    vocab = read_resource(agent, "wr://status-vocabulary")
    assert vocab["mimeType"] == "application/json"
    payload = json.loads(vocab["text"])
    assert [s["word"] for s in payload["statuses"]] == [
        "next", "wip", "review", "blocked", "done", "dropped"
    ]
    assert payload["closed"] == ["done", "dropped"]
    assert payload["blank"] == texts.BLANK_RULE
    assert payload["unknown_word"] == texts.UNKNOWN_WORD_RULE


@pytest.mark.parametrize("name", ["friday", "catch-up", "read-back"])
def test_each_playbook_is_served_under_its_own_name(agent, name):
    assert read_resource(agent, f"wr://playbooks/{name}")["text"] == texts.PLAYBOOKS[name]


def test_a_playbook_that_does_not_exist_is_not_a_500(agent):
    answer = rpc(agent, "resources/read", {"uri": "wr://playbooks/monday"})
    assert answer["error"]["code"] == -32602
    assert "no playbook named 'monday'" in answer["error"]["message"]


def test_the_three_prompts_hand_back_the_playbooks(agent):
    names = [p["name"] for p in rpc(agent, "prompts/list")["result"]["prompts"]]
    assert names == ["friday", "start_my_week", "catch_up"]
    friday = rpc(agent, "prompts/get", {"name": "friday"})["result"]["messages"][0]
    assert friday["role"] == "user"
    assert friday["content"]["text"] == texts.FRIDAY
    mine = rpc(agent, "prompts/get", {"name": "start_my_week"})["result"]["messages"][0]
    assert mine["content"]["text"].startswith("# Start nora's week")


# --- the guest list -------------------------------------------------------------------------------
#
# `allowed_hosts` exists for exactly one thing — the DNS-rebinding protection on `/mcp` — so it is
# tested here rather than beside the settings nothing on this surface reads.


def test_the_derived_list_names_every_address_this_server_answers_on():
    cfg = Config(
        data_dir="/tmp/does-not-need-to-exist", bind="0.0.0.0", port=8383,
        base_url="http://192.168.1.10:8383",
    )
    assert cfg.allowed_hosts == [
        "0.0.0.0:8383", "0.0.0.0", "192.168.1.10:8383", "localhost:8383", "127.0.0.1:8383",
    ]


def test_a_proxied_base_url_gets_both_the_bare_host_and_the_port():
    """`Host: weekly.example` through a proxy on 443, and `weekly.example:8383` direct."""
    cfg = Config(data_dir="/tmp/does-not-need-to-exist", base_url="https://weekly.example")
    assert "weekly.example" in cfg.allowed_hosts
    assert "weekly.example:8383" in cfg.allowed_hosts


def test_the_derived_list_has_no_duplicates_when_bind_is_loopback():
    cfg = Config(data_dir="/tmp/does-not-need-to-exist")
    assert cfg.allowed_hosts == ["127.0.0.1:8383", "127.0.0.1", "localhost:8383"]
    assert len(set(cfg.allowed_hosts)) == len(cfg.allowed_hosts)


def test_a_list_written_by_hand_replaces_the_derived_one_entirely(scratch, monkeypatch):
    from server.config import load_config

    path = scratch / "config.toml"
    path.write_text(
        f'[server]\nallowed_hosts = ["weekly.lan", "weekly.lan:8383"]\n'
        f'[data]\ndir = "{scratch / "data"}"\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("WEEKLY_ALLOWED_HOSTS", raising=False)
    assert load_config(path).allowed_hosts == ["weekly.lan", "weekly.lan:8383"]


def test_the_environment_takes_a_comma_separated_list_and_wins(scratch, monkeypatch):
    from server.config import load_config

    path = scratch / "config.toml"
    path.write_text(
        f'[server]\nallowed_hosts = ["ignored.example"]\n[data]\ndir = "{scratch / "data"}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("WEEKLY_ALLOWED_HOSTS", " a.lan:8383 , b.lan , ")
    assert load_config(path).allowed_hosts == ["a.lan:8383", "b.lan"]


# --- the audit trail ------------------------------------------------------------------------------


def test_a_write_through_a_tool_is_audited_as_the_person_not_as_the_assistant(agent, conn):
    from server import audit

    before = ok(agent, "read_draft")["revision"]
    ok(agent, "write_draft", content="# nora\n\n## lsio-driver\n", if_match=before)
    row = conn.execute(
        "SELECT a.action, a.via, u.username FROM audit a JOIN users u ON u.id = a.actor_id "
        "ORDER BY a.id DESC LIMIT 1"
    ).fetchone()
    assert row["action"] == audit.DRAFT_WRITE
    assert row["username"] == "nora"
    assert row["via"] == audit.VIA_TOKEN
