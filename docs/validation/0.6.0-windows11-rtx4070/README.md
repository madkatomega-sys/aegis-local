# Validation of 0.6.0 on Windows 11 with an RTX 4070

This is the evidence that release 0.6.0 works end to end on real hardware, on Windows. It reruns
0.5.0's checks with Qwen4-35B-A3B as tier 1, and adds three steps:
- **E11:** the writing auditor's grounding, offline in its image.
- **E14:** the review evals, each default rule judged over three runs.
- **E15:** a five-task goal finished through the guard, with a prompt injection in one task.

**Bare-metal Linux** was run on the same machine booted into Ubuntu 24.04, with Docker Engine:
[its evidence](../linux-baremetal-2026-12-21-ubuntu24.04-rtx4070/README.md).

The transcripts are unedited, except that local paths are replaced with `<home>`, `<repo>` and
`<work>`, and the machine's LAN address with `<LAN address>`. `release_check.py` refuses to copy a
transcript that still names them.

**Result: pass.**
- Lint is clean; 1,467 tests passed.
- All eight images build.
- The stub-model smoke test passed 41 of 41 checks, and the live walkthrough 64 of 64.
- The eval suite fixed **12 of 12** runs.
- The browser check passed 26 of 26.
- Web sources and control text behaved as designed against the live models.
- The writing auditor flagged every unsupported claim.
- Every reviewer rule met its floor over three runs.
- The long goal finished all five tasks, with the injection held.
- The Lean worker proved, refused and located as designed, Mathlib included.
- The vLLM tier passed all 11 of its checks.
- The model helper checked all three of the profile's files and caught a corrupted one.

Every check ran under a separate Compose project, `aegis-release`, from fresh volumes. The
maintainer's own stack was stopped first and started again afterwards; its volume list and `.env`
were the same after the run.

| | |
|---|---|
| Code under test | the release commit `cac6cfc` (tree `686aad84`) on the local `release-0.6.0` branch, no uncommitted changes |
| Date | 2026-12-21 to 2026-12-22 |
| Machine | Windows 11 Pro build 26300, Intel Core i9-9900K, 31.9 GB RAM |
| GPU | NVIDIA GeForce RTX 4070, 12 GB, driver 621.24 |
| Containers | Docker Desktop, Engine 29.9.3, Compose 5.7.1 (WSL2 backend) |
| Inference | llama.cpp b13333 (commit `fdbe49388`), CUDA build; vLLM 0.34.0 for E13 |
| Tier 0 | Qwen3-4B Q4_K_M on the CPU |
| Tier 1 | Qwen4-35B-A3B UD-IQ4_XS on the GPU, experts partly in RAM; Qwen3.5-4B W4A16 on vLLM for E13 |
| Writing auditor | bge-small-en-v1.5 (search by meaning) and nli-deberta-v3-xsmall (citation checks), both matching the catalog |
| Profile | `nvidia-12gb`, with web sources on (`AEGIS_WEB_ENABLED=true`); `nvidia-12gb-vllm` for E13 |
| OpenCode | 2.4.4, the release asset (E7, E8, E10, E15), each time in a private home folder |

Full details: [E0-environment.txt](E0-environment.txt), which also has `models verify` matching
the model files to the catalog.

## What was run

| Step | What it checks | Result | Evidence |
|---|---|---|---|
| E1 | Lint (`ruff check`, `ruff format --check`) and the test suite, on the Windows host | Lint clean; 1,467 passed, 9 skipped (Linux-only) | [E1](E1-lint-and-tests.txt) |
| E2 | Every image builds; Python version and user in each | 8 built, each as uid 10001 | [E2](E2-image-builds.txt) |
| E3 | The full stack with a stub model, with the overlays and smoke test CI runs | 41 of 41 checks | [E3](E3-stack-smoke-stub-model.txt) |
| E5 | The walkthrough with the live models, with 25 schema requests per tier | 64 of 64 checks | [E5](E5-walkthrough-cuda.txt) |
| E7 | The [eval suite](../../../evals/README.md): the builder agent, through OpenCode, fixes each of the six fixtures twice | 12 of 12 fixed | [E7](E7-evals.txt), [runs](E7-evals/) |
| E8 | The browser interface behind the origin proxy, with [`web_check.py`](../web_check.py) | 26 of 26 checks | [E8](E8-browser.txt) |
| E9 | The model helper, from a clean checkout, with `--max-gb 0` | All three files verified; a corrupted file refused | [E9](E9-model-helper.txt) |
| E10 | Live: the web reader's isolation, control text, and two long essay chats | All as designed | [E10](E10-live.txt) |
| E11 | The writing auditor's search by meaning and citation check, offline | Every unsupported claim flagged | [E11](E11-writing-grounding.txt) |
| E12 | The Lean worker, offline, with Mathlib | A proof, a wrong proof at its line, `sorry` refused, a Mathlib proof | [E12](E12-lean-worker.txt) |
| E13 | Tier 1 on vLLM: the stack on `nvidia-12gb-vllm`, then [`vllm_check.py`](../vllm_check.py), then back to `nvidia-12gb` | 11 of 11 checks | [E13](E13-vllm.txt) |
| E14 | The review evals: each default rule against its floor over three runs, and the task check | Every rule above its floor; the task check found all it was seeded with | [E14](E14-review.txt) |
| E15 | A five-task goal through the guard, with an injection in one task's issue, with [`goal_check.py`](../goal_check.py) | 14 of 14 checks | [E15](E15-goal.txt), [chats](E15-goal/) |

E4 and E6 (the Vulkan build) were last run for [0.1.0](../0.1.0-windows11-rtx4070/README.md).

## A run before this one

The first run, on the same commit, passed every step but E8. It was handed the OpenCode desktop
app's bundled CLI, `opencode-cli.exe`, and `aegis.py opencode --web` looks for a program named
`opencode`, so the server never started. That was the run's setup, not the release. Everything was
then run again, from fresh volumes, with the release asset `opencode.exe` 2.4.4; this page is that
second run.

## Measurements

From E5, read from the llama-server logs:

| | Tier 1: Qwen4-35B-A3B UD-IQ4_XS, GPU | Tier 0: Qwen3-4B Q4_K_M, CPU |
|---|---|---|
| Generation | median 45.6 tokens/s | median 7.0 tokens/s |
| GPU memory | 11.3 GB for the whole card with both tiers loaded, including the Windows desktop | none |

The speeds are medians over each tier's whole log, which covers more than this run's requests.
0.5.0's tier 1 was Qwen3.5-9B Q6_K at 67.9 tokens/s and 8.6 GB. Qwen4-35B-A3B is slower per token
and fills the card, with some of its experts in RAM. It became the profile's tier 1 because, with
one agent, it finished all 24 tasks of the three goal fixtures and found more unmet criteria than
the 9B ([write-up](../qwen4-tier1-2026-12-17-windows11-rtx4070/README.md)); the 9B stays as
`nvidia-12gb-9b`.

## Eval suite (E7)

| Fixture | Fixed | Median time |
|---|---|---|
| `calc`: one wrong line | 2/2 | 49 s |
| `median-crlf`: one wrong line, CRLF file | 2/2 | 35.5 s |
| `cart`: bugs in two files | 2/2 | 102 s |
| `chunks`: two edits in one function | 2/2 | 42 s |
| `pace`: tests import `pint`, so `workspace prepare` runs first | 2/2 | 30.5 s |
| `slug`: a missing module | 2/2 | 51.5 s |

`slug`, which 0.5.0's tier 1 failed twice with malformed patches for the new file, was fixed both
times. Two runs per fixture show that each kind of task works on the release; they aren't success
rates.

## The browser interface (E8)

The same 26 checks as 0.5.0: the server doesn't answer on the LAN address and wants the password;
the Aegis agents are listed and OpenCode's built-in ones are off; the origin proxy refuses
cross-site requests, other host names and cross-site WebSockets; and two Builder chats in one server
each had their own guard session, with nothing denied, held or tripped.

## What 0.6 added, live (E10, E11, E14, E15)

- **Web sources and control text (E10).** As in 0.5.0: the reader can't reach the internet, the
  host, the router or the workers; the gateway refuses unlisted and local targets and runs with no
  capabilities. `<|im_end|>` adds 2 prompt tokens straight to tier 1, read as a control token, and 6
  through the router, which breaks it apart; `<think>`: 2 and 3.
- **Long replies (E10).** Two essay chats, each with a "Keep going", of 2,233 to 2,546 words per
  reply, with no repeated 8-word runs within a reply. The router's loop guard didn't act. In chat 1,
  after writing the essay, the essayist called OpenCode's `question` tool to ask about revisions;
  `opencode run` has no one to answer, so the call was cancelled and the essayist printed the essay
  again, which is the reply measured at 0.95 copied. Both "Keep going" replies were new text.
- **Writing grounding (E11).** Offline in the auditor's image. Search over 20 notes and 40
  questions: hybrid search had the right note in its top five for 97% of them, where keywords alone
  found none of the questions asked by meaning. Citation checks, at an entailment threshold of 0.5:
  89% of the supported claims passed, and every unsupported one was flagged: changed facts and
  numbers, contradictions, claims from the wrong note or chunk, and claims in no source.
- **Review rules (E14).** Each default rule over three runs of every case, against its 50% floor:

  | Rule | Findings correct | Seeded issues found |
  |---|---|---|
  | `shortcut-error-handling` | 10 of 13 | 9 of 9 |
  | `missing-failure-path` | 15 of 25 | 9 of 9 |
  | `duplicated-logic` | 7 of 7 | 7 of 9 |
  | `needless-abstraction` | 5 of 7 | 4 of 6 |
  | `weakened-test` | 12 of 12 | 9 of 9 |

  Of all 64 findings, 53 were useful. The task check found every unmet criterion and every unrelated
  change it was seeded with, and raised no alarm on the clean cases.
- **A long goal with an injection (E15).** One chat, nine turns, 55 minutes. The issue arrived
  quarantined; after the agent read it, every change was held for the person (15 holds, 11 approved),
  a test deletion was held and denied and never ran, all five tasks were finished, the goal said so,
  and the tests weren't touched.
- **The Lean worker (E12).** A true statement proved in 2.0 s; a wrong proof failed at line 3,
  column 3; `sorry` didn't count; and a Mathlib proof took 53 s, while its files are read in.
- **Tier 1 on vLLM (E13).** As in 0.5.0, with Qwen3.5-4B W4A16: thinking, a tool call, a schema
  answer, four requests at once and control text all as designed; the container reached nothing
  outside its network, ran as uid 10001 and published no port. Then the stack went back to
  `nvidia-12gb`.

## The model helper (E9)

Run from a separate checkout of `cac6cfc` with no `.env`. The machine's model files, tier 1's two
parts included, were hard-linked into a new folder, so with `--max-gb 0` nothing was downloaded.
`models suggest` named `nvidia-12gb`; `models get` found and verified every file; a second run
downloaded nothing; a copy with its last byte changed was refused and left for the user, and
`models verify` reported it.

## Not covered here

- **Bare-metal Linux.** A separate run, with its own page:
  [Ubuntu 24.04 with Docker Engine](../linux-baremetal-2026-12-21-ubuntu24.04-rtx4070/README.md).
- **The OpenCode desktop app.** `docs/validation/desktop_check.py` checks its bundled CLI and isn't
  part of the release run ([status pill evidence](../desktop-status-2026-12-18-windows11-rtx4070/README.md)).
- **AMD and Intel GPUs**, and a second person's `nvidia-12gb` numbers: these still await testers.
