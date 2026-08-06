"""One spelling of "a call over the real MCP endpoint", for the four modules that make one.

Everything here drives `POST /mcp` — the transport the SDK built, the ASGI door in front of it,
JSON-RPC on the wire — rather than calling the tool functions in `server/mcp/tools.py`. That is
deliberate and it is most of what these tests are for: the bearer check happens in middleware
before the transport parses a body, the DNS-rebinding guard answers before the middleware, the
session manager has to have been started by the application's lifespan, and a refusal has to arrive
as a tool error carrying `[code] text`. None of those exist when a test imports a function and
calls it.

`config_for` is here for one reason: `TestClient` sends `Host: testserver`, and the transport's
DNS-rebinding protection refuses a Host nobody put on the list. Every MCP module overrides the
`cfg` fixture with this, and the modules that are ABOUT the guest list add their own hosts to it.
"""
from __future__ import annotations

from itertools import count
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from server.config import Config

from .conftest import TIMEZONE

# What an MCP client puts on every request: it will take a JSON body or an event stream, and the
# transport refuses a request that accepts neither.
ACCEPT = "application/json, text/event-stream"

# The Host `TestClient` sends, and a LAN name standing in for the address a colleague's agent was
# actually pointed at. Both are names in a test, and the transport treats them as it would treat
# `weekly.lan:8383` on somebody's network: on the list or refused.
TEST_HOST = "testserver"
LAN_HOST = "weekly.lan:8383"

# Ids are unique across a whole test session rather than per call, so a response read off the wire
# can never be matched to the wrong request by a coincidence of numbering.
_ids = count(1)


def config_for(scratch: Path, **overrides: Any) -> Config:
    """The Config every MCP test module runs on: the shared one, plus the Host TestClient sends."""
    settings: dict[str, Any] = {
        "data_dir": scratch / "data",
        "timezone": TIMEZONE,
        "allowed_hosts": [TEST_HOST],
    }
    settings.update(overrides)
    return Config(**settings)


def post(client: TestClient, body: dict[str, Any], **headers: str) -> httpx.Response:
    """One raw POST to `/mcp`. The only helper that hands back a status code.

    Everything a refusal at the door does — 401 from the bearer middleware, 421 from the Host
    check, 403 from the Origin check, 202 for a notification — is an HTTP fact with no JSON-RPC
    envelope around it, so a test about one of those needs the response and not the body.
    """
    return client.post("/mcp", json=body, headers={"Accept": ACCEPT, **headers})


def envelope(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """One JSON-RPC request, with an id nothing else in this session will use."""
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": next(_ids), "method": method}
    if params is not None:
        body["params"] = params
    return body


def rpc(client: TestClient, method: str, params: dict[str, Any] | None = None,
        **headers: str) -> dict[str, Any]:
    """One JSON-RPC call that must reach the transport. Returns the whole envelope.

    A 200 here says the request got through both doors — it does NOT say the call succeeded. A
    JSON-RPC error and a refused tool both arrive with status 200, which is what the envelope is
    for, and asserting the status separately is how a 401 stops being mistaken for a refusal.
    """
    body = envelope(method, params)
    response = post(client, body, **headers)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["id"] == body["id"], f"answered {answer['id']}, asked {body['id']}"
    return answer


def call(client: TestClient, name: str, **arguments: Any) -> tuple[bool, str, dict | None]:
    """One tool call. Returns (is_error, the text block, the structured content)."""
    result = rpc(client, "tools/call", {"name": name, "arguments": arguments})["result"]
    return (
        bool(result.get("isError")),
        str(result["content"][0]["text"]),
        result.get("structuredContent"),
    )


def ok(client: TestClient, name: str, **arguments: Any) -> dict[str, Any]:
    """One tool call that must succeed, as its structured content.

    The structured content and the text block are built from one dict in `tools._ok`, so reading
    one of them is reading both. `text_of` is for the tests that say so out loud.
    """
    errored, text, structured = call(client, name, **arguments)
    assert not errored, f"{name} refused: {text}"
    assert structured is not None, f"{name} returned no structured content"
    return structured


def refused(client: TestClient, name: str, **arguments: Any) -> str:
    """One tool call that must be refused, as the sentence it was refused with.

    That sentence is the assertion in almost every failure test here: it is `errors.py`'s, in
    `[code] text` form, and it is compared against `errors.<factory>(...).bracketed` rather than
    against a substring — a refusal that got reworded on the way through the tool layer is exactly
    the failure this door was built to make impossible.
    """
    errored, text, structured = call(client, name, **arguments)
    assert errored, f"{name} was expected to refuse and did not: {text}"
    assert structured is None, "a refusal carries a sentence, not structured content"
    return text


def text_of(client: TestClient, name: str, **arguments: Any) -> str:
    """The text block of a successful call — the JSON an assistant reads, as text."""
    errored, text, _structured = call(client, name, **arguments)
    assert not errored, f"{name} refused: {text}"
    return text


def read_resource(client: TestClient, uri: str) -> dict[str, Any]:
    """One `resources/read`, as the single content block this server's resources return."""
    return rpc(client, "resources/read", {"uri": uri})["result"]["contents"][0]
