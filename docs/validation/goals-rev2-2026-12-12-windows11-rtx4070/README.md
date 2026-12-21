# The hierarchy on rev, again, 2026-12-12, Windows 11, RTX 4070 (12 GB)

A fourth look at A5's hierarchy, on the same fixture as the
[third](../goals-rev-2026-12-12-windows11-rtx4070/README.md), with what that one found fixed: the
prompts show the call form (#151), a check no longer saves over what other calls wrote (#150), and a
subagent takes the brief for its file or none (#152).

```bash
python evals/goals.py run --fixtures rev --arms hierarchy --minutes 30 --out <dir>
```

- Commit: `052f4ca`, with the guard image rebuilt from it. Profile `nvidia-12gb`, OpenCode 2.4.4.
- Tier 0: Qwen3-4B Q4_K_M. Tier 1: Qwen3.5-9B Q6_K. Both on llama-server,
  tier 1 on the GPU and tier 0 on the CPU.
- Calls held for approval were denied (`--holds deny`). One run.

[report.md](report.md) has the table; [runs.jsonl](runs.jsonl) has every round, call count by role,
breaker trip and failure check.

## What it measured

| | Second run | Third run | This run |
|---|---|---|---|
| Proofs finished | 0 of 3 | 0 of 3 | 2 of 3 |
| Specification failures | 108 | 0 | 45 |
| Misalignment failures | 6 | 0 | 5 |
| Calls held for approval | 0 | 1 | 0 |

It finished `append` and `twice`, and the goal's own count matches the eval's score. It is one run on
one fixture: it shows that the hierarchy can finish these proofs, not how often it will.

The first chat's three builders each took the brief for their own file, though all three briefs were
open when the first two called.

## What still went wrong

- **Leads started builders without writing a brief.** Two leads started six, each for a file that an
  earlier builder's open brief covered, and the guard refused all 45 of their calls. Three were for
  `Rev/Main.lean` while its first builder was still at work; that builder finished the proof. The
  refusals said to report back, but two of the six made 12 calls each and one made 14. Many of those
  were `goal__brief`, which the refusal named and only the lead may call.
- **One lead went back to a builder that could do nothing.** In the third chat the lead did return to the
  builder with the brief, but that one was paused after five failed calls, and only a message from the
  user resumes it.
- **Builders took `code__read_file`'s tab for part of the file.** It wrote a padded number and a tab before
  each line. A builder sent that to Lean, which answered that tabs aren't allowed, and then indented
  the file's first line. A later one spent most of its calls removing tabs that weren't there, though the
  prompt says they aren't in the file.
- **`length` failed on steps it didn't need.** Lean's error was "No goals to be solved". Without the
  proof's last steps, after `rw [ih]`, Lean accepts it. The leads blamed `omega`, then tabs.
- **Three chats ended with a brief and no subagent.** In two of them the lead said it had started one.
- **No builder's own `goal__check` passed a task.** One tried, with a wrong task ID. The leads ran the rest.

## Which line numbers to show

To choose another form, the 9B model was given `code__read_file`'s result for four small files (two Lean
files, a Python file, and a Makefile with real tabs), in four forms, at temperature 0.6. It was asked
to copy text for `code__replace_in_file`, to pass on the whole file, and, for two of the forms, whether
the file has tabs. The second batch was stopped early, so the counts are uneven.
[line-formats.jsonl](line-formats.jsonl) has every answer.

| | Padded number, tab | `12:text` | `12: text` | `12\|text` |
|---|---|---|---|---|
| Copied the text to replace exactly | 37 of 39 | 18 of 24 | 18 of 24 | 36 of 38 |
| Passed on the whole file exactly | 5 of 38 | 6 of 24 | 4 of 24 | 10 of 38 |
| Said rightly whether the file has tabs | 5 of 14 | | | 13 of 14 |

`12|text` copies about as well as the tab and isn't taken for part of the file. In every form the model
often left the numbers in when it passed on a whole file, so `lean__check_lean_file` now takes them out.

## Changed after this run

- `goal__check`'s failure, and the refusal of a second brief for the same files, name the subagent that
  has the brief and say whether it can still make calls.
- A subagent without a brief is told to make no more calls, and isn't pointed at `goal__brief`.
- A lead may repeat a failed check once its subagent has changed a file.
- `code__read_file` writes `12|text`, and the Lean worker takes such numbers out.

The [next run](../goals-rev3-2026-12-13-windows11-rtx4070/README.md) tried them. Chats that end with a brief
and no subagent aren't addressed.
