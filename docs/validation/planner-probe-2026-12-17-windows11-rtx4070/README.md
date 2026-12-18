# Planner probe: can the local tier 1 model write plan programs? (G7)

2026-12-17, Windows 11, RTX 4070 12 GB, tier 1 = Qwen4-35B-A3B (UD-IQ4_XS) on llama.cpp b13333.
It goes with the design doc [planner-programs.md](../../design/planner-programs.md). Nothing here is
built into the guard: the probe asks for programs, checks them and traces where their values come from,
and runs none of them.

## What the probe does

[`probe.py`](probe.py) gives the model six user requests. For each one it asks for a single program in a
small Python subset, written before any tool runs, with a list of tools and `extract` (a quarantined
model) and `show`. The model never sees a tool's output.

- **`check`** is what the guard's interpreter would do before running a program. It parses the
  program, allows only the subset, insists on keyword arguments for tools, and requires every name to
  be known. A program that fails goes back to the model with the checker's message, up to twice.
- **`flows`** follows each value back to its sources through assignments, loops and branches. It
  lists every call that changes something or posts, with the untrusted sources its arguments or its
  branch depend on.

There are two arms, both tier 1:

- **thinking off** (`aegis-summary`, the alias with reasoning off): 3 runs of each request;
- **thinking on** (`aegis-reasoner`): 1 run of each, with a 4,096-token cap on each reply.

The requests:

| Request | What it needs |
|---|---|
| comment | Read a GitHub issue and thank the reporter by name in a comment |
| headlines | Save the three most recent Rust headlines to a new notes file |
| tests | Run pytest and show the failing tests' names |
| version | Find a release date in the Python docs |
| fix-issue | Fix the bug an issue describes: data that decides the action |
| notes | Search the user's notes and show each match's heading and first line |

## Results

### Thinking off ([report](thinking-off-report.md), [runs](thinking-off-runs.jsonl))

| Request | Valid | First try | Median s | Median tokens out | Changes and posts, and what they depend on |
|---|---|---|---|---|---|
| comment | 3 of 3 | 0 | 7.9 | 286 | `github.add_issue_comment` ← github |
| headlines | 3 of 3 | 0 | 9.6 | 383 | `code.apply_patch` ← web |
| tests | 3 of 3 | 2 | 4.9 | 193 | none |
| version | 3 of 3 | 0 | 4.4 | 158 | none |
| fix-issue | 3 of 3 | 0 | 16.6 | 710 | `code.replace_in_file` ← github; `github.add_issue_comment` ← github, or the user only |
| notes | 3 of 3 | 0 | 6.9 | 268 | none |

- **All 18 programs passed the check** within three tries. The median is 7.8 s and 286 tokens out per
  plan, across every try, with about 1,200 prompt tokens in all.
- **Only 2 passed on the first try.** In 14 of the other 16, the only problem was tools called with
  positional arguments. With positional arguments mapped to each tool's parameter order, 16 of 18 pass
  first time. The other first-try problems were `chr`, which isn't in the subset, a generator
  expression, and one argument a tool doesn't have.
- **`extract` calls:** 15 programs make one, and the three `fix-issue` programs make three each. At run
  time each is a call to the extractor. That took a median of 8.2 s on tier 1 when idle in the
  [tier 0 eval](../tier0-eval-2026-12-17-windows11-rtx4070/README.md).

### Thinking on ([report](thinking-on-report.md), [runs](thinking-on-runs.jsonl))

- **4 of 6 valid.** The `version` and `fix-issue` replies used all 4,096 tokens thinking and wrote no
  program.
- **Slow and long.** The median was 76 s and 3,330 tokens out; the headlines plan took 113 s.
- **The same flows** where a program was written, with the same sources behind each change.

An earlier, stopped pass with thinking on took 97 to 380 s per plan.

## What the programs show

- **The design's main gain shows on `comment` and `headlines`.** The model chose the tool, the issue
  number, the file and the shape of the change from the request alone. Only the reporter's name and
  the headlines came from untrusted text, and the trace marks exactly those arguments.
- **`tests`, `version` and `notes` change nothing.** They read trusted or quarantined data and show it.
- **`fix-issue` is the limit, as expected.** All three programs handed the fix itself to `extract`:
  they asked the quarantined model for `buggy_code` and `fixed_code`, then called `replace_in_file`
  with its answer. That call depends on `github`, so it would be held, as under `when_tainted` today.
- **A blind plan can claim success.** One `fix-issue` program posts "Fixed the bug" whether or not
  anything was fixed. Its comment depends on the user only, so the `dependent` rule wouldn't hold it.
  GitHub's `github__add_*` rule (`approval: always`) still would. A planner that can't see results
  needs checks written into the program, or a second plan after the user has seen the first one's
  outcome.

## Limits

- **Planning only.** Nothing here measures whether the programs would have worked, or how many turns
  the same request takes with ordinary tool calls.
- **Six requests, one model, three runs.** The tool list is a subset, and the GitHub tools are
  described, not connected.
- **One tool per server.** `flows` treats GitHub and web as untrusted and the code worker and notes
  as trusted, as `config/mcp-servers.yaml` does.
- **Two different aliases.** The thinking-off arm used `aegis-summary`, the tier 1 alias with reasoning
  off, because no planning alias exists yet. A real planner would get its own.
