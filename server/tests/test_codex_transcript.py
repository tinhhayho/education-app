"""One Friday, end to end, through the stdio bridge — and the transcript of it, kept as a file.

This is the session the whole phase exists for. An agent that speaks stdio starts the bridge on
`/usr/bin/python3`, connects to a real server on a real port, reads the manual and the Friday
playbook, finds out who it is, opens this week's form, writes down what the person dictated, asks
week.py what it makes of it, and reads the report back. Every step is a real message on a real
pipe; nothing here calls a function in-process.

**Why a golden file.** Each step is asserted on its own below — the carried board arrives with
`did` and `effort` blank, the saved file is byte for byte what was dictated, the summary line is
the line `python3 week.py nora` prints. What those assertions cannot do is notice that the whole
conversation changed shape: a field renamed, a sentence reworded, a step that quietly started
answering something else. The transcript is the record of what an assistant is told across a whole
session, and a diff of it is the only place that shows up.

Two hashes are the only volatile things in it — a revision and a commit — and both are normalised,
because the point of this file is the words and not the SHA-256 of a byte that changed. Everything
else is frozen: the clock is `$WEEKLY_FAKE_NOW`, the weeks are this repository's four fixtures, and
week.py is deterministic by law.

Regenerate with:

    WR_UPDATE_GOLDEN=1 server/.venv/bin/python -m pytest server/tests/test_codex_transcript.py

and READ THE DIFF before keeping it. A golden that is regenerated without being read is a file
that agrees with whatever the code does now, which is not a test of anything.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import textwrap
from pathlib import Path

import pytest
from fastapi import FastAPI

from server import __version__, auth, weekfs
from server.config import Config
from server.mcp import content as texts

from .conftest import TIMEZONE, run_weekpy
from .live import Bridge, free_port, serving

# Monday of 2026-W33, the morning after the week this repository's newest fixture covers. Monday
# on purpose: this week has no file yet, so `start_week()` really writes one and the carried board
# is a fact about the file it just made.
MONDAY_W33 = "2026-08-10T09:00:00"

GOLDEN = Path(__file__).resolve().parent / "golden" / "codex_friday.txt"
UPDATE = "WR_UPDATE_GOLDEN"

# What the person said, as they said it. Dictation, not summary: every word of a `did` line is
# theirs, which is why this is a constant in the test rather than something composed from the
# week's contents.
DICTATED_T5 = (
    "drew the new bus layout with the PMIC on its own segment; the NTC stays where it is"
)
DICTATED_NEXT_T5 = "take it to the design review on the 14th"


@pytest.fixture
def port() -> int:
    return free_port()


@pytest.fixture
def cfg(scratch: Path, port: int) -> Config:
    return Config(data_dir=scratch / "data", timezone=TIMEZONE, bind="127.0.0.1", port=port)


@pytest.fixture
def session(app: FastAPI, port: int, conn, reporter, seeded_dir, fake_now):
    """The server up on a port, a token for `nora`, and the clock on Monday morning."""
    fake_now(MONDAY_W33)
    secret, _id = auth.create_token(conn, int(reporter["id"]), "codex")
    with serving(app, port) as base:
        yield f"{base}/mcp", secret


class Transcript:
    """The session as a document: one block per step, in the order they happened."""

    def __init__(self) -> None:
        self.blocks: list[str] = []

    def step(self, title: str, *lines: str) -> None:
        self.blocks.append("\n".join([f"--- {title} ---", *lines]))

    def block(self, title: str, body: str) -> None:
        """A whole document — a week file, the plain-text report — fenced so a diff reads."""
        self.blocks.append(
            "\n".join([f"--- {title} ---", "<<<", body.rstrip("\n"), ">>>"])
        )

    def text(self) -> str:
        return "\n\n".join(self.blocks) + "\n"


def steady(text: str) -> str:
    """The transcript with the four volatile things in it named rather than spelled out.

    A revision is the SHA-256 of the bytes and a commit is git's hash of a tree that carries a
    timestamp; both change on every run. The port is whatever the OS handed out, and it appears in
    `html_url` because that is a real link to a real server. The version is this build's.

    Nothing else here moves: the clock is frozen, the weeks are the four fixtures, and week.py is
    deterministic by law — so everything that is not on this list is compared as it stands.
    """
    text = re.sub(r"\b[0-9a-f]{64}\b", "<revision>", text)
    text = re.sub(r"\b[0-9a-f]{12,40}\b", "<commit>", text)
    text = re.sub(r"http://127\.0\.0\.1:\d+", "http://<server>", text)
    return text.replace(__version__, "<version>")


def summarise(name: str, document: str) -> list[str]:
    """A long static document, as the three facts a diff would want about it."""
    lines = document.splitlines()
    return [
        f"{name}: {len(lines)} lines",
        f"first: {lines[0]}",
        f"last: {lines[-1]}",
    ]


def fields(payload: dict, *names: str) -> list[str]:
    return [f"{name}: {json.dumps(payload[name], ensure_ascii=False)}" for name in names]


def test_the_friday_session(session, seeded_dir, data_dir):
    url, token = session
    seen = Transcript()

    with Bridge(url, token) as bridge:
        # 1. Connect. Nothing else happens until this has.
        hello = bridge.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "codex", "version": "1"},
        })["result"]
        bridge.notify("notifications/initialized")
        bridge.nothing_more()
        seen.step(
            "initialize",
            f"protocolVersion: {hello['protocolVersion']}",
            f"serverInfo: {hello['serverInfo']['name']} {hello['serverInfo']['version']}",
            *textwrap.wrap(f"instructions: {hello['instructions']}", 96),
        )

        # 2. Read the form's own manual, and the playbook for what is about to happen.
        manual = bridge.request("resources/read", {"uri": "wr://manual"})["result"]["contents"][0]
        seen.step("resources/read wr://manual", f"mimeType: {manual['mimeType']}",
                  *summarise("manual", manual["text"]))

        friday = bridge.request("prompts/get", {"name": "friday"})["result"]
        message = friday["messages"][0]
        assert message["content"]["text"] == texts.FRIDAY
        seen.step("prompts/get friday", f"role: {message['role']}",
                  *summarise("friday", message["content"]["text"]))

        # 3. Who am I, and what week is it here?
        me = bridge.call("whoami")
        seen.step(
            "tools/call whoami",
            *fields(me, "who", "display_name", "role", "current_iso", "week_span", "locks_at",
                    "timezone", "have_weeks", "can_read"),
            f"capabilities: {len(me['capabilities'].splitlines())} lines, "
            f"first: {me['capabilities'].splitlines()[0]}",
        )
        assert me["capabilities"] == texts.CAPABILITIES

        # 4. Open this week's form. It is Monday, so there is none yet and week.py writes one.
        started = bridge.call("start_week")
        assert started["created"] is True
        assert started["filename"] == "nora-2026-W33.md"
        form = started["content"]
        body = form[form.index("# nora"):]
        assert "[T5]" in body and "[T3]" in body, "the open board came forward"
        assert "[T1]" not in body, "a task closed in W32 stays in the week that closed it"
        for line in body.splitlines():
            if line.startswith(("- did:", "- effort:")):
                assert line in ("- did:", "- effort:"), f"carried forward: {line!r}"
        seen.step("tools/call start_week",
                  *fields(started, "created", "who", "iso", "filename", "carry", "tool_output",
                          "state", "revision"))
        seen.block("the form week.py wrote", form)

        # 5. Write down what they said. Their words, in their file, and nothing else touched.
        filled = form.replace(
            "### [T5] I2C: move the PMIC bus off the shared segment\n"
            "- status: wip\n"
            "- did:\n"
            "- next: write it up for the design review on the 14th\n",
            "### [T5] I2C: move the PMIC bus off the shared segment\n"
            "- status: wip\n"
            f"- did: {DICTATED_T5}\n"
            f"- next: {DICTATED_NEXT_T5}\n",
        )
        # "deliberately parked", which is not the same answer as the blank it replaces.
        filled = filled.replace(
            "### [T3] bring up the console UART on the dev board\n- status: blocked\n- did:\n",
            "### [T3] bring up the console UART on the dev board\n- status: blocked\n- did: -\n",
        )
        assert filled != form and DICTATED_T5 in filled

        saved = bridge.call("write_draft", content=filled, if_match=started["revision"])
        stored = (seeded_dir / "weeks" / "nora-2026-W33.md").read_bytes()
        assert stored == filled.encode("utf-8"), "byte for byte what was dictated"
        assert saved["revision"] == weekfs.sha256_bytes(stored)
        assert saved["unchanged"] is False
        seen.step("tools/call write_draft",
                  *fields(saved, "who", "iso", "filename", "revision", "bytes", "state",
                          "unchanged", "commit", "error"),
                  f"findings: {json.dumps(saved['findings'], ensure_ascii=False)}",
                  f"warnings: {json.dumps(saved['warnings'], ensure_ascii=False)}")
        seen.block("the file as it now stands", stored.decode("utf-8"))

        # 6. Ask week.py what it makes of the saved file. Nothing is written.
        checked = bridge.call("validate_draft")
        seen.step("tools/call validate_draft",
                  *fields(checked, "who", "iso", "filename", "checked", "counts_by_kind", "note"),
                  f"findings: {json.dumps(checked['findings'], ensure_ascii=False)}")

        # 7. Read the report back: the line week.py prints, and the block that goes in the email.
        shown = bridge.call("preview")
        printed = run_weekpy(data_dir, "nora")
        assert printed.returncode == 0, printed.stderr
        assert printed.stdout.strip() == f"wrote nora-weekly.html — {shown['summary_line']}"
        seen.step("tools/call preview",
                  *fields(shown, "who", "iso", "summary_line", "html_url", "filename", "revision"))
        seen.block("plain_text — what goes in the email", shown["plain_text"])

        report = bridge.call("get_report")
        assert report["weeks"] == 5
        assert report["summary_line"] == shown["summary_line"]
        assert report["plain_text"] == shown["plain_text"]
        seen.step("tools/call get_report",
                  *fields(report, "who", "weeks", "board", "finished", "loose", "summary_line",
                          "html_url"))

        assert bridge.close() == 0

    # The pipe carried nothing but newline-delimited JSON from beginning to end.
    assert all(line.endswith("\n") and line.count("\n") == 1 for line in bridge.raw)
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in bridge.raw)

    compare(steady(seen.text()))


def compare(transcript: str) -> None:
    """The transcript against the golden file, or the golden file against the transcript."""
    if os.environ.get(UPDATE):
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(transcript, encoding="utf-8")
        pytest.fail(
            f"{UPDATE} was set: {GOLDEN} has been rewritten. Read `git diff -- {GOLDEN}` before "
            f"keeping it, then run the test again without {UPDATE}."
        )

    assert GOLDEN.is_file(), (
        f"there is no golden transcript at {GOLDEN}. Write one with "
        f"`{UPDATE}=1 server/.venv/bin/python -m pytest server/tests/test_codex_transcript.py`."
    )
    expected = GOLDEN.read_text(encoding="utf-8")
    if transcript == expected:
        return
    diff = "\n".join(difflib.unified_diff(
        expected.splitlines(), transcript.splitlines(),
        fromfile=f"{GOLDEN.name} (recorded)", tofile="this run", lineterm="",
    ))
    pytest.fail(
        "the Friday session no longer reads the way it did.\n\n"
        f"{diff}\n\n"
        "If the change is intended, regenerate with "
        f"`{UPDATE}=1 server/.venv/bin/python -m pytest server/tests/test_codex_transcript.py` "
        "and READ THE DIFF — this file is what an assistant is told across a whole session."
    )
