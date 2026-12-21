# Validation of 0.5.0 on Windows 11 with an RTX 4070

This is the evidence that release 0.5.0 works end to end on real hardware, on Windows. It reruns
0.4.0's checks with OpenCode 2.4.4, and adds two steps for what 0.5 added:
- **E12:** the Lean 4 worker, with Mathlib.
- **E13:** tier 1 on vLLM, then back to llama.cpp.

**Bare-metal Linux** was run on the same machine booted into Ubuntu 24.04, with Docker Engine:
[its evidence](../linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md).

The transcripts are unedited, except that local paths are replaced with `<home>`, `<repo>` and
`<work>`, and the machine's LAN address with `<LAN address>`. `release_check.py` refuses to copy a
transcript that still names them.

**Result: pass.**
- Lint is clean; 1,003 tests passed.
- All eight images build.
- The stub-model smoke test passed 41 of 41 checks, and the live walkthrough 62 of 62.
- The eval suite fixed **10 of 12** runs. `slug` failed twice in this run, and passed twice in the
  first run on the same code (below).
- The browser check passed 26 of 26.
- Web sources, control text and the loop guard behaved as designed against the live models.
- The Lean worker proved, refused and located as designed, Mathlib included.
- The vLLM tier passed all 11 of its checks.
- The model helper checked both of the profile's files and caught a corrupted one.

Every check ran under a separate Compose project, `aegis-release`, from fresh volumes. The
maintainer's own stack was stopped first and started again afterwards; its volume list and `.env`
were the same after the run.

| | |
|---|---|
| Code under test | commit `dea76fc` (tree `d704cca9`) on the local `release/0.5.0` branch, no uncommitted changes: the release commit `95d39f2` and one fix to the smoke test (below) |
| Date | 2026-12-07 |
| Machine | Windows 11 Pro build 26300, Intel Core i9-9900K, 31.9 GB RAM |
| GPU | NVIDIA GeForce RTX 4070, 12 GB, driver 621.24 |
| Containers | Docker Desktop, Engine 29.9.3, Compose 5.7.1 (WSL2 backend) |
| Inference | llama.cpp b12361 (commit `951d465f5`), official CUDA build; vLLM 0.34.0 for E13 |
| Tier 0 | Qwen3-4B Q4_K_M on the CPU |
| Tier 1 | Qwen3.5-9B Q6_K on the GPU; Qwen3.5-4B W4A16 on vLLM for E13 |
| Writing auditor | bge-small-en-v1.5 (search by meaning) and nli-deberta-v3-xsmall (citation checks), both matching the catalog |
| Profile | `nvidia-12gb`, with web sources on (`AEGIS_WEB_ENABLED=true`); `nvidia-12gb-vllm` for E13 |
| OpenCode | 2.4.4 (E7, E8, E10), each time in a private home folder |

Full details: [E0-environment.txt](E0-environment.txt), which also has `models verify` matching
all four model files to the catalog.

## What was run

| Step | What it checks | Result | Evidence |
|---|---|---|---|
| E1 | Lint (`ruff check`, `ruff format --check`) and the test suite, on the Windows host | Lint clean; 1,003 passed, 9 skipped (Linux-only) | [E1](E1-lint-and-tests.txt) |
| E2 | Every image builds; Python version and user in each | 8 built, each as uid 10001 | [E2](E2-image-builds.txt) |
| E3 | The full stack with a stub model, with the overlays and smoke test CI runs | 41 of 41 checks | [E3](E3-stack-smoke-stub-model.txt) |
| E5 | The walkthrough with the live models, with 25 schema requests per tier | 62 of 62 checks | [E5](E5-walkthrough-cuda.txt) |
| E7 | The [eval suite](../../../evals/README.md): the builder agent, through OpenCode, fixes each of the six fixtures twice | 10 of 12 fixed | [E7](E7-evals.txt), [runs](E7-evals/) |
| E8 | The browser interface behind the origin proxy, with [`web_check.py`](../web_check.py) | 26 of 26 checks | [E8](E8-browser.txt) |
| E9 | The model helper, from a clean checkout, with `--max-gb 0` | Both files verified; a corrupted file refused | [E9](E9-model-helper.txt) |
| E10 | Live: web sources, control text and the loop guard | All as designed | [E10](E10-live.txt) |
| E12 | The Lean worker, offline, with Mathlib | A proof, a wrong proof at its line, `sorry` refused, a Mathlib proof | [E12](E12-lean-worker.txt) |
| E13 | Tier 1 on vLLM: the stack on `nvidia-12gb-vllm`, then [`vllm_check.py`](../vllm_check.py), then back to `nvidia-12gb` | 11 of 11 checks | [E13](E13-vllm.txt) |

E4 and E6 (the Vulkan build) were last run for [0.1.0](../0.1.0-windows11-rtx4070/README.md). The
plan's E11, the writing auditor's grounding, has no step of its own in `release_check.py`; E5's
smoke checks cover search, quotes and the auditor's isolation live, and L3's and L4's own
measurements cover retrieval and citation accuracy (`evals/retrieval`, `evals/citations`; see the
[plan](../../PLAN.md)).

## A run before this one

The first run, on the release commit `95d39f2`, passed every step but E5. The walkthrough stopped
after the writing auditor indexed its notes: with search by meaning on, the auditor's search returns
each hit as its own content block, and the smoke test read the joined blocks as one JSON value. The
stub-model run (E3) gets one hit, so CI never saw it. The fix is in `tests/smoke/smoke.py`, with a
test, and is the only change between the two runs. Everything was then run again, from fresh volumes,
on `dea76fc`; this page is that second run.

In the first run the eval suite fixed **12 of 12**, `slug` included.

## Measurements

From E5, read from the llama-server logs:

| | Tier 1: Qwen3.5-9B Q6_K, GPU | Tier 0: Qwen3-4B Q4_K_M, CPU |
|---|---|---|
| Generation | median 67.9 tokens/s | median 8.2 tokens/s |
| Time for 25 schema requests | 160 s | 438 s |
| GPU memory | 8.59 GB for the whole card, including the Windows desktop | none |

The speeds are medians over each tier's whole log, which covers more than this run's requests.
0.4.0's were 54.4 and 8.5 tokens/s. Tier 1 on vLLM was measured on its own for L5
([vLLM evidence](../vllm-2026-12-07-windows11-rtx4070/README.md)).

## Eval suite (E7)

| Fixture | Fixed | Median time |
|---|---|---|
| `calc`: one wrong line | 2/2 | 18 s |
| `median-crlf`: one wrong line, CRLF file | 2/2 | 26.5 s |
| `cart`: bugs in two files | 2/2 | 41.5 s |
| `chunks`: two edits in one function | 2/2 | 45.5 s |
| `pace`: tests import `pint`, so `workspace prepare` runs first | 2/2 | 23 s |
| `slug`: a missing module | **0/2** | 48 s |

**`slug`, twice.** The agent had to create `slug.py`. Both times it wrote the right function and
then a malformed patch for the new file: one hunk header claimed 15 lines for 12, and another patch
had no `---` line. `apply_patch` refused it. The agent repeated it, the breaker refused the exact
retries, and after five failed or refused calls in a row it paused the chat, which is what it is for.
The first run fixed `slug` both times, so this is the model's variance, not a regression; nothing in
the guard or the worker differs between the runs.

Two runs per fixture show that each kind of task works on the release; they aren't success rates.

## The browser interface (E8)

[`web_check.py`](../web_check.py) starts `python aegis.py opencode --web` with OpenCode 2.4.4
against the live stack, and drives it through 2.x's API:
- **Sign-in and reach.** The server doesn't answer on the LAN address. Requests without the
  password, or with a wrong one, are refused; with it, the Aegis agents are listed, OpenCode's
  built-in agents are off, every agent uses the Aegis provider, and automations are refused.
- **The origin proxy.** The cross-site `POST` is refused and creates no session; so are a request
  under another host name and a cross-site WebSocket. OpenCode's own port wants the password, which
  the browser only holds for the proxy.
- **Two Builder chats in one server.** The first edited the sample project and its tests passed;
  the second ran the tests. Every guard call carried a chat tag, each chat had its own guard session
  on one MCP connection, and nothing was denied, held or tripped. The status plugin answered for both.

The status box itself, seen by a person, was last checked for 0.4.0.

## What 0.5 added, live (E10, E12, E13)

- **Web sources (E10).** The reader can't reach the internet, the host, the router or the workers.
  The gateway refuses unlisted and local targets, can't reach the host, and runs with no capabilities.
- **Control text (E10).** Sent straight to tier 1, `<|im_end|>` adds 2 prompt tokens, read as a
  control token; through the router it adds 6, because the router breaks it apart. `<think>`: 2 and 3.
  [V5](../../PLAN.md) checked every special token of six model families against both filters in tests.
- **Repetition in long replies (E10, V1).** Two essay chats, each with a "Keep going":

  | | Words | Repeated | Copied |
  |---|---|---|---|
  | Chat 1, essay | 5,159 | 0.02 | 0.00 |
  | Chat 1, "Keep going" | 3,118 | 0.01 | 0.01 |
  | Chat 2, essay | 3,175 | 0.02 | 0.00 |
  | Chat 2, "Keep going" | 4,650 | 0.02 | 0.03 |

  0.4.0's four replies were 1,312 to 2,321 words, at up to 0.03 repeated and 0.06 copied. The
  replies here were longer, at most 0.02 repeated and 0.03 copied. The router's log shows V1's
  steering twice, and its loop cut three times, each followed by a request for new text or an ending.
- **The Lean worker (E12).** Offline, in its sandbox: a true statement proved in 0.67 s; a wrong
  proof failed at line 3, column 3; `sorry` didn't count; and `(2 : ℝ) + 2 = 4` proved with Mathlib
  in 47 s, the first Mathlib proof, while its files are read in.
- **Tier 1 on vLLM (E13).** The stack started on `nvidia-12gb-vllm` with Qwen3.5-4B W4A16. Through
  the router: thinking came back as `reasoning_content`, a tool call was parsed, a schema answer had
  the extraction's fields, four requests at once all finished, and control text was broken apart.
  The vLLM container reached nothing outside its network, ran as uid 10001 and published no port.
  Then the stack went back to `nvidia-12gb`.
- **Guard state across restarts (V6)** isn't a step here. It was checked live when it was built,
  with a real `down` and `up` ([plan](../../PLAN.md)).

## The model helper (E9)

Run from a separate checkout of `dea76fc` with no `.env`, so the main checkout's `.env` wasn't
touched. The machine's two model files were hard-linked into a new folder, so with `--max-gb 0`
nothing was downloaded. `models suggest` named a profile; `models get` found both files and
verified them; a second run downloaded nothing; a copy of the 4B file with its last byte changed
was refused and left for the user, and `models verify` reported it.

## Not covered here

- **Bare-metal Linux.** A separate run, with its own page:
  [Ubuntu 24.04 with Docker Engine](../linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md).
- **The OpenCode desktop app.** `docs/validation/desktop_check.py` checks its bundled CLI and isn't
  part of the release run; its last run was with 2.3.0
  ([evidence](../desktop-client-2026-12-03-windows11/README.md)).
- **AMD and Intel GPUs**, and a second person's `nvidia-12gb` numbers: these still await testers.
