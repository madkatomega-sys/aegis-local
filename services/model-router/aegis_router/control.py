"""Breaks apart text in a chat that the model would read as its own control tokens.

llama-server turns text such as `<|im_start|>` or `<think>` into the real token wherever it appears, in any message
or tool description. A file, a test's output or a pasted page could then end its message and start one that claims
to be the system's. The guard already does this for untrusted content; here it is done for everything a tier is sent.
Only the shapes of control tokens are matched, so code such as `<|>` or `x <| y` is left as it is.

The shapes come from the catalog's model families, read from their files (tests/data/control-tokens.json, written
by docs/validation/control_tokens.py): `<|im_start|>` (Qwen), `<|turn>` and `<turn|>` (Gemma 4), the same
with full-width bars (DeepSeek), and named ones such as `<think>`, `<start_of_turn>` or `<bos>`.
"""

from __future__ import annotations

import re
from typing import Any

NAMED = (
    "think|tool_call|tool_response|tools|start_of_turn|end_of_turn|image_soft_token|bos|eos|pad|unk|mask"
    r"|tts_[a-z_]{1,30}"
)
CONTROL = re.compile(
    r"<(?=\|[^\s|<>]{1,40}\|?>)"  # <|im_start|>, <|turn>
    r"|<(?=[^\s|<>]{1,40}\|>)"  # <turn|>
    r"|<(?=\uff5c[^\s\uff5c<>]{1,40}\uff5c>)"
    rf"|<(?=/?(?:{NAMED})>)"
    r"|\[(?=/?(?:INST|SYS|AVAILABLE_TOOLS|TOOL_CALLS|TOOL_RESULTS)\])",
)
FIELDS = ("messages", "tools")  # what a chat template renders


def neutralize(text: str) -> str:
    return CONTROL.sub(lambda m: m.group(0) + " ", text)


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return neutralize(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def without_control(body: dict[str, Any]) -> dict[str, Any]:
    """The request, with control text broken apart in its messages and tools."""
    return {**body, **{k: _clean(body[k]) for k in FIELDS if k in body}}
