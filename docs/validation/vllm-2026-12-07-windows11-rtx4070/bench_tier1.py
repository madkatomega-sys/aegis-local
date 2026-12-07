"""Tier 1's speed through the router, the same for llama-server and vLLM.

prompt: a fresh ~6,000-token prompt (a nonce first, so no prefix cache helps), one token out.
single: one 600-word answer, thinking off; tokens/s from the first token to the last.
parallel: four such answers at once; all must finish, and the total tokens/s over the wall time.
Each is run three times; the median is reported. Usage: bench_tier1.py <label> <out.json>
"""

import json
import statistics
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx

ROUTER = "http://127.0.0.1:4000/v1/chat/completions"
ALIAS = "aegis-summary"  # tier 1, thinking off
FILLER = (
    "The river town kept careful records of every flood, every bridge repair and every harvest, and the "
    "clerks wrote them in a plain hand so that later readers could follow the town's long history. "
)
TOPICS = ["a lighthouse keeper", "a night train", "a mountain bakery", "a lost map", "a winter market",
          "a city orchard", "a quiet observatory", "a river ferry", "a desert radio station", "a library cat",
          "an old canal", "a glass workshop", "a hill garden", "a harbour clock", "a paper mill"]  # fmt: skip


def prompt_speed() -> float:
    text = f"[{uuid.uuid4()}] " + FILLER * 160 + "\nIn one word, what does the town keep?"
    started = time.monotonic()
    body = httpx.post(ROUTER, json={"model": ALIAS, "max_tokens": 1, "messages": [{"role": "user", "content": text}]},
                      timeout=600).json()  # fmt: skip
    return body["usage"]["prompt_tokens"] / (time.monotonic() - started)


def answer(topic: str, results: list) -> None:
    started, first, tokens, finish = time.monotonic(), None, 0, None
    body = {"model": ALIAS, "stream": True, "max_tokens": 900, "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": f"Write a 600-word story about {topic}."}]}  # fmt: skip
    with httpx.stream("POST", ROUTER, json=body, timeout=900) as r:
        for line in r.iter_lines():
            if not line.startswith("data: {"):
                continue
            event = json.loads(line[6:])
            for choice in event.get("choices", []):
                if (choice.get("delta") or {}).get("content") and first is None:
                    first = time.monotonic()
                finish = choice.get("finish_reason") or finish
            if event.get("usage"):
                tokens = event["usage"]["completion_tokens"]
    ended = time.monotonic()
    rate = tokens / max(ended - (first or started), 1e-6)
    results.append({"tokens": tokens, "finish": finish, "first": (first or ended) - started, "rate": rate})


def single(topic: str) -> dict:
    out: list = []
    answer(topic, out)
    return out[0]


def parallel(topics: list[str]) -> dict:
    out: list = []
    threads = [threading.Thread(target=answer, args=(t, out)) for t in topics]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.monotonic() - started
    return {"total_rate": sum(r["tokens"] for r in out) / wall, "finished": [r["finish"] for r in out],
            "tokens": [r["tokens"] for r in out], "wall": wall}  # fmt: skip


label, dest = sys.argv[1], sys.argv[2]
single(TOPICS[-1])  # warm up
prompts = [prompt_speed() for _ in range(3)]
singles = [single(TOPICS[i]) for i in range(3)]
parallels = [parallel(TOPICS[3 + 4 * i : 7 + 4 * i]) for i in range(3)]
report = {
    "label": label,
    "prompt_tokens_per_s": round(statistics.median(prompts), 1),
    "single_tokens_per_s": round(statistics.median(r["rate"] for r in singles), 1),
    "single_first_token_s": round(statistics.median(r["first"] for r in singles), 2),
    "parallel4_total_tokens_per_s": round(statistics.median(r["total_rate"] for r in parallels), 1),
    "parallel4_all_finished": all(f in ("stop", "length") for r in parallels for f in r["finished"]),
    "raw": {"prompts": prompts, "singles": singles, "parallels": parallels},
}
Path(dest).write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps({k: v for k, v in report.items() if k != "raw"}, indent=2))
