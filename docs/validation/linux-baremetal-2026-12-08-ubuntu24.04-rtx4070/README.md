# Bare-metal Linux: Ubuntu 24.04 with Docker Engine on an RTX 4070

The release check (`docs/validation/release_check.py`) on Ubuntu installed on the machine itself, not
under WSL2: Docker Engine, the NVIDIA open kernel driver, and llama.cpp's Linux CUDA build. This is
the "bare-metal Linux" item that [the WSL2 run](../linux-wsl2-2026-11-30/README.md) left open.

**Result:** Aegis runs on bare-metal Linux, and the launcher's bridge binding keeps llama-server
off the LAN. Every check that ran passed, once two bugs in the validation scripts were fixed (in this
pull request). Not run here: E9, E12 and E13, which read tens of GB from this machine's disk (below).
One limit in the product was found too small on Linux: the Lean worker's memory, with Mathlib.

| | |
|---|---|
| Machine | i9-9900K, 32 GB RAM, RTX 4070 12 GB: the machine of the Windows 11 runs, booted into Ubuntu |
| Linux | Ubuntu 24.04.4 LTS, kernel 7.0.0-44, Python 3.12.3, run as an ordinary user in the `docker` group |
| Disk | Ubuntu, Docker's data and the models are on a **USB external hard disk** (a spinning disk) |
| GPU driver | `nvidia-driver-620-open` 620.73.04 (Secure Boot on, module key enrolled); NVIDIA Container Toolkit |
| Containers | Docker Engine 29.1.3 and Compose 2.40.3, Ubuntu's packages (`docker.io`, `docker-compose-v2`) |
| Inference | llama.cpp b12361, `ubuntu-cuda-13.5-x64` and its `cudart` archive, both checked against GitHub's SHA-256 |
| OpenCode | 2.4.4, `opencode-linux-x64.tar.gz`, checked against the release's `SHA256SUMS` |
| Profile | `nvidia-12gb`: Qwen3.5-9B Q6_K on the GPU, Qwen3-4B Q4_K_M on the CPU; web sources on; the auditor's embedding and NLI models; Lean on, with Mathlib |
| Code | `43205c2` (tree `56cdfec`): `main` at `40a1198` and this pull request's two fixes, both to validation scripts only. The commits were signed off afterwards (`20557ea`, the same tree) |

## Runs

The release check ran three times. The product code was the same in all three (`main` at
`40a1198`); only the validation scripts changed between them.

| Step | Run | Result | Transcript |
|---|---|---|---|
| E0 environment | 2 | pass: every model file matches its SHA-256 | [E0](E0-environment.txt) |
| E1 lint and tests | 2 | pass: `ruff check`, `ruff format`, 1009 tests, none skipped | [E1](E1-lint-and-tests.txt) |
| E2 image builds | 2 | pass: eight images, each runs as uid 10001 | [E2](E2-image-builds.txt) |
| E3 stub stack | 2 | pass: 41 of 41 smoke checks | [E3](E3-stack-smoke-stub-model.txt) |
| E5 walkthrough, live | 2 | **pass: 63 of 63** | [E5](E5-walkthrough-cuda.txt) |
| E7 evals through OpenCode | 1 | pass: 11 of 12 fixed (slug 1 of 2) | [E7](E7-evals.txt), [summary](E7-evals/summary.md) |
| E8 browser interface | 1 | pass: every check | [E8](E8-browser.txt) |
| E10 web sources, control text, essays | 3 | pass: the web reader's isolation, control text, two essay chats | [E10](E10-live.txt) |
| E9, E12, E13 | | not run: see below | |

- **Run 1** (at `40a1198`) passed E0 to E3, E7 and E8. E5 stopped at the writing auditor (fix 1) and
  E10 at its first request to tier 1 (fix 2).
- **Run 2** (at `43205c2`) passed E0 to E5 and was stopped by hand during E7.
- **Run 3** (at `43205c2`) ran only E10, on the live stack E7 starts, through `release_check.run_all`,
  so the separate Compose project, the restore and the `.env` check applied as in a full run.

E7 and E8 are from run 1: the fixes don't touch the evals, `web_check.py` or anything they run.

## What it shows

**The bridge binding works, and nothing is on the LAN.** With Docker Engine, `aegis.py up` bound
both tiers to the bridge gateway, and the containers reached them as `host.docker.internal`:

```text
LISTEN 0      4096       127.0.0.1:4100  0.0.0.0:*
LISTEN 0      4096       127.0.0.1:4000  0.0.0.0:*
LISTEN 0      512       172.17.0.1:8081  0.0.0.0:*
LISTEN 0      512       172.17.0.1:8080  0.0.0.0:*
```

Nothing answered on the machine's LAN address, on any of the four ports, and after `down` none of
them was open, on loopback or on the bridge. This was checked from the machine itself. A host on the
same network that adds a route to `172.17.0.0/16` through this machine would be another test; it
needs a second machine and wasn't run.

**The control plane works the same as on Windows.** Tokens, quarantine and taint, held and
single-use approvals, the breaker, every sandbox's isolation (the Lean worker's included), `prepare`,
and the workspace round trip all passed (E5). In the browser, sign-in, the origin checks, per-chat
guard sessions and the status plugin all passed (E8). The web reader can't reach the internet, the
host, the router or the workers; `<|im_end|>` and `<think>` reach tier 1 through the router as text
(6 and 3 tokens), not as control tokens (2); and in two essay chats the router steered the reasoner
out of its repeats (E10).

**Speed.** Tier 1 generated at a median 59.7 tokens/s (54.3 under WSL2 on this card, 54.2 on Windows
in 0.3.0), tier 0 on the CPU at 12.4. Both tiers loaded took 7935 MiB of the card. Anything that reads
from disk was slow here and says nothing about Linux: hashing the 10 GB of models took 268 s, and the
first `import Mathlib` read for 11.5 minutes.

## What it found

1. **The smoke test failed whenever the embedding model is installed** (fixed: `tests/smoke/smoke.py`).
   `search` returns a list, which MCP sends as one content block per hit, and the smoke client joins
   them with newlines. By keywords alone (CI) the query finds one note; with search by meaning it finds
   several, and `json.loads` stopped at the second ("Extra data"). The walkthrough then skipped every
   check after it. It now reads every JSON value in the text; `tests/test_smoke.py` covers it.
2. **Three checks assumed the tiers listen on 127.0.0.1** (fixed: `release_check.py`, `walkthrough.py`).
   E10's control-text check asked tier 1 at 127.0.0.1 and stopped the run with "connection refused".
   The walkthrough's listening check would have failed on the bridge address, and its "all ports closed
   after down" check only looked at loopback, so it couldn't have seen a tier left running on Linux.
   All three now ask the launcher where `up` binds the tiers (`llama_bind_host`).
3. **The Lean worker's 4 GB memory limit is too small for Mathlib on Linux** (not fixed here). On
   Linux, the page cache of the files Lean maps counts against the container's memory limit.
   `lake env lean` on a file that imports Mathlib, in the `lean-prepare` image, read from this disk:

   | Limit | Result | Time | Peak memory |
   |---|---|---|---|
   | 4 GB | timed out | 15 min (the limit set) | 4096 MiB, at the limit 4200 times |
   | 4 GB, the files already in memory | timed out | 15 min | 4096 MiB, at the limit 3743 times |
   | none | proved | 11.5 min, reading from this disk | 6237 MiB |
   | none, the files already in memory | proved | 14.6 s | (charged to the run before) |

   `aegis.py lean mathlib` at 4 GB stopped making progress for 1 h 43 min, with 40 s of CPU used; at
   8 GB it finished in 20 minutes. The worker reads Mathlib through `LEAN_PATH` rather than Lake, so it
   may need less than `lean-prepare`; it wasn't measured here (an image fault, below, got in the way).
   E12 runs its Mathlib probe with `docker run` and no memory limit, so it can't see this. The fix,
   raising `mem_limit` for `lean-worker` and `lean-prepare`, is left for its own pull request.
4. **The doctor's port warnings look only at loopback.** On Linux the tiers listen on the bridge
   address, so "port 8080 for tier0 is already in use" can't fire there. Minor; not fixed.

## What this doesn't show

- **E9, E12 and E13 weren't run.** They read tens of GB from this USB hard disk (E9 hashes the models
  again; E12 maps Mathlib; E13 loads vLLM's 36 GB image and its model), and the run was cut short for
  time. Lean without Mathlib is covered by E5: a true proof, a wrong one at line 3, and `sorry`.
- **An image fault after a shutdown.** After the machine was shut down and started again, the four
  files in the Lean worker image's `/app` were empty; the other images, Mathlib's 9137 compiled files,
  the models (by SHA-256) and the repository (`git fsck`) were intact. Docker's build cache would have
  served the same layer again, so the cache was cleared and every image rebuilt with `--no-cache`. The
  cause isn't known; a disk this slow, with gigabytes still to write at shutdown, is the likeliest.
- Podman, rootless containers, other GPUs, and a LAN test from a second machine.

The user's home, the repository's path, the run's folder, the LAN address and the user name are
replaced in the transcripts, by `release_check.py`'s own scrubber.
