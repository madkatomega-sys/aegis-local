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

## What it doesn't do

- **Tell an open chat.** The guard has no channel to push a changed tool list on. A client sees a module's
  tools when it next asks for the list, which can mean a new chat.
- **Hide the swap.** While tier 1's server is replaced, the router has nowhere to send requests, and they fail.
- **Give a longer context.** The router's limits are in `router.yaml`. A module's `ctx` must be at least
  the profile's, and what is above it isn't used yet (C4).
- **Work beside tier 2 or vLLM.** A module with a model is refused when the profile runs either one.
- **Cover today's stack.** The workbench becomes a module in K3. Until then `lean enable` still works, and
  a Lean turned on that way can't also be loaded as a module.
