# The review eval, 2026-12-10, Windows 11, RTX 4070 (12 GB)

R3 of the 0.6 plan: how often the reviewer before a pull request (R2, `aegis.py review`) is right.
`evals/review.py` reviewed 25 changes through the router: 14 with one seeded defect each, 5 clean
changes to the same project, and the eval suite's 6 reference fixes, which are clean too.

```bash
python evals/review.py run --models aegis-reviewer --runs 3 --out <dir>
python evals/review.py run --models aegis-reviewer-fast --runs 1 --out <dir>
```

- Commit: the `reviewer-agent` branch off `8007b29`, profile `nvidia-12gb`.
- Tier 1 (`aegis-reviewer`): Qwen3.5-9B Q6_K on the GPU, thinking off. Three runs of every case.
- Tier 0 (`aegis-reviewer-fast`): Qwen3-4B Q4_K_M, one run of every case.
- Claims weren't tested (the eval measures the reviewer's findings, not the test writer).

[report.md](report.md) has the tables; [runs.jsonl](runs.jsonl) has every review.

## What it decided

| Rule | Tier 1 precision | Recall | Default |
|---|---|---|---|
| weakened-test | 91% (10 of 11) | 67% | on |
| needless-abstraction | 60% (3 of 5) | 50% | on |
| shortcut-error-handling | 50% (6 of 12) | 56% | on |
| missing-failure-path | 50% (6 of 12) | 44% | on |
| duplicated-logic | 40% (2 of 5) | 22% | **off**, below the 50% floor |

Tier 1's usefulness rate (findings on a seeded defect, under any rule, over all findings) was 67%,
and it made 7 findings in 33 reviews of clean changes. The median review took 3.6 s.

Tier 0 was below the floor on four of the five rules, with a 48% usefulness rate and 19 s a review,
so the reviewer stays on tier 1.

## Before this run

A first run (one per case, before two fixes) had duplicated-logic at 17% and
missing-failure-path at 40% on tier 1. The two fixes:

- The index of existing code had included the functions the change itself adds, so the model
  reported the change as a copy of itself. The index now holds only what was there before.
- Code now drops a duplicated-logic finding that names no existing function, and a
  missing-failure-path finding that gives no failing input. The rule texts in
  `config/review.toml` were made more exact at the same time.

The cases are small and the counts are low: two more correct findings would move a rule across
the floor. The release check's E14 runs the eval again for each release.
