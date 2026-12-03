"""Chat tags: which OpenCode chat a tool call belongs to.

OpenCode keeps one MCP connection to the guard for as long as its server runs, so every chat in the
GUI would otherwise share one guard session: one breaker, one call budget, one taint flag. The Aegis
OpenCode plugin (`.opencode/plugins/aegis-chat.ts`) adds a `_aegis_chat` argument to each guard
tool call: the chat's root session ID and an HMAC of it keyed with the client token. The model
never sees the client token, so it can't forge a tag to move a call into another chat's (cleaner)
state.

A call without a tag uses the connection's own session, as before. That is the stricter of the two:
everything the connection does counts against one breaker and one taint flag. A tag that doesn't
verify is refused.

The tag can also carry a turn: the ID of the user's latest message in the chat, which the plugin
learns from OpenCode when the user sends it (never from a subagent's prompt, which the model
writes). It is signed with the chat, so the model can't make one up. When the turn changes, the
guard lifts a stopped breaker for that chat: the user's next message is what resumes it.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

TAG_ARG = "_aegis_chat"
_CHAT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def sign(chat: str, token: str, turn: str | None = None) -> str:
    """The tag the plugin sends for `chat`: "<chat>.<hex HMAC-SHA256 of 'aegis-chat:<chat>'>", or with
    a turn, "<chat>.<turn>.<hex HMAC-SHA256 of 'aegis-chat:<chat>:<turn>'>"."""
    signed = f"aegis-chat:{chat}" if turn is None else f"aegis-chat:{chat}:{turn}"
    mac = hmac.new(token.encode(), signed.encode(), hashlib.sha256).hexdigest()
    return f"{chat}.{mac}" if turn is None else f"{chat}.{turn}.{mac}"


def split(params: dict[str, Any], token: str) -> tuple[dict[str, Any], str | None, str | None, str | None]:
    """Take the chat tag out of a tools/call's arguments.

    Returns (params without the tag, the chat ID or None, the turn or None, a problem or None). The
    tag is always removed, so it never reaches the call digest or the upstream worker."""
    arguments = params.get("arguments")
    if not isinstance(arguments, dict) or TAG_ARG not in arguments:
        return params, None, None, None
    arguments = dict(arguments)
    tag = arguments.pop(TAG_ARG)
    params = {**params, "arguments": arguments}
    if not isinstance(tag, str):
        return params, None, None, "the chat tag is malformed"
    head, _, _mac = tag.rpartition(".")
    chat, dot, turn = head.partition(".")
    valid = _CHAT_ID.fullmatch(chat) and (not dot or _CHAT_ID.fullmatch(turn))
    if not valid or not hmac.compare_digest(tag, sign(chat, token, turn if dot else None)):
        return params, None, None, "the chat tag isn't signed by the Aegis plugin"
    return params, chat, (turn if dot else None), None
