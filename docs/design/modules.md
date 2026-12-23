# Modules: loading and unloading on demand (K1)

Status: **K1's design, with its first module, Lean.** [ROADMAP-1.0.md](../ROADMAP-1.0.md) says what modules
are for. This page says how one is loaded.

## What a module is

A module is a file, `config/modules/NAME.toml`. It names what to start and what the guard may then offer:

```toml
[module]
format = 1                     # this file's format
name = "lean"                  # the same as the file's name
description = "Lean 4 proof checking."

[workers]
compose_profile = "lean"       # in docker-compose.yml, so `up` alone doesn't start them
services = ["lean-worker"]
vram_gb = 0                    # what the workers themselves add on the GPU

[tools]
namespace = "lean"             # the guard's prefix: lean__check_lean_file
url = "http://lean-worker:8000/mcp"
trust = "trusted"

[model.nvidia-12gb]            # optional, per profile: takes tier 1's place while the module is loaded
model = "C:/models/file.gguf"  # or AEGIS_MODULE_LEAN_MODEL in .env
ctx = 32768
gpu_layers = 99
extra_args = ["--jinja"]
peak_vram_gb = 10.5            # the whole card, as in a profile's [measured]
```

Policy fragments (K2), agent roles and evals join the format when something reads them. An unknown key is
refused, so a setting that does nothing can't look as if it does.

## Decisions

1. **The guard reads the manifest itself.** `config/modules` is mounted into it read-only, and the admin API
   takes only a module's name. A URL never arrives over the API, and an address must be a service on the
   internal networks (`http://` and a name without dots). Servers on the internet stay in `mcp-servers.yaml`.
2. **A module's model takes tier 1's place.** One 12 GB card can't hold a second reasoner. So loading stops
   tier 1's `llama-server` and starts the module's on the same port. The router's address and aliases stay
   the same, so it needs no restart and no new API. Only one loaded module can bring a model.
3. **The budget is the whole card.** Profiles record `peak_vram_gb` for the whole card, desktop included,
   and so do modules. A load is refused, with the numbers, when that is more than the profile's `vram_gb`.
   A module's model with no measured number for the profile is refused too. `module load NAME --measure`
   loads it anyway and prints the number to write down.
4. **Unloading drains.** The guard refuses new calls to the module, waits for those in flight, then drops its
   tools. If they don't finish in time it takes the module back and says so. Tier 1's server is swapped
   only when it reports no request running or waiting.
5. **Loaded modules survive a restart of the guard**, which keeps their names in its data volume. `down`
   unloads everything. `up` on a running stack keeps what is loaded.
6. **A failed load is undone,** in reverse order, back to the profile's own tier 1.

## Measured

On the reference machine (RTX 4070 12 GB, i9-9900K, 32 GB RAM, Windows 11, llama.cpp b13333), 23 December 2026.
The swap used a temporary manifest that put Qwen3.5-9B Q6_K in tier 1's place. The model files had been read
before, so a first load after a restart of the machine can take longer.

| Step | Time |
|---|---|
| Tier 1 away, Qwen4-35B-A3B to the 9B | 9.0, 9.6 and 9.5 s |
| Tier 1 away, the 9B back to Qwen4-35B-A3B | 16.6, 16.5 and 16.5 s |
| Lean's worker, started and healthy | 16.2 to 16.3 s |
| `module load lean`, all of it | 16.8 s |
| `module unload lean`, all of it | 1.6 s |
| `module load` with the 9B, all of it | 26.8 and 27.4 s |
| `module unload` with the 9B, all of it | 18.0 to 18.2 s |

The 9B's whole-card peak was 8.3 GB. Neither the guard nor the router restarted in a load or unload. A load
waited for a 33-second answer to finish before it touched tier 1. An unload let a 12-second Lean check finish
and refused a new one meanwhile. With `--wait 1` it gave up instead, and Lean stayed loaded.

**Under WSL2** (Ubuntu 26.04 on the same machine, Docker Desktop, llama.cpp b12361), the same day, the same
checks gave the same results. That llama.cpp is too old for Qwen 4, so tier 1 was Qwen3.5-9B Q6_K and the
module's model Qwen3-4B Q4_K_M. The model files were read from the Windows disk, which is slow from WSL.

| Step | Time |
|---|---|
| Tier 1 away, the 9B to the 4B | 3.0 and 3.0 s |
| Tier 1 away, the 4B back to the 9B | 40.5 and 38.5 s |
| `module load lean`, all of it | 16.2 s |
| `module unload lean`, all of it | 0.9 s |

Bare-metal Linux hasn't been run.

## What it doesn't do

- **Tell an open chat.** The guard has no channel to push a changed tool list on. A client sees a module's
  tools when it next asks for the list, which can mean a new chat.
- **Hide the swap.** While tier 1's server is replaced, the router has nowhere to send requests, and they fail.
- **Give a longer context.** The router's limits are in `router.yaml`. A module's `ctx` must be at least
  the profile's, and what is above it isn't used yet (C4).
- **Write policy.** The guard denies a tool that no rule in `policy.yaml` matches, so a module with a new
  namespace needs a rule there until K2. `module load` names the tools that are denied.
- **Work beside tier 2 or vLLM.** A module with a model is refused when the profile runs either one.
- **Cover today's stack.** The workbench becomes a module in K3. Until then `lean enable` still works, and
  a Lean turned on that way can't also be loaded as a module.
