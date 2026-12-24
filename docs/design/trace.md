# One trace per run (K7)

Status: **built.** `aegis.py trace` writes everything the guard decided in one run to one file:

```bash
python aegis.py trace g-1a2b3c                     # a goal, over all its chats
python aegis.py trace ses_4f2c                     # a chat with its subagents; a subagent's ID gives the same
python aegis.py trace g-1a2b3c --out run.jsonl     # or --out - for the terminal; default .aegis/traces/ID.jsonl
python aegis.py trace g-1a2b3c --events robot.jsonl   # with the events a module recorded, in their places
```

`aegis.py goal list` shows goals' IDs, and `aegis.py status` the chats'.

## The format

One JSON object to a line, oldest first, in the [event format](modules.md#the-contract-and-checking-a-module-against-it-k6)
that modules use. `tree` is the chat at the top of the tree and `turn` the user's message it came after. What a
line has nothing to say about is left out of `data`.

| `source` | `kind` | `data` |
|---|---|---|
| `guard` | `run` | The first line: what was asked for, how many calls, and what is missing |
| `guard` | `call` | `chat`, `parent`, `role`, `goal`, `brief`, `tool`, `digest`, `decision`, `rule`, `reason`, `ok`, `result_digest`, `tainted`, `marks`, `approval` |
| `guard` | `approval` | `status` is `asked`, then `approved`, `denied` or `expired`, with the reason, the taint's sources and which arguments carried untrusted text |
| `guard` | `goal` | An entry of the goal's log. `entry` is its kind: `round`, `brief`, `check`, `failure`, `tier`, `note`, `budget` |
| a module's name | see modules.md | The module's own |

- **`decision`** is `allow`, `hold`, `deny`, `refuse`, `trip` or `error`. A breaker's stop is a `trip`, and `rule`
  says which one.
- **`marks`** is what the call marked the tree with: `private`, `isolated` or `untrusted:SOURCE`. Taint never
  clears, so the first mark is where a tree became tainted.
- **`approval`** is the same ID on the call that was held, on the approval's lines, and on the call that used it.
- **A call's time is when it ended,** so what it caused, such as an entry in a goal's log, is before it.

```bash
# every decision that wasn't a plain yes
python aegis.py trace g-1a2b3c --out - | jq -c 'select(.data.decision? // "allow" | . != "allow") | .data'
```

`tests/test_guard_app.py` drives a lead, a builder and a verifier through denials, a poisoned issue, an approval
used, one refused and a stopped chat. It then rebuilds each decision from the trace alone and compares it with what
each chat was told.

## Before you share one

A trace has no arguments, no tool output and no tokens. It does have text: goals' notes, tasks' check results, the
reasons for decisions and servers' error messages. Some of that can name your files, and some can come from an
untrusted source. Read it first, and don't give it to an agent as if it were yours.

## What isn't in it

- **Calls from before 0.7.** The ledger didn't say which tree they were in.
- **What the model was sent and what it wrote.** The guard doesn't see either. The game suite (A6m) will add them.
- **A chat's move to tier 2,** unless its goal's task moved too, and `aegis.py reset`.
- **The oldest entries of a long goal's log.** A goal keeps its latest 400. The first line names a goal that has
  dropped some.
- **When an approval was given, if it then expired unused.** Only its expiry is kept.
- **A running module's events.** Nothing carries them to the guard yet (A1m), so they come from a file.
