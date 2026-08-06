"""What an assistant can read without calling anything: the form, the vocabulary, the laws.

A resource here is a document, not an operation. Nothing below reads anybody's week, nothing below
depends on who is asking, and nothing below writes. That is the line: a question about SOMEBODY —
their manual with their next free id, their weeks — is a tool, because the answer is about them.

`wr://manual` and `wr://sample-week` are built from week.py's own constants through week.py's own
`_form_text`, and never written out again here. A second copy of the form's text is a second answer
to what the form says, and this server is not allowed to have one.
"""
from __future__ import annotations

import json

from mcp.server.mcpserver.exceptions import ResourceNotFoundError

from . import content as texts
from .app import SERVER
from .auth import current_ctx

# The week `wr://sample-week` is written for, and the name on it. Both fixed, so this document is
# the same bytes on every machine on every day — law 10. A sample that moved with the calendar
# would also read as a claim about the week somebody is in, which it is not: it is illustrative,
# and every line of it is meant to be overwritten.
SAMPLE_WHO = "example"
SAMPLE_ISO = "2026-W01"


@SERVER.resource(
    "wr://manual",
    name="manual",
    title="The form's manual, as a template",
    description=(
        "The instructions week.py prints at the top of every form, with its placeholders unfilled. "
        "Call get_form_manual() for the same text formatted for you, including your next free id."
    ),
    mime_type="text/markdown",
)
def manual() -> str:
    """week.py's MANUAL, line for line, with `{invoke}` `{who}` `{nextid}` left as they are."""
    mod = current_ctx().mod
    header = (
        "> This is the template. `get_form_manual()` returns it filled in for you — your name, "
        "this week, and the next free task id, which is a fact about your weeks and not a constant."
    )
    return "\n".join([header, ""] + list(mod.MANUAL))


@SERVER.resource(
    "wr://sample-week",
    name="sample-week",
    title="A filled-in week, as an example",
    description=(
        "One complete week file, built from week.py's own sample, for a made-up person in a fixed "
        "week. Illustrative only: it shows the shape of a filled form and is not a claim about "
        "anybody's work. start_week(sample=true) writes one of these as a real first week."
    ),
    mime_type="text/markdown",
)
def sample_week() -> str:
    """`week.py --new-week example 2026-W01 --sample`, without a folder and without a file.

    Assembled through `mod._form_text` — the function `cmd_new_week` calls — from `mod.SAMPLE` and
    `mod.SAMPLE_ASKS`, so it is the form week.py writes and not an imitation of it. The next free
    id is `_next_id([])`, which is what a person with no weeks would be told, and it is `T1` even
    though the example already uses `T1..T3`: the number counts the weeks on record, and there are
    none.
    """
    mod = current_ctx().mod
    domains = [(name, [(tid, title, list(fields)) for tid, title, fields in tasks])
               for name, tasks in mod.SAMPLE]
    asks = [(qid, text, list(fields)) for qid, text, fields in mod.SAMPLE_ASKS]
    return mod._form_text(SAMPLE_WHO, SAMPLE_ISO, domains, asks, mod._next_id([]))


@SERVER.resource(
    "wr://status-vocabulary",
    name="status-vocabulary",
    title="The status set, and what a blank one means",
    description=(
        "The six words a status may be, what each one means, which two close a task, and the two "
        "rules that catch people out: what a blank status is read as, and what happens to a word "
        "that is not in the set."
    ),
    mime_type="application/json",
)
def status_vocabulary() -> str:
    """The set out of week.py, and the rules about it out of content.py. Neither is retyped."""
    mod = current_ctx().mod
    payload = {
        "statuses": [
            {"word": word, "short": short, "meaning": meaning}
            for word, (short, meaning) in mod.STATUSES.items()
        ],
        "closed": list(mod.CLOSED),
        "blank": texts.BLANK_RULE,
        "unknown_word": texts.UNKNOWN_WORD_RULE,
        "closing_a_task": texts.CLOSED_RULE,
        "three_answers": texts.THREE_ANSWERS,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


@SERVER.resource(
    "wr://laws",
    name="laws",
    title="The laws, and the Never list",
    description=(
        "The rules that bind anything writing in this format, adapted to these tools. Read them "
        "before the first write, not after the first mistake."
    ),
    mime_type="text/markdown",
)
def laws() -> str:
    """`content.LAWS`. Authored once there and quoted here."""
    return texts.LAWS


@SERVER.resource(
    "wr://playbooks/{name}",
    name="playbook",
    title="One playbook",
    description=(
        "Step-by-step for the three things people actually ask for: `friday` (help me write this "
        "week), `catch-up` (what did I finish, what is stuck), `read-back` (read my report back "
        "before I send it)."
    ),
    mime_type="text/markdown",
)
def playbook(name: str) -> str:
    """One of `friday`, `catch-up`, `read-back`.

    An unknown name is `ResourceNotFoundError`, which the SDK turns into "invalid params" — the
    honest answer, because the caller asked for a document that does not exist rather than making
    a request this server refused.
    """
    try:
        return texts.PLAYBOOKS[name]
    except KeyError:
        raise ResourceNotFoundError(
            f"no playbook named {name!r}: there are {', '.join(sorted(texts.PLAYBOOKS))}."
        ) from None


# Every resource this module registers, static ones by URI. `mount_mcp` checks the list against the
# SDK's own, so a resource that was renamed shows up at startup and not on the first read.
RESOURCE_URIS = (
    "wr://manual",
    "wr://sample-week",
    "wr://status-vocabulary",
    "wr://laws",
)
PLAYBOOK_TEMPLATE = "wr://playbooks/{name}"
