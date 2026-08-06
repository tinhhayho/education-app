"""The three things the JSON API and the web UI do identically, written once.

Not a place for "shared helpers". Each of these exists because the API and the browser ask the
same question of the same service function and must get the same answer down to the header: two
spellings of an ETag is two caches disagreeing about whether somebody's page has changed.
"""
from __future__ import annotations

from fastapi import Request, Response

from .. import services
from ..auth import Principal


def ctx_of(request: Request) -> services.Ctx:
    """The process state. Put on `app.state` by `create_app`; never built per request."""
    return request.app.state.ctx


def unquote(value: str) -> str:
    """`"9f8e…"` -> `9f8e…`. Browsers and `curl --etag-compare` quote these; humans do not.

    `W/` is stripped too. A weak validator on a week file would be a claim that two different
    revisions are equivalent enough, which is not a thing this server believes about anybody's
    text — but a client that sends one meant the revision inside it.
    """
    value = value.strip()
    if value.startswith("W/"):
        value = value[2:]
    return value.strip('"')


def report_response(
    ctx: services.Ctx, principal: Principal, who: str, if_none_match: str | None
) -> Response:
    """The rendered page, out of the cache, with the ETag that is the whole of `weeks/`.

    The bytes are handed over untouched. Nothing is injected into them and nothing ever will be:
    the six tabs, the folding and the timeline are week.py's page, and a server that added its own
    chrome inside it would be hand-editing the output — law 8, by another route. The web UI frames
    this in an iframe instead, which is why the toolbar is outside it.

    The ETag is deliberately coarse (anybody's file changing changes it): a page that is wrong for
    a week is worse than a render that costs a few milliseconds too often.
    """
    html, key = services.report_html(ctx, principal, who)
    etag = f'"{key}"'
    if if_none_match and unquote(if_none_match) == key:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(content=html, media_type="text/html; charset=utf-8", headers={"ETag": etag})
