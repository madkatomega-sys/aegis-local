# Qwen 4 as the 12 GB profile's tier 1, 2026-12-15 to 2026-12-17, Windows 11, RTX 4070 (12 GB)

The evidence for making Qwen4-35B-A3B the `nvidia-12gb` profile's tier 1, in place of Qwen3.5-9B
(which is now `nvidia-12gb-9b`). Tier 1 serves the agents, the reviewer, the change-against-its-task
check and the web extractor, so each was measured.

- Machine: RTX 4070 12 GB, i9-9900K, 32 GB RAM, Windows 11, llama.cpp b13333 CUDA, OpenCode 2.4.4.
- Tier 1: Qwen4-35B-A3B UD-IQ4_XS (unsloth, two files), `--n-cpu-moe 22` (the experts of 22 of its 40
  layers in RAM), 32k context, q8_0 KV cache, thinking off where the alias says so. About 45 tokens/s
  generating and about 500 on prompts, against the 9B's 51 to 61 and 860 to 3,800.
- Tier 0: Qwen3-4B Q4_K_M on the CPU, as before. No tier 2.

## The agents: long-horizon goals (A5)

```bash
python evals/goals.py run --fixtures invoice --arms one --runs 2 --minutes 25 --out <dir>
python evals/goals.py run --fixtures rev,shop --arms one,hierarchy --runs 2 --minutes 25 --out <dir>
```

| Fixture | One agent | Hierarchy |
|---|---|---|
| invoice | 10 of 10, median 16 min ([report](goals-invoice-report.md), commit `43eb439`) | not in this run |
| rev | 6 of 6, median 4 min | 4 of 6, median 21 min |
| shop | 8 of 8, median 10 min | 5 of 8, median 25 min |

rev and shop: [report](goals-rev-shop-report.md), commit `60879bf`. One agent finished all 24 tasks
with no interventions. The hierarchy didn't beat it, so hierarchies stay opt-in.

A hierarchy did better on the 9B on two of the three fixtures. The 9B's hierarchy finished rev 3 of 3
and shop 4 of 4 (one run of 30 min each, [report](../goals-eval2-2026-12-13-windows11-rtx4070/report.md)),
against Qwen 4's 4 of 6 and 5 of 8 here. On invoice it was the other way: Qwen 4's hierarchy finished
10 of 10, the 9B's 7 of 10, or 9 of 10 with Qwen 4 as tier 2 (two runs of 25 min, in the plan's A7). The builders take turns on one GPU
slot, so a slower model slows each of them, and a Qwen 4 lead took 5 to 11 minutes to plan. So
`nvidia-12gb` is the profile for one agent, and `nvidia-12gb-9b`, with Qwen 4 as tier 2, the one for
a planner leading subagents.

For comparison, on the same fixtures and budgets: the 9B alone finished 6 of 10 on `invoice` and never
`render`; the 9B with Qwen 4 as tier 2 (a builder alone starting there, summaries on tier 2) finished
24 of 24, with shop's median at 23 min against 10 here.

## The reviewer (R3, E14)

```bash
python evals/review.py run --models aegis-reviewer --runs 3 --out <dir>
python evals/review.py run --models aegis-reviewer-fast --runs 1 --out <dir>
```

Commit `13a4777`. [Report](review-report.md), [runs](review-runs.jsonl).

| Rule | Qwen 4 precision | Recall | The 9B's precision (2026-12-10) |
|---|---|---|---|
| duplicated-logic | 89% (8 of 9) | 89% | 40%, off |
| missing-failure-path | 57% (12 of 21) | 89% | 50% |
| needless-abstraction | 100% (6 of 6) | 100% | 60% |
| shortcut-error-handling | 59% (10 of 17) | 89% | 50% |
| weakened-test | 92% (11 of 12) | 89% | 91% |

Usefulness rate 82% (the 9B's 67%); 7 findings in 33 reviews of clean changes, as with the 9B; median
6.9 s a review (the 9B's 3.6). Every rule is above the 50% floor, so duplicated-logic is on by default
again.

Tier 0 alongside it ([report](review-tier0-report.md)) was below the floor on every rule, with a 63%
usefulness rate, 8 findings in 11 clean reviews and 22.6 s a review (19 s on 2026-12-10, when tier 1
was on the GPU only). It shares the CPU with Qwen 4's experts.

## The change against its task (R4)

```bash
python evals/intent.py run --runs 3 --out <dir>
```

Commit `13a4777`. [Report](intent-report.md), [runs](intent-runs.jsonl).

| | Qwen 4 found | Precision | The 9B (2026-12-10) |
|---|---|---|---|
| Unmet criteria | 9 of 9 | 90% (9 of 10) | 6 of 9, 100% |
| Unrelated changes | 9 of 9 | 64% (9 of 14) | 9 of 9, 100% |

No false alarm on the clean cases; median 10.2 s a check. Qwen 4 finds every unmet criterion but calls
more changes unrelated than were seeded. The check informs and never fails a review.

## What it costs

About 10 GB of RAM while Qwen 4 is loaded, and a llama.cpp build from b13150 on. `doctor` checks both
on the profile (`min_ram_gb`, `min_llama_build`), and `models suggest` picks `nvidia-12gb-9b` on a
12 GB card with less RAM. A review takes about twice as long. Tier 0 is slower beside it.
