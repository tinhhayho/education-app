"""A real server on a real port, and the stdio bridge talking to it as a real subprocess.

`TestClient` is an ASGI shortcut: it never binds a socket, never writes a byte to a pipe, and runs
the application in the calling thread. That is the right tool for almost everything in this suite
and the wrong one for two questions, both of which are what this module exists for.

  * **The bridge is a separate program on a different Python.** It claims to run on
    `/usr/bin/python3` with nothing installed — no venv, no `mcp`, no `fastapi` — and the only way
    to hold it to that is to start it that way and see. It talks over stdin and stdout, so what it
    does with a slow answer, a malformed line and an EOF is only observable through a pipe.
  * **Two requests at once.** The bridge sends each message on its own thread precisely so a slow
    call does not hold up the next one, and answers are matched by id rather than by order. In an
    ASGI shortcut there is no "at once" to observe.

So: uvicorn in a thread, on a port the OS picked, running the same application everything else in
this suite runs. The lifespan is uvicorn's — which is also what makes this the only place where
`mount_mcp`'s context manager is entered by the real server rather than by a test client.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI

# The bridge, and the interpreter it promises to run on. Not `sys.executable`: that is the venv,
# which has the SDK in it, and a test that used it would pass on the day somebody adds an import.
BRIDGE = Path(__file__).resolve().parents[1] / "bridge" / "wr_mcp_bridge.py"
PYTHON3 = "/usr/bin/python3"


def free_port() -> int:
    """A port nothing is listening on. Bound, read and released, which is what everybody does."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextlib.contextmanager
def serving(app: FastAPI, port: int, timeout: float = 30.0) -> Iterator[str]:
    """Run `app` under uvicorn on `port` until the block ends. Yields the base URL.

    uvicorn installs signal handlers only on the main thread and skips them elsewhere, which is
    what makes running it in one of these safe. `server.started` is the flag it sets after the
    socket is listening AND the lifespan has finished starting up — so a request made after this
    yields is a request the MCP session manager is already running for.
    """
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="uvicorn-under-test", daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            server.should_exit = True
            raise RuntimeError("uvicorn did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=timeout)
        assert not thread.is_alive(), "uvicorn did not stop"


class Bridge:
    """`wr_mcp_bridge.py` as a subprocess: write a line on stdin, read lines from stdout.

    Every line that ever arrives is kept, in arrival order, so a test can assert BOTH what came
    back and when — which is the whole of the pipelining question. The reader is a thread because
    `readline()` on a pipe blocks for ever, and a test that hangs says nothing about why.
    """

    def __init__(self, url: str, token: str, python: str = PYTHON3, timeout: float = 30.0) -> None:
        self.timeout = timeout
        # The token goes in the ENVIRONMENT, which is how a real agent is configured and the only
        # way that does not put it in this machine's process list for anybody to read. Passing
        # `--token` still works and warns on stderr; `test_bridge.py` covers that path on purpose.
        self.proc = subprocess.Popen(
            [python, str(BRIDGE), url, "--timeout", str(int(timeout))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env={**os.environ, "WR_MCP_TOKEN": token},
        )
        self.raw: list[str] = []
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self._next_id = iter(range(1, 10_000))

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    # --- writing ------------------------------------------------------------------------------

    def send_raw(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def send(self, message: dict[str, Any]) -> dict[str, Any]:
        self.send_raw(json.dumps(message))
        return message

    def request(self, method: str, params: dict[str, Any] | None = None,
                request_id: int | None = None) -> dict[str, Any]:
        """One request, and the one answer it gets. Asserts the id came back on it."""
        message: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": next(self._next_id) if request_id is None else request_id,
            "method": method,
        }
        if params is not None:
            message["params"] = params
        self.send(message)
        answer = self.read()
        assert answer["id"] == message["id"], f"answered {answer['id']}, asked {message['id']}"
        return answer

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """A message with no id. Nothing may come back for it — see `nothing_more`."""
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)

    def call(self, name: str, request_id: int | None = None, **arguments: Any) -> dict[str, Any]:
        """One `tools/call`, as its structured content. Refusals fail the test here."""
        answer = self.request("tools/call", {"name": name, "arguments": arguments}, request_id)
        result = answer["result"]
        assert not result.get("isError"), f"{name} refused: {result['content'][0]['text']}"
        return dict(result["structuredContent"])

    # --- reading ------------------------------------------------------------------------------

    def read(self) -> dict[str, Any]:
        """The next line of stdout, parsed. Every line is JSON or this fails saying so."""
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty:
            raise AssertionError(
                f"the bridge said nothing in {self.timeout}s; stderr: {self.stderr_so_far()}"
            ) from None
        if line is None:
            raise AssertionError(f"the bridge closed stdout; stderr: {self.stderr_so_far()}")
        self.raw.append(line)
        assert line.endswith("\n"), f"stdout is newline-delimited; got {line!r}"
        message = json.loads(line)
        assert isinstance(message, dict) and message.get("jsonrpc") == "2.0", line
        return message

    def nothing_more(self, settle: float = 0.4) -> None:
        """Assert the bridge has nothing to say. For a notification, which has no answer."""
        time.sleep(settle)
        assert self._lines.empty(), "the bridge answered something nobody asked for"

    def stderr_so_far(self) -> str:
        """Whatever is already on stderr, without blocking on more of it."""
        if self.proc.poll() is None or self.proc.stderr is None:
            return "(still running)"
        return self.proc.stderr.read()

    # --- ending -------------------------------------------------------------------------------

    def close(self) -> int:
        """Close stdin — the client is gone — and wait for the bridge to exit."""
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            self.proc.stdin.close()
        return self.proc.wait(timeout=self.timeout)

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=self.timeout)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()

    def __enter__(self) -> "Bridge":
        return self

    def __exit__(self, *exc: object) -> None:
        self.kill()
