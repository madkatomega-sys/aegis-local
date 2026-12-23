# Aegis-Local: the road to 1.0

This document takes the extension notes (a shared kernel with three swappable modules, and a
four-layer "world-model harness") and sets them against what Aegis-Local is and what 0.6 built.
It ends in phases from 0.7 to 1.0, each item with a test that says when it is done, in the same
form as [PLAN.md §9](PLAN.md#9-milestones-and-acceptance-criteria).

It is a proposal. Section 3 lists the decisions it needs from the maintainer before any of it
starts, because some of the notes run against goals and non-goals the project holds today.

## 1. The notes in one paragraph

Keep the deterministic parts, meaning the action airlock, constrained output, the stall watchdog
and the `llama-server` wrapper, as a small shared kernel. Build three modules on it that load and
unload on demand:

- **A, the real-time sensorimotor loop:** games and a PX4/Gazebo drone. It holds a short sliding
  buffer of latent states and a small JEPA predictor for model-predictive control.
- **B, the asynchronous desktop and web operator:** office documents and social media. It needs
  quarantine of untrusted web text, approval queues, credential isolation and rate limits.
- **C, the dialectical knowledge studio:** business, philosophy and politics. It runs a GraphRAG
  store, plus Proposer, Red-Team Critic and Synthesizer loops.

The world-model outline adds a four-tier memory: sensorimotor buffer, episodic strip, procedural
playbooks and a knowledge graph. It also adds a training pipeline and a split between edge and
cloud.

## 2. Assessment against the current plan

### What already exists

Most of the kernel the notes describe is what 0.1 to 0.6 built. Their names map onto ours like this:

| In the notes | In Aegis-Local today | Gap |
|---|---|---|
| Action interception airlock | The guard: every tool call is hashed, checked against policy, held for approval, or refused, and ledgered ([PLAN §4](PLAN.md#4-architecture)) | Gates MCP tool calls only. No HID, browser or flight commands yet |
| GBNF grammar enforcement | The router's `response_schema` aliases, enforced by llama.cpp's grammar sampler | None for text. A sensorimotor loop wouldn't send its ticks through it |
| Anti-stall watchdog | The breaker: repeat, retry, oscillation and near-miss rules, budgets, rounds (R6), and goal budgets (A1) | Watches calls, not time or state. Nothing fires if an agent sits still or loops on calls that each look new. "Dark cave" needs a time-to-live and a progress signal |
| Taint firewall | Taint marks, quarantine through the extractor, `when_tainted` approvals, per-value `when_carrying` (L1). A tree shares one taint (A3) | CaMeL-style planner programs (G7) are only a [design doc](design/planner-programs.md). A web operator needs them most |
| Human-in-the-loop approval queues | Approvals in the ledger, `aegis.py approve` | No rate limits per destination. No draft-before-publish flow for outbound text |
| Credential isolation | Tokens in `.aegis/tokens.env`; workers have no network; the GitHub token lives in the guard only | No vault for many secrets, and no way to use a secret without the model seeing it |
| Hierarchical subgoals, Proposer/Critic/Synthesizer | Goals (A1), the tree in the guard (A3), hierarchies with briefs (A2), failure checks (A4) | Roles are coding roles. Dialectical roles would be new prompts on the same machinery |
| Tier 2 procedural playbooks | A6: playbook lessons from failed runs, merged by a person | No store an agent reads at run time, and no provenance or taint on lessons |
| Tier 3 knowledge graph | The writing auditor: FTS5 plus Qdrant hybrid search (L3), NLI citation checks (L4), quote verification | Chunks, not entities and claims; no graph, no versions of an argument |
| Glass-box telemetry | The ledger (every call, decision, rule, taint and role), goal logs, release-check transcripts | `aegis.py trace` joins them for one run (K7). It doesn't have the model's own text |
| Swappable modules | Profiles (`AEGIS_PROFILE`), `aegis lean enable`, the web reader behind `AEGIS_WEB_ENABLED` | Enabling is a config edit and a restart. Nothing loads or unloads on demand, and nothing budgets VRAM |

**Today's stack is itself a module** (K3 made it two: the workbench, and Lean, which is optional). The code, math, Lean and writing workers, with their agents,
are a coding and proof workbench sitting on the kernel. Porting it onto the module contract
(K3 below) is the cheapest way to prove the contract before any new module depends on it.

### Where the notes fit well

- **B (operator)** is closest to what Aegis is for. Its main risks are prompt injection from web
  pages, credential theft and runaway posting. Those are the guard's job, and the parts it needs
  are extensions of parts that exist.
- **C (studio)** reuses the writing auditor, the hierarchy machinery and the citation checks. Its
  new parts are a graph store and the evals for it. It needs no new kind of actuation, so it
  carries the least risk.
- **The memory tiers 2 and 3** fit, as long as everything written to memory keeps its provenance
  and taint. That is the same rule A1 applies to goal notes. Persistent memory is how one injection
  outlives the session it arrived in, so memory poisoning becomes a headline threat in the threat
  model.

### Where the notes don't fit as written

1. **The guard can't sit in a 30 to 100 Hz loop.** It is an HTTP proxy that writes SQLite for
   every call, and a tier-1 decision takes seconds of generation (Qwen4-35B-A3B runs at about 46
   tokens a second on the reference machine), not 50 decisions a second. In module A the airlock has to gate the executive's *intents* (a waypoint, a mission
   leg, a game objective) at a low rate. The reflex loop needs a deterministic envelope inside the
   module, and for the drone the flight controller's own failsafes must stay the authority: geofence,
   altitude limit, return on low battery. The guard is defence in depth there, never the last line.
2. **A real drone is a physical-safety system.** Its safety case can't rest on a local LLM
   harness. Before 1.0, module A should be simulation only (PX4 SITL with Gazebo). Real flight
   comes after 1.0, with a separate safety case and the operator's legal responsibilities written
   down.
3. **Training is a non-goal today.** §V of the notes covers continual pretraining across domains,
   fine-tuning on SASH layouts, and distilling trajectories into adapters. PLAN §2 says "Training
   or fine-tuning models" is a non-goal, and one 12 GB GPU can't pretrain a VLA in any case. What
   can fit:
   - training the ~15M-parameter latent predictor in module A on simulator rollouts (LeWorldModel
     reports a few hours on one GPU);
   - A6's prompt and playbook improvement, which changes no weights.

   Adapter fine-tuning would be a goal change (decision D1).
4. **A private cloud node is a non-goal too.** §VI's edge/cloud split runs against goal 1 (one
   local machine) and the "multi-user or server" non-goal. A second machine on the user's own LAN
   might be acceptable. It reopens the loopback-only rule that G2 is testing now (decision D2).
5. **Hot-swapping is bounded by VRAM.** On the reference machine (RTX 4070, 12 GB) tier 1,
   Qwen4-35B-A3B, fills it, with some of its experts in system RAM. "Swapping in" a module means stopping one `llama-server` and starting
   another, plus its workers. That takes seconds to tens of seconds, not milliseconds, and the
   kernel stays resident on the CPU tier. That is fine for B and C, and for A only between
   missions, never during one.
6. **Games and social platforms carry rules of their own.** Online games forbid automation and
   anti-cheat treats it as cheating. Social platforms limit automated posting and some require
   disclosure. Before 1.0, games should be offline and single-player, run in a VM; Lumine 2's own
   README advises a dedicated machine or VM because it sends OS-level input. Posting should
   stay draft-only, against a local mock platform, until the user turns on a real account for
   one destination.
7. **"Bulletproof" isn't a claim Aegis makes.** PLAN §2 says the harness makes unauthorized actions
   impossible to *execute* and unverified output *visible*. It doesn't say models stop being wrong.
   1.0 should keep that wording and back each guarantee with a test, as now.

Some claims in the notes are unmeasured here, and a few are unverified anywhere. Each is used
below only as something to measure, not something to rely on:
- "a harness raises completion by about 20 points";
- Lumine 2's results;
- the speed of LeWorldModel's planning;
- INTACT's and SADL's results (search-free control, collapse prevention), as their papers and
  repositories report them;
- the gains reported for training-only auxiliary heads on JEPA world models (inverse dynamics,
  depth, a Fourier head), read here from abstracts only.

A December 2026 post claiming JEPA is "completely solved" had no paper, code or weights behind it
when this was written. Nothing here depends on it.

The sources found for them are at the end.

## 3. Decisions needed before 0.7

D4 is decided (23 December 2026), as recommended: goals 3 and 4 in PLAN §2 now cover every module. The others
are still open.

| | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Training | Keep the non-goal / allow small models trained locally (the latent predictor) / allow adapter fine-tuning | Allow only module A's predictor, trained on simulator data, before 1.0. Revisit adapters after |
| D2 | A second machine | Loopback only / the user's LAN with mutual TLS / any network | Loopback only for 1.0. A LAN design doc in 0.9 if B or C need more memory |
| D3 | Module A's scope for 1.0 | Ship it / ship it as experimental, simulation only / leave it out of 1.0 | Experimental and simulation only; real flight after 1.0 |
| D4 (decided) | Goals 3 and 4 in PLAN §2 | Keep "coding, math, physics, writing" / widen to modules | Widen: the kernel's guarantees, plus each module's verifiers |
| D5 | Real accounts in module B | Never before 1.0 / one opt-in destination with drafts only / full autonomy | One opt-in destination, every post held as a draft |
| D6 | Module A's predictor | LeWorldModel-style JEPA / a plain baseline / both | Both, as A5m's arms, plus a JEPA with a training-only inverse-dynamics head. A JEPA is adopted only if it beats the baseline on fixed missions |
| D7 | Module A's game suite | One game (A4m) only / the full six-genre suite in 0.9 / A4m's game in 0.9, the suite growing as a study | A4m's game for 0.9. The suite (A6m, A7m) grows one genre at a time; only cycles 0 and 1 count towards 1.0 |

## 4. The shape at 1.0

```text
                 ┌──────────────────────── kernel (always resident) ────────────────────────┐
 OpenCode ──MCP──► guard: policy, taint, quarantine, approvals, breaker+watchdog, tree, goals │
 (or another     │ router: aliases, grammar/schema, tiers        ledger + trace   vault (K4)  │
  MCP client)    │ module manager (K1): manifests, VRAM budget, load / unload               │
                 └───────┬─────────────────────┬──────────────────────┬────────────────────┘
                         │ MCP (typed JSON)     │ MCP                  │ MCP: intents only (≤ a few Hz)
                 ┌───────▼───────┐     ┌────────▼────────┐    ┌────────▼───────────────────────┐
                 │ W: workbench  │     │ C: studio       │    │ A: sensorimotor (experimental) │
                 │ code, math,   │     │ graph + vectors │    │ own process and loop, envelope │
                 │ Lean, writing │     │ dialectic roles │    │ SITL / VM; ring buffer, JEPA   │
                 └───────────────┘     └─────────────────┘    └────────────────────────────────┘
                                       ┌─────────────────┐
                                       │ B: operator     │  browser in a container, documents
                                       │ (MCP)           │  by library, desktop only in a VM
                                       └─────────────────┘
```

- **The module contract:** a module is a manifest. It names:
  - its workers (containers on the internal network);
  - its tool namespace;
  - a policy fragment scoped to that namespace;
  - its agent roles and prompts;
  - its model loadout and VRAM need;
  - its evals.

  Modules talk to the kernel only through MCP and the router's OpenAI API, both typed JSON on local
  sockets, as the notes ask. A module can add rules for its own tools. It can't loosen a kernel
  rule or another module's rules.
- **Module A's two loops:** a fast inner loop (perception, buffer, predictor, controller) stays
  inside the module, behind a deterministic envelope. It reports to the kernel as events: stalls,
  envelope trips, prediction-error spikes, mission results. The guard sees the executive's
  intents as tool calls, like any other.
- **Memory:** tiers 0 and 1 are module A's, kept in its own process. Tier 2 (playbooks) and
  tier 3 (the graph) are kernel services. Each has provenance, taint and versions on every entry,
  and the guard gates every write.

## 5. Phases

IDs: **K** kernel, **W** workbench, **C** studio, **B** operator, **A** sensorimotor, **E** release
validation. Sizes as in PLAN: S, M, L.

### 0.6: released

0.6.0 shipped A5 and A6, the G items and R5 ([validation](validation/0.6.0-windows11-rtx4070/README.md)).
Three of these matter for what follows:
- G7, the CaMeL design doc, is the basis for B's handling of web content.
- A5's long-horizon fixtures are the model for every module's evals.
- A6's playbooks become tier 2 (K8).

### 0.7: the kernel and the module contract

K1, K2, K3 and K6 are built: [design/modules.md](design/modules.md). So is K7: [design/trace.md](design/trace.md). K3's release checks, E0 to E15, run with 0.7's.

| ID | Work | Done when | Size |
|---|---|---|---|
| K1 | **Module manager.** `aegis.py module list / load / unload / status`. A manifest per module, and a VRAM budget per profile, measured rather than assumed. Loading starts the module's workers and its `llama-server` and registers its tools with the guard. Unloading drains calls in flight and stops them. | A module loads and unloads without restarting the guard or router. A load that would exceed the profile's VRAM is refused with the numbers. Swap time on the reference machine is measured and written down | L |
| K2 | **Policy fragments.** A module's policy file may only match its own namespace. The kernel merges fragments after its own rules, and keeps the stricter of two decisions. | A fragment that matches another namespace, loosens a kernel rule, or turns off taint for its own untrusted tools is refused at load, with tests. The merged policy is printed by `aegis.py policy show` | M |
| K3 | **The workbench as a module.** Today's code, math, Lean and writing stack moves onto the manifest format, unchanged in behaviour. | The full suite and E0–E15 pass with the workbench loaded as a module. Unloading it leaves the guard with no code tools | M |
| K4 | **A credential vault.** Secrets live in the kernel. A tool's argument may name a secret (`{secret:mastodon-test}`), and the guard substitutes it after its decision and before the call leaves. The model, the ledger and the workspace only ever see the name. | Tests: a secret never appears in a model request, a ledger row, an approval, or a worker's logs. A tainted chat can't name a secret its module didn't declare | M |
| K5 | **Watchdog: time to live and progress.** Each goal and brief gets a time to live and a progress signal: a check that changed state, or a module's own signal. A tree that goes past its time to live with no progress is interrupted and told to re-plan, and then paused if it happens again. | The "dark cave" test passes on both kinds of agent. A text agent that only reads, and an A-module stub whose state stops changing, are both interrupted within their time to live, and nothing that makes progress is | M |
| K6 | **A versioned kernel API and a conformance suite.** The guard's admin API, the chat tag, the module manifest and the event format each carry a version, and each has a contract test a module can run on its own. | `aegis.py module check <manifest>` runs the conformance suite. Every module in the repository passes it in CI | M |
| K7 | **One trace per run.** A JSONL export that joins ledger rows, breaker trips, taint marks, approvals, goal events and module events, keyed by tree and turn. | `aegis.py trace <goal or chat>` writes it. A test rebuilds a hierarchy run's decisions from the trace alone | S–M |
| K8 | **Tier 2: playbooks an agent reads.** A6's accepted lessons go into a store an agent queries by context. Each lesson carries its source run, who accepted it and its taint, and agents can't write to it. | A lesson from a tainted run is shown as untrusted. Only `aegis.py` writes lessons, through a person. An eval arm with the playbook is compared against one without | M |
| E16 | **Release check: modules.** Load, unload and reload each module, and run its smoke test after each. | Part of `release_check.py`; the swap times are in the report | S |

### 0.8: the dialectical knowledge studio (module C)

| ID | Work | Done when | Size |
|---|---|---|---|
| C1 | **A versioned claim graph.** A `knowledge` worker holds a graph (claims, entities, sources, and edges for supports, attacks and depends-on) in SQLite beside Qdrant vectors. Nodes are never overwritten: a revision is a new version linked to the old. Every node carries provenance and taint. | Tests: a revision keeps its history. A node from untrusted input stays marked through every derivation. A claim with no source can't be stored as "supported" | L |
| C2 | **Ingestion with provenance.** Sources come from the vault and from web reads through quarantine. Claims are extracted under a schema, and each extracted claim cites a span that the existing quote check verifies. | On a fixture corpus, extracted claims' cited spans verify. An injected instruction in a source becomes a tainted node, never an instruction | M |
| C3 | **Dialectical roles on the hierarchy.** Proposer, red-team critic and synthesizer are roles with briefs (A2), working on a goal (A1). Each round logs the arguments that survived, the assumptions that failed and the questions left open, as new graph versions. | A round can't delete a premise, only add a version. The A4 failure checks apply to the new roles. The synthesizer's output cites graph nodes, and the citations verify | M |
| C4 | **A studio loadout.** With W and A unloaded, the profile spends the GPU on one larger or longer-context model, from the MODEL-LOADOUTS candidates for the user's hardware. | The loadout is measured on the reference machine (context, tokens a second, VRAM) and documented as tested or not | S–M |
| C5 | **Studio evals.** Three scores: multi-hop questions over a fixture corpus; the critic finding planted flaws (a false premise, a circular argument, a misquoted source); and the share of claims whose provenance holds up. | `evals/studio.py` reports each, with baselines from the plain essayist. Floors are set from the first runs and enforced in E17 | M |
| E17 | **Release check: studio.** | The C5 floors hold on the reference machine | S |

### 0.9: the desktop and web operator (module B)

| ID | Work | Done when | Size |
|---|---|---|---|
| B1 | **A browser worker.** Playwright in a container with its own profile, never the user's browser. Egress is allowlisted per goal. Page text and the accessibility tree go through quarantine; screenshots are for the user, not the model. | The web injection fixtures, extended to pages, forms and hidden text, never reach a held action without approval. Navigation off the allowlist is refused | L |
| B2 | **Documents by library.** Word, Excel and PowerPoint files are read and written with libraries inside the sandbox, not through a GUI. Changes are diffed and exported like code patches. | Round-trip tests on fixture files. A document from an untrusted source taints the session that reads it | M |
| B3 | **A desktop only inside a VM.** GUI automation, with the accessibility tree first and pixels second, runs only against a disposable VM. Its HID input goes to the VM, never the host. | The worker can't find or reach the host's desktop, with a test. The VM is reset between goals | L |
| B4 | **Outbound gates.** Every post, message or send is a draft until the user approves it. Rate limits apply per destination and per day. PII is redacted in drafts. Each destination is turned on by the user, one at a time. | Tests: no outbound call happens without an approval naming the exact text. The rate limiter refuses past its limit. Redaction catches the fixture PII set. Real posting is off by default | M |
| B5 | **Planner programs (G7, built).** For B's highest-risk flows the privileged planner writes the program from the user's request alone, and untrusted page content can only fill values. | The `when_carrying` misses listed in G7's doc are closed for B's flows, with tests | L |
| B6 | **A mock social platform and operator evals.** A local server that behaves like a social site, for posting, replies, DMs and rate-limit responses. Evals run on it with injected replies. | `evals/operator.py` reports tasks done, approvals asked, injections that reached a draft (target: none reach a send), and the rate-limit refusals that fired | M |
| K9 | **The LAN question (D2).** A design doc only, if B or C needs a second machine. | The doc says what it would take (mutual TLS, a second guard or not) and what it would cost the threat model | S |
| E18 | **Release check: operator.** | B1's and B6's injection numbers hold, and B4's gates are tested live against the mock platform | S |

### 0.9 alongside B: the sensorimotor module (A), experimental and simulation only

| ID | Work | Done when | Size |
|---|---|---|---|
| A1m | **Module skeleton and event socket.** A process with its own loop, a typed event stream to the kernel, and MCP tools for intents only: mission legs, waypoints, game objectives. | The guard sees each intent as a tool call, and the ledger records it. No tick passes through the guard. The conformance suite (K6) passes | M |
| A2m | **A deterministic envelope.** For the drone: geofence, altitude, speed, and return on low battery, checked by the module before each setpoint, with PX4's own failsafe parameters set to the same or tighter values. For games: allowed keys, window focus checked, and a kill switch. | Tests drive setpoints outside the envelope and none reach PX4. A test turns the module's check off, and PX4's failsafe still holds the vehicle | M |
| A3m | **PX4 SITL and Gazebo in containers.** Scripted missions with wind and obstacles, run headless in CI; observed runs show Gazebo's window. | Five fixture missions run from `aegis.py module load sensorimotor` with no manual step; their logs go to the trace | M–L |
| A4m | **One offline game in a VM.** A single-player open-source game, in its own window. Capture of that window at 5–10 Hz goes into the module's ring buffer. | A fixture save with a "dark" scene (static frames) trips K5's watchdog within its time to live and forces a re-plan | M |
| A5m | **The latent predictor, as a study.** A LeWorldModel-sized JEPA trained on SITL rollouts, used for short-horizon MPC, compared with a baseline (straight-line planning with the envelope). Three arms, collapse checks on every run, and latent surprise logged; see the notes below. | A written result: planning latency, mission success and envelope trips for each arm, over at least five seeds, with each run's collapse check. A JEPA arm is kept only if it beats the baseline (D6) | L |
| A6m | **A game suite, one genre at a time (D7).** Six genres, two candidate games each, all open source, offline and single-player, in A4m's VM with networking off. Games are official downloads, used unchanged and never redistributed; Aegis uses only the interfaces each one ships. Every scored run plays in the game's own window, watched live, and leaves its video, its trace with the model's full reasoning, and a manifest of its scaffolding config. Each game is its own challenge, with a card in [design/game-suite.md](design/game-suite.md). The list is below. | The first game of each genre runs from one command in the VM, in its own window, with the observer panel beside it. Its seeds replay exactly, or, for a game without replay, the spread over 20 runs is measured. The random and scripted arms are scored on five seeds each | L |
| A7m | **Testing cycles and reports.** Every approach runs as an arm on the same games, seeds, time budget and envelope, against hypotheses H0 to H4 below. Each cycle's plan (suite, seeds, arms) is committed before it runs, and each ends at a gate. | Cycles 0 and 1 have run on every game in the suite, every run with its manifest and K7 trace, with a report in `docs/results/`: the scorecard, raw per-episode CSV, replays of the best and worst episodes, and a verdict on H0, H2 and H4. Null and negative results are published the same way | M |

Notes on A5m, from the 2026 JEPA work (sources at the end):

- **Arms.** (1) The baseline. (2) LeWorldModel as published, with SIGReg as its only
  anti-collapse term. (3) The same model plus a training-only inverse-dynamics head that must pick
  each transition's action out of the batch (Action-NCE). SITL logs every action, so it needs no
  extra labels, and the head is dropped at inference, so planning cost is unchanged. SIGReg stops
  collapse but is reported to leave latents that miss physical properties in fast dynamics, and
  its fixed Gaussian geometry to hold back a multi-object task; arm 3 tests whether that matters
  for a drone in wind. A depth or Fourier auxiliary head is a later arm, only if arm 3 helps.
- **Collapse checks.** Collapse leaves the loss near zero, and effective rank alone can look high
  when every scene maps to the same vector plus noise. Each run logs effective rank *and* the mean
  pairwise distance between embeddings of different scenes, and a run whose distances fall
  toward zero is marked collapsed rather than averaged in. SADL reports baseline collapse in half
  of ten seeds, so one seed proves nothing.
- **Planner cost.** The first planner is the usual sampling search (CEM). If its latency breaks
  the control loop's budget, an INTACT-style learned goal-to-action operator with a small
  verification set is the candidate to try next. Its proposals still pass A2m's envelope like any
  other setpoint, and it is judged against the same baseline.
- **Latent surprise.** Log the distance between predicted and observed embeddings at each step. It
  is not wired to anything in 1.0; the result says whether it separates normal flight from
  injected faults well enough to become a second signal for K5's watchdog after 1.0.
- **Code taken from outside.** Only from the authors' own repositories, pinned to a commit, never
  from mirrors. A pin of SADL must come after its December 2026 fix for batch-norm leakage in the
  projector.

Notes on A6m and A7m:

- **The suite.** Checked on 18 December 2026; one card per game in [design/game-suite.md](design/game-suite.md):

  | Genre | Candidates | How the agent connects | Decision tempo |
  |---|---|---|---|
  | Reflex | Neverball; Chromium B.S.U. (statistical only: no seed or replay) | Screen capture and keys | 10s of ms |
  | Driving | SuperTuxKart (via pystk2-gymnasium); TORCS; Speed Dreams in reserve | pystk2-gymnasium's state API; a TORCS robot plugin and results-only races | ~100 ms |
  | Flight | JSBSim alone, stepped from Python; FlightGear on JSBSim for the screenshot arms; PX4 SITL from A3m stays the anchor | JSBSim's Python module; FlightGear's property interface; MAVLink | 100 ms to 1 s |
  | Walking | Luanti; small Godot scenes of our own, with known ground truth | Lua mods or built-in telemetry | ~1 s |
  | Puzzle | Pingus; Enigma (continuous marble physics, faster than the others) | Screen capture and mouse | 1 to 10 s |
  | Branching dialogue | inkle's *The Intercept*, its ink script only; short ink stories of our own, with every ending known; Ren'Py's *The Question* as a smoke test | Text and choices from the ink runtime; screen text for Ren'Py | Turn-based |

  Games that step on command let a run slow time to half or quarter speed, which is how H4 is
  tested.
- **Ground rules.** Each game is the official release or a distribution package, installed when the
  VM image builds, used unchanged and never redistributed. Aegis reads the screen, sends input, or
  uses an API, plugin or mod interface the game documents (TORCS robots, Luanti mods); patches,
  such as TORCS's SCR server, are out. Every game is free to download for this use; licences are
  listed on each card. Levels are split into a tuning set and a held-out set before cycle 1, and
  only the held-out set is scored. Games without exact replay are scored over at least 20 runs.
- **Watching and recording.** Set out in full in the design notes:
  - Every scored run plays in the game's own window, with an observer panel beside it, never over
    it. The panel shows the streaming reasoning, the intents, the tempo state, envelope trips and
    the watchdog. Headless modes are for debugging only.
  - Each arm runs in one tempo mode: real time, slowed, or pause to think. In pause to think,
    stepped games wait, and real-time games are paused with their own pause key, so the pause
    shows. Each pause is logged with its reason.
  - The observer can pause, take over or press the kill switch. A run with a takeover is scored
    apart.
  - Every model call keeps its prompt, its reasoning (`reasoning_content`), its answer, its parsed
    intent and its timings in the run's K7 trace, stamped with the game's clock and frame.
  - A run manifest freezes the scaffolding config: arm, model and hash, server flags, router tier,
    prompts and playbooks with hashes, intent schema, envelope, game version, level, seed, tempo,
    capture settings, harness commit and hardware. A run without one doesn't count.
- **Hypotheses.** Each is written so a result can refute it.
  - H0: scripted controllers match every learned approach. If it holds, the scripted controller
    ships.
  - H1: in reflex, driving and flight games, a JEPA predictor in the fast loop beats the LLM alone.
  - H2: in puzzle and dialogue games, the LLM alone matches or beats any world-model arm.
  - H3: LLM intents over JEPA reflexes beat either alone on long walking, flight and driving
    missions.
  - H4: latency, not judgment, limits the LLM; its scores rise steeply when the game is slowed.
- **Arms.** Random (R), scripted per game (S), the LLM alone on state as text and on screenshots
  (if the local tier takes images; candidate models in [the suite's notes](design/game-suite.md#models-for-the-screenshot-arms)),
  the LLM setting goals for S, the three JEPA arms of A5m
  (J, J with the inverse-dynamics head, and J with an INTACT-style planner), the LLM setting goals
  for the best J arm, and a person playing the same seeds as a reference. J arms train only on
  recorded play within D1. An arm that loses to S on every game of a genre for two cycles is
  dropped from that genre, and the report says so.
- **Cycles and their gates.**
  0. The harness: games, telemetry, replays, scoring, envelopes; R and S only. Gate: one command
     per game, exact replay of seeds.
  1. Baselines and the LLM alone, with the tempo sweep. Gate: the first report; verdicts on H0, H2
     and H4.
  2. World models: reproduce LeWorldModel on its own published task first, then train J arms on the
     reflex, driving, flight and walking games. Gate: reproduction in range, collapse checks pass.
  3. Faster planning, hybrids and ablations. Gate: verdicts on H1 and H3.
  4. The drone, which is A5m. Gate: D6 decided.
  5. The open cycle, every release: new ideas enter as arms, and new local model tiers rerun 1 to 4
     on the frozen suite.
- **The scorecard,** the same for every arm and game: success rate with a 95% interval over at
  least five seeds; score normalised between random and human; decision latency (median and 95th
  percentile); late actions counted apart from wrong ones; envelope trips; GPU memory, wall time,
  training hours and LLM tokens per decision; pauses (count and total time) and interventions;
  and, for J arms, A5m's collapse and surprise measures.
- **New ideas.** Each failed episode is tagged with its first cause: perception, prediction,
  planning, latency, goal or envelope. The counts per genre choose which idea to try next. Each idea
  gets a one-page card first: its hypothesis, the arm it adds, its cost, and the result that would
  retire it. Candidates so far:
  - the LLM writes a controller program per game, tested in simulation, that runs at full speed;
  - the world model's surprise wakes the LLM to re-plan;
  - the world model checks a few LLM-proposed plans before one runs;
  - recorded LLM decisions are distilled into a small fast policy;
  - the controller acts on the predicted next frame to hide latency;
  - per-game playbooks from failed runs (A6, tier 2).

Real hardware is not in 1.0. It needs its own safety case: tethered tests, a hardware kill switch,
and the user's local rules for flying.

### 1.0: release

| ID | Work | Done when | Size |
|---|---|---|---|
| R1.0a | **Kernel API v1 frozen.** | Manifests, the chat tag, the event format and the admin API are at v1. A change after this needs a new version and keeps the old one working for a release | S |
| R1.0b | **The threat model per module.** | THREAT-MODEL.md has a section for each module. Every row names its test | M |
| R1.0c | **Validation on reference hardware**, Windows 11 and bare-metal Linux. | E0–E18 pass on both, with swap times and each module's eval numbers in the report. A stays marked experimental | M |
| R1.0d | **Guide and examples.** | A user can load each module, run its example goal and read its trace from the guide alone | M |

## 6. Not before 1.0

- Pretraining or fine-tuning the executive model, and distilling trajectories into adapters
  (decision D1).
- A cloud or second-machine node (decision D2).
- Flight on real hardware, online games, and autonomous posting on real accounts.
- Tier 1's KV-cache "episodic strip". It is an optimisation for module A's executive and waits
  until A5m shows the executive is the bottleneck.

## 7. Risks

| Risk | Current thinking |
|---|---|
| Swap time makes modules feel heavy | Measure it in K1. Keep tier 0 and the kernel resident on the CPU. Offer "pinned" modules for users with more VRAM |
| Memory poisoning through tiers 2 and 3 | Provenance and taint on every entry. Writes to tier 2 only through a person. Graph nodes from untrusted input stay marked |
| The operator's injection surface is far larger than GitHub issues | B5 (planner programs) before real accounts. Drafts only. An allowlist per goal |
| A local executive is too weak for long-horizon game or flight missions | A is experimental. Lumine 2 reports a 10B agent built on Qwen3.5-9B, the reference tier-1 model before 0.6, but it was trained for play. Aegis's executive, now Qwen4-35B-A3B, isn't, so A5m and A4m measure what an untrained executive can do |
| Scope: three modules on a one-maintainer project | One module a release. A can slip past 1.0 without blocking it (D3) |
| Scope: eleven games on top of the drone | One game per genre first, the second only once the first gives clean results. Only cycles 0 and 1 count towards 1.0 (D7) |
| The local LLM is too slow for anything but turn-based games | That is H4's question, and a slow result is still published. It points at distillation and generated controllers |

## Sources

- Lumine 2: [README](https://raw.githubusercontent.com/LumineResearch/Lumine2/main/README.md);
  the original Lumine is [arXiv 2511.08892](https://arxiv.org/abs/2511.08892). Reported results
  differ between secondary sources and were not checked here.
- LeJEPA and SIGReg: [arXiv 2511.08544](https://arxiv.org/abs/2511.08544). LeWorldModel:
  [arXiv 2603.19312](https://arxiv.org/abs/2603.19312).
- What SIGReg leaves out, behind A5m's arm 3 (abstracts only):
  - "physical representation laziness" in LeWorldModel, with a Fourier auxiliary head,
    [arXiv 2609.04264](https://arxiv.org/abs/2609.04264);
  - a contrastive inverse-dynamics head that matches SIGReg on average and reports 80% vs 58% on a
    multi-object scene task, [arXiv 2608.17542](https://arxiv.org/abs/2608.17542),
    [code](https://github.com/jackboyla/action-contrastive-jepa);
  - depth supervision on an 18M-parameter model trained on real outdoor robot video,
    [arXiv 2607.16314](https://arxiv.org/abs/2607.16314).
- INTACT, search-free goal-conditioned control: [arXiv 2607.26056](https://arxiv.org/abs/2607.26056),
  [code](https://github.com/zju3dv/INTACT-JEPA). SADL, the collapse diagnosis and fix:
  [arXiv 2611.21596](https://arxiv.org/abs/2611.21596), [code](https://github.com/zju3dv/SADL).
  Their numbers differ between the papers, the READMEs and press coverage, and were not checked
  here.
- The game suite's interfaces (A6m):
  [pystk2-gymnasium](https://github.com/bpiwowar/pystk2-gymnasium) for SuperTuxKart,
  [JSBSim](https://github.com/JSBSim-Team/jsbsim), [Luanti's licensing](https://docs.luanti.org/for-creators/licensing/),
  [ink](https://github.com/inkle/ink) and [The Intercept](https://github.com/inkle/the-intercept).
  Licences (A6m), read on 18 December 2026: each project's own LICENSE, COPYING or README; the
  [TORCS licences page](https://torcs.sourceforge.net/licenses/); [Ren'Py's licence](https://www.renpy.org/doc/html/license.html);
  and Debian's copyright files for Chromium B.S.U., Neverball, SuperTuxKart, TORCS and FlightGear
  (`metadata.ftp-master.debian.org/changelogs/main/<letter>/<package>/stable_copyright`).
- Real-time game benchmarks behind H4: [Orak](https://arxiv.org/abs/2506.03610),
  [GameDojo](https://arxiv.org/abs/2611.30771) and [LiveWorldBench](https://arxiv.org/abs/2612.08593),
  read at abstract level.
- The December 2026 "solved JEPA" claim and its status: a community tracker,
  [hhxpoint/solved-jepa](https://github.com/hhxpoint/solved-jepa).
- MAST, the failure taxonomy behind A4: [arXiv 2503.13657](https://arxiv.org/abs/2503.13657).
- CaMeL, behind G7 and B5: [arXiv 2503.18813](https://arxiv.org/abs/2503.18813).
- The "about 20 points from a harness" figure: no source found; to be measured on Aegis's own
  evals rather than cited.
