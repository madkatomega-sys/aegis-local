# Aegis-Local: Project Plan

This document is the plan of record. It explains what Aegis-Local is, why each part exists,
how the parts fit together, and what has to be true before each stage counts as done. It
deliberately has no calendar dates. Stages are ordered by dependency, not by deadline.

- [1. Why this project exists](#1-why-this-project-exists)
- [2. Goals and non-goals](#2-goals-and-non-goals)
- [3. The end product](#3-the-end-product)
- [4. Architecture](#4-architecture)
- [5. The five build stages](#5-the-five-build-stages)
- [6. Cross-platform design (Windows 11 and Linux)](#6-cross-platform-design-windows-11-and-linux)
- [7. Hybrid model router and GPU loadouts](#7-hybrid-model-router-and-gpu-loadouts)
- [8. Build strategy: scratch vs. OpenCode plugin vs. hybrid](#8-build-strategy-scratch-vs-opencode-plugin-vs-hybrid)
- [9. Milestones and acceptance criteria](#9-milestones-and-acceptance-criteria)
- [10. Design corrections made while scaffolding](#10-design-corrections-made-while-scaffolding)
- [11. Risks and open questions](#11-risks-and-open-questions)
- [12. Licensing](#12-licensing)

---

## 1. Why this project exists

Martin Davis's *The Universal Computer* traces the computer back to a problem in logic, not
arithmetic. Leibniz wanted a language in which arguments could be settled by calculation.
Boole and Frege turned inference into rules for moving symbols around. Turing showed that one
simple machine could imitate any other if the other machine's rules were written onto the same
tape as its data. Gödel and Turing then proved where that program stops: some true statements
can't be proved inside a system, and no program can decide, in general, whether another program
will halt.

Three of those results describe today's AI agents with uncomfortable precision.

| Classical result | What it means for an LLM agent | What we build in response |
|---|---|---|
| Instructions and data share one tape | System prompts, user requests, and untrusted web or repo text all arrive in one token stream. Text that *looks* like an instruction can act like one (prompt injection). | Keep the control plane out of the model. Label untrusted data at the boundary and quarantine it before a privileged model sees it. |
| Halting is undecidable | A model can't reliably tell from inside its own reasoning that it is stuck. It will retry slight variations of a failing step indefinitely. | Detect loops *outside* the model, in deterministic code that hashes every tool call and enforces hard budgets. |
| A system can't certify itself | Asking a model "are you sure?" produces another plausible completion, not a check. | Every claim that can be checked is checked by something that isn't a language model: a compiler, a test suite, a computer algebra system, a unit checker, a source hash. |

The thesis of the project: **treat the language model as a fast, useful, untrusted coprocessor,
and put it inside a deterministic harness that the model cannot talk its way out of.** Nothing in
this design depends on models getting smarter. A better model makes the harness more productive;
it doesn't make the harness unnecessary.

## 2. Goals and non-goals

**Goals**

1. Run entirely on one local machine (Windows 11 or Linux), with no cloud dependency required.
2. Enforce safety and reliability *out of process*, at network and protocol boundaries the model
   and the IDE can't bypass.
3. Make each kind of work trustworthy. The kernel (the guard, the router and the ledger) gives every
   module the same guarantees, and each module pairs its work with deterministic verifiers of its own and
   says what they can't check. The workbench is the first: **coding, math, physics, and writing**.
4. Stay model-agnostic, the modules included. Any model that llama.cpp (or another OpenAI-compatible server) can serve
   should work. GPU profiles are suggestions, not requirements.
5. Stay IDE-agnostic at the core. OpenCode is the first-class frontend, but the router speaks the
   OpenAI API and the guard speaks standard MCP, so other clients can attach.
6. Be redeployable from a Git clone with one command, and identical in behavior across operating
   systems.
7. Be a healthy open-source project: permissive license, clear contribution path, reviewable code.

**Non-goals**

- Training or fine-tuning models.
- Replacing OpenCode or building a new IDE.
- Claiming hallucination is "eliminated." The harness makes unverified output *visible* and makes
  malformed or unauthorized actions *impossible to execute*. A fluent wrong paragraph of prose can
  still be written; the writing auditor's job is to flag it.
- Multi-user or server deployment. This is a single-user workstation tool. Everything binds to
  loopback.

## 3. The end product

A single Git repository that, after `python aegis.py up`, gives a user:

- A **local inference engine** (llama.cpp `llama-server`) running natively on their GPU, with
  grammar and JSON-schema constrained output.
- A **model router** on `127.0.0.1:4000` that exposes stable model aliases
  (`aegis-reasoner`, `aegis-fast`, `aegis-extractor`) and sends each request to the right tier.
- An **MCP guard proxy** on `127.0.0.1:4100/mcp` that is the *only* MCP server the IDE talks to.
  It fronts every tool server, hashes every call, labels untrusted output, quarantines it, trips
  circuit breakers on loops, and holds destructive actions for human approval.
- **Sandboxed tool workers** for code, math/physics, and writing, on a container network with no
  route to the internet.
- A **drop-in OpenCode configuration** with least-privilege agents (planner, builder, verifier,
  essayist) and a small status plugin.

## 4. Architecture

```text
┌──────────────────────────────── HOST (Windows 11 or Linux) ─────────────────────────────────┐
│                                                                                             │
│   OpenCode (TUI / desktop)                         llama-server (native GPU: CUDA / ROCm /  │
│   config/opencode.json                             SYCL / Vulkan / Metal), one per tier     │
│        │ OpenAI API          │ MCP (Streamable HTTP)          ▲                             │
│        │ 127.0.0.1:4000      │ 127.0.0.1:4100/mcp             │ host.docker.internal        │
└────────┼─────────────────────┼────────────────────────────────┼─────────────────────────────┘
         │                     │                                │
┌────────┼─────────────────────┼──────── CONTAINER RUNTIME ─────┼─────────────────────────────┐
│        ▼                     ▼                                │                             │
│   ┌───────────────┐    ┌──────────────────────┐               │                             │
│   │ model-router  │◄───┤ mcp-guard-proxy      │   network: inference (host access only)     │
│   │ tier select,  │────┼──────────────────────┼───────────────┘                             │
│   │ budgets,      │    │ cycle breaker        │                                             │
│   │ schema inject │    │ taint + quarantine   │── network: egress ──► GitHub MCP (optional) │
│   └───────────────┘    │ approvals, audit log │                                             │
│                        └──────────┬───────────┘                                             │
│                                   │ network: sandbox (internal, no internet route)          │
│              ┌────────────────────┼─────────────────────┐                                   │
│              ▼                    ▼                     ▼                                   │
│       code-worker          math-physics-mcp      writing-auditor                            │
│       git worktree,        SymPy, pint,          vault index (SQLite FTS5),                 │
│       pytest, ruff,        SciPy                 citation hash checks                       │
│       pyright, cargo                                                                        │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
```

### The planes

| Plane | Components | Trust | Who can change its behavior |
|---|---|---|---|
| Control | `aegis.py`, `mcp-guard-proxy`, `model-router`, `config/*.yaml` | Trusted, deterministic | Only the user, by editing config |
| Inference | `llama-server` tiers | Untrusted output, stateless | Nobody at runtime; it only maps tokens to tokens |
| Execution | sandbox workers | Untrusted input, contained | Nobody; workers run what the guard forwards, inside limits |
| Frontend | OpenCode, plugin, agents | Convenience only | The user; **never relied on for enforcement** |

The rule that holds the design together: **a decision that matters for safety is made by the
control plane, never by a model and never by the IDE.**

### A request, end to end

1. The user asks `@planner` in OpenCode to fix a failing test referenced in a GitHub issue.
2. OpenCode calls the GitHub tool through the guard proxy. The guard forwards it, receives the
   issue text, and labels it **TAINTED** (source: `github`).
3. Because the session holds write-capable tools, the guard does not return the raw issue text.
   It sends the text to the router's `aegis-extractor` alias (Tier 1 since 0.6, no tools, JSON-schema
   constrained) and returns only the structured extraction, still labeled as tainted-derived.
4. The planner (Tier 1) writes a plan and hands it to the builder, which calls
   `code__apply_patch`. The guard checks the session's taint level (tainted, so mutating calls
   need approval) and holds the call until the user runs `python aegis.py approve <id>`. When the
   approved call is repeated, the guard checks its hash against the session history (no loop)
   and lets it through once.
5. After approval, `code-worker` applies the patch to its own worktree and runs the test suite.
   A non-zero exit code is returned as a failure, not as a suggestion to try harder.
6. If the planner retries the same failing patch, or alternates between two patches, the cycle
   breaker trips and the session stops with the trace attached.
7. When tests pass, `aegis workspace export` writes the verified diff back to the user's checkout.

## 5. The five build stages

Each stage closes one failure mode. Stages are listed in dependency order.

### Stage 1: Constrained inference substrate

- **What:** A host-native `llama-server` per resident tier, started by `aegis.py` from a GPU
  profile. Flash attention on, KV cache quantized (`q8_0`) where the backend supports it,
  bound to loopback.
- **Why:** Free sampling lets a model emit broken JSON, invented flags, and malformed diffs.
  Grammar-constrained decoding masks every token that would violate the grammar before sampling,
  so invalid tool-call syntax cannot be produced. Running natively (not in a container) gives full
  GPU speed on every vendor and avoids WSL2 GPU passthrough gaps on Windows.
- **How:** `config/profiles/*.toml` describe each tier: model file, quantization, context size,
  GPU layers, port. `aegis.py up` picks the backend binary for the OS, launches the tiers, waits
  for `/health`, and records PIDs under `.aegis/run/`.
- **Done when:** `aegis.py doctor` reports the GPU backend, and each tier answers a
  schema-constrained request with valid JSON 100 times out of 100.

### Stage 2: Hybrid model router

- **What:** A small FastAPI service (`services/model-router`) exposing the OpenAI API with stable
  aliases, forwarding to tier endpoints.
- **Why:** A large model on every trivial request wastes time and VRAM; a small model on calculus
  or a multi-file refactor makes quiet mistakes. Stable aliases also mean the IDE config never
  changes when the user swaps models.
- **How:** `config/router.yaml` maps aliases and task hints to tiers. Selection order, all
  deterministic: explicit alias → `X-Aegis-Task` header → prompt-size threshold → default tier.
  The router enforces per-request token caps and injects a JSON schema for the extractor alias.
  Tier 2 (symbolic oracles) is not a model at all: math, units, and compilation always go to
  sandbox tools, never to model weights.
- **Done when:** Routing decisions are unit-tested, streaming passes through unchanged, and
  swapping a profile requires no OpenCode change.

### Stage 3: Control/data firewall and loop breaker

- **What:** `services/mcp-guard-proxy`, a Streamable HTTP MCP gateway. The IDE sees one MCP
  server; the guard fans out to the real ones and prefixes their tools (`math__solve`,
  `code__run_tests`).
- **Why:** Prompt injection is the unified tape again. Loop detection can't live in a prompt
  because the model can't see that it is looping. Both checks have to sit outside the model.
- **How:**
  - **Canonical call hashing.** Every `tools/call` is reduced to `(tool, canonical JSON args)` and
    hashed. Repeats, A→B→A→B oscillation, and runs of near-identical *failing* calls trip the
    breaker. Near-identical is measured with deterministic text similarity; an embedding
    similarity is built and tested but not wired in ([design/embeddings.md](design/embeddings.md#the-breaker)).
  - **Budgets.** Hard caps on tool calls per session and on consecutive failures.
  - **Taint labels.** Each upstream server has a trust level, in its module's manifest
    (`config/modules`) or `config/mcp-servers.yaml`. Output from `untrusted` sources marks the session tainted (a high-water mark that never goes back
    down within a session).
  - **Quarantine.** Raw untrusted output is passed through the extractor (Tier 0 until 0.6, now Tier 1) with a fixed
    schema before it is returned, so a privileged model reads fields, not free text.
  - **Approvals.** Tools marked `mutating` require out-of-band approval when the session is
    tainted, or always, per policy. Approval happens through `aegis approve`, not through the
    model.
  - **Audit log.** Every call, decision, and result hash goes into SQLite.
- **Done when:** Breaker and taint logic have full unit coverage; a scripted prompt-injection test
  (malicious text in a fixture issue) cannot cause a mutating call without approval.
- **Known limit:** This is session-level taint tracking, a simplified cousin of the
  capability-based designs in Google DeepMind's CaMeL and Microsoft's FIDES. Full per-value
  tracking needs the planner to emit a program the harness interprets. That is a research
  milestone, not a launch requirement.

### Stage 4: Ephemeral execution sandboxes

- **What:** Three MCP workers, each a container with a read-only root filesystem, `tmpfs` scratch,
  dropped capabilities, `no-new-privileges`, CPU/memory/PID limits, and **no route to the
  internet**.
  - `code-worker`: a Git worktree in a named volume; `pytest`, `ruff`, `pyright`, and other
    allowlisted commands; edits as unified diffs or as exact find-and-replace; diff.
  - `math-physics-mcp`: SymPy for exact algebra, calculus, and ODEs; pint for dimensional checks;
    SciPy for numerics.
  - `writing-auditor`: indexes a read-only notes vault into SQLite FTS5 (BM25), hashes every chunk,
    and verifies that quoted citations match their source chunk byte for byte.
- **Why:** Even a well-meaning model can run a destructive command on the wrong path. And the
  model should never do mental math: numeric and symbolic claims must come from tool output.
- **How:** Workers expose MCP over HTTP only on the internal `sandbox` network. The user's repo is
  copied into a volume (`aegis workspace load`), never bind-mounted read-write, so the agent can't
  touch the host checkout and Windows avoids slow cross-filesystem I/O.
- **Done when:** Each worker passes its own tests, can't resolve or reach external hosts, and a
  write outside its volume or `tmpfs` fails.

### Stage 5: IDE and GitHub integration

- **What:** `config/opencode.json`, agent prompts in `config/agents/`, and a status plugin in
  `.opencode/plugins/`.
- **Why:** A deterministic backend is only useful if daily work feels normal: diffs, LSP
  diagnostics, chat, PRs.
- **How:** OpenCode points at the router as an OpenAI-compatible provider and at the guard as its
  only MCP server. OpenCode's own host-side `edit`, `bash`, and `webfetch` tools are turned off,
  so every action goes through the guard. Agents are least-privilege: the planner can't write,
  the builder changes only the sandboxed workspace, the verifier can only call verification
  tools, and the essayist can only cite indexed sources. GitHub access goes through the guard
  with a fine-grained token, and GitHub content is always labeled untrusted.
  `python aegis.py opencode` starts OpenCode with `OPENCODE_CONFIG` and the client token set.
- **Done when:** A fresh clone plus `aegis.py up` plus `opencode` works on both operating systems
  with the same config files.

## 6. Cross-platform design (Windows 11 and Linux)

One architectural choice makes portability straightforward: **inference runs natively on the
host; everything else runs in containers.**

| Concern | Decision | Reason |
|---|---|---|
| GPU access | `llama-server` on the host, never in a container | WSL2 GPU passthrough works well for CUDA but is uneven for ROCm and SYCL. Native binaries work for every vendor. |
| Container runtime | Docker Desktop or Podman Desktop on Windows (WSL2); Docker Engine or rootless Podman on Linux | Same Compose file everywhere. |
| Host reachability | `extra_hosts: host.docker.internal:host-gateway` | Supported by Docker and Podman on both OSes. See open question on Linux loopback binding. |
| MCP transport | Streamable HTTP, not stdio | stdio framing between Windows consoles and Linux containers is fragile. HTTP keeps `opencode.json` byte-identical across OSes. |
| Launcher | One Python CLI (`aegis.py`) using only the standard library | No drift between `.sh` and `.ps1` scripts; no `pip install` needed before first run. Profiles use TOML because Python reads it natively. |
| Line endings | `.gitattributes` forces LF | Git for Windows' `autocrlf` breaks container entrypoints. |
| Workspace I/O | Repo copied into a named volume | Bind-mounting `C:\` paths into WSL2 containers is slow and would let the agent touch the host checkout. |
| Network exposure | Every published port binds to `127.0.0.1` | An unauthenticated inference or tool endpoint must never be reachable from the LAN. |
| Paths in citations | POSIX `vault://` URIs | Citation hashes stay valid if the vault moves between machines. |

## 7. Hybrid model router and GPU loadouts

The router is model-agnostic. Profiles are written in terms of **size classes** so they age well;
the model names below are candidates that were current when this plan was written and should be
re-checked (availability, license, and benchmark results) before a profile is promoted to
"tested". Full tables live in [MODEL-LOADOUTS.md](MODEL-LOADOUTS.md).

| Hardware class | Tier 0 (extractor / fast) | Tier 1 (reasoner) | Placement strategy |
|---|---|---|---|
| NVIDIA 8 GB | 1–4B dense, Q4–Q6 (CPU) | 7–9B dense, Q4 | Tier 1 on GPU, Tier 0 in system RAM |
| NVIDIA 12 GB | 4B dense, Q6–Q8 (CPU) | 9–14B dense, Q4–Q6 | Tier 1 on GPU, Tier 0 in system RAM |
| NVIDIA 16 GB | 4B dense, Q8 | 20–30B MoE (3–4B active), IQ4 | MoE gives large-model quality at small-model speed |
| NVIDIA 24–32 GB | 9B dense, Q6 | 27–32B dense, Q4–Q5 | Both tiers resident on GPU |
| AMD 16–24 GB discrete | 4B dense, Q8 | 16 GB: 20–30B MoE; 24 GB: 27–32B dense | ROCm HIP build, Vulkan fallback |
| AMD unified-memory APU (96–128 GB) | 9B dense, Q8 | 30–35B MoE or 100B+ MoE, Q4–Q6 | Large sparse MoE suits high capacity, modest bandwidth |
| Intel Arc 12–16 GB | 4B dense, Q6 | 12 GB: 9–14B dense; 16 GB: 20–30B MoE | SYCL build, Vulkan fallback |
| CPU only | 1–4B dense, Q4 | 7–9B dense, Q4 | Slow but functional; good for CI and testing |

## 8. Build strategy: scratch vs. OpenCode plugin vs. hybrid

| Option | Gains | Costs | Verdict |
|---|---|---|---|
| A. Custom harness and custom UI | Total control | Rebuild diffs, LSP, file trees, sessions, keybindings before any real work | Too much undifferentiated work |
| B. OpenCode plugin only | Fast to build, great UX | Enforcement lives inside the process being guarded. Hooks may not cover every path (subagent sessions, MCP calls), and a plugin can be disabled or bypassed by a misconfigured agent. | Not a security boundary |
| C. **Hybrid: OpenCode frontend, out-of-process kernel** | Good UX for free; guarantees hold even if the frontend misbehaves | Two moving parts to keep in sync | **Chosen** |

Under option C, the OpenCode plugins are conveniences. If they are removed, nothing about safety
changes. That is the test of a correct split.
- **`aegis-status`** shows status in the terminal interface.
- **`aegis-chat.ts`** tags each guard call with its chat. The guard then keeps one breaker, budget,
  and taint flag per chat, instead of one for the whole OpenCode server. Without the tag, every
  chat shares one guard session, which is stricter, not looser. The tag is signed with the client
  token, which the model never sees, so the model can't use it to escape its own chat's state.

## 9. Milestones and acceptance criteria

| Milestone | Contents | Exit criteria | Status in 0.1 |
|---|---|---|---|
| **M0 Foundation** | License, README, governance and contribution docs, this plan, repository layout, config schemas, service skeletons, unit tests, CI | CI green; `docker compose config` validates; docs reviewed | Done |
| **M1 Inference** | `aegis.py doctor/up/down/status`, profile loader, native launch on both OSes | One profile verified per GPU vendor available to maintainers | NVIDIA verified on Windows 11 (CUDA and Vulkan). Linux native launch verified on bare metal (Ubuntu 24.04, Docker Engine, CUDA; [evidence](validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md)). AMD and Intel profiles await testers. |
| **M2 Router** | Alias routing, streaming pass-through, schema injection, token caps | Routing tests; OpenCode chats through the router | Done, except the OpenCode chat check (below) |
| **M3 Guard** | MCP gateway, upstream sessions, breaker, taint, quarantine, approvals, audit log | Injection fixture test passes; breaker trips on scripted loops | Done: unit-level and full-stack fixture tests |
| **M4 Sandboxes** | code, math-physics, writing workers | Each worker's tests pass; egress test fails to connect, as intended | Done: isolation is checked on every CI run |
| **M5 Integration** | OpenCode config, agents, status plugin, GitHub upstream | Clean-clone walkthrough on Windows 11 and Linux | Partly: launcher walkthrough done on Windows 11; OpenCode and the hosted GitHub MCP endpoint verified since ([GitHub](validation/github-2026-12-19-windows11-rtx4070/README.md)) |
| **M6 Release 0.1** | Threat model review, signed container images, tested profile matrix, docs pass | Tagged release, published images, changelog | Done |
| **Later** | Per-value taint (CaMeL-style planner programs), Lean 4 worker, NLI claim checker, Qdrant hybrid search, embedding-based similarity, vLLM backend | Proposed through issues and design docs | Planned for 0.5 ([below](#the-plan-for-05-grounded-answers-and-a-second-backend)) |
| **0.6** | Review before the pull request, long-running goals with agent hierarchies, and what 0.5 left open | Planned | [The plan for 0.6](#the-plan-for-06-closing-the-gaps-review-before-the-pull-request-and-long-running-goals) |

The open items from M1 and M5 carried into 0.2: an OpenCode walkthrough with a pinned minimum
version, the GitHub upstream against a real token, a native Linux run on real hardware, and AMD
and Intel profile reports.

Where they stand in 0.2:

| Item | Status |
|---|---|
| OpenCode walkthrough | Done for OpenCode 1.19.5 and 2.3.0 ([PLATFORMS.md](PLATFORMS.md#opencode-versions)) |
| GitHub upstream with a real fine-grained token | **Done in 0.6 (G5).** Deferred from 0.2 by the maintainer's decision, then run against the hosted endpoint with a read-only token ([evidence](validation/github-2026-12-19-windows11-rtx4070/README.md)). CI still tests the guard's handling of GitHub content against a fixture server |
| Native Linux run on real hardware | **Done** ([evidence](validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md)): Ubuntu 24.04 with Docker Engine on an RTX 4070, through the release check. The bridge-address binding kept `llama-server` off the LAN ([§11](#11-risks-and-open-questions)). Not run there: E9, E12 and E13, and a test from a second machine |
| AMD and Intel profile reports | Open, awaiting testers |

Until a deferred item is run and its evidence added under `docs/validation/`, treat it as
untested, not as passing.

In 0.3, the three open items stay where they were: the GitHub token and native Linux checks are still
deferred and open, and AMD and Intel reports still await testers. `aegis.py models suggest` can
now detect AMD and Intel GPUs, but only its parsing is tested; nobody has run it on those cards.
One more item is open:

| Item | Status |
|---|---|
| The OpenCode 2.x desktop app | **Experimental.** Its background service reads `AEGIS_CLIENT_TOKEN` from its own environment, so the app must start with it ([W6](validation/opencode2-service-2026-11-27-windows11/README.md)). With that, chat tags and the code-mode lockdown work under 2.3.0 ([W8](validation/opencode2-plugins-2026-11-27-windows11/README.md)). The app has no status display (2.x's terminal interface has one since V2), and it hasn't been through the release checks. `aegis.py opencode --web` runs 1.19.5 or 2.3.0 ([GUIDE.md](GUIDE.md#8-the-opencode-desktop-app-and-other-clients)) |

### The plan for 0.4: hardening and breadth

0.3 made the harness easy to set up and use in the browser. 0.4 does three things:
- closes the one known gap that 0.3 found, the browser server accepting cross-site requests;
- makes the release checks harder to get wrong;
- gets measured numbers for more than one profile.

Everything below can be done on the maintainer's machine. Items that need something only the
maintainer can provide are marked **(needs you)**.

**Already done since 0.3** (on `main`, in the changelog's Unreleased section):
- **The workers moved to the mcp 2.x SDK** (#53). This was checked on Windows, in WSL Ubuntu
  (286 tests, none skipped), and with the Docker smoke test. The live-model walkthrough and the
  eval suite haven't run on it yet. They are part of 0.4's release validation.
- **The release workflow's Docker actions moved to their new majors** (#54). A dry run built
  every image. Login, push and signing will first run on the 0.4 tag.
- **The minor pins were raised:** fastapi, ruff, sympy and pint (#55, #56).

#### Workstreams

| # | Work | Done when | Size |
|---|---|---|---|
| W1 | **An origin check in front of the browser server.** `opencode --web` starts OpenCode on an internal loopback port and puts a small proxy, from the standard library, on the user-facing port. The proxy refuses three kinds of request: a `Host` other than `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding); a cross-site `Origin`, or a cross-site `Referer` when no `Origin` is sent; and a request that changes state without `Content-Type: application/json`. It passes everything else through, including the event stream. | Unit tests for each refusal, and for streaming. `web_check.py` judges the cross-site POST: refused, no session created. The threat model's known limitation is closed. A chat in a real browser works through the proxy. | M |
| W2 | **A real-browser sign-in check (needs you).** Sign in to `opencode --web` in Edge or Chrome, run one chat, and confirm the status toast. This is a short manual step in the release checklist, recorded in the evidence. | It is in the 0.4 evidence, with the browser and its version. | S |
| W3 | **Release checks that stop when their setup fails.** E9 becomes `docs/validation/model_check.py`. It hard-links files with `os.link`, so no shell can rewrite the command, and it stops before downloading if any setup step fails. `models get` gains `--only tier0` / `--only tier1` and `--max-gb N`: it refuses a plan bigger than `N`, so a check can't fetch more than was approved. | Tests for `--only` and `--max-gb`. `model_check.py` refuses to go on after a failed link, and that is tested. The validation scripts all exit non-zero on a setup failure. | S |
| W4 | **Measure `nvidia-8gb` and `cpu-only` on this machine (needs you: downloads).** The RTX 4070 can run the 8 GB profile's files: tier 1 Qwen3.5-9B Q4_K_M (5.63 GB) on the GPU, and tier 0 Qwen3.5-4B Q6_K (3.46 GB) on the CPU. The 8 GB fit is shown by peak GPU memory staying under 8 GB. `cpu-only` runs both of its files (Qwen3.5-4B Q4_K_M 2.71 GB and the 9B Q4_K_M) on the CPU. Each profile gets the eval suite, with `--runs 5` for `cpu-only`, which is slow. | `[measured]` filled in for both profiles, with evidence under `docs/validation/`. Each profile's `download` files are marked `measured` in the catalog. The guide's table says which profiles have numbers. | M |
| W5 | **The Linux launcher under WSL2 (needs you: one Docker Desktop setting).** The GPU is visible in WSL Ubuntu (`nvidia-smi` sees the RTX 4070), but Docker isn't reachable there until Docker Desktop's WSL integration is turned on for Ubuntu. With it on, run `aegis.py doctor`, `up` and the walkthrough from Ubuntu, with a Linux CUDA build of llama-server (a download). This exercises the Linux launch path and its bridge-address binding. | Evidence under `docs/validation/`. The plan's "native Linux" item is split: Linux launcher, done under WSL2; bare-metal Linux, still open. WSL2's network is NAT'd, so the LAN check isn't the same as on a real Linux host, and the evidence says so. | M |
| W6 | **The OpenCode 2.x hang, time-boxed to one day.** Reduce the hang in `serve --service` to the smallest setup that shows it, with and without the Aegis config, and report it upstream with the reproduction. If 2.x's standalone `opencode serve` works, consider `--web` support for 2.x behind W1's proxy. | An upstream issue with the reproduction, linked from GUIDE section 8, and a decision: support 2.x in 0.4, or wait for a fix upstream. | S–M |
| W7 | **The GitHub upstream with a real token (needs you: a fine-grained token).** Run the walkthrough's GitHub steps against the hosted endpoint, read-only on a scratch repository. | Evidence, and the plan's deferred item closed. | S |
| W8 | **OpenCode 2.x support, if 0.4 has room (found by W6).** Two parts. First, plugins for 2.x's API, which wants a default export with an `id` and a `setup` or `effect`; 1.x calls every export as a plugin, so each version needs its own file. Second, a fresh look at 2.x's code-mode tool `execute`, which calls OpenCode's own tools from JavaScript; one call returned the worktree list. | Chat tags and the status display work under 2.x. The tools reachable through `execute`, for each agent, are listed in the evidence and match the lockdown. `opencode --web` may then accept 2.x. | M |

Sizes: S is up to half a day, M one to two days.

**Progress:**
- **W1 and W3 are done** (#60, #59).
- **W6 is done:**
  - The "hang" is the token missing from the environment of the background service, which the
    desktop app starts itself. Without it the guard refuses the connection, and the agent loops
    without Aegis tools ([evidence](validation/opencode2-service-2026-11-27-windows11/README.md)).
  - GUIDE §8 now says how to give the app that environment, and what's still missing under 2.x.
  - The upstream report was filed on 2026-12-02 as [anomalyco/opencode#67853](https://github.com/anomalyco/opencode/issues/67853).
  - Decision: 2.x stays unsupported in 0.4, unless W8 gets done.
- **W8 is done, apart from the 2.x status display:**
  - The plugins serve both OpenCode plugin APIs. Chat tags work under 2.3.0, including code-mode
    calls, forks and subagents.
  - The code-mode audit found OpenCode's own code-mode tools uncovered by the permission rules
    (`worktree_create` ran `git` on the host). They are turned off by name.
  - `fetch` in code mode is refused, because the config denies `webfetch`
    ([evidence](validation/opencode2-plugins-2026-11-27-windows11/README.md)).
  - The desktop app is now **experimental**, not unsupported. It still has no status display (2.x
    gives toasts only to GUI and TUI plugins), and it hasn't been through the release checks.
  - `opencode --web` stays on 1.x.
- **W2 ran on 2026-11-30, in Chrome 158** ([evidence](validation/browser-sign-in-2026-11-30-windows11/README.md)):
  - Sign-in, the refusals and one chat work.
  - The toast can't be confirmed, because the browser page doesn't show it. The plugin sends the
    event, and no script of the page handles it. The proxy now adds a status display to the page;
    a person still has to confirm it in Chrome or Edge.
  - After a canceled sign-in, the Reload button on Chrome's error page is refused by the W1 proxy as
    cross-site, and so is every refresh after it. Fixed, and retested by a person.
  - The server stops; whether the page then fails to load wasn't reported.
- **Replies that loop are cut and corrected** in the router ([evidence](validation/loops-2026-12-01-windows11/README.md)):
  exact repeats, a few words over and over, a phrase that keeps opening paragraphs, and rewording. A cut reply is
  gone on with while it is short of a length the user named. Long replies can still repeat a phrase or a sentence
  shape below these limits; that is set aside until after 0.4.
- **W2's two open items are done:** the router breaks apart control text in trusted content too (#86), and the
  proxy shows the Aegis status in the browser page (#87).
- **W7 was dropped** from 0.4 by the maintainer's decision. The GitHub upstream with a real token stays deferred and open.
- **W9, safe web sources, is done** (added during 0.4; [evidence](validation/web-sources-2026-11-30-windows11/README.md)):
  - A web reader with no route out, a gateway to a fixed source list, and guard rules that keep private
    data and web queries apart. Off by default; every call waits for approval.
  - It found and fixed two gaps that also affected GitHub: chat control text in untrusted content, and
    untrusted servers' error text.
  - Control text in trusted content is now broken apart too, in the router. Open: a wider search.
- **W5 is done, under WSL2** ([evidence](validation/linux-wsl2-2026-11-30/README.md)):
  - The launcher bound llama-server to an address that Docker Desktop's bridge keeps to itself, so it
    couldn't start. That is fixed, and every walkthrough check passes in Ubuntu.
  - `up` stops as soon as llama-server exits, and `doctor` warns when llama-server lists no GPU.
  - The "native Linux" item is split: the launcher under WSL2 is done; bare-metal Linux with Docker
    Engine was done later, in 0.5 ([evidence](validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md)).
- **W4 is done, with fewer runs than planned:**
  - `nvidia-8gb` fixed 17 of 18 eval runs. Its tier 1 ran at about 49 tokens/s on the GPU
    ([evidence](validation/8gb-and-cpu-2026-11-27-windows11-rtx4070/README.md)).
  - The 8 GB fit is shown by the tiers' own memory, about 6.1 GB, not by the whole card. The card
    peaked at 9.4 GB, because this desktop used 3.2 GB on its own.
  - `cpu-only` fixed 12 of 12, with a median of 267 s per run.
  - Runs: 3 of each fixture on `nvidia-8gb` and 2 on `cpu-only`, not 5, to keep the CPU run near
    an hour.
  - Both profiles' `[measured]` blocks and their catalog files are filled in. They stay
    `tested = false`.
  - Found along the way, and fixed: the eval's `manifest.json` took the profile name from `.env`,
    not from the running stack. `up` now records the profile it starts.

#### Order

1. **W3, then W1.** They are code-only, they need nothing from you, and W1 is the security fix.
2. **W4 and W5** once the downloads and the Docker setting are approved. Each can run while the
   other is being written up.
3. **W6, time-boxed.**
4. **W2 and W7** whenever you have ten minutes and a token.
5. **Release validation for 0.4:**
   - 0.3's E0–E9, from fresh volumes;
   - E8 with the proxy's cross-site check judged;
   - E9 through `model_check.py` with `--max-gb`;
   - the live walkthrough and eval suite on mcp 2.x;
   - the W2 manual step.

#### Not in 0.4

These stay in "Later" (§9's table):
- per-value taint;
- the Lean 4 worker;
- guard sessions that survive a restart;
- AMD and Intel reports, which still await testers.

`nvidia-12gb` stays `tested = false` until a second person reproduces its numbers.

**Where 0.4 ended:** W1 to W6, W8 and W9 are done, and so are the loop guard, the control-text cleanup and the
browser status display, which were added during 0.4. W7, the GitHub token check, was dropped. The release
validation is in [validation/0.4.0-windows11-rtx4070](validation/0.4.0-windows11-rtx4070/README.md).

### The plan for 0.5: grounded answers and a second backend

0.4 hardened the browser interface and the release checks. 0.5 does three things:
- finishes what 0.4 left open;
- brings in the items from the "Later" row of the milestones table: writing checked against its
  sources, proofs checked by a prover, finer-grained taint, and vLLM;
- makes the release checks part of the repository.

Items that need something only the maintainer can provide are marked **(needs you)**. No download
starts without the maintainer's approval of its file, source and size.

#### Left open by 0.4

| # | Work | Done when | Size |
|---|---|---|---|
| V1 | **Repetition in long replies, below the loop limits.** A phrase or sentence shape that comes back too rarely to be cut. It needs a gentler measure across the whole reply, and a correction that doesn't cut. | Essay chats like 0.4's E10 repeat less than in 0.4. Code, lists and tool arguments are never affected. | M |
| V2 | **OpenCode 2.x: the status display, and `--web`.** 2.x gives toasts only to GUI and TUI plugins, so it needs one of those, or the proxy's script. Then 2.x goes through the release checks. | Status shows under 2.x, and `opencode --web` accepts 2.x. The desktop app is supported, or stays experimental with the reason written down. | M |
| V3 | **Held calls from ended chats.** At the end of 0.4, four web lookups from a long-finished chat were still waiting for approval. | Held calls expire when their chat ends or after a set time, with tests. `aegis.py pending` shows how long each has waited. | S |
| V4 | **Release checks in the repository that stop on failure.** 0.4's validation script lived outside the repository. The release commit was made although two tests had failed, because the script didn't check their result. | One script runs E0 to E10 under its own Compose project and stops at the first failed setup step. The release-commit step refuses while any test fails. | S–M |
| V5 | **A wider search for control text** ([threat model](THREAT-MODEL.md#known-limitations)). | Each model family in the catalog is checked, and the threat model lists what is and isn't covered. | S |
| V6 | **Guard sessions that survive a restart.** A restart now loses each chat's budget, taint and breaker. | A chat's state is kept across `down` and `up`, with tests. | M |
| V7 | **Newer OpenCode versions.** In progress: 2.4.4 is the pinned version, 1.x is no longer supported, and the release check runs on 2.x. `evals/interactive.py` drives interactive chats through 2.x's `/api` server, and an answered question resumes a paused chat. IDEs get `aegis.py acp`, and `evals/acp.py` drives it over ACP; the IDE's own MCP servers are removed by `aegis-mcp.ts`. Still to do: try `aegis.py acp` in an IDE. Follow [anomalyco/opencode#67853](https://github.com/anomalyco/opencode/issues/67853). | PLATFORMS lists the checked versions, and the guide's pin is updated or confirmed. | S–M |

#### From "Later"

| # | Work | Done when | Size |
|---|---|---|---|
| L1 | **Per-value taint, a first step.** Full per-value tracking needs a planner that emits a program, and OpenCode doesn't ([§10](#10-design-corrections-made-while-scaffolding)). A first step that fits: the guard keeps the text of each untrusted result, and holds a change only when its arguments carry that text. A design doc comes first. Chat-level taint stays the default, and the new rule is opt-in. | A design doc in `docs/`. An opt-in rule, tested with copied, reworded and split text. The injection tests still never reach a change without approval. The threat model says what the rule misses. | L |
| L2 | **A Lean 4 worker (needs you: downloads).** A new sandbox like the others: read-only root, no network, a pinned toolchain. Tools to check a proof and report its errors with their positions. Mathlib only if its download is approved. | The worker's tests pass. A correct proof passes, and a wrong one fails at the right line. CI checks its isolation. An agent, or the math agent, can use it. | M–L |
| L3 | **Hybrid search in the writing auditor, and embedding similarity for the breaker (needs you: a download).** Both need embeddings, so one decision comes first: whether they run in the worker (a small ONNX model, so the sandbox keeps no route out) or in a third llama-server. Qdrant runs on the auditor's own network, with no egress. Results combine BM25 and vector search. | On a fixed set of notes and questions, it finds more of the right chunks than BM25 alone. Qdrant can't reach anything outside its network. The breaker can use embeddings, and its tests cover reworded repeats. | M–L |
| L4 | **An NLI claim checker (needs you: a download).** An optional score for whether a cited chunk supports the sentence that cites it. It runs in the writing auditor with a small local model, so the auditor still has no route out. | `audit_draft` flags citations whose chunk doesn't support the sentence. A labelled set of supported and unsupported citations shows how often it is right. It is off unless the model is present. | M |
| L5 | **A vLLM backend (needs you: downloads).** A profile whose tier runs vLLM in a GPU container. The router already speaks the OpenAI-compatible API. The work is in the launcher, in profiles with non-GGUF model files, and in checking again what 0.4 measured on llama-server: control text, parallel requests and the loop guard. | A vLLM profile passes the walkthrough and the eval suite, with its numbers beside llama.cpp's. The control-text check passes on vLLM's tokenizer. | M–L |

Sizes: S is up to half a day, M one to two days, L more than two days.

#### Needs you, outside the code

- **The GitHub upstream with a real token:** a fine-grained token, or a decision to drop it for good.
- **AMD and Intel reports, and a second person's `nvidia-12gb` numbers:** outside testers.

#### Order

1. **V3 and V4.** They are small, and they make the rest safer to release.
2. **Two decisions before code:** where embeddings run (L3, which L4 builds on), and L1's design doc.
3. **V1 and V2.**
4. **L3, then L4.** Same worker, and they can share one set of test notes.
5. **L2.**
6. **L5.**
7. **L1's opt-in rule.**
8. **V5 to V7** in between, and the "needs you" items whenever they are available.

**Progress:**
- **V2 is done, apart from the release checks under 2.x:** a status display in 2.x's terminal interface
  (plugin RPC from the server part to a terminal part), and `--web` accepts 2.x with its own sign-in. The
  desktop app stays experimental: its plugins load only from the global config, as a prebuilt bundle.
- **V3 is done:** held calls expire when their connection closes, when the guard restarts, or after a
  day, and `pending` shows how long each has waited. Since 0.6 a tagged chat's belong to the chat, not its
  connection, so closing and reopening OpenCode no longer ends them.
- **V4 is done:** `docs/validation/release_check.py` runs E0 to E10 and stops on a failed setup step, and
  `.github/scripts/prepare_release.py` won't commit while a check fails. GOVERNANCE.md lists the release steps.
- **V5 is done:** each family's special tokens are read from its model file
  (`docs/validation/control_tokens.py`), and a test checks every one against the router's and the guard's
  filters. Gemma 4's `<|turn>` and `<turn|>`, open on one side, got through the router, and `<turn|>` through
  the guard too, as did a few named tokens of Gemma 3 and Qwen3.5; they are now broken apart. Qwen3, Qwen3.5 and Gemma 4 from the catalog are covered, and
  Gemma 3, DeepSeek-R1 and Qwen2.5-Coder besides. The threat model says so.
- **V6 is done:** each tagged chat's taint, fingerprints (hashes only) and breaker are saved in the
  guard's data volume and read back when the chat next makes a call, after a restart of the guard or of
  OpenCode, or from a second connection. An unreadable record fails closed. Checked live: a chat paused
  by failed patches was still paused after `down` and `up`, and the user's next message resumed it.
  Untagged connections, call arguments and held calls aren't kept.
- **V1 is built, not yet measured live:** the router pauses a long reply at a sentence end when a phrase
  or a sentence opening has become a habit, and asks the model to go on in other words. Whether essays
  repeat less than in 0.4 is measured by E10 at release.
- **Embeddings are decided:** [the models run in the writing auditor with ONNX Runtime, and vectors go in
  Qdrant](design/embeddings.md).
- **L3 is done:** `python aegis.py models auditor` fetches bge-small-en-v1.5, and with it the auditor's
  search fuses BM25 with search by meaning, Qdrant on the writing network holding the vectors. On
  `evals/retrieval` (20 notes, 40 questions) the right note is in the top five for 97% of questions,
  against 50% by keywords alone; for questions in other words than the note's, 95% against 0%. Qdrant
  was checked live: no route out, no reach to other networks, 401 without its key. The breaker's
  embedding similarity catches reworded repeats in tests and stays unwired, as decided.
- **L4 is done:** `python aegis.py models auditor --use nli` fetches nli-deberta-v3-xsmall, and with it
  `audit_draft` flags cited sentences whose chunk doesn't entail them (the best of the whole chunk and
  its three-sentence windows, below 0.5). On `evals/citations` (72 labelled citations) it flags 37 of
  37 unsupported and passes 31 of 35 supported, at about a tenth of a second a citation. Checked live
  through the guard.
- **L2 is done:** a Lean 4.36.0 worker (`services/sandboxes/lean-worker`), optional because its image is
  4.5 GB: `python aegis.py lean enable`. `check_theorem` writes the statement itself and reads the
  axioms from Lean's own answer, so `sorry`, a new axiom, or printed text that mimics the answer don't
  count; errors come back at their line and column in the proof. `python aegis.py lean mathlib` fetches
  Mathlib v4.36.0 (7.3 GB) in a separate container with its own network; the worker mounts it
  read-only. Checked live through the guard: core proofs in 0.2 s, Mathlib proofs in about 4 s (16 s
  for the first, while its files are read in). The CI smoke test runs the worker and checks its
  isolation; the release check's E12 runs its proofs offline.
- **L1 is done:** [per-value taint](design/per-value-taint.md), an opt-in `when_carrying` approval
  mode. The guard fingerprints every untrusted result and error, and what the extractor reported
  (8-word runs and exact identifiers), and holds a call on such a tool only when an argument carries
  them, or the record is incomplete. Every hold now says which arguments carry untrusted text
  (`aegis.py pending`, the ledger). The design's cases are tests, misses included; the scripted
  injection's own patch copies nothing and goes through under `when_carrying`, which is why it stays
  opt-in. Checked live through the guard.
- **L5 is done:** a tier 1 on vLLM (`backend = "vllm"`, profile `nvidia-12gb-vllm`), in a GPU
  container with no route out and no host port, from vLLM's own image pinned by digest. `models get`
  fetches safetensors folders pinned file by file. Checked live: thinking (the router now takes
  vLLM's `reasoning` field), tool calls, schema answers, control text, four requests at once and the
  loop guard; release step E13 runs these checks. Measured beside llama.cpp with the same 4B on an
  RTX 4070 ([evidence](validation/vllm-2026-12-07-windows11-rtx4070/README.md)): the eval fixed 13 of 18 on vLLM and 14 of 18 on llama.cpp, and
  llama.cpp was faster for one request (123 against 76 tokens/s); vLLM led only with four at once.
  No Qwen3.5-9B vLLM build fits 12 GB.

If 0.5 runs long, L1 and L5 move to 0.6. They are the largest and most open-ended, and nothing
else depends on them.

#### Release validation for 0.5

- E0 to E10 as in 0.4, run by V4's script, from fresh volumes.
- **E11:** writing grounding, for L3 and L4.
- **E12:** the Lean worker, for L2.
- **E13:** a vLLM profile, for L5.
- E8 under OpenCode 2.x, if V2 lands.

### The plan for 0.6: closing the gaps, review before the pull request, and long-running goals

0.5 shipped on 9 December 2026, verified on Windows 11 and on bare-metal Ubuntu 24.04. 0.6 does three
things:
- closes what 0.5 and earlier releases left open or unverified;
- adds **review before a pull request exists**: a local, adversarial reviewer whose findings are
  checked, with deterministic checks in front of it;
- adds **long-running goals**: a goal that outlives one chat, worked on by a small hierarchy of the
  existing agents that the lead puts together per task, inside the guard's budgets and taint.

The same rule as before holds for the new work: the model proposes, deterministic code decides.
A reviewer's finding counts only with a line it points at; a goal's task is done only when its
check passes, never because an agent says so; and an agent that improves a prompt proposes a
change that a person merges.

Since the tag, `main` has the Lean containers' 8 GB memory limit (found by the Linux run) and
httpx 0.29 and uvicorn 0.55. The writing auditor stays on Python 3.14 until onnxruntime supports
3.15.

Items that need something only the maintainer can provide are marked **(needs you)**. No download
starts without the maintainer's approval of its file, source and size.

#### Left open by 0.5

| # | Work | Done when | Size |
|---|---|---|---|
| G1 | **E11 in the release check.** The 0.5 plan named E11, writing grounding for L3 and L4, but `release_check.py` has no such step; the two features were only measured on their own. | E11 runs `evals/retrieval` and `evals/citations` against the live auditor and fails below 0.5's numbers (97% top-five, every unsupported citation flagged). | S |
| G2 | **The rest of bare-metal Linux.** Done on one machine: E9, E12 (Mathlib under the worker's 8 GB, 68 s from cold) and E13 pass on Ubuntu 24.04 with Qwen 4 as tier 1, with the rest of the release check; E14's reviewer rules sat near their floor ([evidence](validation/linux-baremetal-2026-12-21-ubuntu24.04-rtx4070/README.md)). The run found that `up` left tier 1's llama-server on the GPU when tier 1 moved to vLLM, now fixed. The probe from a second machine is deferred out of 0.6 by the maintainer's decision. As planned: E9, E12 and E13 weren't run on Linux, and neither was the Lean worker at 8 GB. Nobody has tried to reach the tiers from another machine on the network. | E9, E12 and E13 pass on Linux, E12 under the worker's limit. A probe from a second machine gets no answer from either tier. The evidence goes beside 0.5's. | M |
| G3 | **`doctor` on Linux.** Its port warnings look only at 127.0.0.1, and on Linux the tiers listen on the bridge address. | `doctor` checks the address `up` will bind, with tests for both cases. | S |
| G4 | **The breaker's embedding similarity, wired in.** Done: on at 0.93 in the shipped policy, 0 (off) without one. In the eval ledgers it refused 11 failing chains that difflib missed and no call that went on to work ([measured](validation/breaker-similarity-2026-12-17-windows11-rtx4070/README.md)). Built and tested in 0.5, not connected ([embeddings.md](design/embeddings.md#the-breaker)). It catches a repeat reworded to dodge the exact-match rule. | Off by default, on with a policy setting. Its threshold is set from the ledgers of the 0.5 and 0.6 eval runs, and the false trips it would have caused there are counted and written down. | M |
| G5 | **The GitHub upstream with a real token.** Done: an agent reads issues, pull requests, diffs and files through the guard with a read-only token, and every write waits for approval ([evidence](validation/github-2026-12-19-windows11-rtx4070/README.md)). GitHub had renamed its tools, so the shipped policy hid the ones that open an issue or a pull request; it has rules for them now. Deferred since 0.2. R5 below depends on it. | The walkthrough reads issues and pull requests through the guard with a read-only token, and a write is held for approval. Or the upstream is removed, with the reason. | S–M |
| G6 | **The desktop app and the browser status display under 2.x.** Done: the app is supported, with a status pill above each chat's message box, from the status plugin's window part (`gui-experimental.js`, an API OpenCode marks experimental). `desktop_check.py` passed on 2.4.4 and now runs that part as the app's windows do. The browser page can't show status: it loads no plugin's window part, and a script of the proxy's would need the page's password ([evidence](validation/desktop-status-2026-12-18-windows11-rtx4070/README.md)). The old reason the app stayed experimental, that a window part loads only from the global config, was wrong for 2.4.4. The app was experimental, and the browser page showed no status under 2.x. | The app goes through `desktop_check.py` on 2.4.4 and is supported, or stays experimental with the reason written down. The browser page shows status, or the guide says why it can't. | M |
| G8 | **Tier 0's place beside Qwen 4.** With Qwen 4 as tier 1 (A7), tier 0 shares the CPU with its experts, and nothing had measured tier 0's two jobs since 0.1. | `evals/tier0.py` measures quarantine and titles on both tiers, idle and with tier 1 busy, and each job runs where it did better. *As built:* tier 0 did what two of three injections asked in every run and was three times slower; tier 1 obeyed none. Quarantine (`aegis-extractor`) moved to tier 1; titles stay on tier 0, which answered in about 1 s while tier 1 kept them waiting 26 ([write-up](validation/tier0-eval-2026-12-17-windows11-rtx4070/README.md)). | S |
| G7 | **Per-value taint, step 2: a design doc.** Done: [planner-programs.md](design/planner-programs.md). With thinking off, Qwen 4 wrote a valid plan for all 6 probe requests in 3 runs (18 of 18), in a median of 7.8 s ([probe](validation/planner-probe-2026-12-17-windows11-rtx4070/README.md)). It closes four of `when_carrying`'s five misses for calls inside a program, not text that comes back in a new chat, and not work where the data decides the action. `when_carrying` misses changes untrusted content causes without copying it. The fix in the literature is CaMeL's: a privileged planner writes a program from the user's request only, a quarantined model reads untrusted data without tools, and values carry their origin through an interpreter ([Debenedetti et al.](https://arxiv.org/abs/2503.18813)). Hierarchies (A2) are the first place Aegis has a planner, so the design comes now; the code can wait. | A design doc says what a planner program would look like over OpenCode and the guard, what it would cost on a local model, and which of `when_carrying`'s misses it closes. | M |

#### Review before the pull request

Writing code got cheap and review didn't. The studies cited in
[How my team fixed the AI code review traffic jam](https://madkatomega.blog/posts/how-my-team-fixed-the-ai-code-review-traffic-jam/)
report that AI-assisted pull requests are larger, wait longer and come back more often, and that a
reviewer's attention drops past a few hundred lines. The article's answer is to review on the author's machine, before a pull request exists, against rules written by
experienced people and kept in the repository; to check each pull request against its ticket and
its pipeline before a person looks at it; and to keep open pull requests from colliding. Addy Osmani
argues the same from the other side: review effort should follow blast radius, longevity and
ownership, and tests the agent changed itself prove little
([Agentic code review](https://addyosmani.com/blog/agentic-code-review/)).

Benchmarks of review bots say the hard part is precision. Most generated comments in
[SWR-Bench](https://arxiv.org/abs/2509.01494) were invalid, and
[CR-Bench-v2](https://arxiv.org/abs/2611.02566) measures a usefulness rate (useful comments over
all comments) because noise is what makes people ignore a reviewer. Aegis already has what most
review bots lack: a sandbox that can run the code. So a finding here has to point at a line, and
where it can be tested, the verifier tests it.

| # | Work | Done when | Size |
|---|---|---|---|
| R1 | **Deterministic checks first.** Code, not a model, rejects what a rule can see: a diff over the size cap (250 changed lines of code, configurable), and changes that weaken tests: deleted assertions, new skip or `xfail` markers, lowered coverage thresholds, new lint or type-check suppressions, and secrets. | `aegis.py review` runs them on the workspace diff in `code-worker`, with a test for each rule. A diff over the cap gets a suggested split by file and module. | M |
| R2 | **A local adversarial reviewer.** A new read-only `reviewer` subagent, told to act as a skeptical principal engineer, with rules in `REVIEW.md` in the reviewed repository (so everyone runs the same ones). It looks for the article's five traps: oversized diffs, duplicated logic that ignores an existing helper, shortcut error handling (swallowed errors, broad permissions, hard-coded values), missing failure paths, and needless abstraction. Its answer is schema-constrained: each finding has a file, a line range, a rule, a severity, and the evidence. | `aegis.py review` runs R1 and then the reviewer, before a pull request. A finding without a line in the diff is dropped by the guard, not shown. Where a finding claims behaviour ("this fails when the list is empty"), the verifier writes a test for it in the sandbox, and the finding is marked confirmed or unconfirmed. *As built:* `aegis.py review` drops the finding itself (the guard sees tool calls, not the reviewer's answer), and the test comes from a second schema-constrained call rather than the verifier agent. It runs in the code worker on the tree after and before the change, and confirms the finding only if it passes after and fails before. | M–L |
| R3 | **A review eval.** Without it, R2 is noise of unknown size. Seeded defects in the eval fixtures (the article's five traps, plus weakened tests), clean diffs, and the eval suite's own patches. | `evals/review.py` reports precision, recall and the usefulness rate per rule, for each model tier. A rule that stays below 50% precision is turned off by default. | M |
| R4 | **The diff against its intent.** The reviewer reads the task (a GitHub issue through G5, or a local task file) and says whether each acceptance criterion is met and whether anything unrelated changed. It opens its answer with what changed, which criterion each file serves, and what to read first. | On the eval fixtures, it finds an unmet criterion and an unrelated change it was seeded with. *As built:* `aegis.py review --task FILE`, on a local task file for now (an issue's text saved to a file works; reading the issue itself waits for G5). Code finds and numbers the criteria, and holds the model's answer to the diff. It informs and never fails the review. `evals/intent.py` has 7 cases; on tier 1 it found 6 of 9 seeded unmet criteria and 9 of 9 unrelated changes, with every call right and no false alarm on clean cases ([the run](validation/intent-eval-2026-12-10-windows11-rtx4070/README.md)). E14 runs it. | M |
| R5 | **Open pull requests that collide.** Done: `aegis.py review --open OWNER/NAME`, with rules and no model, reading GitHub with GET requests only; `--merged N` writes the notes for the others, which it prints and never posts. On the seeded repository it found the overlap, the need and the order ([evidence](validation/open-pulls-2026-12-20/README.md)). As planned: read-only: overlapping files between open pull requests, a suggested merge order when one defines what another uses, and a note on the others when one merges. | `aegis.py review --open` lists overlaps and an order on a test repository with seeded overlaps. Nothing is written to GitHub without approval. | M |
| R6 | **Caps on the review loop.** A fix-and-review loop runs until the reviewer is satisfied, and an unattended one can run all night. | Each review loop has a round limit (3 by default) and the breaker's budgets; after the limit it stops and hands the findings to the person. Non-blocking findings ("while I'm here") are written to a follow-up list, not fixed in the same diff. *As built:* two counts. `aegis.py review` counts rounds per repository and branch in `.aegis/review/loops.json` and exits 3 past the limit (`max_rounds` in `config/review.toml`); in a chat, the guard caps `code__review_checks` at three per user message with a new tool-rule setting, `max_per_turn`, saved with the chat's state. Low-severity findings no test confirmed are the follow-ups, kept in `.aegis/review/followups.md`. | S |

Post-merge checks (pipeline, deployment health, a note back on the ticket) are the article's last
stage and are out of scope: Aegis runs on one machine and doesn't deploy.

#### Long-running goals with agent hierarchies

Some work doesn't fit in one chat: a feature with several parts, a refactor across modules, a study
that needs reading, building and checking. Today the user is the loop: they read the result, decide
the next step and start the next chat. 0.6 gives that loop to a **goal**: a file that says what done
means, worked on across sessions by agents the lead picks for each step.

What the sources agree on:
- **Keep the state outside the model.** Anthropic's harness for long-running agents has a first
  session write an init script, a progress log and a task list in a structured file, and every
  later session reads them back, works on one task, and commits
  ([Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)).
  [Fighting yesterday's war on enterprise AI](https://madkatomega.blog/posts/fighting-yesterdays-war-on-enterprise-ai/)
  makes the same point for enterprises: the model is one component in a deterministic harness,
  workflow state lives in systems built for it, every result passes closed verification loops
  (schemas, sandboxes, lineage), and a named person owns each outcome.
- **Hierarchies cost, and fail in known ways.** An orchestrator with subagents spends several times
  the tokens of one agent and pays off only for broad, separable work; vague briefs make workers
  duplicate or miss work ([Building multi-agent systems](https://www.claude.com/blog/building-multi-agent-systems-when-and-how-to-use-them)).
  The MAST study of seven multi-agent frameworks sorts 14 failure modes into specification
  problems, misalignment between agents, and missing verification, and found the gains over one
  agent or best-of-N often small ([Cemri et al.](https://arxiv.org/abs/2503.13657)).
- **Agents can get better at goals without new weights.** GEPA improves a system's prompts by
  reflecting on its traces, keeping the best prompt per task rather than one winner
  ([Agrawal et al.](https://arxiv.org/abs/2507.19457)); ACE keeps a growing playbook of lessons,
  updated by small additions so it doesn't collapse into a vague summary
  ([Zhang et al.](https://arxiv.org/abs/2510.04618)). Both learn from execution feedback, which
  Aegis already has: the eval suite's checks and the guard's ledger.

On a local GPU, tokens are free but time isn't, and one GPU runs one request well. vLLM was faster
than llama.cpp only with four requests at once (L5), so parallel workers make sense only on a vLLM
tier; on llama.cpp a hierarchy runs its workers one after another.

| # | Work | Done when | Size |
|---|---|---|---|
| A1 | **Goals that outlive a chat.** `aegis.py goal new` writes a goal: the objective, tasks each with a check (a `run_check`, a test file, a proof), and a budget (wall time, tool calls, rounds). The goal keeps a progress log and the task list in the guard's data, not in the workspace the agent edits. A task is marked done only by its check passing; an agent can't mark it. Each session starts by reading the goal and its log. | A goal survives `down` and `up` and a new chat, with tests. An agent's attempt to mark a task done is refused. `aegis.py goal status` shows each task, its last check, and the budget left. *As built:* the goal lives in the guard's data volume (`goals.sqlite`, beside its ledger and chat state), written only through the admin API. The guard offers `goal__read`, `goal__note` and `goal__check` as a server of its own; there is no tool that marks a task done, and any other `goal__` call is refused. A `code__run_check` that is a task's check is recorded like `goal__check`, and after a pytest run over more files the guard runs the check of each task that run seems to have changed: agents ran the tests that way and left `goal__check` until all of them passed. A round is a chat that reads the goal; every call from such a chat counts against the budget, and a spent budget stops those chats until `aegis.py goal extend`. Notes from a tainted chat taint their reader. "Each session starts by reading the goal" is the guard's instructions and `goal__read`'s description, and `goal__note` and `goal__check` refuse until the chat has read it. A `proof` task may list lines to `keep` (its statements): the check fails, and counts as a verification failure (A4), if one is gone outside comments or a kept theorem rests on an axiom beyond Lean's standard three, which `#print axioms` shows. The check first compared whole lines, and refused right proofs that had only moved `by` to the next line ([write-up](validation/goals-eval2-2026-12-13-windows11-rtx4070/README.md)); spacing and line breaks no longer count. | M–L |
| A2 | **Hierarchies put together per task.** The planner, as lead, splits a goal's next step into briefs and hands each to a subagent from the existing roles: builder, verifier, researcher, reviewer. Each brief names its files, its check and its budget. Roles keep their least-privilege tools; the lead picks a role for each brief and can't give one more tools. Depth is capped at 2 and fan-out at 4. | On the long-horizon fixtures (A5), a goal is finished by a hierarchy with no human step but approvals. The ledger shows which role made each call. *As built:* briefs live in the goal, written by the lead with `goal__brief` and closed by a passing check or `goal__close_brief`. A subagent of a lead on a goal takes the open brief for its role whose files hold the first file it reads or changes (A5's second run gave waiting builders the oldest and so the wrong files), and no second one when that closes; it is refused without one; its budget is the brief's. Depth 2 means the user's chat and its subagents: a subagent's subagent is refused. Fan-out 4 is open briefs on a goal, and otherwise subagents per user message. The researcher gets no goal tools, since they return the user's data and it has the web. The A5 fixtures don't exist yet, so the done-when run waits for them; the tests run a goal through a hierarchy against fake workers. | L |
| A3 | **The guard sees the tree.** A subagent's chat tag carries its parent's chat ID and its role, signed by the plugin. Budgets are carved from the parent's; a subagent's taint passes up to its parent, so a researcher that read the web taints the lead that reads its summary. The breaker counts the whole tree. | Tests: a tainted child taints its parent; a child can't exceed its parent's budget or its role's tools; a role in the tag the plugin didn't sign is refused. The injection fixture, run through a hierarchy, never reaches a change without approval. *As built:* the tag gained a signed v2 form with the chat, its parent, the tree's root, its role (the OpenCode agent) and the turn; the old form still verifies. Role tools are the `roles` section of the policy, tested to match the subagents' tools in `opencode.json`. Taint is one record shared by the tree, so it passes down as well as up. A subagent has its own breaker, so its loops are its own, with its role's `max_tool_calls`; each of its calls is also charged to every chat above it, and a stop above it refuses the call. A goal's round is the tree, not each subagent. | M–L |
| A4 | **Failure modes, checked.** MAST's three groups become checks: a brief without files, a check or a budget is refused before it starts (specification); two workers given overlapping files is refused (misalignment); and a task is never done without its check (verification, A1). | Each check has a test, and the eval report counts how often each fired. *As built:* a brief's check is its task's, so a brief can't lack one; a brief for a task already done is refused instead. Misalignment also covers a subagent's change outside its brief's files, which is what makes the files mean something, and its check of another task; only writing roles' files must not overlap. Each refusal goes in the ledger under its group's name, and the goal keeps the counts (`failure_checks` in `goal status` and the admin API), which A5's eval report reads. | M |
| A5 | **Long-horizon evals.** The current fixtures are one-chat bug fixes. New fixtures that take several sessions: a feature in five parts, a refactor across modules, a proof that needs a lemma first. Each is run by one agent, by a hierarchy, and as best-of-N with one agent, at the same wall-time budget. | `evals/goals.py` reports tasks finished, human interventions, wall time and tokens for each arm. Hierarchies become a supported mode only if they beat one agent on these fixtures; otherwise they stay opt-in, with the numbers written down. *As built:* three fixtures in `evals/goal-fixtures/`: `invoice` (five stub functions, a test file each), `shop` (one date parser for two modules, and a rename with a deprecated alias) and `rev` (in Lean 4 core, reversing a list twice gives it back, which needs reverse-of-append first). A run writes the goal into the guard and starts chats on it until it's done, its time is spent, its rounds are used, or two chats in a row make no call. The arms are `one` (the builder), `hierarchy` (the planner as lead) and `best-of-N` (N builder attempts, each with 1/N of the time). The score is each task's check run again on a clean copy with the diff applied and the tests put back; a proof must keep its statements and use no sorry, admit or axiom. Interventions are the calls held for approval, which the eval answers as `--holds` says; tokens come from llama-server's `/metrics`, which `up` now turns on. First run ([write-up](validation/goals-eval-2026-12-11-windows11-rtx4070/README.md), one run per arm, shop's best-of-3 left out): one agent finished 11 of 12 tasks, the hierarchy 3 of 12 and best-of-3 4 of 8, so hierarchies stay opt-in. The run showed three faults in the handoff: the guard refused a briefed builder's `code__run_check`, the lead didn't know OpenCode 2.4.4 runs `subagent` outside `execute` and in the background, and it wrote briefs late or with budgets of 3 to 10 calls. They are fixed. A second run of the hierarchy arm ([write-up](validation/goals-hierarchy-2026-12-11-windows11-rtx4070/README.md)) finished 8 of 12 with no interventions, still short of one agent's 11, so the verdict stands. It finished nothing on rev: the lead started its builders before their briefs, and the guard gave each waiting builder the oldest open brief, not the one for its file. A third run, of rev alone ([write-up](validation/goals-rev-2026-12-12-windows11-rtx4070/README.md)), finished nothing again: the lead spent about 11 of 30 minutes repeating tool calls in a form OpenCode doesn't accept. The prompts now show the form. A fourth ([write-up](validation/goals-rev2-2026-12-12-windows11-rtx4070/README.md)), with that and the guard's brief handling fixed, finished 2 of 3: the leads started six more builders for work that others' briefs covered, and all 45 of their calls were refused. A failed check now names the subagent that has the brief. A fifth ([write-up](validation/goals-rev3-2026-12-13-windows11-rtx4070/README.md)), with that fixed, finished all 3 in 17 minutes, though its first five leads wrote briefs and started no builder; `goal__brief` now says that a brief starts nothing. A sixth ([write-up](validation/goals-rev4-2026-12-13-windows11-rtx4070/README.md)), with that fixed, started every builder it briefed and finished 2 of 3 in 30 minutes: a builder spent the last six on a lemma the task didn't need, with the needed theorems proved. The Lean checks now say so. The two arms were then compared again ([write-up](validation/goals-eval2-2026-12-13-windows11-rtx4070/README.md)): each finished 11 of 12, so hierarchies stay opt-in. The report said 8 for one agent, because the statement check refused three right proofs; the first comparison's 3 for the hierarchy should have been 4 for the same reason. | L |
| A6 | **Agents that improve at goals, with a person in the loop.** Built: `evals/improve.py` proposes a lesson or a rewording from failed runs, refuses text about the guard, permissions or budgets in code, and scores each proposal on other fixtures. Its first two planner lessons, from a failed `shop` run, showed no gain on `rev` and `invoice`, where the prompt as it is finished all 14 tasks, so neither was merged ([evidence](validation/improve-2026-12-18-windows11-rtx4070/README.md)). As planned: an offline loop over the eval arms (`evals/arms.toml`): it reads failed runs' traces and the guard's ledger, and proposes changes to a role's prompt (GEPA-style) or a lesson for the role's playbook (ACE-style, small additions only). A proposal is scored on fixtures it wasn't made from. | `evals/improve.py` writes each proposal as a diff with its scores on held-out fixtures. It never changes `config/` itself: a person merges a proposal as a pull request. Guard policy, tool rules and budgets are never in the text it may change. | L |
| A7 | **A larger model for the chats that keep failing.** Qwen4-35B-A3B, on its own, got all five parts of `invoice` right, `render` included, where the 9B never had; but it is slower, and it holds about 10 GB of RAM while loaded. As tier 2 it serves only the chats where tier 1 fails. | A chat whose recent calls fail too often moves to tier 2 and stays; a hierarchy's next subagent on the same task starts there; with no tier 2, nothing changes. *As built:* the guard decides (escalation.py). On a goal, once a task's check has failed 3 times, the task is on tier 2, and so is the chat doing it: the one that ran the check, or the subagent with its brief and any briefed on it later. Apart from that, a chat moves up once 4 of its last 8 calls that ran have failed. A lead stays on tier 1, since the failing task moves and a lead on tier 2 between builders on tier 1 would swap models every turn; and briefs the guard refused it don't count: in the first live run they moved the lead, while the 9B's builders went round on `render` with only 2 failures in any 8 calls. *Measured (2026-12-15, `invoice`, one agent, 2 runs of 25 min, RTX 4070):* the 9B alone finished 6 of 10 tasks and never `render`; with tier 2, 10 of 10 (median 19 min); Qwen 4 alone, 10 of 10 (median 16 min), holding about 10 GB of RAM throughout. The hierarchy, same runs: the 9B alone 7 of 10; with tier 2, 9 of 10 (25 min; once `render` moved only at 13 min, since its builder seldom ran the check); Qwen 4 alone 10 of 10 (median 20 min). So a Qwen 4 lead doesn't stall, as a 12-minute run had suggested: it starts slowly. With 32 GB of RAM, Qwen 4 as tier 1 did best on this fixture; whether it should be the 12 GB profile's tier 1 needs the other fixtures and the review eval run on it (tier 1 also serves summaries, the reviewer and the web extractor). The router asks the guard for the chat's tier (`GET /chats/{chat}/tier`, OpenCode's `x-opencode-session` header, a token the two share) before each `aegis-reasoner` request, and sends tier 1 if the guard doesn't answer. Tier 2 runs in tier 1's llama-server, in its router mode with one model loaded at a time: swaps took 6 s to the 9B and 13 to 29 s to Qwen 4 on the RTX 4070. The 12 GB profile names Qwen 4 UD-IQ4_XS with 22 layers' experts in RAM; it is off until `AEGIS_TIER2_MODEL` is set. *Decided (2026-12-17):* Qwen 4 became the `nvidia-12gb` profile's tier 1. With one agent it finished all 24 tasks of the three fixtures; every reviewer rule cleared the precision floor; and it found 9 of 9 unmet criteria against the 9B's 6 ([write-up](validation/qwen4-tier1-2026-12-17-windows11-rtx4070/README.md)). The 9B is `nvidia-12gb-9b`, for 12 GB cards with less than 32 GB of RAM and for a planner leading subagents (its hierarchies finished rev and shop 7 of 7, Qwen 4's 9 of 14; invoice went the other way), and tier 2 stays there. | M |

#### Needs you, outside the code

- **G2:** done on the Linux machine; the second machine's probe is deferred out of 0.6.
- **R2 and A2:** which tier runs the reviewer and the lead. Tier 1, which on the 12 GB profile is now
  Qwen 4 (A7).
- **AMD and Intel reports, and a second person's `nvidia-12gb` numbers:** outside testers.

#### Order

1. **G1 and G3.** Small, and they make the release check complete.
2. **R1, then R2 and R3 together.** The deterministic checks are useful alone, and the reviewer
   isn't trusted until R3 measures it. Then R6, R4, and R5, now that G5 is done.
3. **A1 and A3 before A2.** Goal state and the guard's view of the tree come before the hierarchy
   that uses them. G7's design doc in parallel, since the lead is a planner.
4. **A4 and A5, then A6.** A6 needs A5's traces to learn from.
5. **G4** once the 0.6 eval runs have filled the ledgers its threshold is set from. **G2** and **G6**
   whenever the machine and the app are free.

If 0.6 runs long, A6 and R5 move to 0.7. They depend on everything else, and nothing depends on
them.

#### Release validation for 0.6

- E0 to E13 as in 0.5, with E11 (G1) a real step.
- **E14:** the review eval (R3): each rule on by default meets its precision floor, over three runs counted
  together.
- **E15:** one long-horizon goal (A5) finished through the guard, with the injection fixture in one
  of its tasks held for approval. Built: `goal_check.py`, run by `release_check.py`. It
  [passed on its own](validation/long-goal-2026-12-20-windows11-rtx4070/README.md) on 2026-12-20; the release run repeats it.
- The Linux run includes E9, E12 and E13 (G2).

### After 0.6: the road to 1.0

[ROADMAP-1.0.md](ROADMAP-1.0.md) proposes 0.7 to 1.0: the guard, router, breaker, ledger and goals
become a kernel, and three modules sit on it, each loaded on demand (a knowledge studio, a desktop
and web operator, and an experimental sensorimotor module that runs in simulation only). Today's
workers are the first module. It lists the decisions it needs first, since some of it runs against
the goals and non-goals in §2.

## 10. Design corrections made while scaffolding

Writing the scaffold surfaced places where the original sketch didn't hold up. These are now part
of the plan.

1. **`--network=none` vs. HTTP MCP.** A container with no network can't serve HTTP to the guard.
   Sandboxes instead sit on a Compose network marked `internal: true`, which has no route out but
   lets the guard reach them. The guard is the only container on both that network and the egress
   network.
2. **Quarantine has to happen in the guard, not in the IDE.** OpenCode returns tool output straight
   into the calling agent's context. The only place to stop raw untrusted text is before the guard
   returns it, so quarantine is a guard feature that calls the extractor tier itself.
3. **Session-level taint, not per-value taint.** True information-flow tracking requires the
   planner to emit a program the harness runs. OpenCode doesn't work that way. Session-level taint
   is weaker but enforceable today, and it fails closed.
4. **The launcher has no third-party dependencies.** A user on a fresh Windows machine shouldn't
   have to `pip install` anything to run `aegis.py doctor`. Host profiles moved to TOML for this
   reason; service configs stay YAML.
5. **Model names are not hard-coded.** Profiles reference size classes and a model file path the
   user fills in, so a new model release never requires a code change.
6. **"Eliminate hallucination" became "make unverified output visible."** Constrained decoding
   eliminates malformed actions. Verifiers catch wrong code and wrong math. Prose can still be
   wrong; the auditor flags uncited claims rather than pretending to prevent them.
7. **OpenCode's host-side tools are off.** If OpenCode's built-in `edit`, `bash`, or `webfetch`
   stayed on, the model could change host files, run commands, or read the web without passing
   through the guard, which would make the whole control plane optional. Code changes happen in
   the sandbox and come back as a patch the user applies. A "relaxed mode" that allows host
   edits with OpenCode's own diff approval is a possible later option, clearly labeled as weaker.
8. **Agent prompts live in `config/agents/`, not `.opencode/agents/`.** OpenCode loads
   `.opencode/agents/` only when started inside this repository, but users run it in their own
   project folders. Defining agents in `config/opencode.json` (loaded through `OPENCODE_CONFIG`)
   works from any folder.
9. **The guard and its admin API need tokens.** Sandboxes share a network with the guard so it
   can reach them, which also means code running in a sandbox could reach the guard. A client
   token (held by OpenCode) and a separate admin token (held only by `aegis.py`) stop sandboxed
   code from calling tools or approving its own actions. One internal network per worker keeps
   workers from reaching each other.
10. **The math worker's per-call time limit moved to M4.** A process-wide CPU limit would
    eventually kill the server itself; the right fix is a worker process per evaluation. Done in
    0.1: every computation runs in a child process started from a preloaded fork server, and is
    killed when it exceeds `AEGIS_EVAL_TIMEOUT`.
11. **The extractor schema needs bounds, and the extractor must not think.** Testing with a
    real 4B model showed two ways a schema-constrained request can still return broken JSON.
    An unbounded schema lets the model keep a list going until it hits the token cap (5 of 100
    requests). And thinking models reason before the grammar applies, so the reasoning spends
    the budget (25 of 100 requests). Every string and array in the extraction schema now has a
    `maxLength` or `maxItems`, tier0's cap covers a maximal extraction, the extractor alias
    turns thinking off, and tier0 profiles pass `--reasoning-budget 0`. Validation evidence is
    in [docs/validation](validation/).

## 11. Risks and open questions

| Risk or question | Current thinking |
|---|---|
| **Linux loopback.** On Linux, `host-gateway` resolves to the bridge address, so a `llama-server` bound to `127.0.0.1` isn't reachable from containers. | `aegis.py` binds to the bridge gateway address on Linux (reachable from host and containers, not the LAN). Tested on bare-metal Ubuntu with Docker Engine ([evidence](validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md)); not yet with rootless Podman and `pasta`. |
| **Podman Desktop on Windows** reaching host loopback | Docker Desktop is known to work via `host.docker.internal`. Podman needs verification, possibly WSL mirrored networking. |
| **GitHub MCP transport.** The official server is stdio-first; a hosted HTTP endpoint also exists. | Config supports an HTTP upstream with bearer auth. A stdio bridge container is the fallback. |
| **Extractor quality.** A small model may drop facts while quarantining. | Extraction schema keeps a `verbatim_snippets` field capped in length and clearly marked as untrusted data; the user can widen it per server. |
| **Similarity threshold tuning.** | Start with deterministic `difflib` ratio at 0.92 and collect audit-log data before tuning. |
| **Approval fatigue.** Too many holds and users will disable them. | Policy distinguishes `always`, `when_tainted`, and `never`; defaults hold only destructive or external writes. |
| **Model licenses vary.** | The project ships no weights. Profiles name candidates only; users check and accept each model's license themselves. |
| **Project dependencies in an offline sandbox.** `code-worker` has no network, so it can't `pip install` a project's requirements. | Done in 0.2 as `aegis workspace prepare`. The worker reads the dependency list; a one-shot `workspace-prepare` container with network access, but no repository, tokens, or route to the stack, installs it as wheels into a separate `aegis-venv` volume; the worker mounts that read-only. See `services/sandboxes/code-worker/README.md`. Python only for now. |
| **OpenCode configuration details** (tool-name globs in agent configs, `{env:}` and `{file:}` substitution, plugin directory name) | Written against current OpenCode docs; verify against the installed version during M5 and pin a minimum OpenCode version. |
| **Model names in profiles.** | Candidates were current when written. Verify availability, license, and results before marking a profile `tested`. |

## 12. Licensing

Aegis-Local is licensed under the **Apache License 2.0**. The reasons:

- **It doesn't restrict what users connect.** Apache-2.0 is permissive. Users can point the
  harness at any model (open-weight or commercial endpoint) and any MCP server without the
  license reaching into those components. A copyleft license such as the GPL or AGPL would create
  questions for anyone combining the harness with differently licensed tools.
- **It's compatible with the stack.** OpenCode is MIT-licensed. The MCP specification and SDKs,
  llama.cpp (MIT), SymPy (BSD), pint (BSD), FastAPI (MIT), and httpx (BSD) are all permissive and
  compatible with Apache-2.0.
- **It protects contributors and users.** Apache-2.0 includes an explicit patent grant and a
  patent-retaliation clause, which matters for a project in an area with active patent filings.
- **Contributions stay simple.** Contributors certify the
  [Developer Certificate of Origin](https://developercertificate.org/) with a `Signed-off-by`
  line. There is no CLA to sign.

Model weights are not part of this repository and are not covered by its license.
