# Platform setup

Aegis-Local runs the same way on Windows 11 and Linux. The only per-OS differences are how you
install the inference engine and the container runtime. After that, every command and config file
is identical.

## Requirements

| | Windows 11 | Linux |
|---|---|---|
| Python | 3.11 or newer (python.org installer or `winget install Python.Python.3.12`) | 3.11 or newer (distribution package) |
| Containers | Docker Desktop (WSL2 backend) or Podman Desktop | Docker Engine or Podman (rootless works) |
| Inference | `llama-server` from a llama.cpp release build for your GPU | `llama-server` from a release build, your package manager, or a source build |
| Frontend | OpenCode 2.4.4, the release asset from GitHub (npm's `opencode-ai` is still 1.x, which Aegis no longer supports) | Same |
| Git | Git for Windows | Distribution package |

## Install llama.cpp

Download the release build that matches your GPU from the llama.cpp releases page, or build it.

| GPU | Windows build | Linux build |
|---|---|---|
| NVIDIA | CUDA build (and the matching CUDA runtime DLLs) | CUDA build |
| AMD discrete | HIP (ROCm) build, or Vulkan | ROCm (HIP) or Vulkan build |
| AMD unified-memory APU | HIP or Vulkan build | Vulkan (RADV) or ROCm build |
| Intel Arc | SYCL build, or Vulkan | SYCL (oneAPI) or Vulkan build |
| None | CPU build | CPU build |

Then tell Aegis where it is, either on `PATH` or in `.env`:

```text
AEGIS_LLAMA_SERVER=C:\tools\llama.cpp\llama-server.exe     # Windows
AEGIS_LLAMA_SERVER=/home/you/.local/bin/llama-server       # Linux
```

## First run

```bash
git clone https://github.com/madkatomega-sys/aegis-local.git
cd aegis-local
cp .env.example .env            # Windows PowerShell: Copy-Item .env.example .env
python aegis.py doctor
python aegis.py up --profile nvidia-12gb
```

`doctor` checks Python, the container runtime, the `llama-server` binary, the selected profile,
and that model files exist. It changes nothing.

## Verified configurations

Configurations where the whole release was run on real hardware, with the evidence. A profile
is marked `tested = true` only once its recommended models have been run; until then, these
results show that the harness works on the hardware, not how fast the recommended loadout is.

| Release | OS and runtime | Hardware | Profile and backend | Models | Result |
|---|---|---|---|---|---|
| 0.6.0 | Windows 11 Pro 26300, Docker Desktop 29.9.3, OpenCode 2.4.4 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b13333 CUDA, web sources on; `nvidia-12gb-vllm`, vLLM 0.34.0, for E13 | Qwen4-35B-A3B UD-IQ4_XS on tier 1 (GPU, experts partly in RAM), Qwen3-4B Q4_K_M on tier 0 (CPU); Qwen3.5-4B W4A16 on vLLM; the writing auditor's two models; all matching the model catalog | All checks pass, E0 to E15: the eval suite fixed 12 of 12 runs; every reviewer rule above its floor over three runs; the long goal finished all five tasks with the injection held; the writing auditor flagged every unsupported claim; tier 1 at 46 tok/s, 11.3 GB GPU memory. [Evidence](validation/0.6.0-windows11-rtx4070/README.md) |
| 0.6 (before release, `761816e`) | Ubuntu 24.04.4 (bare metal, kernel 7.0), Docker Engine 29.1.3, OpenCode 2.4.4 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b13333 CUDA, web sources on; `nvidia-12gb-vllm`, vLLM 0.34.0, for E13 | Qwen4-35B-A3B UD-IQ4_XS on tier 1 (GPU, experts partly in RAM), Qwen3-4B Q4_K_M on tier 0 (CPU); Qwen3.5-4B W4A16 on vLLM; the writing auditor's two models; all matching the model catalog | Every step has a passing run but E14, where one or two reviewer rules fell just below the 50% floor in two of three runs (each above it pooled). E9, E12 (Mathlib under 8 GB) and E13 pass on Linux; the long goal finished with the injection held; the eval suite fixed 12 of 12; tier 1 at 50 to 60 tok/s. Found and fixed: `up` left llama-server on the GPU before vLLM, and three release-check bugs. No test from a second machine (deferred). [Evidence](validation/linux-baremetal-2026-12-21-ubuntu24.04-rtx4070/README.md) |
| 0.5.0 | Windows 11 Pro 26300, Docker Desktop 29.9.3, OpenCode 2.4.4 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b12361 CUDA, web sources on; `nvidia-12gb-vllm`, vLLM 0.34.0, for E13 | Qwen3.5-9B Q6_K on tier 1 (GPU), Qwen3-4B Q4_K_M on tier 0 (CPU); Qwen3.5-4B W4A16 on vLLM; the writing auditor's two models; all matching the model catalog | All checks pass, including the Lean worker with Mathlib and tier 1 on vLLM; the eval suite fixed 10 of 12 runs (12 of 12 in a first run on the same code); tier 1 at 68 tok/s, 8.6 GB GPU memory. [Evidence](validation/0.5.0-windows11-rtx4070/README.md) |
| 0.5.0 | Ubuntu 24.04.4 (bare metal, kernel 7.0), Docker Engine 29.1.3, OpenCode 2.4.4 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b12361 CUDA, web sources on | Qwen3.5-9B Q6_K on tier 1 (GPU), Qwen3-4B Q4_K_M on tier 0 (CPU); the writing auditor's two models; all matching the model catalog | Every check run passes: E0 to E5, E7, E8 and E10; E9, E12 and E13 not run (USB hard disk). Both tiers bound to the bridge gateway, nothing on the LAN address; the eval suite fixed 11 of 12 runs; tier 1 at 60 tok/s. The Lean worker's 4 GB limit is too small for Mathlib on Linux. [Evidence](validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md) |
| 0.4.0 | Windows 11 Pro 26300, Docker Desktop 29.9.3, OpenCode 1.19.5 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b12361 CUDA, web sources on | Qwen3.5-9B Q6_K on tier 1 (GPU), Qwen3-4B Q4_K_M on tier 0 (CPU), both matching the model catalog | All checks pass, including the browser interface's origin checks, web sources, control text and the loop guard against the live models; the eval suite fixed 12 of 12 runs; tier 1 at 54 tok/s, 8.8 GB GPU memory. [Evidence](validation/0.4.0-windows11-rtx4070/README.md) |
| 0.3.0 | Windows 11 Pro 26300, Docker Desktop 29.9.3, OpenCode 1.19.5 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b12361 CUDA | Qwen3.5-9B Q6_K on tier 1 (GPU), Qwen3-4B Q4_K_M on tier 0 (CPU), both matching the model catalog | All checks pass, including the browser interface and a real download through the model helper; the eval suite fixed 12 of 12 runs; tier 1 at 54 tok/s, 8.9 GB GPU memory. [Evidence](validation/0.3.0-windows11-rtx4070/README.md) |
| 0.2.0 | Windows 11 Pro 26300, Docker Desktop 29.9.3 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b12361 CUDA | Qwen3.5-9B Q6_K on tier 1 (GPU), Qwen3-4B Q4_K_M on tier 0 (CPU) | All checks pass; the eval suite fixed 12 of 12 runs; tier 1 at 54 tok/s, tier 0 at 12 tok/s, 8.8 GB GPU memory. [Evidence](validation/0.2.0-windows11-rtx4070/README.md) |
| 0.1.0 | Windows 11 Pro 26300, Docker Desktop 29.9.3 | i9-9900K, 32 GB RAM, RTX 4070 12 GB | `nvidia-12gb`, llama.cpp b12361 CUDA 13.5 and Vulkan | Qwen3-4B Q4_K_M on both tiers | All checks pass; tier 1 at 120 tok/s (CUDA) and 133 tok/s (Vulkan), tier 0 on the CPU at 12 tok/s, 6.6 GB GPU memory. [Evidence](validation/0.1.0-windows11-rtx4070/README.md) |

Every pull request also runs the full stack with a stub model on Linux (Ubuntu, Docker) in CI.
To add a row, run `docs/validation/walkthrough.py` on your machine and open a pull request with
its transcript under `docs/validation/`.

### OpenCode versions

`config/opencode.json` turns off every OpenCode tool that reaches the host, the web, or other
agents, so that all actions go through the guard. Aegis supports OpenCode 2.x and was checked on
2.4.4, by listing the code-mode catalog each agent gets: only the guard's tools, once 2.4's
automations and `list_mcp_events` were turned off. It was checked the same way on 1.19.5 and 2.3.0
([evidence](validation/opencode-2026-11-14-windows11-rtx4070/README.md)); 1.x is no longer
supported. Other versions may add tools the config doesn't know about; check them the same way
before relying on them. On 2.4.4, the Agent Client Protocol server that IDEs use (`aegis.py acp`) was
checked with `evals/acp.py`, including that an IDE's own MCP servers are never connected.

## Windows notes

- Clone with LF line endings. The repository's `.gitattributes` handles this, but if you cloned
  before it existed, commit or stash your work and then run `git add --renormalize .`.
- Keep your projects on the Windows filesystem. `aegis workspace load` copies them into a container
  volume, so container tools don't pay the WSL2 cross-filesystem cost.
- Docker Desktop's `host.docker.internal` reaches services bound to `127.0.0.1` on Windows, so
  `llama-server` stays on loopback.
- If you use Podman Desktop and containers can't reach the host, enable WSL mirrored networking
  (`networkingMode=mirrored` in `%USERPROFILE%\.wslconfig`) and restart WSL. This path is still
  being verified; see the open questions in [PLAN.md](PLAN.md#11-risks-and-open-questions).

## Linux notes

- Bare-metal Linux has been run: Ubuntu 24.04 with Docker Engine and an RTX 4070, through the release
  check ([evidence](validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md)). `up` bound both tiers to the bridge gateway, containers reached them, and
  nothing answered on the machine's LAN address. The launcher and the walkthrough have also run under
  WSL2 with Docker Desktop ([evidence](validation/linux-wsl2-2026-11-30/README.md)). A test from a
  second machine on the network hasn't been run.
- On Linux the files Lean maps count against the Lean containers' memory limit: `import Mathlib`
  needed about 6.2 GB there, so `lean-worker` and `lean-prepare` allow 8 GB (4 GB until 0.5.0) ([evidence](validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md#what-it-found)).
- On Linux, containers reach the host through the bridge address, not `127.0.0.1`. `aegis.py`
  binds `llama-server` to the Docker bridge gateway (for example `172.17.0.1`), which is reachable
  from the host and from containers but not from the LAN. Override with `AEGIS_LLAMA_HOST`.
- With Docker Desktop (for example under WSL2), this machine doesn't have that address, so
  `aegis.py` uses `127.0.0.1`, which containers reach through `host.docker.internal`.
- Rootless Podman with `pasta` networking may need `AEGIS_LLAMA_HOST` set by hand. Reports
  welcome.
- For AMD unified-memory systems, raise the GPU memory allocation (the `amdgpu.gttsize` kernel
  parameter, or the BIOS UMA setting) before loading large MoE models.
