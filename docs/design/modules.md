# Modules: loading and unloading on demand (K1 to K3, K6)

Status: **built, with two modules: the workbench (code, math and writing) and Lean.** [ROADMAP-1.0.md](../ROADMAP-1.0.md) says what modules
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
# with_embeddings = ["qdrant"] # optional: started too when the writing auditor's embedding model is installed

[[tools]]                      # one for each server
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

`[[policy]]` rules are below. Agent roles and evals join the format when something reads them. An unknown key is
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

## The workbench (K3)

Today's stack is on this format too. `config/modules/workbench.toml` has the code, math and writing workers, and
`up` loads it. To the user nothing changes; what does is that it can be taken away:

```bash
python aegis.py module unload workbench   # no code, math or writing tools, and no workers
python aegis.py module load workbench
```

- **What `up` loads:** the workbench, and Lean if `lean enable` set it in `.env`. `module load` and
  `module unload` change that until the next `down`, and an `up` in between keeps the change.
- **A module's servers come and go together.** If one doesn't answer, none of the module's tools are offered.
  Unloading waits for calls to all of them, and for a goal's own checks.
- **The workbench's rules stay in `config/policy.yaml`.** They are the user's to loosen as well as to tighten:
  `when_carrying` on patches, for example, or `never` for reindexing the vault, which is how it ships. A
  module may only tighten, so a rule moved into a manifest would lose that. Lean's one rule did move.
- **Trust is in the manifest.** For a repository you didn't write, set the `code` server to `untrusted` in
  `workbench.toml` and run `up`. `up` restarts the guard when a manifest changes.
- **Lean is a module of its own,** because its image is 4.5 GB and most people leave it off.
- **`up` fails if a module can't load,** with the reason, rather than leaving a stack with no tools.
- **Plain `docker compose up` starts no workers.** They have Compose profiles now. Use `aegis.py up`.

If you changed `config/mcp-servers.yaml`, take its `math`, `code`, `writing` and `lean` entries out when you
update. The guard refuses to load a module whose tools that file already offers.

## A module's policy (K2)

A manifest can hold rules for the module's own tools, written as in `config/policy.yaml`:

```toml
[[policy]]
match = "lean__*"
mutating = false
```

`config/policy.yaml` is the kernel's policy, and a module can add to it but never loosen it. The guard refuses
to load a module when:

- a rule's pattern doesn't start with the module's own `namespace__`;
- a rule has a setting that isn't a rule's, such as `trust` or `quarantine`;
- one of its tools would be decided less strictly than by the kernel's rule. The two are compared for every
  tool the server lists, in every state a chat can be in (read private data, used the web, read untrusted
  content). A rule that leaves out `private`, `isolates` or a cap that the kernel's sets is looser too;
- the kernel has rules for the namespace, and none allows the tool;
- a rule goes below the default approvals, for example `approval: never` on a tool that changes things.
  Only `policy.yaml` can do that;
- an untrusted server's rule turns off what taint does, or the module calls a server trusted that
  `mcp-servers.yaml` calls untrusted.

The manifest is checked before the module's workers start. The comparison needs the server's list of tools,
so it comes last, and a refusal then undoes the load.

**The stricter decision also holds on every call.** A server can add a tool after it was loaded, and after a
restart of the guard nothing has been compared yet. So for each call the guard judges both rules and keeps the
stricter answer. The refusal at load is there to say what is wrong, not to be the only defence.

Loading or unloading a module expires the approvals waiting for its tools, since the rules or the server
behind them may have changed.

`python aegis.py policy show` prints the merged policy, and `policy show TOOL` prints one tool's rules and
what is decided in each state.

## The contract, and checking a module against it (K6)

A module can count on four things, and each has a version. `aegis_guard/contracts.py` holds the numbers, and
the guard gives them at `GET /admin/version`.

| Contract | Version | What it is |
|---|---|---|
| Admin API | 1 | The `/admin/` paths that the launcher uses |
| Chat tag | 2 | The signed `_aegis_chat` argument. The guard checks and removes it, so a module never sees it |
| Manifest | 1 | This page's file format |
| Events | 1 | What a module reports about its own running, below |

**A version goes up when something that worked would stop working.** An added path or field doesn't raise it.
`tests/test_contracts.py` lists what each version has, with signatures written out, so a change has to be made
in both places on purpose. The launcher won't load or unload modules on a guard that speaks another admin API,
and says to run `up`.

```bash
python aegis.py module check                       # every module in config/modules
python aegis.py module check lean --build          # one, with its images and the guard's built first
python aegis.py module check ../mine/robot.toml    # a manifest somewhere else
python aegis.py module check robot --events run.jsonl   # and the events it recorded
```

The check runs the module's real workers and a real guard in a Compose project of their own,
`aegis-check-NAME`, with new tokens and empty volumes, and removes it afterwards. A stack that is running
isn't touched, and needn't be there. No model is used, and none of the module's tools is run. It checks that:

- the manifest is valid, and the guard accepts it and its rules;
- each container is read-only, drops all capabilities, publishes no port, has memory and process limits and a
  health check, mounts the host's folders read-only, and isn't given the kernel's tokens. Its networks are
  internal, with only the module and the guard on them. If this fails, nothing is started;
- the workers start, and the module loads with an admin token and not with an agent's;
- each tool has a name that model APIs take, a description and an object for its input;
- each server answers a call to a tool it doesn't have with an error, and goes on working;
- a forged chat tag is refused before it reaches the module;
- unloading removes its tools and only its, and it loads again.

The services must be in `docker-compose.yml`, wherever the manifest is. The guard joins only the module's
networks in a check, so nothing in it has a route out. That needs Docker Compose 2.24.4 or later. On the
reference machine a check takes 21 to 24 seconds with the images built. It hasn't been tried with Podman.

**Events.** A module with its own loop reports what happens in it, one JSON object to a line, at most 4096
characters:

```json
{"v": 1, "ts": 1789000000.5, "source": "robot", "kind": "stall", "tree": "ses_1", "turn": "msg_4", "data": {"seconds": 20}}
```

`kind` is `progress`, `stall`, `limit` (the module stopped something outside its limits), `surprise` (far from
what it predicted) or `result`. `tree` is the chat at the top of the tree and `turn` the user's message, both
null outside a chat. Every field is required. **Nothing reads events from a running module yet.** The watchdog
(K5) and module A's socket (A1m) will. Until then `--events` checks a recording, and `aegis.py trace --events`
puts one in its run's [trace](trace.md). No module can be called `guard`: that is the source of the guard's own lines.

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

The workbench, the same day, with its images built and the auditor's vector store on. Both models stayed loaded.

| Step | Time |
|---|---|
| `module unload workbench`, all of it | 2.7 s |
| `module load workbench`, all of it | 17.7 s |
| `up` with the workbench unloaded, which left it so | 2.6 s |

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
- **Give subagents its tools.** A subagent's tools come from its role in `config/policy.yaml`, and an agent's
  from `config/opencode.json`. Until a module can bring roles, a new namespace has to be added to both.
- **Check a rule against the truth.** If a manifest says a tool that changes things only reads, the guard
  believes it, as it believes `policy.yaml`. Read a manifest's rules before you load it.
- **Show that a tool does its job.** `module check` runs none of a module's tools, since it can't know which
  arguments are safe. That is for the module's own tests and evals.
- **Work beside tier 2 or vLLM.** A module with a model is refused when the profile runs either one.
