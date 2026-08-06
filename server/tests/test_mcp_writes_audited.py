"""A write through a tool is the same write as a write through a browser or a script.

The claim this file makes is that the MCP door adds nothing and skips nothing. Every accepted
write lands the same audit row and the same git commit as the JSON API's, carried under the name
of the person whose token it is — not under "the assistant", which is not an account and cannot be
one. `via` is `token` because that is the credential that arrived, and it is the only thing about
the row that says which door it came through.

The second claim is an absence. There is no tool that writes somebody else's report and there is
no admin tool, for a manager's token as much as for anybody's. Both are asserted here rather than
assumed, because "the tool takes no `who`" is the whole of how law 4 is enforced on this surface,
and a parameter added in a hurry would take it away with nobody noticing.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from server import audit, errors, gitstore, services, weekfs
from server.config import Config
from server.mcp.tools import TOOL_NAMES

from .conftest import WEDNESDAY_W32, other_client, principal_of, signed_in
from .mcpwire import call, config_for, ok, rpc

MONDAY_W33 = "2026-08-10T09:00:00"

# The four fields of an audit row that say WHAT happened rather than to which bytes. Two writes of
# different text through two doors agree on every one of them or the doors are not the same door.
SHAPE = ("action", "actor_name", "via", "subject")


@pytest.fixture
def cfg(scratch: Path) -> Config:
    return config_for(scratch)


@pytest.fixture
def agent(client: TestClient, conn, reporter, colleague, seeded_dir, fake_now) -> TestClient:
    fake_now(WEDNESDAY_W32)
    return signed_in(client, conn, reporter)


@pytest.fixture
def boss_agent(agent: TestClient, conn, manager) -> TestClient:
    """The manager with a token, as a second client — see the note in conftest.web_client."""
    return other_client(agent.app, conn, manager)


def rows_since(conn: sqlite3.Connection, mark: int) -> list[dict[str, Any]]:
    """Every audit row written after `mark`, oldest first, with `detail` parsed."""
    rows = conn.execute("SELECT * FROM audit WHERE id > ? ORDER BY id", (mark,)).fetchall()
    out = []
    for row in rows:
        record = {k: row[k] for k in row.keys()}
        record["detail"] = json.loads(record["detail"])
        out.append(record)
    return out


def last_id(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit").fetchone()[0])


def commit_meta(data_dir: Path, ref: str = "HEAD") -> dict[str, str]:
    """One commit's subject, body, author and committer, straight out of git.

    Fields are separated by a unit separator rather than by newlines: the body is the one field
    that is allowed to contain a newline, and a format that used them could not say where it ends.
    """
    names = ["subject", "body", "author_name", "author_email", "committer_name",
             "committer_email", "hash"]
    fields = ["%s", "%b", "%an", "%ae", "%cn", "%ce", "%H"]
    proc = subprocess.run(
        ["git", "-C", str(data_dir), "show", "-s", f"--format={'%x1f'.join(fields)}", ref],
        capture_output=True, text=True, check=True,
    )
    values = [part.strip() for part in proc.stdout.split("\x1f")]
    return dict(zip(names, values, strict=True))


def files_in(data_dir: Path) -> dict[str, bytes]:
    folder = Path(data_dir) / "weeks"
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


# --- the row and the commit -----------------------------------------------------------------------


def test_a_save_through_a_tool_is_recorded_under_the_person_whose_token_it_is(
    agent, conn, data_dir, seeded_dir
):
    """Not "an assistant saved this". The token belongs to somebody, and so does the write."""
    mark = last_id(conn)
    before = ok(agent, "read_draft")["revision"]
    text = "# nora — 2026-W32\n\n## lsio-driver\n\n### [T5] a task\n- status: wip\n- did: it moved\n"
    saved = ok(agent, "write_draft", content=text, if_match=before)

    rows = rows_since(conn, mark)
    assert len(rows) == 1, "one save, one row"
    row = rows[0]
    assert row["action"] == audit.DRAFT_WRITE
    assert row["actor_name"] == "nora"
    assert row["via"] == audit.VIA_TOKEN
    assert row["subject"] == "nora/2026-W32"
    assert row["detail"] == {
        "file": "nora-2026-W32.md",
        "bytes": len(text.encode("utf-8")),
        "sha256": weekfs.sha256_bytes(text.encode("utf-8"))[:12],
        "based_on": before,
        "created": False,
        "reopened": False,
        "unchanged": False,
    }

    commit = commit_meta(data_dir)
    assert row["git_commit"] == commit["hash"]
    assert saved["commit"] == commit["hash"][:gitstore.ABBREV]
    assert commit["subject"] == "week: draft nora 2026-W32"
    assert commit["author_name"] == "Tinh"
    assert commit["author_email"] == "nora@weekly.local"
    assert commit["committer_name"] == gitstore.GIT_USER_NAME
    assert commit["committer_email"] == gitstore.GIT_USER_EMAIL
    assert f"via={audit.VIA_TOKEN}" in commit["body"]


def test_the_same_save_through_the_api_door_lands_the_same_shape_of_row(
    agent, conn, data_dir, seeded_dir
):
    """Two doors, one write path. `services.put_draft` is the seam and this is what that buys.

    The bytes differ — a second save of the same text would be `unchanged` — so what is compared
    is everything that is not about the bytes, plus the git subject and the author.
    """
    mark = last_id(conn)
    first = ok(agent, "read_draft")["revision"]
    ok(agent, "write_draft", content="# nora\n\n## lsio-driver\n\n### [T5] one\n", if_match=first)
    through_mcp = rows_since(conn, mark)[-1]
    mcp_commit = commit_meta(data_dir)

    mark = last_id(conn)
    second = ok(agent, "read_draft")["revision"]
    response = agent.put(
        "/api/draft/nora/2026-W32",
        content="# nora\n\n## lsio-driver\n\n### [T5] two\n".encode("utf-8"),
        headers={"If-Match": second, "Content-Type": "text/markdown"},
    )
    assert response.status_code == 200, response.text
    through_api = rows_since(conn, mark)[-1]
    api_commit = commit_meta(data_dir)

    assert [through_mcp[k] for k in SHAPE] == [through_api[k] for k in SHAPE]
    assert set(through_mcp["detail"]) == set(through_api["detail"])
    assert through_mcp["detail"]["created"] == through_api["detail"]["created"] is False
    assert mcp_commit["subject"] == api_commit["subject"] == "week: draft nora 2026-W32"
    assert mcp_commit["author_name"] == api_commit["author_name"] == "Tinh"
    assert mcp_commit["committer_name"] == api_commit["committer_name"]


def test_a_form_made_through_a_tool_is_recorded_as_a_create_and_says_what_it_carried(
    agent, conn, data_dir, fake_now
):
    fake_now(MONDAY_W33)
    mark = last_id(conn)
    started = ok(agent, "start_week")

    row = rows_since(conn, mark)[-1]
    assert row["action"] == audit.WEEK_CREATE
    assert row["actor_name"] == "nora"
    assert row["via"] == audit.VIA_TOKEN
    assert row["subject"] == "nora/2026-W33"
    assert row["detail"]["file"] == "nora-2026-W33.md"
    assert row["detail"]["carry"] == "carry-forward from 2026-W32"
    assert row["detail"]["sample"] is False
    assert row["detail"]["reopened"] is False

    commit = commit_meta(data_dir)
    assert commit["subject"] == "week: create nora 2026-W33"
    assert commit["body"] == "carry-forward from 2026-W32"
    assert commit["author_email"] == "nora@weekly.local"
    assert row["git_commit"] == commit["hash"]
    assert started["commit"] == commit["hash"][:gitstore.ABBREV]


def test_a_save_that_changed_nothing_is_recorded_and_commits_nothing(agent, conn, data_dir):
    """There is nothing for git to record, and the empty `git_commit` on the row would otherwise
    read as a write that failed. `unchanged` in the detail is what stops that."""
    before_head = gitstore.head(data_dir)
    mark = last_id(conn)
    draft = ok(agent, "read_draft")
    saved = ok(agent, "write_draft", content=draft["content"], if_match=draft["revision"])

    row = rows_since(conn, mark)[-1]
    assert saved["unchanged"] is True and saved["commit"] is None
    assert row["action"] == audit.DRAFT_WRITE
    assert row["detail"]["unchanged"] is True
    assert row["git_commit"] is None
    assert gitstore.head(data_dir) == before_head


def test_a_refused_write_leaves_no_row_and_no_commit(agent, conn, data_dir):
    """The audit trail is what was done, not what was attempted and refused by a precondition."""
    before_head = gitstore.head(data_dir)
    mark = last_id(conn)
    errored, said, _structured = call(agent, "write_draft", content="x", if_match="0" * 64)
    assert errored and said.startswith("[revision_mismatch] ")
    assert rows_since(conn, mark) == []
    assert gitstore.head(data_dir) == before_head


# --- one report, and it is your own -----------------------------------------------------------------


def test_a_managers_token_writes_the_managers_own_report_and_nobody_elses(
    boss_agent, conn, seeded_dir, data_dir
):
    """A manager reopens a week; a manager never rewrites one. There is no argument on this tool
    that could name somebody else, so a manager's save lands in a file with a manager's name on
    it — which is a file boss did not have before this call."""
    before = files_in(data_dir)
    mark = last_id(conn)
    saved = ok(boss_agent, "write_draft", content="# boss — 2026-W32\n\n## the team\n",
               if_match="new")

    assert saved["who"] == "boss"
    assert saved["filename"] == "boss-2026-W32.md"
    after = files_in(data_dir)
    assert after["nora-2026-W32.md"] == before["nora-2026-W32.md"]
    assert set(after) - set(before) == {"boss-2026-W32.md"}

    row = rows_since(conn, mark)[-1]
    assert row["actor_name"] == "boss" and row["subject"] == "boss/2026-W32"
    assert commit_meta(data_dir)["author_email"] == "boss@weekly.local"


def test_no_tool_that_writes_takes_somebody_elses_name(agent):
    """The shape of the surface IS the rule. `write_draft`, `validate_draft`, `preview` and
    `start_week` act on the token's owner and have no `who` at all; the tools that READ do."""
    schemas = {t["name"]: t["inputSchema"] for t in rpc(agent, "tools/list")["result"]["tools"]}
    for name in ("write_draft", "validate_draft", "preview", "start_week"):
        assert "who" not in schemas[name]["properties"], name
    for name in ("read_week", "list_weeks", "get_report", "search_weeks"):
        assert "who" in schemas[name]["properties"], name


def test_the_seam_under_those_tools_refuses_another_persons_report_in_errors_words(
    boss_agent, agent, manager, seeded_dir
):
    """The law behind the missing parameter, asserted where it is enforced.

    `services.put_draft` is what every door goes through, and it refuses a write of somebody
    else's week whoever is asking — a manager included. The MCP tools cannot even ask, which is
    why this sentence has no path to the wire and is checked here instead.
    """
    ctx = agent.app.state.ctx
    boss = principal_of(manager, audit.VIA_TOKEN)
    with pytest.raises(errors.WrError) as caught:
        services.put_draft(ctx, boss, "nora", "2026-W32", b"# nora\n", "new")
    assert caught.value.bracketed == errors.not_your_report("boss").bracketed
    assert caught.value.code == "not_your_report"


def test_a_managers_token_gets_the_same_fourteen_tools_and_no_others(boss_agent):
    """No admin tools, for anybody. Accounts, grants, reopens and the dashboard are the web UI's
    job, and a role that could do them here would be a second manager surface to keep honest."""
    names = [t["name"] for t in rpc(boss_agent, "tools/list")["result"]["tools"]]
    assert names == list(TOOL_NAMES)
    forbidden = ("admin", "reopen", "relock", "grant", "token", "password", "deactivate",
                 "reactivate", "submit", "dashboard", "audit")
    assert [n for n in names if any(word in n for word in forbidden)] == []
    assert [n for n in names if "user" in n] == ["list_visible_users"]


def test_a_manager_cannot_reopen_a_week_through_this_door_at_all(boss_agent, conn):
    """The one sanctioned exception to law 7 lives in the web UI, where it is a form somebody
    fills in with a reason. Calling it by name here is "no such tool" and not a refusal."""
    mark = last_id(conn)
    result = rpc(boss_agent, "tools/call", {
        "name": "reopen", "arguments": {"who": "nora", "iso": "2026-W28", "note": "please"},
    })["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == "Unknown tool: reopen"
    assert rows_since(conn, mark) == []
