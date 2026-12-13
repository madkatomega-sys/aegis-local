# The hierarchy on rev finishes, 2026-12-13, Windows 11, RTX 4070 (12 GB)

A fifth look at A5's hierarchy, on the same fixture as the
[fourth](../goals-rev2-2026-12-12-windows11-rtx4070/README.md), with what that one found fixed (#153): a
failed check names the subagent that has the brief, a subagent without one is told to stop, a
builder's edit lets its lead check again, and `code__read_file` writes `12|text`.

```bash
python evals/goals.py run --fixtures rev --arms hierarchy --minutes 30 --out <dir>
```

- Commit: `8cef6a6`, with the guard, code worker and Lean worker images rebuilt from it. Profile
  `nvidia-12gb`, OpenCode 2.4.4.
- Tier 0: Qwen3-4B Q4_K_M. Tier 1: Qwen3.5-9B Q6_K. Both on llama-server,
  tier 1 on the GPU and tier 0 on the CPU.
- Calls held for approval were denied (`--holds deny`). One run.

[report.md](report.md) has the table; [runs.jsonl](runs.jsonl) has every round, call count by role,
breaker trip and failure check.

## What it measured

| | Second run | Third run | Fourth run | This run |
|---|---|---|---|---|
| Proofs finished | 0 of 3 | 0 of 3 | 2 of 3 | 3 of 3 |
| Wall time | 30 min | 30 min | 29 min | 17 min |
| Specification failures | 108 | 0 | 45 | 4 |
| Misalignment failures | 6 | 0 | 5 | 3 |
| Calls held for approval | 0 | 1 | 0 | 0 |

All three proofs keep their statements and pass the check on a clean copy. It is one run on one
fixture, so it doesn't change A5's verdict: that needs both arms on every fixture.

## What the fixes did

- **Extra builders.** One was started without a brief, not six. It made three calls, then reported that it
  had none. The lead then went back to the builder that had the brief.
- **Stopped builders.** Twice the guard told a lead that its builder was stopped, and both times the lead
  closed the brief and wrote a new one. The first lead then sent the work to the stopped builder anyway,
  whose four calls were refused because its brief was closed. The second started a new builder.
- **Checking again.** The last `goal__check` had failed before, with the same arguments. It ran because a
  builder had changed the file since, and it passed.
- **Line numbers.** No builder took them for part of a file. Three sent them to Lean, 13 times in all, and
  the Lean worker took them out each time.

## What still went wrong

- **Five chats in a row ended with briefs and no subagent.** Each of the first five leads wrote three
  briefs, said it had started three builders, and stopped, after about 20 seconds and without one
  `subagent` call. `goal__brief` had answered each time that the lead should start a builder now. The
  eval starts a new chat when one ends; a user would have been told that work was under way when none
  was.
- **"No goals to be solved" was read as success.** Lean reports it as an error, at a step after the proof
  is already finished: here an `rfl` or `simp` after `rw [ih]`. Three builders said it meant the proof was
  complete, and two reported their work done. `twice` was one line too long for the last 5 of the 17
  minutes. The same error kept `length` from finishing in the fourth run.
- **Leads looked for a `sorry` that wasn't there.** When a proof has an error, Lean says that the theorem
  depends on `sorryAx`, and the check passes that on. One lead took it for a `sorry` left in the file.
- **`compileall` passed a Lean file.** It only compiles Python, and exits with 0 for any other file. Chats
  ran it on `Rev/Main.lean` seven times, and two builders gave its result as proof that the file was valid,
  though the builder's prompt says it says nothing about Lean.

## What was changed, and tried on the 9B

The first two changes were tried by sampling the model's next step from real conversations, before and
after the change, at the router's usual settings. [trials.jsonl](trials.jsonl) has every answer, with
those for two earlier drafts of the reply and for conversations where Lean had other errors to report too.

- **`goal__brief` says that nobody is working on the brief yet**, that the next step is to call
  `subagent`, and which goal, task and files its prompt must name. From ten leads' conversations, six of
  this run's and four made the same way afterwards, each played on from its last brief until it ended:

  | `goal__brief`'s reply | Chats | Started any subagent | Started all three |
  |---|---|---|---|
  | Before | 11 | 5 | 5 |
  | After | 10 | 10 | 9 |

- **The Lean worker adds a hint to "No goals to be solved"**: it is an error, and the step at that line
  should be deleted. From three builders' conversations where an extra last step was what was left to
  fix, the next call deleted it in 7 of 9 tries with the hint and 1 of 9 without.
- **A failed proof check leaves out Lean's answer about axioms**, which for a theorem with an error
  lists `sorryAx`. Not tried on the model.
- **`compileall` is refused where there is no `.py` file.** Not tried on the model.

**Still open: proofs given to a verifier.** In three of the four chats made afterwards, the lead wrote its
briefs for a verifier, which can't change files. This run's leads all chose builders. Two notes were tried
and left out, since neither helped. With "a verifier can't change files" in `goal__brief`'s reply, all
three leads started the verifiers anyway. With a line in the planner's prompt saying that only a builder
can, leads chose a verifier in 12 tries of 20, against 10 of 20 without it.

The [next run](../goals-rev4-2026-12-13-windows11-rtx4070/README.md) tried all four.
