# Threat model

Aegis-Local is a single-user workstation tool. This page states what it defends against, what it
doesn't, and where each defense lives. If you find a gap, please report it as described in
[SECURITY.md](../SECURITY.md).

## Assets

- The user's source code, notes, and files on the host.
- Credentials the harness holds: a GitHub token, any API keys in `.env`.
- The integrity of results the user acts on: code that claims to pass tests, math that claims to
  be correct, citations that claim to come from a source.
- The host machine and local network.

## Adversaries and failure sources

| Source | Example |
|---|---|
| Untrusted content | A GitHub issue, web page, or file in a cloned repo containing instructions aimed at the model |
| The model itself | Hallucinated APIs, wrong algebra, confident false citations, retry loops |
| Malicious or buggy tool output | A dependency's test runner printing text designed to look like a system message |
| Network neighbors | Another device on the LAN probing open ports |

Out of scope: an attacker who already has code execution on the host, compromised container
runtimes or GPU drivers, and malicious model weights designed to misbehave under specific
triggers. (The sandbox limits the damage such weights could do, but detecting them is not a goal.)

## Defenses

| Threat | Defense | Where it lives |
|---|---|---|
| Malformed or invented tool calls | Grammar/JSON-schema constrained decoding; strict argument validation | `llama-server`, router, guard |
| Prompt injection leading to an action | Session taint high-water mark; quarantine through the extractor (tier 1, no tools); approvals for mutating tools in tainted sessions; a goal's notes from a tainted chat taint the chat that reads them | Guard |
| A change that copies untrusted text, in a chat where changes are otherwise allowed | Opt-in `approval: when_carrying` on a mutating tool: in a tainted chat, the call is held only if an argument shares an 8-word run or an identifier (URL, host, e-mail, path, long number, token) with what untrusted servers returned or the extractor reported, or if that record is incomplete. Every hold, in any mode, says which arguments carry such text. It misses influence without copying, so it is never the default (Known limitations) | Guard (`fingerprint.py`) |
| A reply that repeats itself without end | The router watches each streamed reply, cuts a loop where it began and asks the model to go on or end; a tool call is passed on only once whole, so one whose arguments loop never reaches a tool | Router (`loops.py`, `streams.py`) |
| Infinite loops and retry spirals | Canonical call hashing, oscillation detection, near-duplicate failure streaks, a failure-streak limit that workspace edits don't reset, a call budget, a per-message cap on review rounds, a goal's budget of hours, calls and rounds; a stuck chat pauses until the user's next message | Guard |
| Destructive commands | Allowlisted commands, no shell, read-only root, `tmpfs` scratch, dropped capabilities, resource limits | Sandbox workers |
| A vLLM tier (optional) reaching out, or being reached | vLLM's own image, pinned by digest, in a container on a network with no route out that only the router shares; no port on the host; a user other than root, read-only root, no capabilities, and offline with usage statistics off. The model folder is mounted read-only. Checked live by `vllm_check.py` (release step E13) | `vllm-tier1`, Compose |
| Data exfiltration from sandboxes | Internal-only network with no route out | Compose networks |
| A malicious or compromised package installed for the project's tests (`workspace prepare`) | The install runs in its own container: it has network access but never sees the repository (it gets only the dependency list), holds no tokens, and shares no network with the router, guard, or workers. By default it installs wheels only, so no build script runs. Requirements must name packages on the index: no pip options, URLs, or paths. The worker mounts the result read-only. The user starts it; the agent can't | `workspace-prepare`, `prepare.py` |
| Host file damage | Repo copied into a volume; changes leave only as an exported diff the user applies | `aegis.py workspace` |
| A workspace edit turning into code execution through Git | Neither edit tool writes under `.git`, where Git reads `core.fsmonitor`, hooks, and similar settings on its next command (including the read-only tools and `workspace export`, which need no approval). `replace_in_file` refuses `.git` and anything outside the workspace after resolving symlinks; `apply_patch` relies on `git apply`, which rejects `.git` paths | `code-worker` |
| LAN exposure | All ports bound to `127.0.0.1` (or the container bridge on Linux; not yet verified on real Linux hardware, see the known limitations) | Compose, `aegis.py` |
| Wrong math or physics | Numeric and symbolic answers come from SymPy, pint, SciPy | `math-physics-mcp` |
| A proof that only looks finished | With the optional Lean worker, Lean decides. `check_theorem` writes the statement itself, so the proof can't swap it, and counts a proof only with no errors, no `sorry` and no axiom beyond Lean's standard three, read from Lean's own `#print axioms` answer at its line (text a proof prints can't pass for it) | `lean-worker` |
| Code that runs while Lean checks a file (`#eval`, macros) | It runs in the Lean worker: no network, read-only root, no capabilities, a time limit per check, and nothing mounted but Mathlib, read-only. Mathlib is fetched by a separate container (`lean-prepare`) on a network of its own, holding no tokens | `lean-worker`, Compose |
| Wrong code | Changes judged by exit codes of tests, type checks, linters | `code-worker` |
| Web content reaching the model, or the model reaching the web, uncontrolled | Off by default. A fixed source list; the model never supplies a URL; output is quarantined and taints the chat | Guard, `web-reader` |
| Private data leaving through a search or a URL | Once a chat has read code, notes or GitHub, each web call waits and shows its query. Once it has used the web, reading those waits. A GitHub search waits once the chat has read both private data and untrusted content. A page is opened by the ID or the exact address of an earlier result, and the reader fetches its own copy of that address | Guard policy (`private`, `outbound`, `isolates`) |
| A web request aimed at this machine or its network | The container that parses pages has no route out. Its gateway connects only to listed hosts on public addresses, to the address it checked, and parses nothing. Its container can't reach private ranges or the host, whatever its code does, and drops all privileges before it serves | `web-egress`, `netblock.py` |
| Untrusted text that forges chat control tokens | Quarantine breaks such text apart before and after the extractor | Guard |
| Trusted text (files, test output, tool descriptions) that forges chat control tokens | Broken apart in everything a tier is sent | Router |
| Invented citations | Quotes checked byte for byte against hashed source chunks; citations to missing chunks reported. With the optional NLI model, a cited sentence its chunk doesn't entail is flagged too (a score, measured by `evals/citations`, not a proof) | `writing-auditor` |
| The user's notes leaving through search by meaning | Optional, and off without its model. The embedding model runs inside the writing auditor (ONNX Runtime on the CPU, telemetry off) from files `aegis.py models auditor` downloaded and checked; nothing is fetched at run time. The vectors go to Qdrant, which is on the writing network only (no route out, no published port), needs an API key the launcher generates, runs as uid 10001 with a read-only root, no capabilities and telemetry off, and is pinned by digest | `writing-auditor`, `qdrant`, Compose |
| Bypass through the IDE | The guard's enforcement never depends on OpenCode, its plugins, or agent prompts. Keeping the other routes closed depends on OpenCode's config, and for MCP servers a client adds, on a plugin (next row). Every OpenCode tool that reaches the host, the web, or another agent is turned off (edit, shell, web, file reading and search, skills, delegation to OpenCode's built-in agents), and only the local models are listed; checked on OpenCode 1.19.5 and 2.3.0 by capturing the tools each agent is offered, and on 2.4.4 by listing each agent's code-mode catalog. OpenCode 2.x's code-mode `execute` tool can call OpenCode's own tools, which the permission rules don't cover; one of them, `worktree_create`, ran `git` on the host. Those tools are turned off by name. `fetch` inside code mode is the `webfetch` permission, which stays denied. Both were checked on 2.3.0 by asking the agents to reach around them ([W8](validation/opencode2-plugins-2026-11-27-windows11/README.md#what-code-mode-can-reach)) | Design rule, `config/opencode.json` |
| MCP servers the client adds | Over ACP an IDE sends its own MCP servers with each session, local commands included, and OpenCode 2.4.4 connects them as given; a project's or user's OpenCode config can add them too. Their tools would bypass the guard. `.opencode/plugins/aegis-mcp.ts` removes every MCP server but the guard before OpenCode connects, and refuses a call to another server's tool if one gets through. This depends on the plugin (see Known limitations). Checked on 2.4.4 by `evals/acp.py`: without the plugin, OpenCode started the IDE's command and the agent called the IDE's HTTP server's tool | `aegis-mcp.ts`, loaded by `aegis.py opencode` and `aegis.py acp` |
| Sandboxed code calling the guard | `/mcp` requires a client token and `/admin` a separate admin token; sandboxes hold neither | Guard, `aegis.py` |
| Workers reaching each other | One internal network per worker | Compose networks |
| Runaway computation (a pathological integral) | Each math computation runs in its own process and is killed at a wall-clock limit; container CPU, memory, and PID limits as backstop | `math-physics-mcp` |
| Overlong or truncated extractions | Extraction schema bounds every field, compiled into the decoding grammar; guard re-validates and caps fields; extractor failure denies the result | Router config, guard |
| A swapped, truncated, or corrupted model download | `aegis.py models get` downloads only the files in `config/models.toml`, over HTTPS from Hugging Face, and checks each one's size and SHA-256 against the catalog. A file that doesn't match is deleted and nothing is written to `.env`. Files already on disk are hash-checked too | `config/models.toml`, `aegis.py` |
| Other machines, or other users, reaching OpenCode's browser server | `aegis.py opencode --web` binds it to `127.0.0.1` only and requires a generated password (HTTP basic auth, user `opencode`), kept in `.aegis/tokens.env`. It refuses OpenCode 2.x, whose server it hasn't checked | `aegis.py` |
| A web page in the same browser driving OpenCode's browser server (cross-site requests, DNS rebinding, cross-site WebSockets) | OpenCode listens on a spare loopback port. The port you open is an origin-checking proxy in front of it, which refuses requests whose `Host` isn't this port on a loopback name, whose `Origin` (or, failing that, `Sec-Fetch-Site` or `Referer`) is another site, or that change state without JSON and without a same-origin `Origin`. The browser holds the password only for the proxy's port, so a page reaching OpenCode's port directly gets a 401 | `aegis_web.py`, `aegis.py` |
| A subagent that read untrusted content handing it to its lead, or a subagent spending past the user's chat | The guard sees the agent tree: one taint for the whole tree, each subagent limited to its role's tools and budget, and its calls charged to every chat above it. Parent, root and role are in the signed chat tag, so a model can't claim another role or leave its tree | `chat.py`, `app.py`, `config/policy.yaml` |
| A lead handing a subagent more than its role allows, or fanning out without limit | A brief sets only a budget, capped at the role's; tools come from the role. A subagent of a lead on a goal can't call anything without a brief for its role; a subagent starts no subagents; a lead has at most four open briefs, or four subagents per user message | `goals.py`, `app.py` |
| A subagent changing files another subagent, or no brief, gave it | Each briefed subagent may change only its brief's files (a change whose files can't be read from it is refused); two builders' briefs can't overlap | `goals.py`, `app.py` |
| A module's manifest loosening the policy | A module's rules can only name its own tools, and are refused at load if they are looser than `config/policy.yaml`'s in any state a chat can be in, go below the default approvals, or turn off taint for an untrusted server. On every call the stricter of the two decisions holds. A manifest that calls a changing tool read-only is believed | `modules.py`, `policy.py`, `tests/test_modules.py` |
| Tampered release images | Images built only by the release workflow from owner-only tags, signed with Sigstore, with SBOM and provenance | `.github/workflows/release.yml` |

## How the defenses are tested

- Every policy, breaker, and taint decision has unit tests (`tests/test_policy.py`,
  `tests/test_breaker.py`).
- `tests/test_lean.py` checks the Lean worker's verdicts with a stand-in for `lean`: a wrong proof
  fails at its line, `sorry` and new axioms don't count, and printed text can't pass for Lean's axiom
  answer. The smoke test runs the real worker on every CI build, through the guard, and checks its
  isolation like the other sandboxes'.
- `tests/test_launcher.py` checks Qdrant's isolation in the Compose file (its profile, the writing
  network only, read-only root, dropped capabilities, the key, the digest pin, user 10001) and that
  `aegis.py up` starts it only when the model is there; `tests/test_vectors.py` checks the client
  refuses to work without the key and that search falls back to keywords when the store fails.
- `tests/test_guard_app.py` drives the guard over HTTP with a fixture GitHub issue that contains
  a prompt injection, and checks that the raw text never reaches the caller, the session is
  tainted, the mutating call it asks for is held, and an approval works exactly once. It also checks
  that held calls expire when their connection closes or the guard restarts, and that a chat's
  taint, fingerprints and breaker survive a restart, an unreadable record failing closed.
- `tests/smoke/smoke.py` runs on every CI build against the real containers. Besides the
  injection and breaker checks, it confirms from inside each sandbox that the internet, the
  router, other sandboxes, and the container's own root filesystem are all unreachable or
  read-only. It also runs `workspace-prepare`: that container can't reach the router, guard, or
  worker, can't see the repository, holds no tokens, and refuses pip options. It installs a real
  wheel, which the worker can then import but not change.
- `tests/test_prepare.py` checks which requirement lines `workspace prepare` accepts: index
  packages, extras, markers, hashes; never options, URLs, or paths. It also checks how
  dependencies are read from requirements files and `pyproject.toml`, and that the compose file
  keeps the install container away from the repository, the tokens, and the stack's networks.
- `tests/test_code_worker.py` checks the edit tools against a throwaway Git repository,
  including that `replace_in_file` won't write into `.git`, outside the workspace, or through a
  symlink to either. `tests/test_policy.py` fails if any code-worker tool other than the readers
  isn't marked mutating, since the `code__*` catch-all rule is read-only.
- `tests/test_guard_app.py` also checks the chat tags: a valid tag gets its own breaker and taint,
  a tag that doesn't verify is refused, untagged calls share the connection's session, and the tag
  never reaches a worker.
- `tests/test_models.py` checks that every catalog entry is pinned (size and a full SHA-256), and
  runs downloads against a local server: a file whose hash doesn't match is deleted, nothing is
  kept from a failed download, and `.env` isn't changed.
- `tests/test_launcher.py` checks that `opencode --web` puts OpenCode behind the proxy on
  `127.0.0.1`, opens the browser on the proxy's port only, sets a password, keeps OpenCode's data
  in a private folder, and refuses OpenCode 2.x.
- `tests/test_web_proxy.py` checks each of the proxy's refusals: other hosts, other origins
  (including `null`, other ports and `https`), cross-site fetch metadata and referers, and
  non-JSON state changes without an origin. It drives the proxy against a stand-in for OpenCode:
  - the password passes through;
  - the event stream arrives as it's sent;
  - redirects point at the proxy;
  - WebSockets are tunnelled both ways, and a cross-site one is refused;
  - a refused request never reaches OpenCode;
  - nothing listens on the LAN address.
  - the status script is added only to whole, uncompressed pages, is served by the proxy itself, and
    shows messages as text.
- `docs/validation/web_check.py` checks the same refusals against the real OpenCode, and that
  OpenCode's own port answers 401 without the password.
- `evals/acp.py` drives `aegis.py acp` as an IDE would, against the real OpenCode and stack. It checks
  that an IDE's HTTP MCP server and local command are never contacted, and that a paused chat
  resumes on the user's message or answer, but not on a question the user declined or the IDE couldn't
  show. `evals/interactive.py` checks the same resumes through OpenCode's `/api` server.
- `tests/test_control.py` and `tests/test_router_app.py` check that text shaped like a control token is broken
  apart in every message and tool description a tier is sent, and that code such as `x <| y` is left alone.
- `tests/test_loops.py` checks that loops of each kind are cut where they began, that a cut reply is gone on with
  or ended, and that ordinary text, code and tool arguments aren't cut.

## Known limitations

- **Session-level taint is coarse.** Once a session reads untrusted content, every later mutating
  call in it needs approval, even calls unrelated to that content. This is intentional: it fails
  closed.
- **`when_carrying` sees copied text, not influence.** On a tool where it is set, a change in a
  tainted chat goes through unless its arguments carry untrusted text. It misses:
  1. influence without copying: a page says "delete the tests" and the model writes its own
     patch that does it (the scripted injection test's own patch goes through this way);
  2. rewording;
  3. short fragments, under 8 words and with no identifier, one per call;
  4. encoding and translation (base64 of an address is not decoded);
  5. text that left the chat and came back: untrusted text written to a file and read in a new
     chat reads as trusted.
  So it suits changes the user often asks for in tainted chats and can undo cheaply (workspace
  edits, under git); not deleting, pushing or anything outbound. It can't be the default. Planner
  programs ([design only](design/planner-programs.md)) would close the first four for calls a program
  makes.
- **vLLM runs code it compiles.** Triton and torch compile GPU kernels when vLLM starts and load
  them, so the vLLM container has one writable folder where files can be executed (`/cache`, in
  memory); `/tmp` stays `noexec`. What vLLM compiles comes from its own image, not from requests, and
  the container can reach nothing but the router. Its image is about 36 GB and isn't rebuilt from
  this repository, so its contents are vLLM's, not reviewed here.
- **The extractor is a model.** Quarantine reduces injection risk; it doesn't remove it. A
  crafted payload could still shape the extracted fields. Approvals are the backstop.
- **A page can shape its own summary.** In the [injection tests](validation/web-sources-2026-11-30-windows11/README.md), 1 of 8 new
  pages dictated it. Facts were kept, and it can't act, but it can mislead.
- **Chat control text is broken apart by shape.** The router breaks apart text shaped like a control token
  (`<|…|>`, `<|…>`, `<…|>`, `<think>`, `<tool_call>`, `[INST]` and the like) in every message and tool description,
  trusted or not, because llama-server reads it as the real token. Every special token of Qwen3, Qwen3.5 and Gemma 4
  (the catalog's families), and of Gemma 3, DeepSeek-R1 and Qwen2.5-Coder, is checked by a test, read from the model's
  own file. A model outside these with control tokens of another shape isn't covered until its tokens are added. The
  model sees such text with a space in it, so a file that contains it on purpose (notes about chat templates, say)
  can come back from an edit with that space.
- **Web lookups in a fresh chat don't wait for approval.** The guard can't see what you type, so a private detail
  you put in a research chat can end up in a query to a listed source, and a page could ask for it. Lookups are logged
  (`aegis.py web`). `approval: always` on `web__*` makes each one wait.
- **Which listed page is opened** can carry a little information to that site.
- **Whoever runs a source sees the query,** your IP address, and the contact, if you set one.
- **Approvals rely on the user reading them.** `aegis approve` shows the tool, arguments, and
  taint sources. Approving blindly defeats the gate.
- **Prose can be wrong without a citation.** The writing auditor flags unsupported claims; it
  can't make a draft true.
- **A chat's state survives a restart only with the chat plugin.** The guard saves each tagged chat's
  taint, fingerprints (as hashes) and breaker in its data volume, by the chat's signed ID, so `down`
  and `up`, or a restart of OpenCode, leave a chat as tainted or as paused as it was. A record that
  can't be read fails closed: the chat comes back with every taint mark set. What isn't kept:
  - a connection without the plugin, which starts untainted after a restart, as before;
  - the arguments of recent calls, so the near-miss rule starts afresh (the repeat, retry and
    oscillation rules don't: they see the calls' digests);
  - held calls, across a restart of the guard. At start it marks every held or approved-but-unused
    call from before it as expired, since a restart can bring another policy. Between restarts a held
    call belongs to its chat, by the chat's signed ID, so it outlives closing and reopening OpenCode;
    without the plugin it belongs to the connection, and expires when that closes. Either way it
    expires `approvals.expire_after_minutes` (a day by default) after it was held, approved or not,
    and that age is checked when the call is made.

  Chats unchanged for `sessions.keep_days` (30) are forgotten when the guard starts; deleting the
  `guard-data` volume forgets them all.
- **A session is a chat, not a whole OpenCode server, when the chat plugin is loaded.**
  - **How it works:** OpenCode keeps one MCP connection for as long as its server runs.
    `.opencode/plugins/aegis-chat.ts` (loaded by `aegis.py opencode`) tags each call with its
    root chat. The guard verifies the tag's HMAC against the client token and keeps separate
    breaker, budget, and taint state for each chat.
  - **What it gives up:** a new chat starts untainted even if an earlier chat in the same server
    read untrusted content. That matches separate `opencode run` invocations, and the chats share
    no conversation context. Sub-agents are tagged with their root chat, so delegating doesn't
    shed taint.
  - **What still carries over:** files. An agent in a tainted chat can write instructions into the
    workspace that a later chat reads (see the next item).
  - **What it doesn't depend on:** the model can't forge a tag, because it never sees the client
    token, and the guard refuses a tag that doesn't verify. Without the plugin, calls carry no
    tag and share the connection's session, as in 0.2.
  - **OpenCode 2.x:** the plugin serves both plugin APIs. Under 2.x, a fork shares its source
    chat's session, so forking doesn't shed taint. A subagent's chat has a session of its own in its
    parent's tree (A3): its tag also carries its parent, the tree's root and its role, all signed,
    and read from OpenCode's record of the session. The tree shares one taint; the subagent gets
    only its role's tools (`roles` in `config/policy.yaml`, none for a role not listed) and its own
    breaker, and each of its calls also counts against every chat above it. 2.x's code
    mode calls tools from JavaScript, but each of those calls still goes through the plugin's hook,
    and is tagged
    ([W8](validation/opencode2-plugins-2026-11-27-windows11/README.md#chat-tags)).
- **Keeping out the client's MCP servers depends on a plugin.** OpenCode 2.4.4 has no setting that
  refuses the MCP servers an IDE sends over ACP, so `aegis-mcp.ts` removes them. An IDE pointed at
  `opencode acp` directly, rather than at `aegis.py acp`, loads neither the plugin nor the Aegis
  config, and has no guard tools either; its tools are then the IDE's and OpenCode's own.
- **A pinned model file is trusted as it was when it was pinned.** The hash stops a file from
  changing under its name; it says nothing about whether the file was safe to begin with. Each
  catalog entry was taken from the model maker's repository or a well-known repackager, and
  `llama-server` parses whatever GGUF you give it (see "malicious model weights", out of scope
  above).
- **The browser interface trusts the browser to send `Origin`.** In 0.3, OpenCode's server acted
  on a "simple" cross-site POST that carried the cached password; the
  [0.3.0 validation](validation/0.3.0-windows11-rtx4070/README.md#e8-the-browser-interface) saw
  one create a session. Since then the proxy in front of it refuses such requests (see Defenses).
  The proxy relies on what current browsers send: `Origin` on every cross-site POST and WebSocket
  handshake, and `Sec-Fetch-Site` on other requests. From a browser that sent neither, a
  cross-site GET would get through. A POST, PUT, PATCH or DELETE without JSON would still be
  refused, and one with JSON needs a CORS preflight, which OpenCode doesn't grant to other origins.
  Even a request that got further would only reach the agent, whose tools all go through the
  guard. Stop the browser interface (Ctrl+C) when you're done.
- **Tokens are stored in plain text** in `.aegis/tokens.env` (mode 0600 on Linux; protected by
  the user profile's permissions on Windows). Anyone who can read your home directory can call
  the guard.
- **A change to the workspace restarts the loop checks.** After a successful `progress` call
  (a new patch or edit), the guard no longer counts earlier results against identical calls, so
  the agent can rerun the tests. An agent that keeps producing new changes is stopped by the
  failure streak (five failed runs in a row) or the call budget, not by the repeat rules.
- **The user's next message resumes a paused chat, and so does their answer to the agent's
  question.** The budget and the failure streak count from the user's latest message or answer,
  which the OpenCode chat plugin signs into its chat tag. The plugin takes a message from OpenCode
  when the user sends it, and an answer when OpenCode's question tool completes with one; a question
  that was cancelled or left unanswered doesn't count. It ignores subagents' chats, whose prompts the
  model writes. The model writes the question and its options, so a user who answers "Yes" to "Go
  on?" resumes the chat as they would by typing "go on". A plugin that OpenCode loads could still send a prompt of its own
  and resume a chat; the guard can't tell that from the user. A loop rule refuses one call and
  doesn't pause the chat, so a model can keep trying new calls until five fail or are refused in
  a row.
- **Every tool that changes the workspace needs its own policy rule.** The `code__*` catch-all
  in `config/policy.yaml` is read-only, so a new code-worker tool that writes is approval-free
  until it gets a `mutating` rule ahead of the catch-all. `tests/test_policy.py` checks this for
  the tools the worker registers today.
- **Prepared packages run inside the sandbox.** `workspace prepare` keeps the install away from
  the repository and the stack, but the packages it installs are then imported by the project's
  tests in the code worker. There they can do anything the tests can: read and change the
  workspace, with no network. Install only dependencies you would run on your own machine.
  `--allow-source-builds` also runs each package's build script, with network access, in the
  install container.
- **The code worker trusts its workspace by default.** Set the `code` server to `untrusted` in
  `config/modules/workbench.toml` when you load a repository you didn't write, so its file contents
  and test output taint the session.
- **The Linux network binding is checked from the machine itself, not from another one.** Under WSL2
  with Docker Desktop, `llama-server` listens on loopback and nothing answered on the LAN address
  ([W5](validation/linux-wsl2-2026-11-30/README.md)). On Linux with Docker Engine, `llama-server` is
  bound to the container bridge address so containers can reach it and the LAN can't. On bare-metal
  Ubuntu 24.04, in 0.5 and again for 0.6, the tiers listened on the bridge gateway and nothing
  answered on the machine's own LAN address
  ([0.6](validation/linux-baremetal-2026-12-21-ubuntu24.04-rtx4070/README.md)). A probe from a second
  machine hasn't been run, so a firewall or routing setup that differs from that machine's is
  untested. Check from another machine that ports 8080 and 8081 don't answer.

Reviewed for release 0.6.0. Changes since 0.4.0, across 0.5 and 0.6:
- approvals: a held call belongs to its signed chat, not its connection, and its age is checked when it is
  made; held calls still expire when the guard restarts;
- the agent tree (A3): a subagent's signed tag carries its parent, root and role; the tree shares one taint,
  each role gets only its listed tools, and a subagent's calls count against every chat above it;
- goals (A1, A2, A4): their state, briefs and checks live in the guard's data, not in the workspace an
  agent edits; a task is done only when its check passes, and an incomplete or overlapping brief is refused;
- review (R1 to R6): checks without a model run before any model reads a diff; the reviewer is read-only,
  each finding must point at a line, and `review --open` reads GitHub with GET requests only and posts
  nothing;
- the GitHub upstream with a real fine-grained token, read-only, and every write held for approval; GitHub
  renamed its tools, and the policy now matches the new names;
- tier 2, a larger model for chats whose calls keep failing; it gets the same tools and the same guard;
- quarantine (`aegis-extractor`) on tier 1 instead of tier 0;
- the breaker's near-miss rule also by embedding similarity, which can only refuse more calls;
- `evals/improve.py` proposes prompt changes from failed runs; it refuses text about the guard,
  permissions or budgets, and a person merges what it proposes;
- from 0.5: a chat's taint and breaker saved across restarts by its signed ID, failing closed; the opt-in
  `when_carrying` approval mode; tier 1 on vLLM, which compiles its own kernels; the Lean worker; the writing
  auditor's offline models; ACP, with the IDE's own MCP servers removed; OpenCode 2.x only, with its
  code-mode tools turned off.

Reviewed for release 0.4.0. Changes since 0.3.0:
- the origin-checking proxy in front of OpenCode's browser server, and the status script it adds to the page
  (served by the proxy, under the page's own policy, showing text only);
- web sources: a reader with no route out, a gateway to listed hosts on public addresses, and the guard's
  `private`, `outbound` and `isolates` rules;
- control text broken apart: by the guard in untrusted content, by the router in everything a tier is sent;
- the router's loop cutting, which can send a chat to the model again with a short instruction, but adds no tool
  and no content from outside the chat;
- OpenCode 2.x's code-mode tools, turned off by name.

Reviewed for release 0.3.0. Changes since 0.2.0: per-chat guard sessions (signed chat tags),
OpenCode's browser server through `aegis.py opencode --web`, and model downloads through
`aegis.py models get`. Changes from 0.1.0 to 0.2.0: the `replace_in_file` edit tool and its `.git`
and symlink protection, the OpenCode lockdown, and `workspace prepare`.
