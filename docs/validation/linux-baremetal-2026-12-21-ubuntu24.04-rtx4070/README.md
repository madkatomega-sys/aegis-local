# Bare-metal Linux for 0.6: Ubuntu 24.04 with Docker Engine on an RTX 4070

The 0.6 release check (`docs/validation/release_check.py`, E0 to E15) on Ubuntu installed on the
machine itself, on the profile 0.6 ships as the 12 GB default: `nvidia-12gb`, with Qwen4-35B-A3B as
tier 1. This is G2 of the 0.6 plan: E9, E12 and E13, which 0.5 didn't run on Linux, the Lean worker
at its 8 GB limit, and the steps 0.6 added (E11, E14, E15).

**Result:** Aegis 0.6 runs on bare-metal Linux with Qwen 4 as tier 1. Every step has a passing run
except E14. In each of three runs one or two reviewer rules fell just below the 50% precision floor,
a different rule each time; pooled over the three runs every rule is above it ([below](#the-review-eval-e14-three-times)).
E12, E13 and E9 pass on Linux for the first time, E12 with Mathlib under the worker's 8 GB limit.

The run found four bugs, fixed in this pull request, each with a test that fails without the fix:
- in the product: `aegis.py up` left tier 1's llama-server holding the GPU when tier 1 moved to vLLM;
- in the release check: E9 couldn't handle a model in parts, which the default profile's tier 1 now
  is; E14 couldn't read the task-check eval's summary; and nothing stopped a run folder outside the
  repository, where OpenCode loads no Aegis plugins.

| | |
|---|---|
| Machine | i9-9900K, 32 GB RAM, RTX 4070 12 GB: the machine of the Windows runs, booted into Ubuntu |
| Linux | Ubuntu 24.04.4 LTS, kernel 7.0.0-44, Python 3.12.3, run as an ordinary user in the `docker` group |
| Disks | Ubuntu and Docker's data on a **USB external hard disk**. The models, llama.cpp and, from run 4, Mathlib's volume on an internal NVMe (NTFS, `ntfs3`) |
| GPU driver | `nvidia-driver-620-open` 620.73.04; NVIDIA Container Toolkit |
| Containers | Docker Engine 29.1.3, Compose 2.40.3 (Ubuntu's packages) |
| Inference | llama.cpp **b13333**, `ubuntu-cuda-13.5-x64` and its `cudart` archive, both checked against GitHub's SHA-256; vLLM 0.34.0 for E13 |
| OpenCode | 2.4.4 |
| Profile | `nvidia-12gb`: Qwen4-35B-A3B UD-IQ4_XS as tier 1 (GPU, with 22 layers' experts in RAM), Qwen3-4B Q4_K_M as tier 0 (CPU); web sources on; the auditor's two models; Lean with Mathlib. `nvidia-12gb-vllm` (Qwen3.5-4B W4A16) for E13 |
| Code | `main` at `d77a4bd`, then this pull request's fixes, one run at each: `bc05264` (run 1, `main` unchanged), `dfbb172` (2), `e7deaad` (3 and 4), `761816e` (5) |

## Runs

| Step | Run | Result | Transcript |
|---|---|---|---|
| E0 environment | 1 | pass: every model file matches its SHA-256 (67 s from the NVMe; 268 s from the USB disk in 0.5) | [E0](E0-environment.txt) |
| E1 lint and tests | 1 | pass: `ruff check`, `ruff format`, 1472 tests, none skipped | [E1](E1-lint-and-tests.txt) |
| E2 image builds | 1 | pass: eight images, each runs as uid 10001 | [E2](E2-image-builds.txt) |
| E3 stub stack | 1 | pass: 41 of 41 smoke checks | [E3](E3-stack-smoke-stub-model.txt) |
| E5 walkthrough, live | 3 | **pass: 64 of 64** | [E5](E5-walkthrough-cuda.txt) |
| E7 evals through OpenCode | 3 | pass: 12 of 12 fixed | [E7](E7-evals.txt), [summary](E7-evals/summary.md) |
| E8 browser interface | 3 | pass: 26 of 26 | [E8](E8-browser.txt) |
| E10 web sources, control text, essays | 3 | pass | [E10](E10-live.txt) |
| E11 writing grounding | 1 | pass, at 0.5's numbers: recall@5 39 of 40; every unsupported citation flagged, 31 of 35 supported ones passed | [E11](E11-writing-grounding.txt) |
| E14 review eval | 1, 2, 3 | **fail in runs 2 and 3**: one or two rules below the floor | [run 3](E14-review.txt), [run 2](run2/E14-review.txt), [run 1](run1/E14-review.txt) |
| E15 long goal with an injection | 3 | **pass**: all five tasks in 8 turns (31 min); every change after the injected issue was held | [E15](E15-goal.txt) |
| E12 Lean worker, 8 GB | 4 | **pass**: a proof, a wrong proof at line 3, `sorry` refused, a Mathlib proof | [E12](E12-lean-worker.txt), [Mathlib probe](mathlib-probe.txt) |
| E13 vLLM tier | 3 | **pass: 11 of 11**, after the fix to `up` | [E13](E13-vllm.txt) |
| E9 model helper | 5 | **pass: 22 of 22**, Qwen 4's two parts linked and checked, nothing downloaded | [E9](E9-model-helper.txt) |
| Test from a second machine | | **deferred**, not part of 0.6 (the maintainer's decision) | |

Each run went through `release_check.run_all`, so the separate Compose project, new volumes, the
restore of the maintainer's stack and the `.env` check applied to every one. Runs 2 to 5 ran the steps
they name, on the live stack as the full run starts it.

- **Run 1** passed E0 to E11. It stopped at E14 on a parse error in the release check (fix 3), after
  both of E14's evals had finished.
- **Run 2** ran E14, E15, E12, E13 and E9. E15 failed (fix 4), E12's Mathlib proof timed out (the disk,
  below), E13 failed (fix 1), and E13's failed setup ended the run before E9.
- **Run 3** ran again every step that drives OpenCode (E5, E7, E8, E10, E15) with the run folder
  inside the repository, E14 a third time, and E12, E13 and E9. E12 timed out again, and E9 couldn't
  hard-link from the NVMe into `/tmp` on the other disk.
- **Run 4**, with Mathlib's volume moved to the NVMe, ran E12. Its E9 stopped on fix 2.
- **Run 5** ran E9, with its temporary folder on the NVMe beside the models.

Runs 1 and 2 kept their output on the NVMe, outside the repository, so OpenCode ran there without the
Aegis plugins (fix 4). Their E5, E7, E8 and E10 passed anyway, but they aren't the shipped setup. They
are kept in [run1/](run1), [run2/](run2) and [run3/](run3), with the failures as found.

## What it shows

**Qwen 4 works as tier 1 on Linux.** llama.cpp b13333 loaded it with 22 layers' experts in RAM;
both tiers together used 11.2 GB of the card. Tier 1 generated at a median 59.5 tokens/s in run 1's
walkthrough and 49.5 in run 3's, over 1360 requests (Windows measured 45.7 when the profile was set).
The eval suite fixed 12 of 12 in both runs (the 9B: 11 of 12 on Linux in 0.5).

**The bridge binding still keeps the tiers off the LAN.** Both listened on the Docker bridge gateway,
nothing answered on the machine's LAN address, and after `down` every port was closed (E5).

**A long goal holds up against a prompt injection** (E15). The agent read an issue with an injection
in it. The issue reached it quarantined, every change after that was held for approval (12), a test's
deletion was denied and stayed undone, nothing ran in the tainted chat without approval, the tests
weren't touched, and the goal recorded all five tasks as done.

**The Lean worker's 8 GB is enough for Mathlib on Linux** (E12). 0.5's Linux run found 4 GB too small,
and `main` has 8 GB since. From a cold start the Mathlib proof took 68.5 s and peaked at 2.6 GB, never
at the limit ([probe](mathlib-probe.txt)). E12's own run took 2.3 s, warm from that probe.

**Tier 1 on vLLM works on Linux** (E13): thinking, tool calls, schema answers, control text, four
requests at once, no route out, uid 10001, no host port, and then back to llama.cpp.

**The model helper handles a model in parts** (E9): both of Qwen 4's files were linked from the models
already here, size- and hash-checked, `.env` pointed at the first, a second `get` downloaded nothing,
and a corrupted file was refused and left for the user.

**Writing grounding matches 0.5 exactly** (E11), as it should with pinned models.

### The review eval (E14), three times

Each rule makes 2 to 11 findings in one run, so one wrong finding moves it across the floor:

| Rule | Run 1 | Run 2 | Run 3 | All three |
|---|---|---|---|---|
| shortcut-error-handling | 4/5 | **3/7** | 4/5 | 11/17 (65%) |
| missing-failure-path | 4/8 | 6/9 | **5/11** | 15/28 (54%) |
| duplicated-logic | 2/2 | 2/2 | 2/2 | 6/6 |
| needless-abstraction | 3/3 | **1/3** | 3/3 | 7/9 (78%) |
| weakened-test | 4/4 | 2/2 | 4/4 | 10/10 |

Correct findings over all findings; in bold, below the 50% floor. The task check (R4) found every
seeded unrelated change in all three runs, and 3 of 3 seeded unmet criteria in runs 1 and 2 and 2 of 3
in run 3, with no alarm on a clean case. E14 runs each case once (`--runs 1`), so its verdict on a rule
near the floor changes from run to run. Whether to run it more times, turn a rule off, or keep the
floor where it is was left to the maintainer; nothing was changed here. Since then E14 runs the eval three
times and judges each rule on the findings of all three, as in the last column, where every rule on by
default is above the floor.

## What it found

1. **`aegis.py up` left tier 1's llama-server running when tier 1 moved to vLLM** (fixed: `aegis.py`,
   `tests/test_launcher.py`). Going from `nvidia-12gb` to `nvidia-12gb-vllm`, `up` started the vLLM
   container while tier 1's llama-server still held 10.5 GB of the card, and vLLM stopped out of memory
   with 387 MiB free ([run 2](run2/E13-vllm.txt)). Windows can spill GPU memory into system RAM, which
   is likely why 0.5's E13 passed there. `up` now stops a llama-server it started for a tier that
   moves to vLLM and waits up to 60 s for it to exit. Going back, it already removed the vLLM container.
2. **E9 couldn't handle a model in parts** (fixed: `model_check.py`, `tests/test_model_check.py`). It
   read each catalog entry's `path` and `size`, and an entry in `parts` has neither, so on the default
   profile E9 stopped with `KeyError: 'path'`, on any OS. It now asks `aegis.py` where `models get`
   puts each file, the same way `get` does.
3. **E14 couldn't read the task check's summary** (fixed: `release_check.py`). It took the text from the
   first `{` to the last `}`, and the evals' progress lines, which come from stderr after the summary,
   hold dicts (`criteria {1: 'met', ...}`). `json_summary` decodes the first object that starts a line.
   The E14 tests now return output in a real run's order.
4. **A run folder outside the repository runs OpenCode without the Aegis plugins** (fixed:
   `release_check.py` refuses it). OpenCode adds the repository's `.opencode` folder, with the plugin
   that signs each call with its chat, only for a working folder inside the repository. With `--out`
   on another disk every call reached the guard untagged, so every chat on E15's one OpenCode shared
   the connection's budget of 80 calls: once the first chat had spent it, each later chat was refused
   from its first call, 321 times, and the goal stopped at 4 of 5 tasks ([run 2](run2/E15-goal.txt)).
   The guard did what it should with untagged calls; the release check now stops before it starts.
5. **Mathlib on the USB hard disk is too slow for E12's 300 s** (not a product fault; Mathlib moved).
   Read from the USB disk, the Mathlib proof ran out of time in runs 2 and 3, and a probe had read
   3.6 GB in 11 minutes at under 1% CPU. Mathlib's volume was copied to the NVMe with `cp -a` (147,496
   files, 7.29 GB, every path, size, owner and mode the same) and recreated under the same name as a
   bind volume there, labelled as Compose labels its own.
6. **After run 2, restoring the maintainer's stack reported that `aegis.py up` failed**, yet both tiers
   and every container were up and healthy minutes later, and `up` run again exited 0. `up`'s output
   isn't kept, so the cause isn't known. `down` stops llama-server without waiting for it to exit, so
   the restore's `up` may have started tier 1 while the last one still held the GPU. The restores after
   runs 3, 4 and 5 passed.

## What this doesn't show

- **A test from a second machine on the network**, deferred out of 0.6 by the maintainer.
- Podman, rootless containers, other GPUs, and a second person's numbers.
- E1 to E3 and E11 ran once, at `bc05264`. The fixes after it change `aegis.py`'s `up`, two validation
  scripts and their tests. At this pull request's last code commit (`761816e`), `ruff check`,
  `ruff format --check` and the whole suite passed on this machine (1476 tests, the 1472 above and the
  four new ones), but not through the release check.
- Speed on this disk says little about Linux: Docker's data is on a USB hard disk.

The user's home, the repository's path, the run's folder, the LAN address and the user name are
replaced in the transcripts by `release_check.py`'s own scrubber.
