# One agent against the hierarchy again, 2026-12-13, Windows 11, RTX 4070 (12 GB)

A5's comparison, run again after the hierarchy's handoff was fixed (#145 to #155). Same three fixtures
and settings as the [first](../goals-eval-2026-12-11-windows11-rtx4070/README.md), without best-of-3:

```bash
python evals/goals.py run --arms one,hierarchy --minutes 30 --out <dir>
```

- Commit: `ba6427d`, with the guard, code worker and Lean worker images rebuilt from it. Profile
  `nvidia-12gb`, OpenCode 2.4.4.
- Tier 0: Qwen3-4B Q4_K_M, on the CPU. Tier 1: Qwen3.5-9B Q6_K, on the GPU. Both on llama-server.
- Calls held for approval were denied (`--holds deny`). One run of each arm.

[report.md](report.md) is the eval's own table and [runs.jsonl](runs.jsonl) has every round, both as the
eval wrote them. **Their score for one agent on rev is wrong**, and so is the report's "it beats one
agent": see below.

## What it measured

| Fixture | One agent, as reported | One agent, corrected | Hierarchy |
|---|---|---|---|
| invoice | 4 of 5, 30 min | 4 of 5, 30 min | 4 of 5, 29 min |
| rev | 0 of 3, 23 min | **3 of 3** | 3 of 3, 10 min |
| shop | 4 of 4, 8 min | 4 of 4, 8 min | 4 of 4, 12 min |
| **All** | 8 of 12 | **11 of 12** | 11 of 12 |

**They tie.** Hierarchies are supported only if they beat one agent, so they stay opt-in. One run each
can't show a small difference either way. Against the first comparison, the hierarchy went from 4 of 12
(corrected) to 11; one agent finished 11 both times.

## The check that refused right proofs

One agent wrote its proofs like this:

```lean
theorem myRev_append {α : Type} (xs ys : List α) : myRev (xs ++ ys) = myRev ys ++ myRev xs :=
  by
    induction xs with
```

The fixture's line ends in `:= by`. Both the goal's `keep` check and the eval's score looked for that exact
line, so with `by` on the next line they said the proof had changed what it proves.

It hadn't. Each rev diff from every A5 run so far was applied again and checked in the Lean worker, with
the fixture's own statement added after it as an `example` proved by the agent's theorem, and the axioms
printed. One agent's three proofs here all pass, with only `propext`. Two runs' scores were wrong:

| Run | Reported | Corrected |
|---|---|---|
| This one, one agent | 0 of 3 | 3 of 3 |
| The first comparison, hierarchy | 0 of 3 | 1 of 3 (`append`) |

- **It cost the agent the goal.** All three proofs were right 6.7 minutes in. The first check after that
  refused them, and the agent spent 16 more minutes and five more chats on files that needed nothing.
- **The refusal misled it.** "The proof changed what it proves: the file no longer holds … := by" led it
  to decide that the file should end at `by`. It asked six times to reset the workspace, which would have
  thrown the proofs away; the eval denies held calls, so nothing was lost.
- **The first write-up misread it.** It said a builder had changed `myRev_append`'s statement and proved
  the new one. The builder had only moved `by`. The goal's check was right to pass it, and the `keep`
  check was added because of that misreading. A proof of a different statement is still worth refusing,
  but no run's score has turned on one.

Both checks now use one rule, in `aegis_guard/statements.py`. A kept line is compared word by word, so
spacing and line breaks don't count, and a theorem's proof may start anywhere after its `:=`. A space
added where there was none, or dropped, still does, since it can change the meaning in Lean. A changed
name, hypothesis or conclusion is still refused, and the refusal shows the statement without `:= by` and
says to put it back. Scored again with it, the two runs above come out as corrected and no other rev run
with a diff changes. On the live stack, two of the agent's own files passed `goal__check`, and the third, with
its statement changed on purpose, was refused. [runs.jsonl](runs.jsonl) keeps the scores as first written.

## What else went wrong

- **invoice never counts as done.** In both arms four functions pass their tests, but no chat called
  `goal__check`, so the goal said 0 of 5. They ran the tests with `code__run_check`, which didn't mark a
  task. The first comparison's one agent did the same. Fixed since: see the end.
- **`render` beat both arms.** It must match the README's column widths exactly. One agent spent its last
  chat counting spaces; the hierarchy's builders ran out of calls on it.
- **A lead told a builder to wait for itself.** On rev, the lead sent one builder the same message,
  "Wait for the subagent to finish its work", 12 times in 70 seconds. It noticed the loop, closed the
  brief and started another builder.
- **Builders before briefs.** On shop, the lead started four builders before it wrote a brief, and they
  were refused. It then wrote the briefs and started new ones.

## rev alone, the same day

Before the comparison, the hierarchy ran rev by itself on the same commit, to try #155
([rev-rerun.jsonl](rev-rerun.jsonl)). It finished 3 of 3 in 7 minutes, with 73 calls in one chat, against
2 of 3 in 30 minutes for the [run before](../goals-rev4-2026-12-13-windows11-rtx4070/README.md).

#155's advice, to delete a theorem the task doesn't need, didn't come up there or in the comparison: no
builder got stuck on one. Its only evidence is still the trials in that write-up.

## invoice counts as done, 2026-12-14

Agents keep `goal__check` for when every test passes, and on invoice `render` never does. On shop, where
everything passed in the end, one agent also left it until then. So the guard now records a
`code__run_check` that is a task's own check, and says in its result what is done and what is still open.

Replaying every such call from this comparison's invoice and shop runs through the new code, both invoice
runs would have said 4 of 5, as scored. One agent's shop goal would have been done in its second chat, not
its third.

Then invoice ran live, 12 minutes for each arm, same models and settings
([invoice-rerun.jsonl](invoice-rerun.jsonl)):

| Run | One agent: passing / recorded | Hierarchy: passing / recorded |
|---|---|---|
| First version: only a task's own check counts | 4 / 4 | 4 / **1** |
| Second version: a run of more files counts too | 4 / 4 | 4 / 4 |

- **The first version missed the hierarchy's work.** Its builder ran the whole `tests` folder. Now, when
  pytest's list of failures doesn't match what the goal says of a task, the guard runs that task's own
  check, and only that decides.
- **The second run didn't show that part**, because everyone ran the files one by one. A direct call to the
  running guard did: `tests` recorded four tasks, a function broken on purpose reopened its task, `tests`
  again after the repair closed it, and a run of a single test changed nothing.
- **Nobody stopped early** on seeing a task recorded: all went on to the next one. In the first version's
  run, one agent's second chat went straight to `render`; before, each new chat ran all five files again.
- **`render` still fails** in all four runs, so invoice stays at 4 of 5. This changes what the goal says,
  not what the agents finish.
