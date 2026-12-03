"""Finds a reply that repeats itself, while it streams.

A model can fall into writing the same passage again and again, and can't tell from inside that it has.
This reads its words as they come and compares them with what the same reply has already said:

- passage:  a run of words that repeats earlier ones exactly, and goes on
- pattern:  the same few words come back again and again, with only a word or two changed between
- phrase:   the same longer phrase comes back again and again, a paragraph apart
- rewording: most of the latest words repeat earlier ones, with small changes between
- symbols:  a long stretch with hardly any letters or digits, over and over

Only a reply's own text is watched for phrases, and not its lists, which often have one in every item.

Below those limits, a long reply's own text is also watched for habits: a phrase, or a way of starting
sentences, that comes back too often across the whole reply but too far apart to be a loop. Nothing is
cut for a habit. The reply is paused at the end of the next sentence, so that it can be asked to go on in
other words (see streams.py).

Text that might be the start of a repeat is held back. If it turns out not to be one it is released; if
it is, it's dropped, so what was released is the reply up to where it began to repeat. Code and tables
repeat by nature, so there more is allowed, and rewording isn't
looked for. Everything here is deterministic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

WORD = re.compile(r"\w+(?:['’]\w+)*")
MORE = re.compile(
    r"(?:(?:ok|okay|yes|good|great|please|now|and|then)[,.!]? )*"
    r"(?:continue|keep (?:going|writing)|go on|carry on|more|next)\b"
)
REUSE = re.compile(
    r"\b(?:re\w+|again|whole|full|entire|everything|all|from the (?:start|top|beginning)|edit\w*|polish\w*|fix\w*|"
    r"expand\w*|version|quot\w+|copy|code|list|table|tests?)\b"
)
LISTED = re.compile(r"(?:[ \t]{2,}|[ \t]*(?:[-*+•|#>]+(?:[ \t]|$)))")  # how a line that isn't a paragraph starts
LENGTH = re.compile(r"\b(\d{1,3}(?:,\d{3})|\d{3,5})[ -]words?\b", re.I)
FENCE = re.compile(r"^[ \t]*(?:```|~~~)", re.M)
SENTENCE = re.compile(r"[.!?…][\"'”’)\]*_]*(?=\s)|\n")


@dataclass(frozen=True)
class LoopConfig:
    gram: int = 8  # this many words in a row, seen before, is the start of a repeat
    passage: int = 60  # a repeat of this many words is a loop
    pattern_gram: int = 4  # this many words in a row,
    pattern_gap: int = 24  # back again within this many,
    pattern_hold: int = 4  # are held from this time on
    pattern: int = 12  # and are a loop at this one
    phrase_gram: int = 6  # in paragraphs, this many words in a row,
    phrase_gap: int = 200  # back again within this many,
    phrase: int = 8  # are a loop at this time
    window: int = 240  # rewording looks at this many of the latest words
    share: float = 0.6  # and trips when this share of them repeats earlier ones
    symbols: int = 1200  # characters with no words in them
    code_factor: int = 6  # how much more a fenced block or a tool's arguments may repeat
    prose_tools: tuple[str, ...] = ()  # tools whose arguments are prose, by the end of their names
    retries: int = 2
    corrections: int = 6  # times an answer that is still short of the length asked for is gone on with
    enough: float = 0.8  # the share of that length from which it only needs an ending
    habit_gram: int = 5  # in a long reply's paragraphs, this many words in a row,
    habit: int = 4  # back this many times anywhere in it, are a habit,
    opening: int = 6  # and so are this many sentences that start with the same two words,
    opening_share: float = 0.15  # if they are this share of its sentences or more
    habit_after: int = 250  # a reply is long from this many words
    steers: int = 2  # times a reply is paused and asked to go on in other words

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> LoopConfig:
        raw = raw or {}
        known = {k: type(getattr(cls(), k))(v) for k, v in raw.items() if k in cls.__dataclass_fields__}
        if unknown := raw.keys() - known.keys() - {"enabled"}:
            raise ValueError(f"unknown loop settings: {sorted(unknown)}")
        return cls(**known)


def _latest(messages: Any) -> str:
    """What the user said last."""
    said = ""
    for message in messages if isinstance(messages, list) else []:
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(p.get("text") or "" for p in content if isinstance(p, dict))
            said = content if isinstance(content, str) else ""
    return said


def wanted(messages: Any) -> int:
    """How many words the user's latest message asks for, or 0 if it doesn't say. A long one may be pasted text."""
    said = _latest(messages)
    if len(said) > 1500:
        return 0
    return max((int(n.replace(",", "")) for n in LENGTH.findall(said)), default=0)


def only_continues(messages: Any) -> bool:
    """Whether the user's latest message asks for more and nothing else, so nothing need be said again."""
    words = " ".join(_latest(messages).lower().split()).lstrip("\"'“‘ ")  # `opencode run` puts a message in quotes
    return len(words.split()) <= 12 and bool(MORE.match(words)) and not REUSE.search(words)


class Watch:
    """One stream of text. `feed` returns what may be shown; `looping` says why to stop, once there is a reason."""

    def __init__(self, config: LoopConfig, factor: int = 1, phrases: bool = False) -> None:
        self.config, self.factor, self.phrases = config, factor, phrases
        self.looping = ""
        self.phrase = ""  # the one that looped
        self.released = ""
        self._buffer = ""  # not yet released
        self._read = 0  # how much of the buffer has been read as words
        self._words: list[str] = []
        self._starts: list[int] = []  # where in the buffer the last `gram` words start
        self._seen: dict[tuple[str, ...], int] = {}
        self._repeats: list[bool] = []
        self._recent = 0  # how many of the last `window` words repeat
        self._run = 0
        self._patterns: dict[tuple[str, ...], tuple[int, int]] = {}  # few words: last seen, times in a row
        self._pattern_until = -1  # the word up to which a pattern is being watched
        self._phrases: dict[tuple[str, ...], tuple[int, int]] = {}  # the same, for longer phrases
        self._joined = 0  # how many of the latest words have only spaces, commas or a line's end between them
        self._listed = False  # whether this line is part of a list, a table or the like
        self._first = False  # whether the latest word is the first of its line
        self._hold = -1  # where in the buffer the repeat being watched starts
        self._wordless = 0
        self._fenced = False
        self.paused = ""  # the habit for which the reply was paused, at the end of a sentence
        self._pending = ""  # a habit found, waiting for its sentence to end
        self._steers = 0
        self._stop_at = -1
        self._unsaid = ""  # what came after the pause
        self._habits: dict[tuple[str, ...], tuple[int, int]] = {}  # last seen, times
        self._openings: dict[tuple[str, ...], tuple[int, int]] = {}  # the sentence last seen in, times
        self._steered: dict[tuple[str, ...], int] = {}  # how many times each habit had been seen when told
        self._sentences = 0
        self._opening: list[str] = []
        self._new_sentence = True

    def feed(self, text: str) -> str:
        if self.looping or self.paused or not text:
            return ""
        self._buffer += text
        return self._scan(final=False)

    def finish(self) -> str:
        """The end of the stream. What is still held wasn't long enough to be a loop."""
        if self.looping:
            return ""
        if self.paused:  # the reply ended just after the pause: what came after it is shown after all
            rest, self.paused, self._unsaid = self._unsaid, "", ""
            self.released += rest
            return rest
        self._pending = ""  # the reply is ending anyway
        out = self._scan(final=True)
        if self.looping:
            return out
        rest, self._buffer, self._read, self._starts, self._hold = self._buffer, "", 0, [], -1
        self.released += rest
        return out + rest

    def remember(self, text: str) -> None:
        """Count this as already said, though not in this reply."""
        words = [m.group().lower() for m in WORD.finditer(text)]
        for i in range(len(words) - self.config.gram + 1):
            self._seen.setdefault(tuple(words[i : i + self.config.gram]), -1)

    def resume(self) -> None:
        """After a loop was cut: go on watching. What was said before still counts as said."""
        self.looping, self._buffer, self._read, self._starts, self._hold = "", "", 0, [], -1
        self._run = self._wordless = self._recent = 0
        self._patterns, self._pattern_until, self.phrase = {}, -1, ""
        self._phrases = {k: (last, min(times, self.config.phrase // 2)) for k, (last, times) in self._phrases.items()}
        self._repeats = [False] * len(self._repeats)
        self._fenced = len(FENCE.findall(self.released)) % 2 == 1
        self._new_sentence = True

    def go_on(self) -> None:
        """After a pause for a habit: go on watching. Nothing was cut, so everything counts as before."""
        self.paused, self._buffer, self._read, self._starts, self._hold, self._unsaid = "", "", 0, [], -1, ""
        self._new_sentence = True

    def _scan(self, final: bool) -> str:
        while match := WORD.search(self._buffer, self._read):
            if match.end() == len(self._buffer) and not final:
                break  # the word may not be whole yet
            self._gap(self._buffer[self._read : match.start()])
            if self.paused:
                return self._pause()
            if not self.looping:
                self._word(match.group().lower(), match.start())
            if self.looping:
                return self._cut()
            self._read = match.end()
        else:
            if final:
                self._gap(self._buffer[self._read :])
            elif len(self._buffer) - self._read > self.config.symbols * self._allowed():
                self._gap(self._buffer[self._read :])
                self._read = len(self._buffer)
            if self.paused:
                return self._pause()
            if self.looping:
                return self._cut()
        return self._release()

    def _allowed(self) -> int:
        return max(self.factor, self.config.code_factor if self._fenced else 1)

    def _gap(self, between: str) -> None:
        if len(FENCE.findall(between)) % 2:
            self._fenced = not self._fenced
        line = between.rpartition("\n")
        if line[1] or not self._words:
            self._listed, self._first = bool(LISTED.match(line[2])), True
        elif self._first:  # "1." or "1)"
            self._listed |= self._words[-1].isdigit() and between[:1] in (".", ")")
            self._first = False
        if between.strip(" ,") and between.strip(" ") != "\n":
            self._joined = 0
        if self.phrases and (ends := [m.end() for m in SENTENCE.finditer(between)]):
            self._new_sentence = True
            quiet = not (self.looping or self._run or self._fenced) and len(self._words) > self._pattern_until
            if self._pending and quiet:  # paused after the sentence, and the line's end if it's there
                self.paused, self._pending, self._stop_at = self._pending, "", self._read + ends[-1]
                self._steers += 1
                self._told()
                return
        marks = len("".join(between.split()))
        self._wordless = self._wordless + marks if marks > 40 else 0
        if self._wordless > self.config.symbols * self._allowed():
            self.looping = "symbols"
            if self._hold < 0:
                self._hold = self._read

    def _word(self, word: str, start: int) -> None:
        size, here = self.config.gram, len(self._words)
        if not self._run and here > self._pattern_until:
            self._hold = -1  # what was held wasn't a loop, though more text came before it could be released
        self._words.append(word)
        self._starts = [*self._starts, start][-size:]
        repeat = False
        if here + 1 >= size:
            gram = tuple(self._words[-size:])
            repeat = gram in self._seen
            self._seen.setdefault(gram, here)
        self._repeats.append(repeat)
        self._recent += repeat
        if here >= self.config.window:
            self._recent -= self._repeats[here - self.config.window]
        if repeat:
            if self._run == 0:
                if self._hold < 0:
                    self._hold = self._starts[0]
                self._run = size - 1
            self._run += 1
        else:
            self._run = 0
        self._joined += 1
        allowed = self._allowed()
        times = self._pattern(here)
        if times >= self.config.pattern_hold * allowed:
            if self._hold < 0:
                self._hold = self._starts[-self.config.pattern_gram]
            self._pattern_until = here + self.config.pattern_gap
        if times >= self.config.pattern * allowed:
            self.looping = "pattern"
        elif self._run >= self.config.passage * allowed:
            self.looping = "passage"
        elif allowed == 1 and self.phrases and self._phrase(here):
            self.looping, self.phrase = "phrase", " ".join(self._words[-self.config.phrase_gram :])
            if self._hold < 0:
                self._hold = self._starts[-self.config.phrase_gram]
        elif allowed == 1 and self._recent >= self.config.share * self.config.window:
            self.looping = "rewording"
            if self._hold < 0:
                self._hold = start
        if self.phrases and not self.looping and allowed == 1 and not self._listed:
            self._habit(word, here)

    def _habit(self, word: str, here: int) -> None:
        """Count the reply's phrases and sentence openings, and note one that has become a habit."""
        cfg = self.config
        found: list[tuple[tuple[str, ...], int, str]] = []
        grew = self._new_sentence or len(self._opening) < cfg.phrase_gram
        if self._new_sentence:
            self._opening, self._new_sentence = [word], False
        elif grew:
            self._opening.append(word)
        if grew and len(self._opening) == 2:
            key = ("^", *self._opening)
            self._sentences += 1
            last, times = self._openings.get(key, (-1, 0))
            if last < 0 or self._sentences - last > 2:  # sentences in a row that start alike are a figure, or a loop
                times += 1
            self._openings[key] = (self._sentences, times)
        if grew and len(self._opening) == cfg.phrase_gram:
            # Judged once the sentence's first words are known: when they are a whole phrase coming back, a
            # paragraph apart, the phrase rule counts them.
            key = ("^", *self._opening[:2])
            times = self._openings[key][1]
            close = self._phrases.get(tuple(self._opening), (-1, 0))[1] >= 2
            if not close and times >= cfg.opening and times >= cfg.opening_share * self._sentences:
                found.append((key, cfg.opening, f'starting sentences with "{" ".join(self._opening[:2])}"'))
        size = cfg.habit_gram
        few = tuple(self._words[-size:])
        if self._joined >= size and all(any(map(str.isalpha, w)) for w in few):
            last, times = self._habits.get(few, (-1, 0))
            if last < 0 or here - last > cfg.phrase_gap:  # closer together, the loop rules count it
                self._habits[few] = (here, times + 1)
                found.append((few, cfg.habit, f'"{" ".join(few)}"'))
        if self._pending or self._steers >= cfg.steers or len(self._words) < cfg.habit_after:
            return
        for key, limit, said in found:
            times = (self._openings if key[0] == "^" else self._habits)[key][1]
            if times >= self._steered.get(key, 0) + limit:
                self._pending = said
                return

    def _pattern(self, here: int) -> int:
        """How many times in a row the latest few words have come back, a short way apart."""
        size = self.config.pattern_gram
        few = tuple(self._words[-size:])
        if len(few) < size or not any(w.isalpha() for w in few):
            return 0  # rows of numbers do this
        last, times = self._patterns.get(few, (-1, 0))
        times = times + 1 if last >= 0 and here - last <= self.config.pattern_gap else 1
        self._patterns[few] = (here, times)
        return times

    def _phrase(self, here: int) -> bool:
        """Whether the latest words, all in one sentence of a paragraph, have come back too many times."""
        size = self.config.phrase_gram
        if self._joined < size or self._listed:
            return False
        few = tuple(self._words[-size:])
        last, times = self._phrases.get(few, (-1, 0))
        if last >= 0 and here - last < size or not all(any(map(str.isalpha, w)) for w in few):
            return False  # the same words overlapping, or numbers
        times = times + 1 if last >= 0 and here - last <= self.config.phrase_gap else 1
        self._phrases[few] = (here, times)
        return times >= self.config.phrase

    def _release(self) -> str:
        """Everything but the repeat being watched, or, with none, the last few words: the start of the next."""
        if self._run or len(self._words) <= self._pattern_until:
            upto = self._hold
        else:
            self._hold = -1
            upto = self._starts[0] if len(self._starts) == self.config.gram else 0
        out = self._buffer[:upto]
        self._drop(upto)
        self.released += out
        return out

    def _drop(self, upto: int) -> None:
        self._buffer = self._buffer[upto:]
        self._read -= upto
        self._starts = [s - upto for s in self._starts]
        if self._hold >= 0:
            self._hold -= upto

    def _told(self) -> None:
        """Every habit the model is told of when paused, the one found and its overlapping phrases, must
        come back as often again to count."""
        for counts, limit in ((self._habits, self.config.habit), (self._openings, self.config.opening)):
            for key, (_, times) in counts.items():
                if times >= self._steered.get(key, 0) + limit:
                    self._steered[key] = times

    def _pause(self) -> str:
        """Everything up to the end of the sentence; what came after it isn't shown, and is asked for again."""
        out, self._unsaid = self._buffer[: self._stop_at], self._buffer[self._stop_at :]
        self.released += out
        self._buffer, self._read, self._starts, self._hold = "", 0, [], -1
        return out

    def _cut(self) -> str:
        out = self._buffer[: max(self._hold, 0)]
        self.released += out
        self._buffer = ""
        return out
