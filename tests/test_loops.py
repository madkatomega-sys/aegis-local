"""Finding a reply that repeats itself, and breaking and correcting it as it streams."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from aegis_router import app as router_module
from aegis_router.loops import LoopConfig, Watch, only_continues, wanted
from aegis_router.routing import RouterConfig
from aegis_router.streams import GAVE_UP, again

CONFIG = LoopConfig(prose_tools=("writing__audit_draft",))
WORDS = [
    a + b
    for a in ["kal", "mor", "ten", "vis", "dro", "pel", "sun", "hak"]
    for b in ["ado", "ine", "uth", "ers", "oma", "ilt"]
]


def prose(count: int, seed: int = 1) -> str:
    """Sentences of made-up words, none of which repeats a run of words."""
    pick = random.Random(seed)  # noqa: S311 - made-up test text
    made = [" ".join(pick.choices(WORDS, k=pick.randint(6, 18))).capitalize() + "." for _ in range(count)]
    return " ".join(made)


PASSAGE = prose(9, seed=7)
LINES = " ".join(f"It is the silence of the {word}." for word in WORDS)


def watch(text: str, step: int = 7, factor: int = 1) -> tuple[str, str]:
    w = Watch(CONFIG, factor)
    shown = "".join(w.feed(text[i : i + step]) for i in range(0, len(text), step))
    shown += w.finish()
    assert shown == w.released
    return w.looping, shown


# -- the watch ----------------------------------------------------------------------------------


@pytest.mark.parametrize("step", [1, 3, 50, 10_000])
@pytest.mark.parametrize(
    "text",
    [
        "",
        "Hi",
        "Hello, world! ",
        prose(60),
        "a\n\n" + prose(3) + "\n",
        "日本語 " * 5,
        "---\n| a | b |\n" * 8,
        "0 0 0 1 " * 12,
    ],
)
def test_text_that_isnt_a_loop_is_unchanged(text, step):
    assert watch(text, step) == ("", text)


@pytest.mark.parametrize("step", [1, 9, 400])
def test_a_repeated_passage_is_cut_where_it_begins(step):
    start = prose(30)
    looping, shown = watch(f"{start} {PASSAGE} {prose(5, 3)} {PASSAGE} {PASSAGE}", step)
    assert looping == "passage" and shown.strip() == f"{start} {PASSAGE} {prose(5, 3)}"


@pytest.mark.parametrize("step", [1, 9, 400])
def test_lines_that_differ_by_a_word_are_cut_after_three(step):
    looping, shown = watch(f"{prose(20)} {LINES}", step)
    assert looping == "pattern"
    assert 3 <= shown.count("It is the silence") <= 4 and prose(20) in shown


def test_a_few_lines_that_start_alike_are_left_alone():
    speech = " ".join(f"We shall fight on the {word}, {prose(1, i)}" for i, word in enumerate(WORDS[:8]))
    assert watch(speech) == ("", speech)
    kept = " ".join(f"It is the silence of the {word}." for word in WORDS[:9])
    text = f"{prose(4)} {kept} {prose(4, 2)}"
    assert watch(text) == ("", text)  # held for a while, and then shown


def test_a_short_quotation_of_itself_is_left_alone():
    text = f"{prose(20)} {prose(3, 9)} {prose(20, 4)} {prose(3, 9)} {prose(8, 5)}"
    assert watch(text) == ("", text)


def test_a_reworded_loop_is_found():
    pick, base = random.Random(4), prose(6, 8).split()  # noqa: S311 - made-up test text
    rounds = []
    for _ in range(12):
        line = list(base)
        for at in range(5, len(line), 28):
            line[at] = pick.choice(WORDS) + "x"
        rounds.append(" ".join(line))
    assert watch(f"{prose(20)} " + " ".join(rounds))[0] in ("rewording", "passage")


def paragraphs(count: int, opening: str = "There is a particular way the sea holds", mark: str = "") -> str:
    return "\n\n".join(f"{mark}{opening} {WORDS[i]}. {prose(3, seed=50 + i)}" for i in range(count))


def phrases(text: str, step: int = 7) -> Watch:
    w = Watch(CONFIG, phrases=True)
    shown = "".join(w.feed(text[i : i + step]) for i in range(0, len(text), step)) + w.finish()
    assert shown == w.released
    return w


@pytest.mark.parametrize("step", [1, 7, 10_000])
def test_paragraphs_that_keep_opening_alike_are_cut_at_the_eighth(step):
    w = phrases(paragraphs(20), step)
    assert (w.looping, w.phrase) == ("phrase", "there is a particular way the")
    assert w.released == paragraphs(8)[: len(w.released)]
    assert w.released.count("There is a particular way") == 7 and w.released.endswith("\n\n")


@pytest.mark.parametrize(
    "text",
    [
        paragraphs(7),
        paragraphs(20, mark="- "),
        "\n".join(f"{i}. {p}" for i, p in enumerate(paragraphs(20).split("\n\n"), 1)),
        paragraphs(20, opening="Why it matters to you: this"),
        paragraphs(20, opening="See https://www.example.com/news/world/europe/latest"),
        paragraphs(20, mark="  "),
        paragraphs(20, mark="> "),
        "## The heading\n\n" + " ".join(["1 2 3 4 5 6 7 8"] * 3) + "\n\n" + prose(20),
        "\n\n".join(f"There is a way the sea holds {WORDS[i]}. {prose(30, seed=i)}" for i in range(12)),
    ],
)
def test_lists_labels_links_and_phrases_far_apart_are_left_alone(text):
    assert phrases(text).looping == ""


def test_after_a_cut_the_same_phrase_is_allowed_less():
    w = phrases(paragraphs(20))
    w.resume()
    assert w.looping == w.phrase == ""
    more = "\n\n".join(f"There is a particular way the sea holds {WORDS[i]}. {prose(3, seed=i)}" for i in range(20, 40))
    w.feed(more)
    assert w.looping == "phrase" and w.released.count("There is a particular way") == 7 + 3


def test_the_model_is_told_which_phrase_it_overused():
    told = again({"messages": []}, "content", "said", "there is a particular way the")["messages"][-1]["content"]
    assert 'You have used "there is a particular way the" too many times' in told
    assert "too many times" not in again({"messages": []}, "content", "said")["messages"][-1]["content"]


def test_thinking_and_tool_arguments_arent_watched_for_phrases():
    assert watch(paragraphs(20))[0] == ""


def test_symbols_and_single_words_over_and_over():
    assert watch("Well " + "!" * 5000)[0] == "symbols"
    assert watch("the " * 400)[0]


def test_code_may_repeat_more():
    code = "\n".join(f"    self.assertEqual(value, {i}, 'x')" for i in range(40))
    fenced = f"Here:\n```python\n{code}\n```\nDone."
    assert watch(fenced) == ("", fenced)
    assert watch(code, factor=CONFIG.code_factor) == ("", code)
    assert watch(f"```\n{code * 12}")[0]  # but not without end


def test_after_a_cut_what_was_said_still_counts():
    w = Watch(CONFIG)
    w.feed(f"{PASSAGE} {PASSAGE}")
    assert w.looping
    w.resume()
    assert w.feed(prose(8, 11))
    w.feed(" " + PASSAGE)
    assert w.looping


def test_the_shipped_settings_load(repo_root: Path):
    import yaml

    raw = yaml.safe_load((repo_root / "config" / "router.yaml").read_text(encoding="utf-8"))
    loops = RouterConfig.from_dict(raw).loops
    assert loops is not None and loops.prose_tools == ("writing__audit_draft",)
    assert RouterConfig.from_dict(raw | {"loops": {**raw["loops"], "enabled": False}}).loops is None
    with pytest.raises(ValueError):
        RouterConfig.from_dict(raw | {"loops": {"enabled": True, "pasage": 3}})


# -- the router ---------------------------------------------------------------------------------


def said(text: str, key: str = "content", size: int = 40) -> list[dict[str, Any]]:
    return [{"delta": {key: text[i : i + size]}} for i in range(0, len(text), size)]


def called(arguments: str, name: str = "aegis_code__apply_patch", size: int = 40) -> list[dict[str, Any]]:
    first = {"index": 0, "id": "c1", "type": "function", "function": {"name": name, "arguments": ""}}
    rest = [{"index": 0, "function": {"arguments": arguments[i : i + size]}} for i in range(0, len(arguments), size)]
    return [{"delta": {"tool_calls": [call]}} for call in (first, *rest)]


STOP = {"delta": {}, "finish_reason": "stop"}
CALL = {"delta": {}, "finish_reason": "tool_calls"}


class Tier:
    """Answers each request with the next script; counts how much of it was taken."""

    def __init__(self, *scripts: list[dict[str, Any]]) -> None:
        self.scripts, self.bodies, self.taken = list(scripts), [], []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        if not self.scripts:
            return httpx.Response(500, json={})
        script, place = self.scripts.pop(0), len(self.taken)
        self.taken.append(0)

        async def stream():
            for choice in script:
                self.taken[place] += 1
                event = {"id": f"r{place}", "model": "m", "choices": [{"index": 0, "finish_reason": None} | choice]}
                yield b"data: " + json.dumps(event).encode() + b"\n\n"
            yield b'data: {"choices":[],"usage":{"completion_tokens":5}}\n\ndata: [DONE]\n\n'

        return httpx.Response(200, content=stream(), headers={"content-type": "text/event-stream"})


@pytest.fixture
def ask(repo_root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(router_module, "CONFIG_PATH", repo_root / "config" / "router.yaml")
    monkeypatch.setenv("AEGIS_TIER0_URL", "http://tier0.test/v1")
    monkeypatch.setenv("AEGIS_TIER1_URL", "http://tier1.test/v1")
    with TestClient(router_module.app) as client:

        def go(*scripts: list[dict[str, Any]], **extra: Any):
            tier = Tier(*scripts)
            router_module.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(tier))
            body = {"model": "aegis-reasoner", "stream": True, "messages": [{"role": "user", "content": "hi"}]} | extra
            raw = client.post("/v1/chat/completions", json=body).text
            assert raw.endswith("data: [DONE]\n\n")
            parts = [json.loads(line[6:]) for line in raw.split("\n\n") if line.startswith("data: {")]
            out: dict[str, Any] = {"content": "", "reasoning_content": "", "arguments": "", "finish": [], "ids": set()}
            for part in parts:
                for choice in part.get("choices", []):
                    out["ids"].add(part["id"])
                    delta = choice["delta"]
                    out["content"] += delta.get("content") or ""
                    out["reasoning_content"] += delta.get("reasoning_content") or ""
                    for call in delta.get("tool_calls") or []:
                        out["arguments"] += call["function"].get("arguments") or ""
                    out["finish"] += [choice["finish_reason"]] if choice.get("finish_reason") else []
            out["usage"] = [p["usage"] for p in parts if "usage" in p]
            return out, tier

        yield go


def test_an_ordinary_reply_is_unchanged(ask):
    thought, text, args = prose(30), prose(40, 2), json.dumps({"patch": prose(20, 3)})
    out, tier = ask([*said(thought, "reasoning_content"), *said(text), *called(args), CALL])
    assert (out["reasoning_content"], out["content"], out["arguments"]) == (thought, text, args)
    assert out["finish"] == ["tool_calls"] and out["usage"] and len(tier.bodies) == 1


def test_a_loop_is_cut_stopped_and_gone_on_from(ask):
    start, after = prose(20), prose(10, 2)
    out, tier = ask([*said(f"{start} {LINES} {LINES} {LINES}"), STOP], [*said(after), STOP])
    assert out["content"].startswith(start) and out["content"].endswith(after)
    assert out["content"].count("It is the silence") <= 4
    assert out["finish"] == ["stop"] and len(out["ids"]) == 1
    assert tier.taken[0] < 60  # the tier was stopped, not read to the end
    again = tier.bodies[1]
    assert [m["role"] for m in again["messages"]] == ["user", "assistant", "user"]
    assert again["messages"][1]["content"] == out["content"][: len(again["messages"][1]["content"])]
    assert "LINES" not in str(again) and again["chat_template_kwargs"] == {"enable_thinking": False}
    assert again["max_tokens"] == tier.bodies[0]["max_tokens"]
    assert not [k for k in again if k.startswith(("dry", "repeat", "presence", "frequency"))]


def test_a_reply_that_keeps_looping_ends_with_a_note(ask):
    looped = [*said(f"{prose(6)} {LINES} {LINES}"), STOP]
    out, tier = ask(looped, looped, looped, looped)
    assert len(tier.bodies) == 3 and out["content"].endswith(GAVE_UP) and out["finish"] == ["stop"]
    assert tier.bodies[2]["max_tokens"] <= 200  # the last try only asks for an ending


def test_a_loop_in_thinking_is_answered_without_thinking(ask):
    out, tier = ask([*said(f"{PASSAGE} {PASSAGE} {PASSAGE}", "reasoning_content"), STOP], [*said("Yes."), STOP])
    assert out["content"] == "Yes." and out["reasoning_content"].strip() == PASSAGE
    assert tier.bodies[1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert [m["role"] for m in tier.bodies[1]["messages"]] == ["user", "user"]


def test_a_tool_call_that_loops_never_reaches_the_client(ask):
    draft = json.dumps({"draft": f"{prose(5)} {LINES}"})
    good = json.dumps({"draft": prose(5)})
    name = "aegis_writing__audit_draft"
    out, tier = ask([*called(draft, name), CALL], [*called(good, name), CALL])
    assert out["arguments"] == good and out["finish"] == ["tool_calls"] and len(tier.bodies) == 2
    out, tier = ask([*called(draft), CALL])  # the same in a tool that takes code is let through
    assert out["arguments"] == draft and len(tier.bodies) == 1


def test_when_the_tier_cant_go_on_the_reply_still_ends(ask):
    out, _ = ask([*said(f"{prose(6)} {LINES}"), STOP])
    assert out["content"].endswith(GAVE_UP) and out["finish"] == ["stop"]


def test_a_reply_under_a_schema_is_passed_on_as_it_is(ask):
    out, tier = ask([*said(LINES), STOP], model="aegis-extractor")
    assert out["content"] == LINES and len(tier.bodies) == 1


@pytest.mark.parametrize(
    ("text", "more"),
    [
        ("Keep going.", True), ("continue", True), ("OK, please continue with three more sections", True),
        ("Go on", True),
        ('"Keep going."', True),
        ('"Rewrite it."', False),
        ("Keep going. Same voice, another 2000 words.", True),
        ("Continue, and rewrite the opening", False), ("Continue from the start", False),
        ("Give me the full essay", False),
        ("Expand it", False), ("", False), ("More " + "words " * 20, False), ("Continue with the same code", False),
        ("Moreover, what is this?", False),
    ],
)  # fmt: skip
def test_what_counts_as_only_asking_for_more(text, more):
    chat = [{"role": "user", "content": "Keep going"}, {"role": "assistant", "content": "a"}]
    assert only_continues([*chat, {"role": "user", "content": text}, {"role": "tool", "content": "x"}]) is more
    assert only_continues([{"role": "user", "content": [{"type": "text", "text": text}]}]) is more


def test_asked_for_more_an_earlier_reply_isnt_said_again(ask):
    before = prose(30)
    chat = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": before}]
    reply = [*said(f"{prose(5, 5)} {before}"), STOP]
    more = [*chat, {"role": "user", "content": "Keep going."}]
    out, tier = ask(reply, [*said(prose(4, 6)), STOP], messages=more)
    assert before[:200] not in out["content"] and out["content"].endswith(prose(4, 6)) and len(tier.bodies) == 2
    out, tier = ask(reply, messages=[*chat, {"role": "user", "content": "Rewrite it, with a new opening."}])
    assert out["content"].endswith(before) and len(tier.bodies) == 1


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Keep going. Same voice, another 2000 words.", 2000), ("A 2,500-word essay", 2500), ("About 900 words", 900),
        ("Explain words", 0), ("In 50 words", 0), ("Summarize: " + "a 3000 word text " * 200, 0), ("", 0),
    ],
)  # fmt: skip
def test_the_length_asked_for(text, words):
    assert wanted([{"role": "user", "content": text}]) == words
    assert wanted([{"role": "user", "content": "5000 words"}, {"role": "user", "content": text}]) == words


def going_on(words: int = 0) -> tuple[str, list[dict[str, Any]]]:
    before = prose(40, 11)
    last = f"Keep going. Another {words} words." if words else "Keep going."
    return before, [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": before},
        {"role": "user", "content": last},
    ]


def test_a_short_reply_is_gone_on_with_until_it_is_long_enough(ask):
    before, chat = going_on(500)
    parts = [prose(14, 20 + i) for i in range(6)]
    out, tier = ask(*[[*said(f"{p} {before}"), STOP] for p in parts], messages=chat)
    assert all(p in out["content"] for p in parts[:3]) and "Another" not in out["content"]
    asked = [b["messages"][-1]["content"] for b in tier.bodies[1:]]
    assert "mentions 500" in asked[0] and "Go on from exactly" in asked[0] and "Go on from exactly" in asked[1]
    assert "closing sentences" in asked[-1] and len(tier.bodies) < 6


def test_a_reply_that_gets_nowhere_is_asked_for_something_new_with_less_to_copy(ask):
    before, chat = going_on(500)
    copy = [*said(before), STOP]
    out, tier = ask(copy, copy, [*said(prose(50, 31)), STOP], messages=chat)
    assert out["content"].strip() == prose(50, 31)
    for body in tier.bodies[1:]:
        assert "Write something new" in body["messages"][-1]["content"]
        kept = body["messages"][-2 if body["messages"][-2]["role"] == "user" else -3]
        assert kept["content"].startswith("Keep going")
        earlier = body["messages"][1 + (body["messages"][0]["role"] == "system")]["content"]
        assert earlier.startswith("[...] ") and before.endswith(earlier[6:]) and len(earlier.split()) == 121
    out, tier = ask(copy, copy, copy, copy, copy, copy, messages=chat)
    assert out["content"] == GAVE_UP and len(tier.bodies) == 4


def test_without_a_length_a_reply_that_looped_twice_is_only_ended(ask):
    before, chat = going_on()
    looped = [*said(f"{prose(20, 41)} {before}"), STOP]
    out, tier = ask(looped, [*said(f"{prose(20, 42)} {before}"), STOP], [*said("It ends."), STOP], messages=chat)
    assert out["content"].endswith("It ends.") and len(tier.bodies) == 3
    out, tier = ask([*said(LINES), STOP], [*said("Yes."), STOP])
    assert "Write something new" not in str(tier.bodies[1])


def test_no_unfinished_sentence_is_left_before_the_note_or_by_the_ending(ask):
    loop = f"{PASSAGE} {PASSAGE} {PASSAGE}"
    first = [*said(f"{prose(20, 51)} {LINES} {LINES}"), STOP]
    out, _ = ask(first, [*said(f"{prose(6, 52)} An unfinished {loop}"), STOP], [*said(f"Half a {loop}"), STOP])
    assert out["content"].endswith(f"\n\n{GAVE_UP}")
    assert out["content"].removesuffix(GAVE_UP).rstrip()[-1] == "."
    cut_short = {"delta": {}, "finish_reason": "length"}
    second = [*said(f"{prose(6, 52)} {LINES}"), STOP]
    out, _ = ask(first, second, [*said("It ends there. And then it"), cut_short])
    assert out["content"].endswith("It ends there.") and out["finish"] == ["stop"]


def test_a_reply_that_is_long_enough_just_stops_when_the_ending_loops(ask):
    before, chat = going_on(100)
    parts = [[*said(f"{prose(14, 60 + i)} {before}"), STOP] for i in range(2)]
    out, tier = ask(*parts, [*said(before), STOP], messages=chat)
    assert out["content"].strip().endswith(prose(14, 61)) and GAVE_UP not in out["content"]
    assert out["finish"] == ["stop"] and len(tier.bodies) == 3
    assert next(m for m in tier.bodies[2]["messages"] if m["role"] == "assistant")["content"].startswith("[...] ")


# -- habits: repetition too far apart to be a loop ----------------------------------------------------


def habitual(times: int, every: int = 22, mark: str = "") -> str:
    """An essay that comes back to one phrase every `every` sentences, too far apart for the loop rules."""
    parts = [f"{mark}{prose(every, seed=100 + i)} Then came the quiet weight of {WORDS[i]}." for i in range(times)]
    return "\n\n".join(parts)


def openings(times: int, every: int = 4) -> str:
    """An essay in which every `every`-th sentence starts with the same two words."""
    sentences = [prose(1, seed=200 + i) for i in range(times * every)]
    return " ".join("Above all " + s[0].lower() + s[1:] if i % every == 0 else s for i, s in enumerate(sentences))


def steered(text: str, config: LoopConfig = CONFIG, step: int = 7) -> tuple[Watch, str]:
    w = Watch(config, phrases=True)
    shown = ""
    for i in range(0, len(text), step):
        shown += w.feed(text[i : i + step])
        if w.paused:
            return w, shown
    return w, shown + w.finish()


@pytest.mark.parametrize("step", [1, 7, 10_000])
def test_a_phrase_that_keeps_coming_back_far_apart_pauses_the_reply_at_a_sentence_end(step):
    text = habitual(8)
    w, shown = steered(text, step=step)
    assert w.paused == '"then came the quiet weight"' and not w.looping
    assert shown == w.released and text.startswith(shown)
    assert shown.endswith(f"the quiet weight of {WORDS[3]}.\n\n")  # the fourth time, and nothing cut


def test_sentences_that_keep_starting_alike_pause_the_reply():
    w, shown = steered(openings(12))
    assert w.paused == 'starting sentences with "above all"' and shown.endswith(".")


@pytest.mark.parametrize(
    "text",
    [
        habitual(3),  # not often enough
        habitual(6, every=2),  # close enough for the loop rules, which let it be
        habitual(8, mark="- "),  # a list
        "```\n" + habitual(8) + "\n```\n",  # code
        " ".join(f"Above all {prose(1, seed=i).lower()}" for i in range(30)),  # every sentence: a figure
    ],
)
def test_lists_code_figures_and_rare_phrases_are_not_habits(text):
    w, shown = steered(text)
    assert not w.paused and shown == text


def test_a_short_reply_has_no_habits():
    assert not steered(habitual(8), LoopConfig(habit_after=100_000))[0].paused


def test_after_going_on_the_same_habit_must_come_back_as_often_again_and_pauses_are_limited():
    w, _ = steered(habitual(8))
    w.go_on()
    w.feed("\n\n" + habitual(9).split("\n\n", 4)[-1])  # four more times, and a sentence after
    assert w.paused == '"then came the quiet weight"'
    w.go_on()
    w.feed("\n\n" + habitual(20))
    assert not w.paused  # two pauses a reply, at most


def test_a_reply_that_ends_just_after_a_pause_loses_nothing():
    text = habitual(4) + " The end"
    w, shown = steered(text, step=10_000)
    assert w.paused
    assert shown + w.finish() == text and not w.paused


def test_a_habit_pauses_the_reply_and_the_model_goes_on_in_other_words(ask):
    text, after = habitual(8), prose(10, 2)
    out, tier = ask([*said(text), STOP], [*said(after), STOP])
    first = text[: text.index(f"of {WORDS[3]}.") + len(f"of {WORDS[3]}.\n\n")]
    assert out["content"] == first + after and GAVE_UP not in out["content"]
    assert out["finish"] == ["stop"] and len(out["ids"]) == 1 and len(tier.bodies) == 2
    assert tier.taken[0] < len(said(text))  # the tier was stopped
    told = tier.bodies[1]["messages"][-1]["content"]
    assert 'using "then came the quiet weight" again and again' in told
    assert tier.bodies[1]["messages"][-2] == {"role": "assistant", "content": first}


def test_when_the_tier_cant_go_on_after_a_pause_the_reply_just_ends(ask):
    out, _ = ask([*said(habitual(8)), STOP])
    assert out["content"].endswith(f"of {WORDS[3]}.\n\n") and out["finish"] == ["stop"]


def test_tool_arguments_and_thinking_have_no_habits(ask):
    args = json.dumps({"draft": habitual(8)})
    out, tier = ask([*said(habitual(8), "reasoning_content"), *called(args, "aegis_writing__audit_draft"), CALL])
    assert out["arguments"] == args and len(tier.bodies) == 1


def test_a_pause_in_a_paragraph_is_joined_with_a_space(ask):
    text, after = habitual(8).replace(f"of {WORDS[3]}.\n\n", f"of {WORDS[3]}. "), prose(10, 2)
    out, _ = ask([*said(text), STOP], [*said(after), STOP])
    assert f"of {WORDS[3]}. {after}" in out["content"]


def test_a_pause_at_the_end_of_a_paragraph_keeps_the_break():
    text = habitual(4).replace(f"of {WORDS[3]}.", f"of {WORDS[3]}.\n\nMore words follow.")
    w, shown = steered(text)
    assert w.paused and shown.endswith(f"of {WORDS[3]}.\n\n")


def test_vllm_s_reasoning_field_is_passed_on_as_reasoning_content(ask):
    """vLLM sends the thinking as `reasoning`; while moving names it sent both, with the same text."""
    thought, text = prose(30), prose(40, 2)
    out, _ = ask([*said(thought, "reasoning"), *said(text), STOP])
    assert (out["reasoning_content"], out["content"]) == (thought, text)
    both = [{"delta": {"reasoning": d["delta"]["reasoning"], "reasoning_content": d["delta"]["reasoning"]}}
            for d in said(thought, "reasoning")]  # fmt: skip
    out, _ = ask([*both, *said(text), STOP])
    assert out["reasoning_content"] == thought  # not twice
