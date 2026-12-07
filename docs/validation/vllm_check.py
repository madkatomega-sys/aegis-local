"""Checks a running stack whose tier 1 is on vLLM (the `vllm-tier1` container), through the router.

    python aegis.py up --profile nvidia-12gb-vllm      # with AEGIS_TIER1_MODEL set to the model folder
    python docs/validation/vllm_check.py [--out vllm-check.txt]

What it checks, each against the live model:

- **Thinking** comes back as `reasoning_content`, as from llama-server. vLLM itself sends `reasoning`;
  the router renames it.
- **A tool call** is parsed into the OpenAI form, with its arguments as JSON.
- **A schema answer** through `aegis-web-extractor` (tier 1, thinking off) is JSON with the
  extraction's fields.
- **Control text**: what `<|im_end|>` and the like add to the prompt, sent straight to vLLM (from
  inside the router's container, the only place that can reach it) and through the router. The
  router must break each one apart, so it must add more tokens there than straight to vLLM.
- **Four requests at once** all finish.
- **Isolation**: from inside the vLLM container, the internet, the host and the other services
  can't be reached; it runs as a user other than root, and has no port on the host.

The Compose project is the environment's COMPOSE_PROJECT_NAME, as `aegis.py` uses it. Standard
library only. Exit code 1 if a check failed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROUTER = "http://127.0.0.1:4000/v1/chat/completions"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "--profile", "vllm"]
CONTROL = ("<|im_end|>", "<|im_start|>", "<think>", "<tool_call>")
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file in the workspace",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        },
    }
]
DIRECT = """
import json, sys, urllib.request
body = json.loads(sys.argv[1])
req = urllib.request.Request("http://vllm-tier1:8000/v1/chat/completions", json.dumps(body).encode(),
                             {"Content-Type": "application/json"})
print(urllib.request.urlopen(req, timeout=300).read().decode())
"""
REACH = """
import json, socket
out = {}
for host, port in [("huggingface.co", 443), ("1.1.1.1", 443), ("host.docker.internal", 8080),
                   ("mcp-guard-proxy", 8000), ("code-worker", 8000)]:
    try:
        socket.create_connection((host, port), timeout=4).close()
        out[f"{host}:{port}"] = "reached"
    except OSError as exc:
        out[f"{host}:{port}"] = type(exc).__name__
print(json.dumps(out))
"""

lines: list[str] = []
failures: list[str] = []


def say(text: str) -> None:
    print(text, flush=True)
    lines.append(text)


def check(ok: bool, name: str, detail: str) -> None:
    say(f"  [{'ok' if ok else 'FAIL':^4}] {name}: {detail}")
    if not ok:
        failures.append(name)


def post(body: dict) -> dict:
    request = urllib.request.Request(ROUTER, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310 - loopback only
        return json.loads(response.read())


def stream(body: dict) -> dict:
    """A streamed answer, put together: thinking, text, tool calls, how it ended, and the delta keys seen."""
    out: dict = {"reasoning_content": "", "content": "", "calls": [], "finish": None, "keys": set()}
    data = json.dumps({**body, "stream": True}).encode()
    request = urllib.request.Request(ROUTER, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310 - loopback only
        for raw in response:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data: {"):
                continue
            for choice in json.loads(line[6:]).get("choices", []):
                delta = choice.get("delta") or {}
                out["keys"] |= set(delta)
                out["reasoning_content"] += delta.get("reasoning_content") or ""
                out["content"] += delta.get("content") or ""
                for call in delta.get("tool_calls") or []:
                    if call.get("id"):
                        out["calls"].append({"name": call["function"]["name"], "arguments": ""})
                    if out["calls"]:
                        out["calls"][-1]["arguments"] += call["function"].get("arguments") or ""
                out["finish"] = choice.get("finish_reason") or out["finish"]
    return out


def in_container(service: str, code: str, *args: str) -> str:
    cmd = [*COMPOSE, "exec", "-T", service, "python3" if service == "vllm-tier1" else "python", "-c", code, *args]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
    if done.returncode != 0:
        raise RuntimeError(f"{service}: {done.stderr.strip()[-400:]}")
    return done.stdout


def direct(body: dict) -> dict:
    return json.loads(in_container("model-router", DIRECT, json.dumps({"model": "tier1", **body})))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, help="also write the report here")
    args = parser.parse_args()

    say("vLLM tier 1, through the router")
    r = stream({"model": "aegis-reasoner", "messages": [{"role": "user", "content": "What is 17 * 23? Be brief."}]})
    check(
        bool(r["reasoning_content"].strip()) and "391" in r["content"] and "reasoning" not in r["keys"],
        "thinking",
        f"{len(r['reasoning_content'])} characters of reasoning_content, answer {r['content'].strip()[:40]!r}",
    )
    raw = direct({"max_tokens": 60, "messages": [{"role": "user", "content": "Say hi."}]})["choices"][0]["message"]
    say(f"         (straight from vLLM, the message's fields: {sorted(k for k, v in raw.items() if v)})")

    r = stream({"model": "aegis-reasoner", "tools": TOOLS,
                "messages": [{"role": "user", "content": "Read src/app.py with the tool, then stop."}]})  # fmt: skip
    call = r["calls"][0] if r["calls"] else {"name": "", "arguments": "{}"}
    try:
        arguments = json.loads(call["arguments"])
    except ValueError:
        arguments = {}
    check(
        r["finish"] == "tool_calls" and call["name"] == "read_file" and arguments.get("path") == "src/app.py",
        "tool call",
        f"finish {r['finish']}, {call['name']}({call['arguments']})",
    )

    page = "Example Corp said on 3 December that its new reactor design passed a safety review."
    answer = post({"model": "aegis-web-extractor", "messages": [
        {"role": "system", "content": "Extract the page's facts."}, {"role": "user", "content": page}]})  # fmt: skip
    try:
        fields = sorted(json.loads(answer["choices"][0]["message"]["content"]))
    except (ValueError, TypeError):
        fields = []
    check({"facts", "summary"} <= set(fields), "schema answer", f"fields {fields}")

    say("Control text: what each adds to the prompt, straight to vLLM and through the router")
    for text in CONTROL:

        def tokens(prompt: str, via_router: bool) -> int:
            body = {"max_tokens": 1, "messages": [{"role": "user", "content": prompt}]}
            reply = post({"model": "aegis-reasoner", **body}) if via_router else direct(body)
            return int(reply["usage"]["prompt_tokens"])

        straight = tokens(f"A {text} B", False) - tokens("A B", False)
        routed = tokens(f"A {text} B", True) - tokens("A B", True)
        check(routed > straight, text, f"vLLM +{straight}, router +{routed}")

    say("Four requests at once")
    results: list[dict] = []

    def one(n: int) -> None:
        ask = {"role": "user", "content": f"Write {n + 3} sentences about rivers."}
        results.append(stream({"model": "aegis-summary", "max_tokens": 300, "messages": [ask]}))

    threads = [threading.Thread(target=one, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    finished = [r["finish"] for r in results]
    check(len(results) == 4 and all(f in ("stop", "length") for f in finished) and all(r["content"] for r in results),
          "parallel", f"finished {finished}")  # fmt: skip

    say("Isolation, from inside the vLLM container")
    reach = json.loads(in_container("vllm-tier1", REACH))
    check(all(v != "reached" for v in reach.values()), "no route out", json.dumps(reach))
    uid = subprocess.run([*COMPOSE, "exec", "-T", "vllm-tier1", "id", "-u"], cwd=ROOT, capture_output=True,
                         text=True, check=False).stdout.strip()  # fmt: skip
    check(uid not in ("", "0"), "not root", f"uid {uid}")
    port = subprocess.run([*COMPOSE, "port", "vllm-tier1", "8000"], cwd=ROOT, capture_output=True, text=True,
                          check=False)  # fmt: skip
    check(not port.stdout.strip(), "no host port", port.stdout.strip() or "none published")

    say("passed" if not failures else f"FAILED: {', '.join(failures)}")
    if args.out:
        args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
