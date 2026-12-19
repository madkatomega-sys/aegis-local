# The first prompt proposals (A6)

`evals/improve.py` on 2026-12-18: Windows 11, RTX 4070 12 GB, Qwen4-35B-A3B (UD-IQ4_XS) as tier 1,
OpenCode 2.4.4. The scored runs used commit `f063d74`.

**Result: the loop works from end to end, and neither scored proposal should be merged.** The prompt as it
is finished every task it was scored on, so these runs couldn't have shown a gain.

## What was scored

Two lessons for the planner, made from one failed run, `shop-hierarchy-02` (1 of 4 tasks in 25 minutes, from
the Qwen 4 fixtures eval of 2026-12-16). [records.txt](records.txt) is what the model was shown of it.

- [p1](planner-lesson-p1.diff): when a task's own check can settle a question, put the question in the brief
  and start the subagent. In the failed run the first brief came 11 minutes in.
- [p2](planner-lesson-p2.diff): brief every task whose files are free, even if it depends on another task.

Each ran against the current prompt with the `hierarchy` arm, 25 minutes a run, in turns:

| Prompt | Fixture | Runs | Tasks finished | Median time | Calls | Refused |
|---|---|---|---|---|---|---|
| as it is | rev | 3 | 9/9 | 8.1 min | 99 | 0 |
| as it is | invoice | 1 | 5/5 | 15.3 min | 44 | 0 |
| p1 | rev | 3 | 8/9 | 20.8 min | 113 | 0 |
| p1 | invoice | 1 | 5/5 | 18.1 min | 66 | 2 |
| p2 | rev | 3 | 9/9 | 8.5 min | 105 | 0 |
| p2 | invoice | 1 | 5/5 | 11.5 min | 30 | 0 |

- **p1** was slower in all four runs and missed one task. One task of 14 can be chance (p = 1). In that run a
  builder ran out of output twice, and time ran out before the planner could brief the task again. Whether the
  lesson caused any of that isn't known.
- **p2** made no difference that three runs can show. Its one `invoice` run was faster, and one run is not
  evidence. It also sits badly with the prompt's own "pick the next open task or two", which `improve.py`
  can't notice and a person should.

## What was only proposed

Rewordings (`--kind prompt`) were tried for two roles and not scored:
[planner](planner-prompt-p1.diff), from failed `shop` and `rev` runs, and [builder](builder-prompt-p1.diff),
from an `invoice` run of the 9B model that kept reading and finished nothing.

## What the runs changed in the tool

- Runs from before this change have no ledger range, so their events are found by time. The first try
  took in the first calls of the next run. The window now ends where the next run starts. The proposals
  here were made after that fix.
- A second `score` overwrote what the first had recorded about its setup. Each now adds a line to
  `meta.jsonl`.
- A reply that ran out of tokens looked like one with no JSON. The tool now says so, and its default limit is
  16,000 tokens instead of 12,000. The proposals here were made with 12,000.
- Refused replies were lost when no proposal came of them. They are now kept in `refused.jsonl`.

## Limits

- Twelve runs on two fixtures. Only a large effect would show.
- `rev` was chosen because the hierarchy had finished 1 of 3 tasks there once in two runs on 2026-12-16. It
  didn't fail in three runs here. Better proposals need harder fixtures to be told apart.
- The model that proposes is the one that failed. Its account of a run is a guess to check: one discarded
  draft said that all four tasks were unfinished when one was done.

[runs.jsonl](runs.jsonl) has every scored run, [scores.jsonl](scores.jsonl) the scores, and
[report.md](report.md) what the tool printed.
