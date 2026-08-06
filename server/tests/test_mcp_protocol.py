"""The wire before any tool runs: the handshake, the catalogue, and the two doors in front of both.

Everything in this file is about `POST /mcp` as a protocol endpoint rather than about weeks. An
assistant's first four messages are `initialize`, `notifications/initialized`, `tools/list` and
`resources/list`, and if any of them answers the wrong shape nothing after it happens at all — so
they are pinned here, on the real transport, with the real middleware in front of it.

The two doors are the reason this is a separate module from `test_mcp_tools.py`. A request to this
endpoint passes the transport's DNS-rebinding guard (Host, Origin, Content-Type) and then this
server's bearer middleware, and BOTH answer with an HTTP status and no JSON-RPC envelope — before
the body is parsed, before a session exists, before a tool is looked up. "No tool ran" is not a
turn of phrase here: it is asserted as no audit row, no changed byte in `weeks/`, and the same git
commit as before.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, LATEST_HANDSHAKE_VERSION

from server import gitstore, weekfs
from server.config import Config
from server.mcp import mcp_running
from server.mcp.app import INSTRUCTIONS
from server.mcp.prompts import PROMPT_NAMES
from server.mcp.resources import PLAYBOOK_TEMPLATE, RESOURCE_URIS
from server.mcp.tools import TOOL_NAMES

from .conftest import WEDNESDAY_W32, signed_in
from .mcpwire import ACCEPT, LAN_HOST, TEST_HOST, config_for, envelope, ok, post, rpc

# The version this server was written against, and the one an agent shipped last year still asks
# for. Both have to be answered with themselves — see the two tests below.
PINNED_VERSION = "2025-06-18"


@pytest.fixture
def cfg(scratch: Path) -> Config:
    """`testserver` because that is what TestClient sends, and one LAN name an operator listed.

    The LAN name is the case this setting exists for: an agent on a colleague's laptop connects to
    `http://weekly.lan:8383/mcp`, and out of the box the transport trusts localhost and nothing
    else.
    """
    return config_for(scratch, allowed_hosts=[TEST_HOST, LAN_HOST])


@pytest.fixture
def agent(client: TestClient, conn, reporter, colleague, seeded_dir, fake_now) -> TestClient:
    """`nora`, holding a bearer token — the only credential this door reads."""
    fake_now(WEDNESDAY_W32)
    return signed_in(client, conn, reporter)


def weeks_now(data_dir: Path) -> dict[str, str]:
    """Every file in `weeks/`, by name, with the hash of its bytes.

    The manifest a "nothing was written" assertion is made against. Names as well as contents,
    because a create that got as far as making a file and then failed would leave a name behind
    with nothing wrong with its bytes.
    """
    folder = Path(data_dir) / "weeks"
    return {p.name: weekfs.sha256_bytes(p.read_bytes()) for p in sorted(folder.iterdir())}


def audit_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0])


# --- the handshake --------------------------------------------------------------------------------


def test_the_handshake_names_this_server_and_says_what_it_is_for(agent):
    """`initialize` is the only message a client sends before it knows anything. It carries the
    name, the version and the paragraph an assistant reads before its first call."""
    result = rpc(agent, "initialize", {
        "protocolVersion": PINNED_VERSION, "capabilities": {},
        "clientInfo": {"name": "tests", "version": "1"},
    })["result"]
    assert result["serverInfo"]["name"] == "weekly-report"
    assert result["serverInfo"]["title"] == "Weekly report"
    assert result["instructions"] == INSTRUCTIONS
    # Three capabilities and no more: this surface has tools, documents and prompts, and does not
    # sample, subscribe or log at the client.
    assert set(result["capabilities"]) == {"experimental", "prompts", "resources", "tools"}


@pytest.mark.parametrize("asked", HANDSHAKE_PROTOCOL_VERSIONS)
def test_every_version_this_handshake_knows_is_echoed_back_unchanged(agent, asked):
    """Negotiation, across the whole range the SDK negotiates through `initialize`.

    An agent pinned to a two-year-old spec keeps working and is answered in its own version; one
    that speaks the newest of them is not talked down to. `2026-07-28` is deliberately not in this
    list: it is negotiated through a `_meta` envelope on the request rather than through the
    handshake, and nothing that connects to this server speaks it that way yet.
    """
    result = rpc(agent, "initialize", {
        "protocolVersion": asked, "capabilities": {},
        "clientInfo": {"name": "tests", "version": "1"},
    })["result"]
    assert result["protocolVersion"] == asked


def test_a_version_this_server_does_not_speak_is_never_echoed_back(agent):
    """The one answer that would be a lie. A client that asked for a version it invented is told
    the newest one this handshake really speaks, and can decide for itself whether that will do."""
    result = rpc(agent, "initialize", {
        "protocolVersion": "1999-01-01", "capabilities": {},
        "clientInfo": {"name": "tests", "version": "1"},
    })["result"]
    assert result["protocolVersion"] == LATEST_HANDSHAKE_VERSION
    assert result["serverInfo"]["name"] == "weekly-report"


def test_the_initialized_notification_is_accepted_and_says_nothing_back(agent):
    """202 with an empty body, which is what the stdio bridge swallows rather than printing.

    A notification has no id and therefore no answer. A server that replied to one would put a
    line on the bridge's stdout that no client is waiting for, and a client reading strict
    newline-delimited JSON would match it to the next request it made.
    """
    response = post(agent, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert response.status_code == 202
    assert response.content == b""


def test_a_method_that_does_not_exist_is_a_json_rpc_error_and_not_a_500(agent):
    answer = rpc(agent, "weeks/summarise_for_me")
    assert answer["error"]["code"] == -32601
    assert "Method not found" in answer["error"]["message"]


# --- the catalogue --------------------------------------------------------------------------------


def test_tools_list_is_exactly_the_fourteen_names_in_the_order_they_were_registered(agent):
    """The list an assistant reads once and then acts from. Order is the order in `tools.py`,
    which is the order they are meant to be read in: who you are, then the form, then reading,
    then the one tool that writes."""
    names = [t["name"] for t in rpc(agent, "tools/list")["result"]["tools"]]
    assert names == list(TOOL_NAMES)
    assert len(names) == 14


def test_resources_list_is_the_four_documents_and_one_template_over_three_playbooks(agent):
    """Seven documents, listed as four plus a template — which is what MCP has instead of listing
    `wr://playbooks/friday`, `…/catch-up` and `…/read-back` as three more entries.

    A client that wants the names finds them in the template's own description; a client that
    reads `wr://playbooks/{name}` gets whichever one it asks for. Both lists are checked against
    the modules' own tuples, and `mount_mcp` checks those against the SDK's registry at startup,
    so a resource that was renamed and not listed fails before a request rather than during one.
    """
    listed = [r["uri"] for r in rpc(agent, "resources/list")["result"]["resources"]]
    assert listed == list(RESOURCE_URIS)
    assert len(listed) == 4

    templates = rpc(agent, "resources/templates/list")["result"]["resourceTemplates"]
    assert [t["uriTemplate"] for t in templates] == [PLAYBOOK_TEMPLATE]
    for name in ("friday", "catch-up", "read-back"):
        assert name in templates[0]["description"]
        block = rpc(agent, "resources/read", {"uri": f"wr://playbooks/{name}"})
        assert block["result"]["contents"][0]["text"].strip()


def test_prompts_list_is_the_three_a_client_can_offer_by_name(agent):
    names = [p["name"] for p in rpc(agent, "prompts/list")["result"]["prompts"]]
    assert names == list(PROMPT_NAMES)
    assert len(names) == 3


# --- the bearer door ------------------------------------------------------------------------------


def test_a_bad_token_is_401_before_any_tool_runs_and_leaves_nothing_behind(
    client, conn, reporter, seeded_dir, fake_now, data_dir
):
    """The whole claim of putting the check in ASGI middleware, asserted as three facts.

    The request is a real `write_draft` with real arguments — the message that would change
    somebody's record if it got through. What must be true afterwards is that `weeks/` is byte for
    byte what it was, the audit table has not gained a row, and git is on the same commit.
    """
    fake_now(WEDNESDAY_W32)
    before_files = weeks_now(data_dir)
    before_rows = audit_count(conn)
    before_head = gitstore.head(data_dir)

    client.headers["Authorization"] = "Bearer wr_0000000000000000000000000000000000000000000000"
    response = post(client, envelope("tools/call", {
        "name": "write_draft",
        "arguments": {"content": "# nora\n", "if_match": "new", "iso": "2026-W32"},
    }))

    assert response.status_code == 401
    assert response.json()["error"] == "not_authenticated"
    assert response.headers["www-authenticate"] == "Bearer"
    assert weeks_now(data_dir) == before_files
    assert audit_count(conn) == before_rows
    assert gitstore.head(data_dir) == before_head


def test_a_token_that_was_revoked_stops_working_at_the_same_door(client, conn, reporter,
                                                                 seeded_dir, fake_now):
    """One implementation of "is this token still good" — `auth.lookup_token` — and this door
    goes through it like the API does."""
    from server import auth as server_auth

    fake_now(WEDNESDAY_W32)
    secret, token_id = server_auth.create_token(conn, int(reporter["id"]), "tests")
    client.headers["Authorization"] = f"Bearer {secret}"
    assert ok(client, "whoami")["who"] == "nora"

    server_auth.revoke_token(conn, token_id)
    assert post(client, envelope("tools/list")).status_code == 401


# --- the transport's own guard --------------------------------------------------------------------


def test_a_spoofed_host_is_refused_by_the_transport_and_nothing_runs(agent, conn, data_dir):
    """DNS rebinding: a page on another origin resolves `weekly.lan` to itself and POSTs here.

    421 is the transport's own answer and it happens before this server's middleware, so there is
    nothing to assert about a principal — only that the record did not move.
    """
    before_files, before_rows = weeks_now(data_dir), audit_count(conn)
    response = post(
        agent,
        envelope("tools/call", {"name": "write_draft",
                                "arguments": {"content": "# nora\n", "if_match": "new"}}),
        Host="evil.example",
    )
    assert response.status_code == 421
    assert "Invalid Host header" in response.text
    assert weeks_now(data_dir) == before_files
    assert audit_count(conn) == before_rows


def test_the_lan_host_an_operator_listed_is_accepted(agent):
    """`allowed_hosts` in the config file, which is the setting that makes agents work at all.

    Without it the derived list is loopback and the bind address, and every colleague's agent gets
    a 421 with nothing in it about why.
    """
    answer = rpc(agent, "tools/list", Host=LAN_HOST)
    assert [t["name"] for t in answer["result"]["tools"]] == list(TOOL_NAMES)


def test_a_lan_name_that_is_not_on_the_list_is_still_refused(agent):
    """One name on the list does not open the door to the next one somebody guessed."""
    assert post(agent, envelope("tools/list"), Host="weekly-staging.lan:8383").status_code == 421


def test_a_page_on_another_origin_cannot_reach_this_endpoint(agent):
    """Origin, the other half of the same guard. An agent sends none and is allowed; a browser
    page sends its own, and only ours is on the list."""
    assert post(agent, envelope("tools/list"), Origin="https://evil.example").status_code == 403
    assert post(agent, envelope("tools/list"), Origin=f"http://{TEST_HOST}").status_code == 200


def test_a_body_that_is_not_json_is_refused_before_it_is_parsed(agent):
    """The transport insists on `application/json`, which is why the bridge sets it explicitly."""
    response = agent.post(
        "/mcp", content=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
        headers={"Accept": ACCEPT, "Content-Type": "text/plain"},
    )
    assert response.status_code == 400
    assert "Content-Type" in response.text


# --- is it up -------------------------------------------------------------------------------------


def test_healthz_says_the_session_manager_is_running(agent):
    """`mcp: true` is the difference between a server that serves pages and one that also answers
    agents. The session manager is started by the application's lifespan and by nothing else."""
    checks = agent.get("/healthz").json()["checks"]
    assert checks["mcp"] is True
    assert agent.get("/healthz").json()["ok"] is True


def test_an_app_whose_lifespan_never_ran_says_mcp_is_not_running(app: FastAPI):
    """The honest answer for a process that was built and not started. `/healthz` reads this
    attribute, and a `getattr` default is what keeps it from raising on a half-built app."""
    assert mcp_running(app) is False


def test_the_endpoint_is_one_exact_path_and_not_a_prefix(agent):
    """`/mcp` is a Route and not a Mount on purpose: a Mount would answer `/mcp/anything`, and a
    POST to `/mcp` itself would take a redirect it does not survive."""
    assert post(agent, envelope("tools/list")).status_code == 200
    assert agent.post("/mcp/tools", json={}, headers={"Accept": ACCEPT}).status_code == 404
