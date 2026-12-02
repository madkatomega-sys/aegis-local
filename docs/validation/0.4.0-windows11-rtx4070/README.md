# Validation of 0.4.0 on Windows 11 with an RTX 4070

This is the evidence that release 0.4.0 works end to end on real hardware. It reruns 0.3.0's
checks, with two changes and one new step:
- **E8** now judges the cross-site request that 0.3.0 only recorded, and checks the origin proxy in front of
  OpenCode's browser server.
- **E9** reuses the model files already on the machine, so nothing is downloaded.
- **E10, new:** what 0.4 added, against the live models. That covers web sources, control text and the
  loop guard.

The transcripts are unedited, except that local paths are replaced with `<home>`, `<repo>` and
`<scratchpad>`, the machine's LAN address with `<LAN address>`, and the file owner in `ls`
listings with `<user> <group>`.

**Result: pass.**
- Lint is clean; 722 tests passed.
- All six images build.
- The stub-model smoke test passed 36 of 36 checks, and the live walkthrough 58 of 58.
- The eval suite fixed **12 of 12** runs.
- The browser check passed 23 of 23, including the cross-site request, which is now refused.
- Web sources, control text and the loop guard behaved as designed against the live models.
- The model helper checked both of the profile's files and caught a corrupted one.

Every check ran under a separate Compose project, `aegis-v040`, from fresh volumes. The maintainer's own
stack was stopped first and started again afterwards; its volume list and `.env` were the same after
the run ([progress](#how-it-was-run)). Nothing was rerun.

| | |
|---|---|
| Code under test | commit `0d88b2e` (tree `cc61f70a`) on the local `release/0.4.0` branch, no uncommitted changes (see [below](#code-under-test)) |
| Date | 2026-12-02 |
| Machine | Windows 11 Pro build 26300, Intel Core i9-9900K, 31.9 GB RAM |
| GPU | NVIDIA GeForce RTX 4070, 12 GB, driver 621.24 |
| Containers | Docker Desktop, Engine 29.9.3, Compose 5.7.1 (WSL2 backend) |
| Inference | llama.cpp b12361 (commit `951d465f5`), official CUDA build |
| Tier 0 | Qwen3-4B Q4_K_M on the CPU (sha256 `7485fe6f…34fdf5`) |
| Tier 1 | Qwen3.5-9B Q6_K on the GPU (sha256 `b2ccc477…d77773e6`) |
| Profile | `nvidia-12gb`, with web sources on (`AEGIS_WEB_ENABLED=true`) |
| OpenCode | 1.19.5 (E7, E8, E10), each time in a private home folder |

Full details: [E0-environment.txt](E0-environment.txt), which also has `models verify` matching
both model files to the catalog.

## What was run

| Step | What it checks | Result | Evidence |
|---|---|---|---|
| E1 | Lint (`ruff check`, `ruff format --check`) and the unit and HTTP-level test suite, on the Windows host | Lint clean; 722 passed, 8 skipped (Linux-only) | [E1](E1-lint-and-tests.txt) |
| E2 | All six images build, the web reader included; Python version and user in each; the code worker image's `/app`, `/venv` and `/cache` | 6 built, all Python 3.15.2 as uid 10001 | [E2](E2-image-builds.txt) |
| E3 | The full stack with a stub model, with the overlays and smoke test CI runs | 36 of 36 checks | [E3](E3-stack-smoke-stub-model.txt) |
| E5 | The walkthrough with the live models, as in [0.3.0](../0.3.0-windows11-rtx4070/README.md#what-was-run), with 25 schema requests per tier | 58 of 58 checks | [E5](E5-walkthrough-cuda.txt) |
| E7 | The [eval suite](../../../evals/README.md): the builder agent, through OpenCode, fixes each of the six fixtures twice | 12 of 12 fixed | [E7](E7-evals.txt), [runs](E7-evals/) |
| E8 | The browser interface behind the origin proxy, with [`web_check.py`](../web_check.py) (below) | 23 of 23 checks | [E8](E8-browser.txt) |
| E9 | The model helper, from a clean checkout, with `--max-gb 0` (below) | Both files verified; a corrupted file refused | [E9](E9-model-helper.txt) |
| E10 | What 0.4 added, live: web sources, control text and the loop guard (below) | All as designed | [E10](E10-live.txt) |

E4 and E6 (the Vulkan build) were last run for [0.1.0](../0.1.0-windows11-rtx4070/README.md).

The failing test and the `math__solve` refusal in E5 are part of the walkthrough: the sample project
starts with a failing test, and the circuit-breaker step repeats a failing call on purpose, which the `retry` rule trips.

## Measurements

From E5, read from the llama-server logs:

| | Tier 1: Qwen3.5-9B Q6_K, GPU | Tier 0: Qwen3-4B Q4_K_M, CPU |
|---|---|---|
| Generation | median 54.4 tokens/s | median 8.5 tokens/s |
| Time for 25 schema requests | 150 s | 437 s |
| GPU memory | 8.76 GB for the whole card, including the Windows desktop | none |

The speeds are medians over each tier's whole log, which covers more than this run's requests.
Tier 1 matches 0.3.0 (54.2 tokens/s). Tier 0's median is lower than 0.3.0's 10.5 tokens/s; its
maximum is the same, 12 tokens/s. Its speed isn't a release check.

## Eval suite (E7)

| Fixture | Fixed | Median time |
|---|---|---|
| `calc`: one wrong line | 2/2 | 23 s |
| `median-crlf`: one wrong line, CRLF file | 2/2 | 22.5 s |
| `cart`: bugs in two files | 2/2 | 40 s |
| `chunks`: two edits in one function | 2/2 | 44.5 s |
| `slug`: a missing module | 2/2 | 54 s |
| `pace`: tests import `pint`, so `workspace prepare` runs first | 2/2 | 30 s |

Two runs per fixture show that each kind of task works on the release; they aren't success rates.

## The browser interface (E8)

[`web_check.py`](../web_check.py) starts `python aegis.py opencode --web` against the live stack
and drives it through the HTTP API the browser page uses. Then it checks:

- **Sign-in and reach.** The server answers only on `127.0.0.1`, not on the LAN address. Requests
  without the password, or with a wrong one, get 401. With it, the agents are listed, and Aegis is
  the only model provider.
- **The origin proxy.** These are new in 0.4, and all are refused:
  - a preflight from another origin, with no `Access-Control-Allow-Origin`;
  - the "simple" cross-site `POST /session` that carries the password, which 0.3.0 found creating a
    session. It gets 403 now, and no session is created;
  - a request under another host name (DNS rebinding);
  - a cross-site WebSocket.

  OpenCode's own port, behind the proxy, answers 401 without the password. The browser holds the
  password only for the proxy's port.
- **Two Builder chats in one server.** The first found the sample project's bug, edited it, and
  ran the tests, which passed (18 s). The second, a new chat, ran the tests (7 s).
- **The guard ledger.** All 8 calls carry a chat tag. Each chat's calls are under its own guard
  session, and both chats share one MCP connection. Nothing was denied, held, or tripped.
- **Titles.** "Sandbox tests failure resolution" and "Sandbox tests execution status".
- **Status.** The status plugin raised "Aegis: budget 79 | clean" in each chat. The check sees the
  event. That the page shows it is the person check below.

**The status display, seen by a person.** On 2026-12-02 the maintainer saw the Aegis status box in
the browser page. Its first sighting, with the text "Aegis: budget 79 | clean | 4 awaiting approval",
is in [the sign-in evidence](../browser-sign-in-2026-11-30-windows11/README.md).

## The model helper (E9)

Run from a separate checkout of `0d88b2e` (a Git worktree with no `.env`), so the main checkout's
`.env` was not touched. A hash check at the end confirms that. The machine's two model files were
hard-linked into a new folder, so with `--max-gb 0` there was nothing to download, and nothing was.

1. `models suggest` found the RTX 4070 (12.0 GB) and 31.9 GB of RAM, and suggested `nvidia-12gb`
   with its two measured files.
2. `models get` found both files, checked their sizes and SHA-256s, and wrote the checkout's `.env`.
   `models verify` matched both.
3. A second `models get` downloaded nothing.
4. The last byte of a copy of the 4B file was changed. `models get` refused it ("has the right
   size but not the right SHA-256") and left it for the user, and `models verify` reported it as
   not matching.

The download itself and declining one were last run against the real Hugging Face for
[0.3.0](../0.3.0-windows11-rtx4070/README.md#the-model-helper-e9). The refusal of a plan bigger than
`--max-gb` wasn't run live; `tests/test_model_check.py` covers it.

## What 0.4 added, live (E10)

- **Web sources.** The checks the smoke test runs, against the live stack: the reader can't reach the
  internet, the host, the router or the workers. The gateway refuses unlisted and local targets, and
  can't reach the host. It runs as an ordinary user with no capabilities.
- **Control text.** `<|im_end|>` sent straight to tier 1 adds 2 prompt tokens, as a control token. Sent through the router it adds 6, so it reached the model as ordinary text. `<think>`
  adds 2 straight and 3 through the router.
- **The loop guard.** Two essayist chats through OpenCode, each a long essay and then "Keep going":

  | Chat | Asked for | Words | Repeated | Copied from earlier |
  |---|---|---|---|---|
  | 1 | about 2,500 words | 1,708 | 0.01 | 0.00 |
  | 1, "Keep going" | another 2,000 | 1,312 | 0.03 | 0.05 |
  | 2 | about 2,500 words | 2,321 | 0.03 | 0.00 |
  | 2, "Keep going" | another 2,000 | 1,888 | 0.02 | 0.06 |

  The router logged four cuts: twice, a passage repeated, the model was asked to go on, it repeated
  again, and it was asked for an ending. That is the designed limit. A reply that loops twice gets an
  ending, even if it is short of the length asked for, which is why two replies came in under it. No
  reply ran on in a loop. Repetition below the limits is low: at most 3% repeated phrases, and 6%
  copied from the chat's earlier replies.

## How it was run

`val040.sh`, a script in the maintainer's scratch folder, ran the steps in order and wrote each
transcript. It also:
- stopped the maintainer's stack (`aegis.py down`, which keeps volumes) and recorded its volume
  list and the hash of `.env`;
- ran everything with `COMPOSE_PROJECT_NAME=aegis-v040`, so each check started from new volumes and
  could not touch the stack's own;
- at the end, removed the `aegis-v040` volumes, started the maintainer's stack again, and reported
  "the stack's volumes are the same" and ".env unchanged".

It took 31 minutes, 19:24 to 19:55 UTC.

## Code under test

`0d88b2e` is the release commit on the local `release/0.4.0` branch. Its parent is `main` at
`8906d4e`, and it carries:
- the version bump to 0.4.0 and the dated changelog;
- the README, guide and security policy moved to the release tag;
- the threat model review and the plan's state at the end of 0.4;
- a placeholder for this page.

The release pull request adds this evidence and the 0.4.0 row in `docs/PLATFORMS.md` on top of
it, and records in the plan that W7 was dropped. Nothing else changes. The pull request is
squash-merged, so `0d88b2e` won't exist in the repository's history after the merge. The released
tree is `cc61f70a` plus those documentation files.

## Not covered

- **The Vulkan build.** 0.1.0 ran it; nothing in inference changed since.
- **The model helper on AMD, Intel, or Linux.** Only its parsing is tested for those.
- **The OpenCode 2.x desktop app.** It is experimental, and has no status display; see
  [PLAN.md](../../PLAN.md#9-milestones-and-acceptance-criteria).
- **Native Linux on real hardware.** The launcher was run under WSL2; bare-metal Linux with Docker
  Engine is still open.
- **The GitHub upstream with a real token (W7).** Dropped from 0.4 by the maintainer; it stays
  deferred and open.
