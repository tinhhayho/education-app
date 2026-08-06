"""The three things people actually ask for, as prompts a client can offer by name.

Each one hands back a playbook from `content.py` — the same words `wr://playbooks/{name}` serves.
A prompt is a starting instruction and not a script: every step in these asks the person a question
whose answer only they have, which is why none of them is a tool that "does Friday".

`read-back` has no prompt of its own. It is one paragraph and it belongs at the END of the Friday
run rather than at the start of anything; it is on the resource list as `wr://playbooks/read-back`
for a client that wants to quote it.
"""
from __future__ import annotations

from mcp.server.mcpserver.prompts import base

from .. import weekfs
from . import content as texts
from .app import SERVER
from .auth import current_ctx, current_principal_mcp


@SERVER.prompt(
    name="friday",
    title="It is Friday, help me write this week",
    description=(
        "Write this week's report with the person, task by task, and read the loose ends back to "
        "them at the end."
    ),
)
def friday() -> list[base.Message]:
    """The Friday playbook, unchanged."""
    return [base.UserMessage(texts.FRIDAY)]


@SERVER.prompt(
    name="start_my_week",
    title="Start my week",
    description=(
        "Get this week's form open — a first week for somebody new, or this week's carried-forward "
        "board for everybody else — and then go through the Friday steps."
    ),
)
def start_my_week() -> list[base.Message]:
    """The onboarding steps for THIS person, then the Friday playbook.

    The steps differ on somebody's first day, and which day it is is a fact about their folder, so
    it is read here rather than hedged in the text. Everything after step one is the same either
    way, which is why this ends by pointing at Friday rather than repeating it.
    """
    ctx = current_ctx()
    who = current_principal_mcp().username
    have = bool(weekfs.week_files(ctx.data_dir, who))
    steps = "\n".join(f"{n}. {step}" for n, step in enumerate(texts.onboarding_steps(have), 1))
    return [base.UserMessage(
        f"# Start {who}'s week\n\n{steps}\n\n"
        f"Then follow the Friday playbook (`wr://playbooks/friday`) for the rest: ask what "
        f"happened task by task, write only what they tell you, and read the loose ends back."
    )]


@SERVER.prompt(
    name="catch_up",
    title="What did I finish, and what is stuck?",
    description=(
        "Read the newest week back: what finished, what left the board with no outcome recorded, "
        "and what is blocked and on whom."
    ),
)
def catch_up() -> list[base.Message]:
    """The catch-up playbook, unchanged."""
    return [base.UserMessage(texts.CATCH_UP)]


PROMPT_NAMES = ("friday", "start_my_week", "catch_up")
