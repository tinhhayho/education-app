"""`server/bridge/wr_mcp_bridge.py` — the stdio adapter, driven as a real subprocess.

It is run with `/usr/bin/python3` and NOT with the server's venv, because that is the whole claim
this file makes: standard library only, no install, on whatever Python a colleague's laptop has.
A test that ran it under the venv would pass on the day somebody added an import to it.

There are two server ends below and they answer two different questions.

  * **`http.server`, canned**, for what the pipe does with one HTTP answer: an event stream, a
    batch, a 202 with no body, a 500, a connection that is not there. A real server produces the
    one shape it happens to be configured for, and half of these shapes it never produces at all.
    It is also the only end that can be made SLOW on purpose, which is what the out-of-order test
    needs — the real server answers everything in single-digit milliseconds, so an assertion about
    which of two answers arrives first would be a coin toss and not a test.
  * **The real application under uvicorn, on a real port**, for the session an agent actually has:
    initialize, the initialized notification, tools/list, a tool call, a token that is wrong. That
    half starts below `--- the real thing ---`.
"""
from __future__ import annotations

import json
import os
import http.server
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from server import auth
from server.config import Config
from server.mcp.tools import TOOL_NAMES

from .conftest import TIMEZONE, WEDNESDAY_W32
from .live import BRIDGE, PYTHON3, Bridge, free_port, serving


class Recorder(HTTPServer):
    """One canned answer, and every request that was made to get it."""

    reply: tuple[int, str, bytes] = (200, "application/json", b"{}")
    extra_headers: dict[str, str] = {}
    seen: list[dict[str, Any]] = []


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802  (the stdlib's spelling)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.seen.append({
            "body": json.loads(body) if body else None,
            "headers": {k.lower(): v for k, v in self.headers.items()},
        })
        status, kind, payload = self.server.reply
        self.send_response(status)
        for name, value in self.server.extra_headers.items():
            self.send_header(name, value)
        if kind:
            self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: Any) -> None:
        pass  # pytest captures enough already


@pytest.fixture
def fake_server():
    """A one-answer HTTP server on a port the OS picks. Stopped whatever the test does."""
    server = Recorder(("127.0.0.1", 0), Handler)
    server.seen = []
    server.extra_headers = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def run(server: Recorder | None, *lines: str, url: str | None = None, token: str = "wr_test",
        timeout: float = 20.0) -> list[dict[str, Any]]:
    """Feed `lines` to the bridge on stdin and return the JSON it wrote on stdout."""
    if url is None:
        assert server is not None
        url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    proc = subprocess.run(
        [PYTHON3, str(BRIDGE), url, "--token", token, "--timeout", "5"],
        input="".join(line + "\n" for line in lines),
        capture_output=True, text=True, timeout=timeout,
    )
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def test_it_runs_on_the_system_python_with_nothing_installed():
    """The claim this file makes. `-I` ignores the environment and any user site-packages."""
    proc = subprocess.run(
        [PYTHON3, "-I", str(BRIDGE), "--help"], capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    assert "usage: wr_mcp_bridge.py URL [--token-file PATH]" in proc.stdout


def test_help_says_where_a_token_comes_from_and_how_to_configure_both_clients():
    proc = subprocess.run([PYTHON3, str(BRIDGE), "--help"], capture_output=True, text=True)
    said = proc.stdout
    assert "/me/tokens" in said
    assert "STATELESS" in said and "no GET listening stream" in said
    assert "claude mcp add --transport http" in said
    assert "[mcp_servers.weekly-report]" in said


def test_no_token_is_a_refusal_and_not_a_run():
    proc = subprocess.run([PYTHON3, str(BRIDGE), "http://x/mcp"], capture_output=True, text=True)
    assert proc.returncode == 2
    assert "no token. Set WR_MCP_TOKEN" in proc.stderr


def test_a_json_answer_is_one_line_and_the_headers_are_what_the_server_asked_for(fake_server):
    fake_server.reply = (200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}).encode())
    out = run(fake_server, '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
    assert out == [{"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}]
    sent = fake_server.seen[0]["headers"]
    assert sent["authorization"] == "Bearer wr_test"
    assert sent["content-type"] == "application/json"
    assert sent["accept"] == "application/json, text/event-stream"


def test_a_batch_answer_becomes_one_line_each(fake_server):
    fake_server.reply = (200, "application/json", json.dumps([
        {"jsonrpc": "2.0", "id": 1, "result": {}},
        {"jsonrpc": "2.0", "method": "notifications/message", "params": {}},
    ]).encode())
    out = run(fake_server, '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
    assert len(out) == 2
    assert out[0]["id"] == 1 and out[1]["method"] == "notifications/message"


def test_an_event_stream_is_parsed_and_its_comments_ignored(fake_server):
    stream = (
        b": keep-alive\n"
        b"event: message\n"
        b'data: {"jsonrpc":"2.0","id":1,"result":{"first":true}}\n'
        b"\n"
        b'data: {"jsonrpc":"2.0","id":2,\n'
        b'data:  "result":{"split":"across data lines"}}\n'
        b"\n"
    )
    fake_server.reply = (200, "text/event-stream", stream)
    out = run(fake_server, '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
    assert out[0]["result"] == {"first": True}
    assert out[1]["result"] == {"split": "across data lines"}


def test_an_accepted_notification_says_nothing(fake_server):
    fake_server.reply = (202, "", b"")
    assert run(fake_server, '{"jsonrpc":"2.0","method":"notifications/initialized"}') == []


def test_an_http_failure_becomes_the_answer_to_the_request_that_caused_it(fake_server):
    fake_server.reply = (401, "application/json", b'{"error":"not_authenticated"}')
    out = run(fake_server, '{"jsonrpc":"2.0","id":5,"method":"tools/list"}')
    assert out[0]["id"] == 5
    assert out[0]["error"]["code"] == -32000
    assert "HTTP 401 from http://127.0.0.1" in out[0]["error"]["message"]
    assert out[0]["error"]["message"].endswith("— check the token")


def test_only_401_and_403_blame_the_token(fake_server):
    fake_server.reply = (500, "text/plain", b"boom")
    out = run(fake_server, '{"jsonrpc":"2.0","id":6,"method":"tools/list"}')
    assert "check the token" not in out[0]["error"]["message"]
    assert "boom" in out[0]["error"]["message"]


def test_a_failure_with_no_id_to_answer_is_not_answered(fake_server):
    """A notification has no reply by definition; inventing one puts a stray on the wire."""
    fake_server.reply = (500, "text/plain", b"boom")
    assert run(fake_server, '{"jsonrpc":"2.0","method":"notifications/initialized"}') == []


def test_a_line_that_is_not_json_is_a_parse_error_with_a_null_id(fake_server):
    fake_server.reply = (200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}).encode())
    out = run(fake_server, "not json at all", '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
    parse = [m for m in out if m.get("error", {}).get("code") == -32700][0]
    assert parse["id"] is None
    assert "Parse error" in parse["error"]["message"]
    assert any(m.get("id") == 1 for m in out), "the good line is still sent"


def test_a_server_that_is_not_there_answers_the_request_rather_than_hanging():
    out = run(None, '{"jsonrpc":"2.0","id":3,"method":"tools/list"}',
              url="http://127.0.0.1:9/mcp")
    assert out[0]["id"] == 3
    assert out[0]["error"]["code"] == -32000
    assert "no answer from" in out[0]["error"]["message"]


def test_the_session_id_from_initialize_is_echoed_on_every_later_request(fake_server):
    """This server is stateless and sends neither header. A stateful one would, so they are kept.

    The two calls are sent one line at a time rather than together: threads make the order of two
    POSTs free, and what is being tested is that the SECOND one carries what the FIRST answered
    with — which is only a fact if the first has finished.
    """
    fake_server.reply = (200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}).encode())
    fake_server.extra_headers = {"Mcp-Session-Id": "abc123", "MCP-Protocol-Version": "2025-06-18"}
    proc = subprocess.Popen(
        [PYTHON3, str(BRIDGE), f"http://127.0.0.1:{fake_server.server_address[1]}/mcp",
         "--token", "wr_test"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    proc.stdin.write('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n')
    proc.stdin.flush()
    proc.stdout.readline()  # the initialize answer, which is what captured the headers
    proc.stdin.write('{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
    proc.stdin.flush()
    proc.stdout.readline()
    proc.stdin.close()
    assert proc.wait(timeout=20) == 0

    first, second = fake_server.seen[0]["headers"], fake_server.seen[1]["headers"]
    assert "mcp-session-id" not in first, "there is nothing to echo before initialize answers"
    assert second["mcp-session-id"] == "abc123"
    assert second["mcp-protocol-version"] == "2025-06-18"


def test_nothing_is_echoed_when_the_server_hands_out_neither(fake_server):
    """Which is this server: stateless, no session id, and no header invented on its behalf."""
    fake_server.reply = (200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}).encode())
    run(fake_server,
        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}',
        '{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
    assert all("mcp-session-id" not in seen["headers"] for seen in fake_server.seen)


def test_a_poisoned_proxy_environment_is_ignored(fake_server, monkeypatch):
    """urllib reads $http_proxy by default; a LAN request must not leave the machine."""
    url = f"http://127.0.0.1:{fake_server.server_address[1]}/mcp"
    fake_server.reply = (200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": 1}}).encode())
    proc = subprocess.run(
        [PYTHON3, str(BRIDGE), url, "--token", "wr_test"],
        input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
        capture_output=True, text=True, timeout=20,
        env={"PATH": "/usr/bin:/bin", "http_proxy": "http://127.0.0.1:9",
             "https_proxy": "http://127.0.0.1:9", "all_proxy": "http://127.0.0.1:9"},
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.splitlines()[0])["result"] == {"ok": 1}


# --- a slow answer does not hold up the next one ---------------------------------------------------
#
# One thread per message is the bridge's whole concurrency design, and the reason it is allowed is
# that a JSON-RPC answer carries the id it belongs to. The delay lives here, in a server that can
# be told to be slow, because that is the only way to make "the second answer arrives first" a fact
# rather than a race between two things that both take four milliseconds.


class SlowRecorder(ThreadingHTTPServer):
    """A request that says `slow` waits; everything else answers at once. One thread per request."""

    delay = 1.0
    seen: list[dict[str, Any]] = []


class SlowHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802  (the stdlib's spelling)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        self.server.seen.append(body)
        if body.get("params", {}).get("slow"):
            time.sleep(self.server.delay)
        payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def slow_server():
    server = SlowRecorder(("127.0.0.1", 0), SlowHandler)
    server.seen = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def test_a_slow_call_does_not_hold_up_the_one_sent_after_it(slow_server):
    """Two requests, back to back, and the second one answers first. Ids are what match them."""
    url = f"http://127.0.0.1:{slow_server.server_address[1]}/mcp"
    with Bridge(url, "wr_test") as bridge:
        bridge.send({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"slow": True}})
        bridge.send({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"slow": False}})
        first, second = bridge.read(), bridge.read()
        assert bridge.close() == 0

    assert [first["id"], second["id"]] == [12, 11], "the quick answer came back first"
    # Both were really POSTed — and which of the two the server picked up first is not asserted,
    # because one thread per message is exactly what makes that free. The ids are what carry the
    # meaning; the order does not.
    assert sorted(m["id"] for m in slow_server.seen) == [11, 12]


# --- the real thing --------------------------------------------------------------------------------
#
# uvicorn on a real port, the real application, the bridge as a subprocess on the system Python.
# This is the arrangement a colleague running Codex actually has, and everything below is one of
# the four things that arrangement does on a Friday.


@pytest.fixture
def port() -> int:
    return free_port()


@pytest.fixture
def cfg(scratch: Path, port: int) -> Config:
    """A Config that names the port uvicorn will really bind.

    `allowed_hosts` is derived from it — `127.0.0.1:<port>` — so the transport's DNS-rebinding
    guard lets a request through that was addressed to the address it is listening on, and refuses
    one that was not. Nothing here overrides the list: the derivation IS what an operator gets.
    """
    return Config(data_dir=scratch / "data", timezone=TIMEZONE, bind="127.0.0.1", port=port)


@pytest.fixture
def token(conn, reporter) -> str:
    """A bearer token for `nora` — what somebody pastes into `~/.codex/config.toml`."""
    secret, _id = auth.create_token(conn, int(reporter["id"]), "codex")
    return secret


@pytest.fixture
def live(app: FastAPI, port: int, conn, reporter, colleague, seeded_dir, fake_now):
    """The server, up and answering on a port, for the length of one test."""
    fake_now(WEDNESDAY_W32)
    with serving(app, port) as base:
        yield f"{base}/mcp"


def test_the_bridge_runs_on_a_python_this_server_is_not_installed_in():
    """The claim, checked against the interpreter rather than taken on trust.

    `-I` ignores the environment and any user site-packages, so what it can import is what a
    laptop with nothing installed can import. Neither of this server's two dependencies is there,
    and the bridge is.
    """
    assert PYTHON3 != sys.executable, "the venv is what the server runs on, not the bridge"
    where = subprocess.run(
        [PYTHON3, "-I", "-c", "import sys; print(sys.executable)"],
        capture_output=True, text=True, timeout=30,
    )
    assert where.stdout.strip() != sys.executable
    assert ".venv" not in where.stdout

    for module in ("mcp", "fastapi", "uvicorn"):
        missing = subprocess.run(
            [PYTHON3, "-I", "-c", f"import {module}"], capture_output=True, text=True, timeout=30
        )
        assert missing.returncode != 0, f"{module} is installed in {PYTHON3}; this proves nothing"
        assert "ModuleNotFoundError" in missing.stderr

    runs = subprocess.run(
        [PYTHON3, "-I", str(BRIDGE), "--help"], capture_output=True, text=True, timeout=30
    )
    assert runs.returncode == 0, runs.stderr


def test_a_whole_session_over_the_pipe(live, token, seeded_dir):
    """Initialize, the notification nobody answers, the tool list, and one call. In that order,
    because that is the order an MCP client does them in and nothing else is a session."""
    with Bridge(live, token) as bridge:
        hello = bridge.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "codex", "version": "1"},
        })
        assert hello["result"]["serverInfo"]["name"] == "weekly-report"
        assert "saving is filing" in hello["result"]["instructions"]

        bridge.notify("notifications/initialized")
        bridge.nothing_more()

        listed = bridge.request("tools/list")
        assert [t["name"] for t in listed["result"]["tools"]] == list(TOOL_NAMES)

        me = bridge.call("whoami")
        assert me["who"] == "nora"
        assert me["current_iso"] == "2026-W32"

        draft = bridge.call("read_draft")
        on_disk = (seeded_dir / "weeks" / "nora-2026-W32.md").read_bytes()
        assert draft["content"] == on_disk.decode("utf-8"), "verbatim, through two hops"

        assert bridge.close() == 0

    # Every line, again, from the outside: newline-delimited and every one of them JSON.
    assert bridge.raw and all(line.endswith("\n") for line in bridge.raw)
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in bridge.raw)
    assert all(line.count("\n") == 1 for line in bridge.raw)


def test_two_calls_sent_back_to_back_are_both_answered_and_carry_their_own_ids(live, token):
    """Against the real server: two messages in flight, two answers, each one its own.

    Which arrives first is the server's business and is not asserted — see the slow-server test
    above for the ordering. What is asserted is that neither answer is the other one's.
    """
    with Bridge(live, token) as bridge:
        bridge.send({"jsonrpc": "2.0", "id": 21, "method": "tools/call",
                     "params": {"name": "search_weeks", "arguments": {"query": "pinmux"}}})
        bridge.send({"jsonrpc": "2.0", "id": 22, "method": "tools/call",
                     "params": {"name": "whoami", "arguments": {}}})
        answers = {a["id"]: a for a in (bridge.read(), bridge.read())}
        assert bridge.close() == 0

    assert set(answers) == {21, 22}
    assert answers[21]["result"]["structuredContent"]["matches"], "the search answered the search"
    assert answers[22]["result"]["structuredContent"]["who"] == "nora"


def test_a_token_the_server_will_not_take_is_answered_and_names_the_flag(live):
    """A 401 has no JSON-RPC in it, so the bridge synthesises one: the request that caused it gets
    an answer, and the answer says which command-line flag to look at."""
    with Bridge(live, "wr_not_a_real_token") as bridge:
        bridge.send({"jsonrpc": "2.0", "id": 31, "method": "tools/list"})
        answer = bridge.read()
        assert bridge.close() == 0

    assert answer["id"] == 31
    assert answer["error"]["code"] == -32000
    assert "HTTP 401" in answer["error"]["message"]
    assert "not_authenticated" in answer["error"]["message"]
    assert answer["error"]["message"].endswith("— check the token")


def test_a_line_that_is_not_json_is_answered_with_a_null_id_and_the_next_one_still_works(
    live, token
):
    """The bridge cannot invent an id for a message it could not parse, and the spec says so:
    null, code -32700. What it must not do is stop reading stdin."""
    with Bridge(live, token) as bridge:
        bridge.send_raw("{not json at all")
        broken = bridge.read()
        assert broken["id"] is None
        assert broken["error"]["code"] == -32700
        assert "Parse error" in broken["error"]["message"]

        assert bridge.call("whoami")["who"] == "nora"
        assert bridge.close() == 0


def test_closing_stdin_ends_the_bridge_with_status_zero(live, token):
    """The client is gone, and so are we. Exit 0 and not a traceback: an agent that shut down
    cleanly must not leave an error in somebody's log."""
    bridge = Bridge(live, token)
    try:
        assert bridge.call("whoami")["who"] == "nora"
        assert bridge.close() == 0
        assert bridge.proc.stderr.read() == ""
    finally:
        bridge.kill()


# --- where the token comes from, and where it must never be -------------------------------------


def test_a_token_on_the_command_line_still_works_and_says_why_it_should_not(tmp_path):
    """`--token` is kept so an agent configured before this existed keeps running, and it warns.

    The warning is the point. An argument is readable by every account on the machine for as long
    as the process lives — `ps`, `/proc/<pid>/cmdline` — and an MCP token is the whole account it
    belongs to. The person who wrote that config sees this the next time they look at their agent's
    stderr, which is the only place they will look.
    """
    proc = subprocess.run(
        [PYTHON3, str(BRIDGE), "http://127.0.0.1:1/mcp", "--token", "wr_x", "--timeout", "1"],
        input="", capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0
    assert "visible to every account on this machine" in proc.stderr
    assert "wr_x" not in proc.stderr, "the warning must not print the token it is warning about"


def test_the_token_can_come_from_a_file_whose_trailing_newline_is_not_part_of_it(tmp_path):
    """`--token-file`, for a config that cannot set an environment variable.

    The newline matters: a file written with `>` ends in one, and a token that silently gained a
    `\\n` would be rejected by the server with no hint as to why.
    """
    token_file = tmp_path / "token"
    token_file.write_text("wr_secret\n")
    token_file.chmod(0o600)

    proc = subprocess.run(
        [PYTHON3, str(BRIDGE), "http://127.0.0.1:1/mcp", "--token-file", str(token_file),
         "--timeout", "1"],
        input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
        capture_output=True, text=True, timeout=30,
    )
    # The connection fails (nothing listens on port 1) and that failure comes back as JSON-RPC,
    # which is the proof the token was accepted and a request was attempted.
    assert proc.returncode == 0
    assert '"error"' in proc.stdout
    assert "visible to every account" not in proc.stderr


def test_a_missing_token_file_is_one_line_and_not_a_traceback(tmp_path):
    proc = subprocess.run(
        [PYTHON3, str(BRIDGE), "http://127.0.0.1:1/mcp", "--token-file", str(tmp_path / "nope")],
        input="", capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 2
    assert "cannot read the token file" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_the_bridge_never_follows_a_redirect_with_the_token_attached():
    """A 302 would hand the bearer to whatever host answered, and feed that host's JSON-RPC back to
    the agent as though the real server had said it. There is no legitimate redirect here: the
    endpoint is one URL somebody typed."""
    seen: list[str] = []

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            seen.append(self.headers.get("Authorization", ""))
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
        proc = subprocess.run(
            [PYTHON3, str(BRIDGE), url, "--timeout", "5"],
            input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "WR_MCP_TOKEN": "wr_secret"},
        )
    finally:
        server.shutdown()

    answer = json.loads(proc.stdout.strip())
    assert answer["id"] == 1
    assert "error" in answer, "a redirect must reach the agent as an error, not as an answer"
    assert "does not follow redirects" in answer["error"]["message"]
    # It reached the first host once, and never the second.
    assert seen == ["Bearer wr_secret"]
