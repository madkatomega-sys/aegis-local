# The Linux launcher under WSL2 (W5)

`aegis.py` and the release walkthrough, run from Ubuntu in WSL2 with Docker Desktop's WSL integration
and a Linux CUDA build of llama-server.

**Result:** it didn't start at first, because of a bug in the launcher. With the fixes in this pull
request it does, and every walkthrough check passes.

| | |
|---|---|
| Machine | Windows 11 Pro 26300, RTX 4070 12 GB, i9-9900K, 32 GB RAM |
| Linux | Ubuntu 26.04 LTS in WSL2 (kernel 6.6.87.2), 15 GB RAM, Python 3.14.4, run as root |
| Containers | Docker Desktop 29.9.3 through its WSL integration, Compose 5.7.1 |
| Inference | llama.cpp b12361, `ubuntu-cuda-13.5-x64` and its `cudart` archive, both checked against GitHub's SHA-256 |
| Profile | `nvidia-12gb`: Qwen3.5-9B Q6_K on the GPU, Qwen3-4B Q4_K_M on the CPU, read from the Windows disk |
| Code | the failures on `main` at `dd73fa1`; run 1 at `93e55e9`, run 2 at `795823f` |
| Images | the `dev` images already built on Windows on 2026-11-21, not rebuilt (`--no-build`) |

The stack ran as its own Compose project (`COMPOSE_PROJECT_NAME`), because the walkthrough ends by
deleting its volumes. Compose's resolved names were checked first.

## What it found

1. **llama-server couldn't bind the bridge address.** On Linux the launcher binds Docker's bridge
   gateway (`172.17.0.1`). With Docker Desktop that address is inside Docker's own VM, so both
   servers exited at once. With llama-server on `127.0.0.1`, a container reaches it through
   `host.docker.internal`. The launcher now uses the gateway only if this machine has that address.
2. **`up` waited out its timeout** (120 s in this run; 600 s by default) although llama-server had
   exited within half a second. It now stops as soon as a server it started exits: 2 s.
3. **Without the CUDA runtime on the library path, llama-server lists no GPU,** and `--list-devices`
   gives no error. `doctor` said "ready" and nothing else. It now warns.
4. **The walkthrough had Windows habits:** it read listening ports with Windows's `netstat`, and
   crashed when `nvidia-smi` wasn't on the `PATH`. Both are fixed, and a crash now leaves the
   transcript.

## Runs

| | [Run 1](run1-console.txt) | [Run 2](run2-walkthrough.txt) |
|---|---|---|
| Extractor (tier 0) JSON valid | 100/100 (1926 s) | 3 runs |
| Reasoner (tier 1) JSON valid | 100/100 (633 s) | 3 runs |
| Router, guard, workers, injection, breaker, isolation, prepare | pass | pass |
| Workspace round trip, approvals through the launcher, listening ports | not reached | pass |
| Outcome | stopped at a missing `nvidia-smi` | all checks passed |
| Generation, tier 1 / tier 0 | 54.0 / 11.2 tokens/s | 54.3 / 10.7 tokens/s |
| GPU memory, whole card | | 8819 MiB |

Run 1's transcript is its console output, since it stopped before writing the file. Run 2 repeated
everything with 3 model runs of each kind in place of 100. Tier 1's speed matches Windows (54.2 in
0.3.0).

**Listening.** In Ubuntu, ports 4000, 4100, 8080 and 8081 listen on `127.0.0.1` only. On Windows, while
it ran, the same four were on `127.0.0.1` only (Docker Desktop and WSL's relay), and none answered on
the machine's LAN address.

**Unit tests.** In Ubuntu, from the same checkout: 361 passed, none skipped or failed.

The user's home path and WSL's address are replaced in the transcripts.

## What this doesn't show

- **Bare-metal Linux.** WSL2's network is behind NAT, and this used Docker Desktop, not Docker Engine.
  The bridge binding, which Docker Engine uses, still hasn't run on real hardware, and the LAN check
  here isn't the one that matters there.
- OpenCode on Linux, Podman, other GPUs, and a non-root user.
