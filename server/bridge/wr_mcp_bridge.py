#!/usr/bin/env python3
"""stdio <-> streamable-HTTP bridge for the weekly-report MCP server. Standard library only.

Some agents speak MCP over a subprocess's stdin and stdout and cannot be pointed at a URL. This is
the adapter: it reads newline-delimited JSON-RPC on stdin, POSTs each message to `/mcp`, and writes
whatever comes back on stdout. It is deliberately a single file with no imports outside the
standard library, so it runs on `/usr/bin/python3` on somebody's laptop with nothing installed and
no virtualenv to activate — the same reason `week.py` is one file.

It is a pipe and not a client. It does not know what a tool is, it never rewrites a message, and it
has no opinion about any of them; the only JSON-RPC it composes itself is the error it synthesises
when the HTTP call fails, because a request that got an id must get an answer or the agent waits
for ever.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request

HELP = """\
usage: wr_mcp_bridge.py URL [--token-file PATH] [--timeout SECONDS]

Bridges an MCP client that speaks stdio to a weekly-report server that speaks streamable HTTP.

  URL           the /mcp endpoint, e.g. http://weekly.lan:8383/mcp
  --token-file  a file whose first line is a bearer token from your own /me/tokens page on that
                server. Keep it mode 600: a token IS the account it belongs to.
  --timeout     seconds to wait for one HTTP response (default 60).

The token can also come from the environment, which is usually easier to configure:

  WR_MCP_TOKEN        the token itself
  WR_MCP_TOKEN_FILE   a file holding it, same as --token-file

There is a --token flag as well and you should not use it. An argument is visible to every account
on the machine for as long as the process runs, in `ps` and in /proc/<pid>/cmdline. Passing one
prints a warning and works, so that an agent configured before this existed keeps running.

The server is STATELESS: every message is its own POST, there is no session to keep alive, and
there is no GET listening stream — so this bridge never opens one. Nothing is delivered to the
client that the client did not ask for.

Claude Code can talk to the server directly and does not need this file:

  claude mcp add --transport http weekly-report http://weekly.lan:8383/mcp \\
      --header "Authorization: Bearer wr_..."

Codex speaks stdio, and this is what it wants in ~/.codex/config.toml:

  [mcp_servers.weekly-report]
  command = "/usr/bin/python3"
  args = ["/path/to/wr_mcp_bridge.py", "http://weekly.lan:8383/mcp"]
  env = { WR_MCP_TOKEN = "wr_..." }

Everything you do through it is written down under the name that token belongs to.
"""

ACCEPT = "application/json, text/event-stream"
PARSE_ERROR = -32700
TRANSPORT_ERROR = -32000


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Turn every redirect into the error it is here, rather than following it with the token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        raise urllib.error.HTTPError(
            req.full_url, code,
            f"the server redirected to {newurl!r}. This bridge does not follow redirects, because "
            f"following one would send your token to whatever host answered. Point --url straight "
            f"at the MCP endpoint.",
            headers, fp,
        )


class Bridge:
    """One endpoint, one token, one stdout. Every message is a POST on its own thread."""

    def __init__(self, url: str, token: str, timeout: float) -> None:
        self.url = url
        self.token = token
        self.timeout = timeout
        # An opener with an EMPTY ProxyHandler. urllib reads $http_proxy by default, and a laptop
        # configured for a corporate proxy would send a LAN request out to it and get back
        # somebody else's 403.
        #
        # And with NO redirect handler, which is the second half of the same idea. urllib follows a
        # 3xx by default and re-sends every header it was given, so one `302 Location:
        # http://elsewhere/` — from a typo'd URL, a captive portal, or a server somebody replaced —
        # would hand this token to another host and then feed that host's JSON-RPC back to the
        # agent as if the real server had answered it. The MCP endpoint is one fixed URL that the
        # person running this typed; there is no legitimate redirect for it to follow.
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirects()
        )
        self.out = threading.Lock()
        # Captured from the initialize response and echoed on every later request, when the server
        # sends them. This one is stateless and sends neither; a future one might.
        self.session_id: str | None = None
        self.protocol_version: str | None = None

    # --- stdout ---------------------------------------------------------------------------------

    def emit(self, message: object) -> None:
        """One JSON message, one line, under one lock. Threads write here; order is not meaning."""
        line = json.dumps(message, separators=(",", ":"), ensure_ascii=False)
        with self.out:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    # --- one message ----------------------------------------------------------------------------

    def send(self, raw: str) -> None:
        """POST one client message and emit whatever the server answers."""
        try:
            message = json.loads(raw)
        except ValueError as exc:
            # The client sent something that is not JSON. Answering with an id would be inventing
            # one, so this is the spec's null-id parse error.
            self.emit(_error(None, PARSE_ERROR, f"Parse error: {exc}"))
            return

        request_id = message.get("id") if isinstance(message, dict) else None
        headers = {
            "Content-Type": "application/json",
            "Accept": ACCEPT,
            "Authorization": f"Bearer {self.token}",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version

        body = json.dumps(message).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                self._capture(message, response)
                self._read(response)
        except urllib.error.HTTPError as exc:
            self._failed(request_id, exc.code, exc.read())
        except Exception as exc:  # URLError, socket timeout, a DNS name that does not resolve
            self._failed(request_id, None, str(exc).encode("utf-8", "replace"))

    def _capture(self, message: object, response: object) -> None:
        """Remember the session id and protocol version the server hands out on `initialize`."""
        if not (isinstance(message, dict) and message.get("method") == "initialize"):
            return
        self.session_id = response.headers.get("Mcp-Session-Id") or self.session_id
        self.protocol_version = response.headers.get("MCP-Protocol-Version") or self.protocol_version

    def _read(self, response: object) -> None:
        """Emit every message in one response: nothing, a JSON body, or an event stream."""
        if response.status in (202, 204):
            return  # accepted, nothing to say — a notification
        kind = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if kind == "text/event-stream":
            self._sse(response)
            return
        payload = response.read()
        if not payload.strip():
            return
        try:
            decoded = json.loads(payload)
        except ValueError as exc:
            self.emit(_error(None, PARSE_ERROR, f"Parse error reading {self.url}: {exc}"))
            return
        for item in decoded if isinstance(decoded, list) else [decoded]:
            self.emit(item)

    def _sse(self, response: object) -> None:
        """Server-sent events until the stream closes: `data:` lines, dispatched on a blank line."""
        data: list[str] = []
        for raw in response:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith(":"):
                continue  # a comment, which is how a stream is kept alive
            if not line:
                if data:
                    self._event("\n".join(data))
                    data = []
                continue
            field, _, value = line.partition(":")
            if field == "data":
                data.append(value[1:] if value.startswith(" ") else value)
            # every other field — `event`, `id`, `retry` — is the transport's, not a message
        if data:
            self._event("\n".join(data))

    def _event(self, text: str) -> None:
        try:
            self.emit(json.loads(text))
        except ValueError as exc:
            self.emit(_error(None, PARSE_ERROR, f"Parse error in event stream: {exc}"))

    def _failed(self, request_id: object, status: int | None, body: bytes) -> None:
        """An HTTP or network failure, as the answer to the request that caused it.

        Only for a message that carried an id. A notification has no answer by definition, and
        inventing one would put a reply on the wire that no client is waiting for.
        """
        if request_id is None:
            return
        said = body.decode("utf-8", "replace").strip()[:300]
        where = f"HTTP {status}" if status is not None else "no answer"
        message = f"{where} from {self.url}: {said}"
        if status in (401, 403):
            message += " — check the token"
        if status is not None and 300 <= status < 400:
            # A redirect that was refused rather than followed (see _NoRedirects). The body is
            # empty here, so without this the agent is told "HTTP 302" and nothing else — and the
            # one thing its owner needs to know is that this was a decision, not a failure.
            message += (
                " — this bridge does not follow redirects, because following one would send your "
                "token to whatever host answered. Point the URL at the MCP endpoint itself."
            )
        self.emit(_error(request_id, TRANSPORT_ERROR, message))


def _error(request_id: object, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.write(HELP)
        return 0
    # The environment first, because a token given as an ARGUMENT is public: every account on this
    # machine can read /proc/<pid>/cmdline while the bridge runs, `ps` prints it, and the agent
    # config that launched it usually lives in a file somebody syncs. A token is the whole account
    # — anything its owner can do, it can do — so the two private ways come first and --token is
    # kept only because an agent config that already uses it must not break today.
    url, timeout = argv[0], 60.0
    token = os.environ.get("WR_MCP_TOKEN", "")
    token_file = os.environ.get("WR_MCP_TOKEN_FILE", "")
    on_argv = False
    rest = argv[1:]
    while rest:
        flag = rest.pop(0)
        if flag == "--token" and rest:
            token, on_argv = rest.pop(0), True
        elif flag == "--token-file" and rest:
            token_file = rest.pop(0)
        elif flag == "--timeout" and rest:
            timeout = float(rest.pop(0))
        else:
            sys.stderr.write(f"wr_mcp_bridge: unexpected argument {flag!r}\n\n{HELP}")
            return 2

    if token_file:
        try:
            # One line: a file written with `>` ends in a newline that is not part of the token.
            token = open(token_file, encoding="utf-8").readline().strip()
        except OSError as exc:
            sys.stderr.write(f"wr_mcp_bridge: cannot read the token file {token_file}: {exc}\n")
            return 2
    if not token:
        sys.stderr.write(
            "wr_mcp_bridge: no token. Set WR_MCP_TOKEN, or WR_MCP_TOKEN_FILE / --token-file to a "
            "file holding one (make one on /me/tokens).\n"
        )
        return 2
    if on_argv:
        # Not a refusal: somebody's agent is configured this way today and breaking it at the point
        # of use helps nobody. A line on stderr, once, where the person who wrote that config will
        # see it the next time they look at why their agent is not answering.
        sys.stderr.write(
            "wr_mcp_bridge: warning — a token passed as --token is visible to every account on "
            "this machine in the process list. Use WR_MCP_TOKEN or --token-file instead.\n"
        )

    bridge = Bridge(url, token, timeout)
    threads: list[threading.Thread] = []
    # One thread per message, so a slow call does not hold up the next one. Answers carry the id
    # they belong to, which is what makes replying out of order legal.
    for line in sys.stdin:
        if not line.strip():
            continue
        thread = threading.Thread(target=bridge.send, args=(line,), daemon=True)
        thread.start()
        threads.append(thread)
        threads = [t for t in threads if t.is_alive()]
    for thread in threads:
        thread.join(timeout=timeout)
    return 0  # stdin closed: the client is gone, and so are we


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
