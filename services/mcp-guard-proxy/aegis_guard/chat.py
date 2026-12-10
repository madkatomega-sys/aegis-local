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

A tree tag (A3, "v2.") also names the chat's parent, its root and its role: a subagent's chat is a
child of the chat that started it, and its role is the OpenCode agent it runs as. The plugin reads
all three from OpenCode's own record of the session, not from anything the model writes, and signs
them with the rest, so a model can't claim a different role or step out of its tree. The guard then
gives a subagent its own breaker and its role's tools, counts its calls against every chat above it,
and shares one taint across the tree.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from typing import Any

TAG_ARG = "_aegis_chat"
_CHAT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ROLE = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class Tag:
    chat: str
    turn: str | None = None
    parent: str | None = None  # the chat that started this one, for a subagent's chat
    root: str | None = None  # the chat at the top of the tree; the chat itself when it has no parent
    role: str | None = None  # the OpenCode agent this chat runs as

    @property
    def top(self) -> str:
        return self.root or self.chat


def sign_tree(chat: str, token: str, *, parent: str = "", root: str = "", role: str = "", turn: str = "") -> str:
    """A tree tag: "v2.<chat>.<parent>.<root>.<role>.<turn>.<hex HMAC-SHA256 of
    'aegis-chat2:<chat>:<parent>:<root>:<role>:<turn>'>". parent, role and turn may be empty; root is
    the chat itself when it has no parent."""
    root = root or chat
    signed = f"aegis-chat2:{chat}:{parent}:{root}:{role}:{turn}"
    mac = hmac.new(token.encode(), signed.encode(), hashlib.sha256).hexdigest()
    return f"v2.{chat}.{parent}.{root}.{role}.{turn}.{mac}"


def _tree(tag: str, token: str) -> Tag | None:
    parts = tag.split(".")
    if len(parts) != 7:
        return None
    _, chat, parent, root, role, turn, _mac = parts
    if not (_CHAT_ID.fullmatch(chat) and _CHAT_ID.fullmatch(root)):
        return None
    if (parent and not _CHAT_ID.fullmatch(parent)) or (role and not _ROLE.fullmatch(role)):
        return None
    if (turn and not _CHAT_ID.fullmatch(turn)) or (not parent) != (root == chat) or parent == chat:
        return None  # a chat with no parent is its own root; a child's root is above it
    expected = sign_tree(chat, token, parent=parent, root=root, role=role, turn=turn)
    if not hmac.compare_digest(tag, expected):
        return None
    return Tag(chat, turn or None, parent or None, root, role or None)


def sign(chat: str, token: str, turn: str | None = None) -> str:
    """The tag the plugin sends for `chat`: "<chat>.<hex HMAC-SHA256 of 'aegis-chat:<chat>'>", or with
    a turn, "<chat>.<turn>.<hex HMAC-SHA256 of 'aegis-chat:<chat>:<turn>'>"."""
    signed = f"aegis-chat:{chat}" if turn is None else f"aegis-chat:{chat}:{turn}"
    mac = hmac.new(token.encode(), signed.encode(), hashlib.sha256).hexdigest()
    return f"{chat}.{mac}" if turn is None else f"{chat}.{turn}.{mac}"


def split(params: dict[str, Any], token: str) -> tuple[dict[str, Any], Tag | None, str | None]:
    """Take the chat tag out of a tools/call's arguments.

    Returns (params without the tag, the tag or None, a problem or None). The tag is always removed,
    so it never reaches the call digest or the upstream worker."""
    arguments = params.get("arguments")
    if not isinstance(arguments, dict) or TAG_ARG not in arguments:
        return params, None, None
    arguments = dict(arguments)
    tag = arguments.pop(TAG_ARG)
    params = {**params, "arguments": arguments}
    if not isinstance(tag, str):
        return params, None, "the chat tag is malformed"
    if tag.startswith("v2."):
        tree = _tree(tag, token)
        return (params, tree, None) if tree else (params, None, "the chat tag isn't signed by the Aegis plugin")
    head, _, _mac = tag.rpartition(".")
    chat, dot, turn = head.partition(".")
    valid = _CHAT_ID.fullmatch(chat) and (not dot or _CHAT_ID.fullmatch(turn))
    if not valid or not hmac.compare_digest(tag, sign(chat, token, turn if dot else None)):
        return params, None, "the chat tag isn't signed by the Aegis plugin"
    return params, Tag(chat, turn if dot else None), None
