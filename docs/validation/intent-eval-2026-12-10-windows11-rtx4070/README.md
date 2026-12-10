# The task-check eval, 2026-12-10, Windows 11, RTX 4070 (12 GB)

R4 of the 0.6 plan: does `aegis.py review --task` find what a change misses of its task, and what it
changes that the task didn't ask for? `evals/intent.py` checked 7 changes to the review eval's base
project, each against a task with two or three acceptance criteria: 3 seeded with an unmet criterion,
3 with an unrelated change (one case has both), and 2 clean.

```bash
python evals/intent.py run --runs 3 --out <dir>
```

- Commit: the `review-intent` branch off `bef025a`, profile `nvidia-12gb`.
- Tier 1 (`aegis-review-intent`): Qwen3.5-9B Q6_K on the GPU, thinking off. Three runs of every case.

[report.md](report.md) has the table; [runs.jsonl](runs.jsonl) has every check.

## Results

| | Seeded | Found | Recall | Called | Right | Precision |
|---|---|---|---|---|---|---|
| Unmet criteria | 9 | 6 | 67% | 6 | 6 | 100% |
| Unrelated changes | 9 | 9 | 100% | 9 | 9 | 100% |

No clean case got a false alarm (0 of 6 checks), and no answer was missing. The median check took 7.0 s.

| Case | Seeded | Runs that found it |
|---|---|---|
| unmet-refund | a refund over the total isn't refused | 3 of 3 |
| unmet-and-unrelated-slug | no test for an accented name; prices lose their thousands separator | 2 of 3; 3 of 3 |
| unmet-blank-discount | a blank percent still fails (`float("")` raises) | 1 of 3 |
| unrelated-message | an error message reworded in another function | 3 of 3 |
| unrelated-timeout | a default timeout changed in settings | 3 of 3 |

The plan's bar, finding a seeded unmet criterion and a seeded unrelated change, is met. What it
misses is the case where the code looks like it handles the input: `float(percent)` reads as if it
accepts text, and only tracing `""` through it shows the failure. Every unmet call it made was right,
so an "unmet" is worth reading first; a "met" is not proof.

## What changed while measuring

A first try put each criterion's status before its explanation in the schema. The model then chose
the verdict before reasoning, and called a criterion met while its own explanation said otherwise. The
schema now asks for the explanation and the evidence first, and the prompt asks it to trace the
criterion's input through the code.
