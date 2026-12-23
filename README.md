# Aegis-Local

**A deterministic harness for local AI.** Aegis-Local runs open-weight language models on your
own Windows 11 or Linux PC and puts them inside a control plane they can't talk their way out of:
constrained output, an out-of-process tool firewall, loop breakers, and sandboxed verifiers for
code, math, physics, and writing.

[![CI](https://github.com/madkatomega-sys/aegis-local/actions/workflows/ci.yml/badge.svg)](https://github.com/madkatomega-sys/aegis-local/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/madkatomega-sys/aegis-local?include_prereleases)](https://github.com/madkatomega-sys/aegis-local/releases)
![Status: alpha](https://img.shields.io/badge/status-alpha-orange.svg)

> **Status: 0.6, alpha.** The router, guard proxy, sandboxes, and launcher work end to end: a
> real model on a local GPU, routed and schema-constrained, with untrusted content quarantined,
> mutating calls held for approval, loops stopped, and sandboxes cut off from the network. 0.6 is
> verified on Windows 11 and on bare-metal Ubuntu 24.04, each with a 12 GB GPU. New in 0.6:
> - **review before a pull request** (`aegis.py review`): checks without a model first, then a local
>   reviewer whose rules are measured for precision, a check of the change against its task, and a
>   list of open pull requests that collide;
> - **goals that outlive a chat** (`aegis.py goal`): tasks with checks and a budget, worked on by a
>   lead and the subagents it briefs, with the whole agent tree inside the guard;
> - **Qwen4-35B-A3B as tier 1** on the 12 GB profile, and an optional tier 2 for the work tier 1
>   keeps failing;
> - the GitHub upstream with a real read-only token, and the OpenCode desktop app with each chat's
>   Aegis status.
>
> An approval now belongs to its chat, so it outlives closing and reopening OpenCode. Aegis runs
> with OpenCode 2.x only (checked on 2.4.4).
>
> What was verified, on which hardware, is listed in the [release notes](CHANGELOG.md) and
> [docs/PLATFORMS.md](docs/PLATFORMS.md#verified-configurations). Configuration and APIs may
> change before 1.0. See the [plan](docs/PLAN.md#9-milestones-and-acceptance-criteria) for
> what's next.

---

## Why

Language models predict plausible text. That makes them useful, and it also means they:

- **follow instructions hidden in data** they were only supposed to read (prompt injection),
- **can't tell they're stuck**, so they retry the same failing step indefinitely,
- **can't verify themselves**: asking "are you sure?" gets another plausible answer, not a check.

These aren't bugs a bigger model will fix. They mirror results from the foundations of computing:
instructions and data sharing one tape, the undecidability of halting, and the limits of
self-verification. Aegis-Local's answer is architectural. Treat the model as a fast, untrusted
coprocessor, and make every decision that matters in deterministic code outside it.

## What you get

| Component | What it does | Why |
|---|---|---|
| **Native inference** (`llama-server`) | Runs models on your GPU (CUDA, ROCm, SYCL, Vulkan) with grammar-constrained output; tier 1 can run on vLLM instead, for NVIDIA GPUs | Malformed tool calls become impossible to emit; full native GPU speed on any OS |
| **Model router** (`:4000`) | OpenAI-compatible endpoint with stable aliases routed to a fast tier and a reasoning tier | Right-size the model per task; swap models without touching your IDE config |
| **MCP guard proxy** (`:4100/mcp`) | The only tool server your IDE sees. Hashes every call, trips circuit breakers on loops, labels and quarantines untrusted content, holds risky actions for your approval | Safety enforced out of process, where neither the model nor the IDE can bypass it |
| **Web sources** (off by default) | Headlines, searches and pages from a fixed list of sites, kept apart from your code and notes | Current information without opening the sandbox to the internet |
| **Sandboxed verifiers** | `code-worker` (tests, types, lint), `math-physics-mcp` (SymPy, pint, SciPy), `writing-auditor` (citation hashes; optional search by meaning and citation checks), `lean-worker` (Lean 4 proofs with Mathlib, optional) | Answers are checked by compilers, algebra systems, and source hashes rather than taken on trust |
| **OpenCode integration** | Drop-in config, least-privilege agents, and the terminal, browser or desktop app interface. A plugin shows each chat's Aegis status in the terminal and the desktop app; the browser page has none | A comfortable daily workflow with diffs, LSP, and GitHub |
| **Review** (`aegis.py review`) | Checks a change before a pull request: rule checks without a model, then a local reviewer whose rules are measured for precision, and a check of the change against its task | Catch shortcuts and unmet requirements before anyone else reads the change |
| **Goals** (`aegis.py goal`) | Tasks with checks and a budget that outlive a chat, worked on by a lead and the subagents it briefs, all inside the guard | Longer work is finished when its checks pass, not when the model says so |
| **Model helper** (`aegis.py models`) | Detects your GPU, suggests a profile, downloads its models from Hugging Face, and checks each file against a pinned SHA-256 | Get the right files for your card without hand-searching, and refuse a file that changed upstream |

```text
OpenCode ──► model-router :4000 ──► llama-server (native GPU, one per tier)
    │
    └──────► mcp-guard-proxy :4100/mcp ──► code-worker │ math-physics-mcp │ writing-auditor │ lean-worker
                                            (internal network, no internet route)
```

## Quick start

New to this? The [setup guide](docs/GUIDE.md) walks through everything from a fresh machine:
- picking a profile for your GPU and downloading its models;
- starting the stack;
- working in OpenCode's browser interface.

Requirements: Python 3.11+, Docker or Podman, a [`llama-server`](https://github.com/ggml-org/llama.cpp/releases)
build for your GPU, and [OpenCode](https://github.com/anomalyco/opencode/releases/tag/v2.4.4)
2.4.4. Platform details are in [docs/PLATFORMS.md](docs/PLATFORMS.md).

```bash
git clone --branch v0.6.0 https://github.com/madkatomega-sys/aegis-local.git
cd aegis-local
cp .env.example .env            # then set AEGIS_LLAMA_SERVER
python aegis.py models suggest  # detects your GPU and picks a profile
python aegis.py models get      # downloads its two models, checks them, and fills in .env
python aegis.py doctor
python aegis.py up --pull
python aegis.py opencode --web  # or `opencode` for the terminal interface
```

`--pull` runs the published container images, which are signed; see
[SECURITY.md](SECURITY.md#verifying-release-images) to verify them. Without it, `up` builds the
images from your checkout.

To work on a repository, copy it into the sandbox and bring the changes back as a patch:

```bash
python aegis.py workspace load ../my-project
python aegis.py workspace export      # writes exports/aegis-<time>.patch for you to review
```

When the guard holds a call, `python aegis.py pending` shows it with the reason and the
untrusted sources the session has read, and which arguments carry their text;
`python aegis.py approve <id>` lets it through once.

## Hardware profiles

Profiles in [`config/profiles/`](config/profiles/) describe which model size class goes on which
tier for a given GPU. Any model llama.cpp can load will work; profiles are starting points, not
requirements.

| Profile | Hardware |
|---|---|
| `cpu-only` | No GPU (testing, CI) |
| `nvidia-8gb`, `nvidia-12gb`, `nvidia-12gb-9b`, `nvidia-16gb`, `nvidia-24gb-plus` | GeForce RTX 30/40/50 series (`nvidia-12gb` needs 32 GB of RAM) |
| `amd-16gb`, `amd-24gb`, `amd-unified-128gb` | Radeon RX 7000/9000, Ryzen AI Max |
| `intel-arc-12gb`, `intel-arc-16gb` | Arc B580, A770 |

See [docs/MODEL-LOADOUTS.md](docs/MODEL-LOADOUTS.md) for the reasoning behind each one. Each
profile names a model for each tier from [config/models.toml](config/models.toml), every file
pinned by SHA-256, which `python aegis.py models get` downloads and checks. `nvidia-12gb` runs
Qwen4-35B-A3B on tier 1; `nvidia-12gb-9b` runs Qwen3.5-9B there, for 12 GB cards with less RAM,
with Qwen 4 as an optional tier 2.

## Repository layout

```text
aegis-local/
├── aegis.py                  Cross-platform launcher (standard library only)
├── aegis_web.py              Origin check in front of OpenCode's browser server
├── docker-compose.yml        Router, guard proxy, and sandboxes
├── .env.example              Backend, profile, and token settings
├── config/
│   ├── router.yaml           Model aliases, tiers, routing rules, token caps
│   ├── policy.yaml           Loop breaker, budgets, taint and approval rules
│   ├── modules/*.toml        Tool servers that load and unload: the workbench, Lean
│   ├── mcp-servers.yaml      The other tool servers (GitHub, web) and their trust levels
│   ├── opencode.json         Drop-in OpenCode configuration
│   ├── models.toml           Model files by repository, size and SHA-256
│   ├── agents/               planner, builder, verifier, reviewer, researcher, essayist prompts
│   └── profiles/*.toml       GPU and model loadouts
├── services/
│   ├── model-router/         OpenAI-compatible tier router (FastAPI)
│   ├── mcp-guard-proxy/      MCP gateway: breaker, taint, quarantine, approvals, audit log
│   ├── qdrant/               Vector store for the writing auditor's search by meaning
│   └── sandboxes/
│       ├── code-worker/      Git worktree, pytest, ruff, pyright
│       ├── math-physics-mcp/ SymPy, pint, SciPy
│       ├── lean-worker/      Lean 4 proof checks (optional), Mathlib if fetched
│       ├── web-reader/       Web sources from a fixed list, and the gateway they go through
│       └── writing-auditor/  Vault index and citation checks
├── .opencode/plugins/        status display, and chat tags for per-chat guard sessions
├── vault-example/            sample notes for the writing auditor
├── docs/                     Plan, threat model, platforms, model loadouts
├── evals/                    Fixtures and runners that score the agents, goals and reviewer end to end
└── tests/                    Unit tests for the control plane
```

## Documentation

- [Project plan](docs/PLAN.md): the why and how of every component, milestones, and open questions
- [Threat model](docs/THREAT-MODEL.md): what the harness defends against, and what it doesn't
- [Platform setup](docs/PLATFORMS.md): Windows 11 and Linux
- [Model loadouts](docs/MODEL-LOADOUTS.md): picking models and quantizations for your GPU
- [Evals](evals/README.md): measuring how often the agents actually fix a broken project, and how precise the reviewer is
- [Setup guide](docs/GUIDE.md): from a fresh machine to OpenCode's browser interface

## Contributing

Contributions are welcome, from bug reports to new sandboxes. Good places to start:

- **GPU profiles**: test a profile on your hardware and submit measured numbers.
- **Sandboxes**: a Rust/C++ build worker, a LaTeX checker.
- **Cross-OS testing**: Podman on Windows, rootless Podman on Linux, unusual distributions.
- **Agent definitions**: least-privilege OpenCode agents for scientific computing, auditing, and
  technical writing.

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Anyone can fork and open pull requests; to have
them merged, request contributor access through the issue template (see
[GOVERNANCE.md](GOVERNANCE.md)). Each pull request comes from its own branch, must be up to date
with `main`, and needs an approving review. Commits need a `Signed-off-by` line
([DCO](https://developercertificate.org/)); there is no CLA. Please follow the
[Code of Conduct](CODE_OF_CONDUCT.md), and report security issues privately as described in
[SECURITY.md](SECURITY.md).

## License

Copyright 2026 the Aegis-Local contributors.

Licensed under the [Apache License, Version 2.0](LICENSE). You may use, modify, and distribute
this project, including commercially, under its terms. See [NOTICE](NOTICE) for attribution.

Aegis-Local does not include model weights. Models you download are governed by their own
licenses, which you accept separately. Third-party tools the containers install (llama.cpp,
SymPy, pint, SciPy, FastAPI, and others) keep their own licenses; all are permissive and
compatible with Apache-2.0.
