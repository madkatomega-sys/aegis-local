"""Relays a tier's streamed reply, and breaks and corrects one that loops; see loops.py.

A loop in the answer is cut where it began, and the model is asked to go on from there; if it loops again,
to write an ending. An answer still well short of the length the user asked for is gone on with more often,
and if it gets nowhere it is asked for something new, with less of the earlier replies in view to copy. A
loop in its thinking is ended, and it is asked to answer without thinking. A tool call is sent on only once
it is whole, so one whose arguments loop is dropped and asked for again. After `retries` of one of these the
reply ends with a note, rather than run on. When the user only asks for more, what earlier replies said
counts as said.

A habit in a long answer (a phrase, or a way of starting sentences, that keeps coming back) cuts nothing:
the answer is paused at the end of a sentence and the model is asked to go on from there in other words.
The client sees one answer, with a short wait in it.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from typing import Any

import httpx

from aegis_router.loops import SENTENCE, WORD, LoopConfig, Watch, only_continues, wanted

KEEP_ALIVE_SECONDS = 2.0
ENDING_TOKENS = 200
STUCK_WORDS = 40  # fewer new words than this between two cuts is getting nowhere
KEPT_WORDS = 120  # of each earlier reply, when asking for something new
ENVELOPE = ("id", "object", "created", "model")
# Where a tier puts the model's thinking: llama-server's name, then vLLM's newer one. Passed on under the first.
REASONING = ("reasoning_content", "reasoning")


def _reasoning(delta: dict[str, Any]) -> str:
    """Take the thinking out of a delta, whichever name the tier used. A server moving from one name to the
    other may send both with the same text, so the first one set is used, not both."""
    found = [delta.pop(key, None) for key in REASONING]
    return next((str(text) for text in found if text), "")


GAVE_UP = "[Aegis ended this reply: it kept repeating itself. Ask for one specific part next, or start a new chat.]"
ASK = {
    "content": "Your reply above began to repeat itself and was cut there. Go on from exactly where it stops, with "
    "what hasn't been said yet, in full sentences that don't start alike. Don't repeat or summarize any of it, and "
    "don't mention this message. If everything has been said, write one closing sentence and stop.",
    "new": "Your reply was cut because it copied what you had already written. Write something new: several paragraphs "
    "on a side of the subject you haven't written about yet, such as one place, person, event or thing, described "
    "closely. Open with different words, and follow on from the last sentence above. Don't repeat or summarize "
    "anything, and don't mention this message.",
    "ending": "Your reply above began to repeat itself again and was cut there. Write one or two closing sentences "
    "that follow from it, in different words, and stop. Don't mention this message.",
    "thinking": "You were repeating yourself while thinking, so thinking was stopped. Answer now, with what you have.",
    "call": "The tool call you were writing was dropped, because its arguments repeated themselves. Write it again, "
    "shorter and with no repetition, or answer without it. Don't mention this message.",
    "steer": "Go on from exactly where your reply above stops, as if nothing had interrupted it, with what hasn't "
    "been said yet. You have been {habit} again and again: from here on, don't. Vary how your sentences start and "
    "how they are built. Don't repeat or summarize anything, and don't mention this message.",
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


def again(payload: dict[str, Any], kind: str, said: str, phrase: str = "", length: int = 0) -> dict[str, Any]:
    """The same request, with what was said so far, asked to go on, or on the last try to end.

    Repetition penalties aren't used: a model gets round them by running words together ("thesea")."""
    out = dict(payload)
    if kind == "steer":
        ask = ASK[kind].format(habit=f"using {phrase}" if phrase.startswith('"') else phrase)
        phrase = ""
    else:
        ask = ASK[kind]
    ask += (
        f' You have used "{phrase}" too many times: don\'t use it, or that kind of sentence, again.' if phrase else ""
    )
    if length and kind in ("content", "new"):
        ask += f" Your reply has about {len(WORD.findall(said))} words so far; the user's message mentions {length}."
    if kind in ("new", "ending") and only_continues(payload.get("messages")):
        out["messages"] = [_shortened(m) for m in payload["messages"]]
    said_message = [{"role": "assistant", "content": said}] if said.strip() else []
    out["messages"] = [*(out.get("messages") or []), *said_message, {"role": "user", "content": ask}]
    out["chat_template_kwargs"] = {**(payload.get("chat_template_kwargs") or {}), "enable_thinking": False}
    if kind == "ending":
        out["max_tokens"] = min(ENDING_TOKENS, int(payload.get("max_tokens") or ENDING_TOKENS))
    return out


def _shortened(message: Any) -> Any:
    """An earlier reply's last words, so that it can be followed but not copied. Other messages stay as they are."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return message
    said = message.get("content")
    starts = [m.start() for m in WORD.finditer(said)] if isinstance(said, str) else []
    return {**message, "content": "[...] " + said[starts[-KEPT_WORDS] :]} if len(starts) > KEPT_WORDS else message


def _sse(data: dict[str, Any]) -> bytes:
    return b"data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n\n"


class Relay:
    def __init__(self, send: Send, payload: dict[str, Any], config: LoopConfig, log: Callable[[str], None]) -> None:
        self.send, self.payload, self.config, self.log = send, payload, config, log
        self.text = Watch(config, phrases=True)
        self.shown = ""  # what the client has of the answer
        self._partial = ""  # after a cut, an unfinished sentence: shown once it's whole, dropped if it's cut
        self._after_cut = self._ending = False
        self._stuck = self._cut_at = 0
        messages = payload.get("messages")
        self.wanted = wanted(messages)
        self.continues = only_continues(messages)
        if self.continues:
            for message in messages:
                if isinstance(message, dict) and message.get("role") == "assistant":
                    content = message.get("content")
                    self.text.remember(content if isinstance(content, str) else "")
        self.envelope: dict[str, Any] = {}
        self._beat = time.monotonic()

    def _chunk(self, delta: dict[str, Any], finish: str | None = None) -> bytes:
        return _sse({**self.envelope, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

    async def stream(self, upstream: httpx.Response) -> AsyncIterator[bytes]:
        tries = {"content": 0, "thinking": 0, "call": 0, "steer": 0}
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
                if self.kind == "steer":
                    self.log(f"habit: {self.text.paused}, after {len(self.text.released)} characters; paused to steer")
                else:
                    rule = self._watch().looping
                    self.log(
                        f"loop in {self.kind} ({rule}), after {len(self.text.released)} characters; "
                        f"try {tries[self.kind]}"
                    )
                phrase = self.text.paused if self.kind == "steer" else self.text.phrase
                if self.kind == "steer":
                    if rest := self._show("", final=True):  # an unfinished sentence from after a cut, now whole
                        yield self._chunk({"content": rest})
                    ask = "steer"
                elif self.kind == "content":
                    self.text.released, self._partial = self.shown, ""
                    ask = self._next(tries["content"])
                    self._after_cut = True
                else:
                    ask = self.kind if tries[self.kind] <= self.config.retries else ""
                glue = self._glue(self.kind == "steer")
                following = None
                if ask:
                    self.log(f"asked for: {ask}")
                    try:
                        following = await self.send(again(self.payload, ask, self.shown, phrase, self.wanted))
                    except httpx.HTTPError as exc:
                        self.log(f"couldn't go on after a loop: {exc}")
                if following is None or following.status_code != 200:
                    if following is not None:
                        await following.aclose()
                    if self.kind != "steer" and not (
                        self._ending and 0 < self.wanted * self.config.enough <= self._cut_at
                    ):  # long enough as it is, or it was only paused
                        ends = len(self.shown) - len(self.shown.rstrip("\n"))
                        yield self._chunk({"content": "\n" * (max(0, 2 - ends) if self.shown else 0) + GAVE_UP})
                    yield self._chunk({}, "stop")
                    break
                upstream = following
                if self.kind == "steer":
                    self.text.go_on()
                else:
                    self.text.resume()
                if glue and self.kind in ("content", "steer"):
                    self.text.released += glue
                    self.shown += glue
                    yield self._chunk({"content": glue})
            yield b"data: [DONE]\n\n"
        finally:
            await upstream.aclose()

    def _next(self, cuts: int) -> str:
        """What to ask for after a cut in the answer, or nothing, to end it."""
        words = len(WORD.findall(self.shown))
        self._stuck = self._stuck + 1 if words - self._cut_at < STUCK_WORDS else 0
        self._cut_at = words
        if self._ending:
            return ""
        short = words < (self.wanted * self.config.enough or (STUCK_WORDS if self.continues else 0))
        if short and cuts <= self.config.corrections and self._stuck < 3:
            return "new" if self._stuck else "content"
        if cuts == 1:
            return "content"
        self._ending = True
        return "ending"

    def _show(self, text: str, final: bool = False) -> str:
        """The part of the answer's next text to send: all of it, or after a cut only whole sentences."""
        if self._after_cut:
            text, self._partial = self._partial + text, ""
            if not final:
                ends = [m.end() for m in SENTENCE.finditer(text)]
                upto = ends[-1] if ends else 0
                text, self._partial = text[:upto], text[upto:]
        self.shown += text
        return text

    def _watch(self) -> Watch:
        if self.kind == "call":
            return next(w for w in self.calls.values() if w.looping)
        return self.thinking if self.kind == "thinking" else self.text

    def _call_watch(self, name: str) -> Watch:
        prose = name.endswith(self.config.prose_tools) if self.config.prose_tools else False
        return Watch(self.config, 1 if prose else self.config.code_factor)

    def _glue(self, paused: bool = False) -> str:
        said = self.shown
        if not said or said[-1].isspace():
            return ""
        if paused:  # in the middle of a paragraph
            return " "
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
                thought, said = _reasoning(delta), delta.pop("content", None) or ""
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
                if said and (shown := self._show(self.text.feed(said))):
                    yield self._chunk({**delta, "content": shown})
                    delta = {}
                if self.text.looping:
                    self.kind = "content"
                    return
                if self.text.paused and not (calls or finish):  # with those, the answer has ended anyway
                    self.kind = "steer"
                    return
                if calls or finish:
                    rest = self._show(
                        self.text.finish(), final=not (self.text.looping or (self._ending and finish == "length"))
                    )
                    if self._ending and finish == "length" and not self.text.looping:
                        finish, choices = "stop", [{**choices[0], "finish_reason": "stop"}]  # that limit was ours
                    if rest:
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
            if rest := self._show(self.text.finish(), final=True):
                yield self._chunk({"content": rest})
            for part in held:
                yield self._chunk(part)
