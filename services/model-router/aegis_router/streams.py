"""Relays a tier's streamed reply, and breaks and corrects one that loops; see loops.py.

A loop in the answer is cut where it began, and the model is asked to go on from there; if it loops again,
to write an ending. A loop in its thinking is ended, and it is asked to answer without thinking. A tool call
is sent on only once it is whole, so one whose arguments loop is dropped and asked for again. After `retries`
of one of these the reply ends with a note, rather than run on. When the user only asks for more, what earlier
replies said counts as said.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from typing import Any

import httpx

from aegis_router.loops import LoopConfig, Watch, only_continues

KEEP_ALIVE_SECONDS = 2.0
ENDING_TOKENS = 200
ENVELOPE = ("id", "object", "created", "model")
GAVE_UP = "[Aegis ended this reply: it kept repeating itself. Ask for one specific part next, or start a new chat.]"
ASK = {
    "content": "Your reply above began to repeat itself and was cut there. Go on from exactly where it stops, with "
    "what hasn't been said yet, in full sentences that don't start alike. Don't repeat or summarize any of it, and "
    "don't mention this message. If everything has been said, write one closing sentence and stop.",
    "ending": "Your reply above began to repeat itself again and was cut there. Write one or two closing sentences "
    "that follow from it, in different words, and stop. Don't mention this message.",
    "thinking": "You were repeating yourself while thinking, so thinking was stopped. Answer now, with what you have.",
    "call": "The tool call you were writing was dropped, because its arguments repeated themselves. Write it again, "
    "shorter and with no repetition, or answer without it. Don't mention this message.",
}
Send = Callable[[dict[str, Any]], Awaitable[httpx.Response | None]]


async def events(upstream: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    async for line in upstream.aiter_lines():
        data = line[5:].strip() if line.startswith("data:") else ""
        if data == "[DONE]":
            return
        if data:
            try:
                event = json.loads(data)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event


def again(payload: dict[str, Any], kind: str, said: str, phrase: str = "") -> dict[str, Any]:
    """The same request, with what was said so far, asked to go on, or on the last try to end.

    Repetition penalties aren't used: a model gets round them by running words together ("thesea")."""
    out = dict(payload)
    ask = ASK[kind] + (
        f' You have used "{phrase}" too many times: don\'t use it, or that kind of sentence, again.' if phrase else ""
    )
    said_message = [{"role": "assistant", "content": said}] if said.strip() else []
    out["messages"] = [*payload.get("messages", []), *said_message, {"role": "user", "content": ask}]
    out["chat_template_kwargs"] = {**(payload.get("chat_template_kwargs") or {}), "enable_thinking": False}
    if kind == "ending":
        out["max_tokens"] = min(ENDING_TOKENS, int(payload.get("max_tokens") or ENDING_TOKENS))
    return out


def _sse(data: dict[str, Any]) -> bytes:
    return b"data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n\n"


class Relay:
    def __init__(self, send: Send, payload: dict[str, Any], config: LoopConfig, log: Callable[[str], None]) -> None:
        self.send, self.payload, self.config, self.log = send, payload, config, log
        self.text = Watch(config, phrases=True)
        messages = payload.get("messages")
        if only_continues(messages):
            for message in messages:
                if isinstance(message, dict) and message.get("role") == "assistant":
                    content = message.get("content")
                    self.text.remember(content if isinstance(content, str) else "")
        self.envelope: dict[str, Any] = {}
        self._beat = time.monotonic()

    def _chunk(self, delta: dict[str, Any], finish: str | None = None) -> bytes:
        return _sse({**self.envelope, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

    async def stream(self, upstream: httpx.Response) -> AsyncIterator[bytes]:
        tries = dict.fromkeys(ASK, 0)
        try:
            while True:
                self.thinking, self.calls, self.kind = Watch(self.config), {}, ""
                async with aclosing(self._one(upstream)) as chunks:
                    async for chunk in chunks:
                        yield chunk
                if not self.kind:
                    break
                await upstream.aclose()  # the tier stops generating
                tries[self.kind] += 1
                rule = self._watch().looping
                self.log(
                    f"loop in {self.kind} ({rule}), after {len(self.text.released)} characters; try {tries[self.kind]}"
                )
                glue = self._glue()
                following = None
                if tries[self.kind] <= self.config.retries:
                    try:
                        ask = "ending" if self.kind == "content" and tries["content"] > 1 else self.kind
                        following = await self.send(again(self.payload, ask, self.text.released, self.text.phrase))
                    except httpx.HTTPError as exc:
                        self.log(f"couldn't go on after a loop: {exc}")
                if following is None or following.status_code != 200:
                    if following is not None:
                        await following.aclose()
                    yield self._chunk({"content": glue + GAVE_UP})
                    yield self._chunk({}, "stop")
                    break
                upstream = following
                self.text.resume()
                if glue and self.kind == "content":
                    self.text.released += glue
                    yield self._chunk({"content": glue})
            yield b"data: [DONE]\n\n"
        finally:
            await upstream.aclose()

    def _watch(self) -> Watch:
        if self.kind == "call":
            return next(w for w in self.calls.values() if w.looping)
        return self.thinking if self.kind == "thinking" else self.text

    def _call_watch(self, name: str) -> Watch:
        prose = name.endswith(self.config.prose_tools) if self.config.prose_tools else False
        return Watch(self.config, 1 if prose else self.config.code_factor)

    def _glue(self) -> str:
        said = self.text.released
        if not said or said[-1].isspace():
            return ""
        return "\n\n" if said.rstrip()[-1:] in ".!?:\"'”’)]" else " "

    async def _one(self, upstream: httpx.Response) -> AsyncIterator[bytes]:
        """One answer from the tier. Ends early, with `self.kind` set, if it loops."""
        ended = False
        held: list[dict[str, Any]] = []  # the tool calls' events, until they are whole
        async with aclosing(events(upstream)) as incoming:
            async for event in incoming:
                choices = event.get("choices") or []
                self.envelope = self.envelope or {k: event[k] for k in ENVELOPE if k in event}
                if not choices or not isinstance(choices[0], dict):
                    yield _sse({**event, **self.envelope})  # usage, or an error
                    continue
                delta, finish = dict(choices[0].get("delta") or {}), choices[0].get("finish_reason")
                thought, said = delta.pop("reasoning_content", None) or "", delta.pop("content", None) or ""
                calls = delta.pop("tool_calls", None) or []
                if thought and (shown := self.thinking.feed(thought)):
                    yield self._chunk({**delta, "reasoning_content": shown})
                    delta = {}
                if self.thinking.looping:
                    self.kind = "thinking"
                    return
                if (said or calls or finish) and (rest := self.thinking.finish()):
                    yield self._chunk({**delta, "reasoning_content": rest})
                    delta = {}
                if said and (shown := self.text.feed(said)):
                    yield self._chunk({**delta, "content": shown})
                    delta = {}
                if self.text.looping:
                    self.kind = "content"
                    return
                if (calls or finish) and (rest := self.text.finish()):
                    yield self._chunk({**delta, "content": rest})
                    delta = {}
                if self.thinking.looping or self.text.looping:
                    self.kind = "thinking" if self.thinking.looping else "content"
                    return
                for call in calls:
                    function = call.get("function") or {}
                    watch = self.calls.setdefault(call.get("index", 0), self._call_watch(function.get("name") or ""))
                    watch.feed(function.get("arguments") or "")
                    if watch.looping:
                        self.kind = "call"
                        return
                if calls:
                    held.append({"tool_calls": calls})
                if finish:
                    for part in held:
                        yield self._chunk(part)
                    yield _sse({**event, **self.envelope, "choices": [{**choices[0], "index": 0, "delta": delta}]})
                    held, ended = [], True
                elif delta:
                    yield self._chunk(delta)
                elif time.monotonic() - self._beat > KEEP_ALIVE_SECONDS:
                    self._beat = time.monotonic()
                    yield b": waiting\n\n"  # a comment, so that the client sees the stream is alive
        if not ended:  # the tier stopped without saying so; pass on what there was
            if rest := self.thinking.finish():
                yield self._chunk({"reasoning_content": rest})
            if rest := self.text.finish():
                yield self._chunk({"content": rest})
            for part in held:
                yield self._chunk(part)
