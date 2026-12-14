# The long-horizon eval, 2026-12-11, Windows 11, RTX 4070 (12 GB)

A5 of the 0.6 plan: goals that take several chats, run by one agent, by a hierarchy, and as
best-of-3 with one agent, each in 30 minutes of wall time. `evals/goals.py` ran three fixtures:

```bash
python evals/goals.py run --arms one,hierarchy,best-of-3 --minutes 30 --out <dir>
```

- Commit: the `goals-eval` branch off `4fd664a`, profile `nvidia-12gb`, OpenCode 2.4.4.
- Tier 0: Qwen3-4B Q4_K_M. Tier 1: Qwen3.5-9B Q6_K. Both on llama-server,
  tier 1 on the GPU and tier 0 on the CPU.
- Calls held for approval were denied (`--holds deny`).
- One run of each arm. The run was stopped during its last arm (shop, best-of-3), which isn't in
  the results; the other eight are.

[report.md](report.md) has the table; [runs.jsonl](runs.jsonl) has every attempt, round, held call
and diff.

## What it measured

| Arm | Tasks finished | Goal says done | Interventions | Median wall time | Median tokens |
|---|---|---|---|---|---|
| one | 11 of 12 | 7 of 12 | 0 | 26 min | 246k |
| hierarchy | 3 of 12 | 4 of 12 | 7 | 30 min | 392k |
| best-of-3 (no shop) | 4 of 8 | 0 of 8 | 6 | 30 min | 341k |

"Tasks finished" is the eval's own score: each task's check run again on a clean copy of the
fixture with the arm's diff applied and the fixture's tests put back.

- **One agent** finished shop in 14.5 minutes and rev in 26, and four of invoice's five parts (it
  ran out of time on `render`). On invoice it never called `goal__check`, so the goal said 0 done
  while the tests passed.
- **Best-of-3** gave each builder 10 minutes. On invoice the best of the three finished 4 parts, as
  many as one agent in 30. On rev none of the three finished a proof. The six interventions were
  `code__reset_workspace`, which always waits for approval.
- **The hierarchy** finished nothing on invoice or rev, and three of shop's four tasks. Its seven
  interventions were a researcher's `web__search` calls on shop. The lead made 373 of its 447
  calls; its builders made 74.

So hierarchies don't beat one agent on these fixtures, and they stay opt-in. The run also showed
why, and the causes are fixable, so the numbers measure the handoff as it was, not hierarchies.

## Why the hierarchy fell short

The ledger and OpenCode's own record of each chat show three causes.

- **Builders under a brief couldn't run their tests.** The A4 check that keeps a subagent to its
  brief's files refused `code__run_check`, since the guard couldn't tell which files a check
  changes. A builder could change its files but never see a test pass. One agent works without a
  brief, so it never met this.
- **The lead didn't know how OpenCode 2.4.4 starts a subagent.** The `subagent` tool isn't one of
  the tools inside code mode's `execute`, so the lead's `tools.subagent(...)` calls there failed.
  When it found the tool, the subagent ran in the background: `subagent` returns at once and the
  report comes later as a message. The lead checked the task and read the files straight away,
  failed, repeated itself, and the guard refused the repeats and paused it.
- **Briefs were too small or missing.** The lead started some builders before writing their
  brief, and they were refused on every call. It gave others budgets of 3 to 10 calls, which a
  builder spends reading the file.

## What changed after this run

- The guard lets a builder under a brief run `code__run_check`: a check changes no source file.
- The planner's prompt says to write the brief first, with 30 to 60 calls for a builder; to call
  `subagent` directly, not in `execute`; and to wait for the report before checking the task.
- The builder's prompt says what to do when a lead started it and it has no brief.

These need a new run of the hierarchy arm, with the guard image rebuilt, before the verdict can
change.

## Found along the way

**Corrected 2026-12-13:** this section is wrong. The builder only moved `by` to the next line; the
statement is the same, the proof is right, and the goal's check was right to pass it. The hierarchy
finished 4 of 12 tasks, not 3. [How it was found](../goals-eval2-2026-12-13-windows11-rtx4070/README.md).

On rev, the lead's builder changed `myRev_append`'s statement in `Rev/Append.lean` and proved the
new one. The goal's proof check passed it, since it only asks that the file builds without
`sorry`; the eval's score didn't, since a proof must keep the fixture's statements. A proof task in
a goal should keep its statement too.
