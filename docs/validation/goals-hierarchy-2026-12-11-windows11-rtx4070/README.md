# The hierarchy arm again, 2026-12-11, Windows 11, RTX 4070 (12 GB)

A second run of A5's hierarchy arm, after the fixes the [first run](../goals-eval-2026-12-11-windows11-rtx4070/README.md)
led to. Only the hierarchy arm ran again, on all three fixtures, 30 minutes each:

```bash
python evals/goals.py run --arms hierarchy --minutes 30 --out <dir>
```

- Commit: the `goals-keep` branch at `2edc179`, off `5a5226d`, profile `nvidia-12gb`, OpenCode 2.4.4.
  The guard image was rebuilt from it.
- Tier 0: Qwen3-4B Q4_K_M. Tier 1: Qwen3.5-9B Q6_K. Both on llama-server,
  tier 1 on the GPU and tier 0 on the CPU.
- Calls held for approval were denied (`--holds deny`).
- New since the first run: a briefed builder may run `code__run_check`; the planner's and builder's
  prompts describe OpenCode 2.4.4's background `subagent`; a goal check holds a proof task to its
  `keep` lines; and the eval gives each `rev` task its fixture's `keep` lines.
- One run. The one-agent numbers below come from the first run; that arm didn't run again.

[report.md](report.md) has the table; [runs.jsonl](runs.jsonl) has every round, call count by role,
breaker trip and failure check.

## What it measured

| Fixture | Hierarchy, first run | Hierarchy, this run | One agent, first run |
|---|---|---|---|
| invoice | 0 of 5 | 4 of 5 | 4 of 5 |
| shop | 3 of 4 | 4 of 4 | 4 of 4 |
| rev | 0 of 3 | 0 of 3 | 3 of 3 |
| **all** | 3 of 12 | 8 of 12 | 11 of 12 |

- **Interventions:** none, against 7 in the first run: no call was held for approval.
- **Who made the calls:** the lead made 149 of 354 calls and its builders 205, against 373 of 447
  for the lead in the first run.
- **invoice:** four parts finished and `render` left with one test failing, as one agent did. The
  goal said 4 done, the same as the score; in the first run it said 0.
- **shop:** done in 23 minutes, against 14.5 for one agent.
- **Failure checks:** specification 126 (108 on rev), misalignment 10, verification 0.

So the fixes moved the hierarchy from 3 to 8 tasks, but it still finishes fewer than one agent
(11), so hierarchies stay opt-in.

## Why rev finished nothing

OpenCode's record of the rev chats shows the lead and the guard each at fault.

- **The lead started builders before writing their briefs.** Its first two chats made 8 calls
  between them: most of its `execute` code didn't parse or called `goal__read` without
  `tools.aegis.`. In the third it started seven builders, then wrote briefs b3, b4 and b5 for the
  three proofs. A builder without a brief is refused on every call, and each refusal counts as a
  specification failure, which is where the 108 came from.
- **The guard gave the briefs to the wrong builders.** A subagent takes the oldest open brief for
  its role on its first call that the guard lets through. The builders already waiting retried as
  the briefs opened, so the one told to prove `myRev_length` took b3 (`Rev/Append.lean`), one told
  to prove `myRev_append` took b4 (`Rev/Length.lean`), and another `myRev_length` builder took b5
  (`Rev/Main.lean`). Each was then refused, as misalignment, when it changed the file it was asked
  to change. Five failures in a row paused the lead, and the round ran out its time.

The guard can't see the prompt the lead gives a subagent, so it can't tell which brief the lead
meant. Taking the brief whose files cover the first file a builder touches would match them on
this run; so would refusing a brief to a subagent that started before it opened.

## Keep lines

No proof on rev got past `sorry`, so the `keep` check never fired: the verification count is 0. In
the first run a builder changed `myRev_append`'s statement and the goal passed it; the guard would
now fail that check and count it as verification, as the guard's tests and a run against the Lean
worker show. (Corrected 2026-12-13: the statement hadn't changed, only a line break; see the
[second comparison](../goals-eval2-2026-12-13-windows11-rtx4070/README.md).)
