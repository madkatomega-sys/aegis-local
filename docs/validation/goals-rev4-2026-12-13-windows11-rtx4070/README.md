# The hierarchy on rev, stuck on a lemma nobody needed, 2026-12-13, Windows 11, RTX 4070 (12 GB)

A sixth look at A5's hierarchy, on the same fixture as the
[fifth](../goals-rev3-2026-12-13-windows11-rtx4070/README.md), with what that one found changed (#154):
`goal__brief` says that a brief starts nothing, the Lean worker calls "No goals to be solved" an error,
a failed proof check leaves out `sorryAx`, and `compileall` is refused where there is no `.py` file.

```bash
python evals/goals.py run --fixtures rev --arms hierarchy --minutes 30 --out <dir>
```

- Commit: `3222d93`, with the guard, code worker and Lean worker images rebuilt from it. Profile
  `nvidia-12gb`, OpenCode 2.4.4.
- Tier 0: Qwen3-4B Q4_K_M, on the CPU. Tier 1: Qwen3.5-9B Q6_K, on the GPU. Both on llama-server.
- Calls held for approval were denied (`--holds deny`). One run.

[report.md](report.md) has the table; [runs.jsonl](runs.jsonl) has every round, call count by role,
breaker trip and failure check.

## What it measured

| | Third run | Fourth run | Fifth run | This run |
|---|---|---|---|---|
| Proofs finished | 0 of 3 | 2 of 3 | 3 of 3 | 2 of 3 |
| Wall time | 30 min | 29 min | 17 min | 30 min |
| Specification failures | 0 | 45 | 4 | 0 |
| Misalignment failures | 0 | 5 | 3 | 3 |
| Calls held for approval | 1 | 0 | 0 | 0 |

`append` and `length` finished in the first chat; `twice` never passed. One run each says nothing about
whether runs got faster or slower, and it doesn't change A5's verdict: that needs both arms on every
fixture.

## What the changes did

- **Starting builders.** All three leads started a builder for every brief they opened, the first one
  three within 30 seconds. In the fifth run, the first five leads started none.
- **"No goals to be solved".** No builder was seen to take it for success. They were still slow to delete
  the step, and one put it back twice when it rewrote the whole file.
- **`compileall`.** All seven tries on Lean files were refused, and no chat gave one as proof.
- **Verifiers.** No lead gave a proof to a verifier. Nothing was done about that, so it may come back.

## What went wrong

- **A lemma nobody needed.** A builder added `myRev_cons` to `Rev/Main.lean` with a statement that can't
  type-check: it gives a list where an element belongs. Each version of the file was rebuilt from the
  edits' diffs and checked again. At 1,401 seconds, with 388 left, the task's two theorems were
  proved and every error was in `myRev_cons`; without it, that file passes. The last builder kept
  repairing the lemma. It broke the finished proof twice as it rewrote the file, mended it, and at the
  end pasted the file in twice.
- **An error taken for another theorem's.** A builder was told of an error at line 12, in `myRev_append`,
  and took it for one in `myRev_myRev`, which it was working on. It edited the wrong theorem three times.
- **Errors cut off.** `goal__check` shows the first 600 characters of Lean's messages, in Lean's order. In
  the three answers looked at, warnings filled it, and the builder never saw that `myRev_myRev` had an
  error too.
- **Scripts that didn't parse.** 21 of the run's 237 `execute` calls were syntax errors, 16 of them from a
  wrong number of closing brackets. Nothing was done about it.

## What was changed, and tried on the 9B

- **Each message from `lean__check_lean_file` says which theorem or definition it is in.**
- **A check says when only an extra theorem fails:** "What this task needs is already proved: myRev_append,
  myRev_myRev. All that still fails is in myRev_cons, which the task doesn't need: delete myRev_cons, then
  check again." `goal__check` says it, and so does `lean__check_lean_file` in a chat on a goal. It is said
  only if Lean's axioms show that the task's theorems use nothing that failed, and never about a theorem
  that some task of the goal keeps.
- **A failed `goal__check` lists errors before warnings.**

Two of the run's builders were played on from six points in their chats, with the tools' real code, the
real Lean, and the model at the router's usual settings. With the code from before the change, the 18
checks in those chats came out as the run had recorded them, but for timings. One thing is only close:
OpenCode had compacted both chats, and the form it gives a summary was guessed.
[trials.jsonl](trials.jsonl) has every step, cut short, and the file each try ended with.

The builder with the extra lemma, from three points:

| What `lean__check_lean_file` said | Finished within 8 steps |
|---|---|
| As before | 0 of 9 |
| "every error is in myRev_cons, which nothing else in this file uses. If your task doesn't ask for myRev_cons, delete it" | 3 of 9 |
| The task's advice, as above | 9 of 9 |
| The same, with the finished code | 9 of 9 |

**Naming the theorem didn't help by itself.** In a first trial with names but no advice in
`lean__check_lean_file`, that builder finished in 1 try of 6, against 0 of 6 before; it never ran
`goal__check`, the only place the advice then was. The builder that mixed up its theorems finished in 0
tries of 9 with the finished code and 0 of 9 before, with 12 steps each, and cleared almost none of its
errors either way. The names stay because the advice is built on them. (In the first trial, a text
encoding fault in the test harness lost some edits' answers, with and without the change. It was fixed
for the others.)

In the next [full runs](../goals-eval2-2026-12-13-windows11-rtx4070/README.md) no builder got stuck this way, so the advice didn't come up.
