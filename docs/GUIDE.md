# Setup guide: from a fresh machine to OpenCode's browser interface

This guide takes you from nothing to working on your own repository in OpenCode's browser
interface, with local models doing the work and the Aegis guard between the agent and your code.
Plan for an hour, most of it downloads.

By the end you'll have:

- two local models running on your machine (no cloud account needed);
- the Aegis stack in containers: the model router, the guard, and the sandboxed workers;
- OpenCode's browser interface on `http://127.0.0.1:4096`, using only those models, with every
  file change going through the guard into a sandboxed copy of your repository.

The steps are the same on Windows 11 and Linux. Where they differ, both are shown.
[PLATFORMS.md](PLATFORMS.md) has more detail on each platform.

## 1. Check your machine

You need:
- 32 GB of RAM is comfortable; 16 GB works with the smaller profiles.
- About 30 GB of free disk for the container images and two model files.
- A GPU is optional (there is a CPU-only profile), but a coding agent is much faster with one.

Once you have Python and the repository ([sections 2](#2-install-the-prerequisites) and
[3](#3-get-aegis-local)), Aegis can do this step for you:

```bash
python aegis.py models suggest
```

It reads the GPU (through `nvidia-smi`, the Windows registry, or `/sys` and `lspci` on Linux) and
the system RAM, then names a profile and the two model files that go with it. Check what it found
against the table below; if it can't read your GPU's memory, it says so and suggests `cpu-only`.

To find your GPU and its memory by hand:

| | Windows | Linux |
|---|---|---|
| NVIDIA | `nvidia-smi --query-gpu=name,memory.total --format=csv` | the same |
| AMD, Intel, any | Task Manager > Performance > GPU: the name, and "Dedicated GPU memory" | `lspci \| grep -i -e vga -e 3d`; then `rocm-smi` (AMD) or your vendor's tool for memory |

Then pick the profile in `config/profiles/` that matches (`python aegis.py profiles` lists them):

| Your GPU | Profile | Backend |
|---|---|---|
| NVIDIA with 8 GB | `nvidia-8gb` | CUDA |
| NVIDIA with 12 GB (RTX 3060 12 GB, 4070, 5070) and 32 GB of RAM, one agent at a time | `nvidia-12gb` | CUDA |
| NVIDIA with 12 GB, for a planner leading subagents, or with less RAM | `nvidia-12gb-9b` | CUDA |
| NVIDIA with 16 GB | `nvidia-16gb` | CUDA |
| NVIDIA with 24 GB or more | `nvidia-24gb-plus` | CUDA |
| AMD with 16 GB / 24 GB | `amd-16gb` / `amd-24gb` | HIP (ROCm) or Vulkan |
| AMD unified-memory APU (Ryzen AI Max) | `amd-unified-128gb` | Vulkan or ROCm |
| Intel Arc 12 GB / 16 GB | `intel-arc-12gb` / `intel-arc-16gb` | SYCL or Vulkan |
| No usable GPU | `cpu-only` | CPU |

Four profiles have measured results so far, all on one RTX 4070 machine:

| Profile | Fixed in the eval suite | Tier 1 speed | Evidence |
|---|---|---|---|
| `nvidia-12gb` | not run yet; 24 of 24 long-horizon tasks with one agent | about 45 tokens/s | [Qwen 4](validation/qwen4-tier1-2026-12-17-windows11-rtx4070/README.md) |
| `nvidia-12gb-9b` | 14/15 | about 51 tokens/s | [12 GB](validation/12gb-tier1-2026-11-17-windows11-rtx4070/README.md) |
| `nvidia-8gb` | 17/18 | about 49 tokens/s; the tiers take about 6.1 GB of GPU memory | [8 GB and CPU](validation/8gb-and-cpu-2026-11-27-windows11-rtx4070/README.md) |
| `cpu-only` | 12/12, about four times slower per run | about 4 tokens/s | [8 GB and CPU](validation/8gb-and-cpu-2026-11-27-windows11-rtx4070/README.md) |

The 8 GB numbers come from a 12 GB card; on a real 8 GB card, the desktop gets about 1.9 GB, so
close heavy programs. The other profiles are reasoned starting points: they should work, but
nobody has reported numbers yet. All stay `tested = false` until a second person reproduces them.

## 2. Install the prerequisites

| What | Windows 11 | Linux |
|---|---|---|
| Python 3.11+ | python.org, or `winget install Python.Python.3.12` | your distribution's package |
| Git | Git for Windows | your distribution's package |
| Containers | Docker Desktop (WSL2 backend) | Docker Engine, or Podman |
| llama.cpp | a release build for your backend (below) | a release build, a package, or a source build |
| OpenCode 2.4.4 | the release asset for your OS (below) | the same |

**llama.cpp.** From the [llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases), take
the build for your profile's backend: CUDA (also the matching `cudart` archive), HIP/ROCm, SYCL,
Vulkan, or CPU. Unpack it anywhere. On Windows, put the CUDA runtime's files beside `llama-server`;
on Linux, put their folder on `LD_LIBRARY_PATH`. Without them llama-server runs on the CPU;
`python aegis.py doctor` warns when it lists no GPU. Aegis was validated with build b12361; the 12 GB
profile's Qwen 4 needs b13150 or later, which `doctor` checks.

**OpenCode.** Use **2.4.4**. That is the version the Aegis config, plugins and launcher were
checked with. Aegis no longer supports OpenCode 1.x, and the launcher refuses it. 2.x isn't on npm
(`npm install -g opencode-ai` still installs 1.x). Download the asset for your OS from the
[v2.4.4 release](https://github.com/anomalyco/opencode/releases/tag/v2.4.4), check it against the
release's `SHA256SUMS`, unpack it, and put the folder holding `opencode` (or `opencode.exe`) on your
`PATH`. Check it:

```bash
opencode --version
```

It should print `opencode v2.4.4`.

## 3. Get Aegis-Local

```bash
git clone --branch v0.6.0 https://github.com/madkatomega-sys/aegis-local.git
cd aegis-local
cp .env.example .env
```

On Windows PowerShell, the last line is `Copy-Item .env.example .env`.

This guide is for release 0.6.0. It adds review before a pull request (`aegis.py review`), goals that
outlive a chat (`aegis.py goal`), Qwen4-35B-A3B as the 12 GB profile's tier 1 with an optional tier 2,
the GitHub upstream with a real token, and the desktop app's status display. Approvals now belong to
their chat.

In `.env`, set your profile and where llama-server is:

```text
AEGIS_PROFILE=nvidia-12gb
AEGIS_LLAMA_SERVER=C:\tools\llama.cpp\llama-server.exe     # Windows
AEGIS_LLAMA_SERVER=/home/you/llama.cpp/llama-server        # Linux
```

## 4. Gather the models

Each profile runs two models:
- **Tier 0**, small, often on the CPU: it writes chat titles, which it can do while tier 1 is busy.
- **Tier 1**, the reasoner: the model the agents actually think with. It also turns untrusted content
  (issues, web pages, unfamiliar files) into structured data for the guard: tier 0 did that until it was
  measured following the injections it should have reported ([measured](validation/tier0-eval-2026-12-17-windows11-rtx4070/README.md)).

### The quick way

```bash
python aegis.py models get
```

For your profile (from `.env`, or the suggested one; `--profile` picks another), this:
1. shows the two files, their size and license, and where they come from;
2. checks there is room on the disk, and asks before downloading anything;
3. downloads from Hugging Face into `models/` in the checkout (ignored by Git; `--dir` puts them
   elsewhere), resuming a download that was cut off;
4. checks each file's SHA-256 against [config/models.toml](../config/models.toml), and deletes a file
   that doesn't match;
5. writes `AEGIS_PROFILE`, `AEGIS_TIER0_MODEL` and `AEGIS_TIER1_MODEL` into `.env`.

Files already there are hash-checked, not downloaded again. `--tier0` and `--tier1` swap in another
model from the catalog (`python aegis.py models list` shows them all, and which were measured).
`--only tier0` (or `tier1`) fetches and sets just that tier's file. `--max-gb N` refuses, before
downloading anything, if the files still missing add up to more than `N` GB.
`python aegis.py models verify` re-checks the files `.env` points at, and the auditor's model if
there is one.

**Optional: search your notes by meaning.** `python aegis.py models auditor` downloads a small
embedding model (133 MB) for the writing auditor, checked the same way, into `models/auditor/`.
With it there, `python aegis.py up` also starts Qdrant on the writing sandbox's network, and the
auditor's `search` finds notes that say the same thing in other words. Without it, search is by
keywords only, as before. Delete `models/auditor/embeddings` to turn it off again.

**Optional: check that citations say what they cite.** `python aegis.py models auditor --use nli`
downloads a small NLI model (293 MB) into `models/auditor/nli`. With it there, after the next
`python aegis.py up`, the auditor's `audit_draft` also flags cited sentences their chunk doesn't
support. It is a score, so read what it flags rather than trusting it blindly; delete the folder to
turn it off.

**Optional: check proofs with Lean 4.** `python aegis.py lean enable` turns on the Lean module (its
worker's image is about 4.5 GB), from the next `python aegis.py up`. The verifier agent then checks a
mathematical claim by proving it in Lean: `lean__check_theorem` says `proved` only if Lean accepts
the proof with no `sorry` and no extra axiom, and points at the line and column where a proof fails.
`python aegis.py lean mathlib` adds Mathlib (about 7.3 GB on disk), fetched by a separate container;
the worker itself has no network. With Mathlib, the worker can use up to 8 GB of memory. `python aegis.py lean status` shows what it has.

To have Lean only for a while, `python aegis.py module load lean` starts it without restarting anything, and
`module unload lean` stops it ([modules](design/modules.md)). The first load needs `--build`. Open a new chat to
see its tools. The code, math and writing tools are a module too, `workbench`, which `up` loads:
`python aegis.py module unload workbench` takes them away until you load it again or run `down`.

`config/models.toml` pins every file by repository, name, size and SHA-256, so a file that changes
upstream is refused rather than run. Read each model's license before you use it; all the files
in the catalog today are Apache-2.0, except the auditor's embedding
model, which is MIT.

### By hand

Open your profile's file in `config/profiles/`. `size_class` and `quant` under `[tiers.tier0]` and
`[tiers.tier1]` say what to get, `candidates` names models that fit, and `download` is the catalog
entry `models get` would use. [MODEL-LOADOUTS.md](MODEL-LOADOUTS.md) explains the choices.

For each tier:

1. **Find a GGUF build** of a candidate on [Hugging Face](https://huggingface.co): search for the
   model name plus "GGUF". Prefer the model maker's own repository; otherwise use a well-known
   repackager.
2. **Pick the file** with the profile's quantization in its name, for example `Q6_K` or `Q4_K_M`.
3. **Check the license** on the base model's page, and note the file's SHA-256: Hugging Face shows
   it on the file's page.
4. **Download it** to a folder outside the repository (model files never belong in Git), and check
   the hash:

   ```bash
   sha256sum Qwen3.5-9B-Q6_K.gguf                    # Linux
   Get-FileHash Qwen3.5-9B-Q6_K.gguf -Algorithm SHA256   # Windows PowerShell
   ```

5. **Point `.env` at the files:**

   ```text
   AEGIS_TIER0_MODEL=C:\models\Qwen3-4B-Q4_K_M.gguf
   AEGIS_TIER1_MODEL=C:\models\Qwen3.5-9B-Q6_K.gguf
   ```

**What the 12 GB profiles were measured with**, on an RTX 4070:

| Profile, tier | File | From | SHA-256 | License |
|---|---|---|---|---|
| `nvidia-12gb`, 1 | `Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf` (20.5 GB) and `-00002-of-00002.gguf` (11.5 GB), in one folder | `unsloth/Qwen4-35B-A3B-GGUF`, folder `UD-IQ4_XS` | `9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832` and `419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4` | Apache-2.0 |
| `nvidia-12gb-9b`, 1 | `Qwen3.5-9B-Q6_K.gguf` (7.36 GB) | `lmstudio-community/Qwen3.5-9B-GGUF` | `b2ccc477f0a2449de299bef560b63e498cae94a2f3a3bae13df01168d77773e6` | Apache-2.0 |
| both, 0 | `Qwen3-4B-Q4_K_M.gguf` (2.50 GB) | `Qwen/Qwen3-4B-GGUF` | `7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5` | Apache-2.0 |

Qwen 4 comes in two files: put both in one folder and point `AEGIS_TIER1_MODEL` at the first;
llama-server loads the second from beside it. `models get` does this for you.

Qwen 4 is a mixture of experts: 35B parameters, of which 3.8B work on each token. The profile keeps
the experts of 22 of its 40 layers in system RAM, about 10 GB, so it needs 32 GB of RAM; with less,
use `nvidia-12gb-9b` (`models suggest` picks it, and `doctor` says so). Against the 9B, with one agent
it finished all 24 tasks of the long-horizon fixtures, and as the reviewer every rule cleared the
precision floor ([measured](validation/qwen4-tier1-2026-12-17-windows11-rtx4070/README.md)). It is
slower: about 45 tokens a second against the 9B's 51, about 500 on prompts against 860 or more, and a
review takes about 7 seconds against 3.6.

**One agent or a hierarchy.** Qwen 4 is the better model for one agent working through a goal. For a
planner leading subagents (a hierarchy), use `nvidia-12gb-9b`: there the planner and its builders run
on the 9B, and a task that keeps failing its check moves to Qwen 4 as tier 2. The builders take turns
on one GPU slot, so a slower model slows every one of them, and a Qwen 4 lead took 5 to 11 minutes to
plan. On `rev` and `shop` the 9B's hierarchy finished 7 of 7 tasks (one run, 30 minutes); Qwen 4's
finished 9 of 14 (two runs, 25 minutes). `invoice` went the other way: Qwen 4's hierarchy finished
10 of 10, the 9B's 7 of 10, or 9 of 10 with Qwen 4 as tier 2. The runs differ in count and length, so take this as a lean, not a rule.

The 9B on tier 1 fixed 14 of 15 eval runs, against 10 of 19 with a 4B on tier 1. If your GPU has
less memory than the profile assumes, use a smaller quantization (for example `Q4_K_M`) before you
drop to a smaller model.

### Tier 1 on vLLM (NVIDIA, optional)

A profile can run tier 1 on [vLLM](https://docs.vllm.ai) instead of llama-server:
`backend = "vllm"` under `[tiers.tier1]`, as in `config/profiles/nvidia-12gb-vllm.toml`. Tier 0
stays on llama-server. vLLM serves several requests at once faster than llama-server, at the cost
of a large image and a slower start.

- **What it needs:** an NVIDIA GPU that Docker can use (`docker info` lists an `nvidia` runtime;
  Docker Desktop on Windows has it), about 36 GB of disk for vLLM's image, and a model in
  safetensors form, not GGUF.
- **The model:** `python aegis.py models get --profile nvidia-12gb-vllm --only tier1` downloads the
  catalog's folder into `models/<id>/`, checks every file's SHA-256, and points
  `AEGIS_TIER1_MODEL` at the folder. It also sets `AEGIS_PROFILE`; set it back to switch profiles.
- **Starting it:** `up` starts tier 1 in the `vllm-tier1` container, which has no route out and no
  port on the host; only the router reaches it. The first start takes a few minutes while vLLM
  loads the model and compiles for your GPU. `docker compose logs vllm-tier1` shows its progress.
  Switching back to a llama-server profile stops the container first, to free the GPU.
- **On a 12 GB card** the profile runs the 4B: no Qwen3.5-9B vLLM build fits with room for its
  cache. There, llama-server with the same 4B was faster for one person, and the eval results
  were the same ([measured](validation/vllm-2026-12-07-windows11-rtx4070/README.md)). vLLM pays off with several requests at once, and on
  larger cards.

### When the model keeps failing: tier 2 (optional)

A profile can name a larger model as tier 2, for the chats where tier 1 fails too often.
`nvidia-12gb-9b` names Qwen4-35B-A3B, the model `nvidia-12gb` now runs as tier 1. In one trial on an RTX 4070, it got all five parts of the `invoice` eval
right on its own, `render` included, which the 9B never did. But it runs at about 40 tokens a second
against the 9B's 50, and it thinks for longer, so it isn't the right model for every step.

- **Which model each chat starts on:** a builder working alone (the one-agent way, `--agent builder`)
  starts on tier 2: with one agent, Qwen 4 finished every task of all three long-horizon fixtures
  (30 of 30), sooner than the 9B moving up after three failed checks. A planner, and the subagents it
  starts, begin on tier 1: a Qwen 4 lead took 5 to 11 minutes to plan, and builders sharing its one
  GPU slot finished fewer tasks than 9B builders did. Titles, extraction, web pages and review stay
  on tier 1 or tier 0, where the 9B reads long prompts 2 to 7 times faster.
  `escalation.solo` in `config/policy.yaml` lists the roles that start on tier 2 when alone; an empty
  list starts every chat on tier 1. The guard learns a chat's role from its first tool call, so a
  chat's very first reply comes from tier 1.
- **How a chat moves up:** on a goal, once a task's check has failed 3 times, the task moves to
  tier 2, and so does the chat doing its work: its next requests go to tier 2, for the rest of the
  chat. Apart from that, a chat moves up once 4 of its last 8 calls that ran have failed. The model
  is told in the result of the call that tipped it. Calls the guard refused don't count.
  `escalation` in `config/policy.yaml` sets the numbers.
- **In a hierarchy:** the subagent with the task's brief moves up with the task, and so does every
  subagent briefed on it later. `goal__read` shows the task with `"tier": "tier2"`. The lead stays on
  tier 1: the task that failed moves, and a lead on tier 2 between builders on tier 1 would swap the
  models at every turn.
- **Or Qwen 4 as tier 1,** which is what `nvidia-12gb` does now: with 32 GB of RAM it did as well or
  better (below, and on all three fixtures), at the cost of about 10 GB of RAM held throughout. Tier 2
  keeps that RAM free until a task needs it, and the 9B reviews about twice as fast.

  | `invoice`, 2 runs of 25 min, RTX 4070 | One agent | Hierarchy |
  |---|---|---|
  | 9B only | 6 of 10 tasks | 7 of 10 |
  | 9B, with Qwen 4 as tier 2 | 10 of 10, median 19 min | 9 of 10, 25 min |
  | Qwen 4 only | 10 of 10, median 16 min | 10 of 10, median 20 min |
- **On one GPU:** tier 2 runs in tier 1's llama-server, which holds one model at a time and swaps
  them as requests ask for each (llama-server's router mode). On the RTX 4070, swapping to the 9B
  took about 6 seconds, and to Qwen 4 13 to 29 seconds. Qwen 4 keeps the experts of 22 of its 40
  layers in system RAM, so it needs 32 GB of RAM, and llama.cpp b13150 or later.
- **Turning it on:** download the two files of `UD-IQ4_XS` from
  [unsloth/Qwen4-35B-A3B-GGUF](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) (32.0 GB in all) into
  one folder, set `AEGIS_TIER2_MODEL` in `.env` to the first file, and run `python aegis.py up`.
  `models get` doesn't download tier 2 yet. Leave `AEGIS_TIER2_MODEL` empty and nothing changes:
  no chat moves, and tier 1 runs as before.
- **What decides it:** the router asks the guard which tier each request's chat is on, using
  OpenCode's `x-opencode-session` header and a token only the two share. If the guard doesn't
  answer, the request goes to tier 1. `aegis-reasoner` and `aegis-summary` follow their chat,
  so a chat on tier 2 is summarized there too: on tier 1, each summary swapped the models twice, about
  30 to 40 seconds, and the 9B's summaries left out what Qwen 4 had read, so it read the files again.
  Titles, extraction and review stay where they were.

## 5. Start the stack

```bash
python aegis.py doctor
python aegis.py up
python aegis.py status
```

- **`doctor`** checks Python, the container runtime, llama-server, the profile, and the model
  files. Fix anything it marks before going on.
- **`up`** starts both llama-server tiers and the containers.
  - **On a release tag:** `up --pull` uses that release's published, signed images (see
    [SECURITY.md](../SECURITY.md) to verify them).
  - **Without `--pull`,** it builds the images from your checkout, which takes several minutes the
    first time. Always do this on `main`: `--pull` would run the last release's images, which may
    not match `main`'s config and plugins.
- **`status`** should show both tiers healthy, the router, and the guard.

The first start takes a few minutes while the models load.

## 6. Load your repository into the sandbox

The agent never touches your checkout. It works on a copy in a container volume, and its changes
come back as a patch you review.

```bash
python aegis.py workspace load ../my-project
python aegis.py workspace prepare
```

- **`load`** copies your repository's **committed** HEAD. Commit or stash your work first; it
  doesn't copy uncommitted changes.
- **`prepare`** is only needed if your tests import packages. It installs what `requirements*.txt`
  and `pyproject.toml` declare, as wheels only. See
  [the code worker's README](../services/sandboxes/code-worker/README.md#project-dependencies-workspace-prepare)
  for what it accepts and why.

## 7. Open OpenCode's browser interface

```bash
python aegis.py opencode --web ../my-project
```

It prints the address and a password:

```text
OpenCode opencode v2.4.4 browser interface: http://127.0.0.1:4096/
sign in with "Use password": server address http://127.0.0.1:4096, password ...
```

Your browser opens at that address (`--no-browser` leaves it closed). On OpenCode's sign-in page,
choose **Use password**, and enter the address and password the launcher printed. The page
remembers both. The server listens only on `127.0.0.1`, and the password keeps other programs on
your machine out. Stop it with Ctrl+C. `--port` picks another port.

The address you open is an origin check in front of OpenCode, which itself listens on a spare
port (the launcher prints which). The check refuses requests that other web pages in your
browser could send there. Always use the address the launcher prints, not OpenCode's own port.

The **+** button starts a chat in the folder you gave the launcher. The page's **Automations** list
stays empty: the Aegis config turns automations off, and the server refuses to create one.

**Aegis status in the browser.** The browser interface has no status display. In OpenCode 2.4.4 a
plugin shows things only through a part that runs in a client: a terminal part, or a window part
for the desktop app. The browser page carries the code that runs window parts, but it gets them
from the desktop app, so in a browser it never loads one
([evidence](validation/desktop-status-2026-12-18-windows11-rtx4070/README.md)). Under OpenCode 1.x,
the launcher's proxy added a script of its own to the page. A 2.x page signs its own requests in,
so such a script could only ask for status with the password the page keeps, and Aegis doesn't
read it. Use the desktop app or the terminal interface, which both show status, or the commands:
`python aegis.py status` shows a chat's budget, untrusted-content flag and breaker, and
`python aegis.py pending` the calls waiting for approval.

What the command sets up for you:
- OpenCode uses the Aegis config: only the local models, and only the agents below. Its own file,
  shell, and web tools are off, so every action goes through the guard.
- The Aegis plugins are loaded. One tags each tool call with its chat, so each chat gets its own
  breaker, call budget, and untrusted-content flag in the guard.
- A private OpenCode data folder under `.aegis/opencode-web`, separate from any other OpenCode
  setup on the machine.

**Working in it.** Pick the agent in the box under the prompt:

| Agent | Can do |
|---|---|
| Planner (default) | Read the sandbox and run checks; plans, can't change files |
| Builder | Change files in the sandbox, run tests, linters and type checks |
| Essayist | Write prose with checked citations from your notes vault |
| Researcher | Look things up in the listed web sources, if you turned them on (below) |

**Long chats.** When a chat nears what the model holds, OpenCode replaces its older part with a summary and
goes on. A summary can lose details, so put what must not be lost in a file, or start a new chat for a new task. Each
model takes one request at a time: with two chats open, the second waits.

**Replies that repeat.** The router watches each reply for repetition. If one starts to loop, it's cut where it began and
the model is asked to go on, then to end, and if that fails the reply ends with a note. If your message names a length
("another 2000 words"), it's asked to go on up to six times while it is well short of that. When you only ask for more ("keep going"), repeating
an earlier reply counts too. A few words appear late, because text that
might be a repeat is held until it isn't. `docker compose logs model-router` shows each one. To change or turn it off, see
`loops` in `config/router.yaml`, then run `up`. It can't undo a loop that is already in a chat: start a new one.

**Replies that lean on one phrase.** A long reply can come back to the same phrase, or start sentence
after sentence the same way, too far apart to be a loop. Then nothing is cut: the reply pauses at the
end of a sentence, for a moment, while the model is asked to go on in other words. It happens at most
twice a reply, and never in code, lists, thinking or tool calls.

**Web sources (off by default).** Set `AEGIS_WEB_ENABLED=true` in `.env` and run `python aegis.py up`. The
researcher can then use about 250 news, reference, research and software sources in
[config/web-sources.toml](../config/web-sources.toml), and nothing else. Edit that list to add or remove sites, and
run `up` again; the notes at its top say how. Lookups run without asking; `python aegis.py web` shows what was looked up. Use a chat of its own for
research, and put nothing private in it: queries go to the sources. Once a chat has used the web, reading your code or
notes in it waits for approval, and once it has read them, so does each lookup. To approve every lookup instead, set
`approval: always` on `web__*` in `config/policy.yaml`. Many news sites are listed only, because they refuse AI
crawlers: you get titles and links, and open them yourself. [How it was tested](validation/web-sources-2026-11-30-windows11/README.md).

A typical task: ask the Planner what's wrong, then switch to the Builder and ask it to fix it and
show the tests pass. When you're happy, export the change and apply it yourself:

```bash
python aegis.py workspace export
git -C ../my-project apply ../aegis-local/exports/aegis-<time>.patch
```

**Before a pull request, check the change.** `python aegis.py review` checks the sandbox's changes
against rules a reviewer would apply, without a model: more than 250 changed lines of code (with a
suggested split), deleted assertions, newly skipped tests, lowered coverage thresholds, removed
security scans, new lint or type-check suppressions, and credentials. It exits 1 when anything must
be fixed. The same checks run on your own checkout, before you push:

```bash
python aegis.py review
python aegis.py review --repo ../my-project --base main
```

When nothing blocks, a reviewer model reads the change next (tier 1, through the router). It
looks for what the rules can't see: logic that duplicates an existing helper, errors swallowed or
hidden behind a default, inputs the change doesn't handle, needless abstraction, and tests changed
to fit the code. Code, not the model, decides what you see: a finding that doesn't point at a line
the diff shows is dropped. Where a finding claims behaviour ("fails on an empty list"), a second
call writes a test for it, which runs in the code worker, never on your machine. The finding is
**confirmed** only if the test passes on the change and fails without it, and only a confirmed
finding fails the review; the rest are for you to judge.

```bash
python aegis.py review --checks-only      # the rules alone, no model
python aegis.py review --no-tests         # the reviewer, without testing its claims
```

A repository can raise the cap, exclude paths and turn rules on or off in `.aegis-review.toml` at
its root (`max_changed_lines`, `exclude`, `disable`, `enable`), and add its own rules in a
`REVIEW.md`, which the reviewer reports as `house-rule`. The credential check can't be turned off or
excluded. Which reviewer rules are on by default, and how often each is right, is in
[`config/review.toml`](../config/review.toml), measured by `evals/review.py`. The agents can run the
checks with `code__review_checks`, and the planner can hand a change to the `reviewer` subagent.

**The change against its task.** With `--task`, the reviewer also reads what the change was for: a
Markdown file, such as an issue's text, whose acceptance criteria are listed under a heading like
`## Acceptance criteria` or `Done when:`, or as checkboxes. Its answer opens with what changed, what
to read first, and which criteria each file serves; then it says whether each criterion is met, and
lists changed lines no criterion needs. Code holds the answer to the diff and the task: a criterion it
skips is "unclear", and a file it says serves none is reported as unrelated. This part never fails
the review; it tells you where to look.

```bash
python aegis.py review --repo ../my-project --base main --task issue-42.md
```

**Open pull requests that collide.** With `--open`, the command compares a GitHub repository's open pull
requests with each other instead: which change the same files, and the same lines; which defines a function or
constant another uses; and an order to merge them in. `--merged 12` adds what to tell the others once number 12
merges. It only reads GitHub and posts nothing; a note is yours to send. Rules decide all of it, so no model
runs, and the stack needn't be up. A private repository needs a `GITHUB_PAT` that can read it
([GitHub](#github-optional)); a public one works without. Names are matched by spelling, so take the order as a
suggestion.

```bash
python aegis.py review --open owner/name
python aegis.py review --open owner/name --merged 12
```

**Review loops stop.** A fix-and-review loop could run all night, so each change gets three reviews.
`aegis.py review` counts them per repository and branch (or for the sandbox), outside the repository;
the fourth runs the checks but not the model, and exits with code 3: the change and its open
findings go to a person. `--new-loop` starts the count afresh, and `max_rounds` in
`config/review.toml` (or `--max-rounds`) changes the limit. In a chat, the guard allows
`code__review_checks` three times per message you send (`max_per_turn` in `config/policy.yaml`).

Low-severity findings are follow-ups: worth doing, but not in this change. They are listed apart, don't
fail the review, and are kept in `.aegis/review/followups.md`, once each. A low finding a test
confirmed stays a finding.

**Subagents in the guard.** When the planner hands work to the `reviewer` or `verifier`, the guard
sees the subagent as a child of the chat that started it. The plugin signs the child's place in the
tree and its role (the agent it runs as), read from OpenCode's own record of the session, so a model
can't claim another. The guard then:
- gives the subagent only its role's tools, from the `roles` section of `config/policy.yaml` (keep it
  in step with the subagents' tools in `config/opencode.json`; a test checks that they match). A
  subagent whose role isn't listed there gets no tools;
- gives it its own breaker, with the role's `max_tool_calls`, and counts each of its calls against
  every chat above it as well, so the tree can't spend more than the chat the user is in;
- shares one taint across the tree: a subagent that read a GitHub issue taints the lead that reads
  its report, and a lead that read one taints the subagents it starts.

`aegis.py status` lists each subagent's chat with its role and parent, and the guard's ledger
records the role that made each call.

A subagent starts no subagents of its own, and a chat starts at most four for each of your messages.
The planner may start any of the four roles; the builder and the researcher are still agents you can
pick yourself, too.

**A hierarchy on a goal.** Ask the planner to work on a goal (see the next item) and it leads: for each
step it writes a brief with `goal__brief`, naming the role, the task (whose check is the brief's
check), the files, a budget of tool calls and what to do, and then starts a subagent of that role.
A brief starts nothing: until the planner's `subagent` call shows in the chat, no subagent is at work,
whatever it says. If it stops there, tell it to start them.

The guard holds the brief, not the subagent's prompt:
- a subagent of a lead on a goal can't make a call until it has taken a brief for its role. It
  takes the one whose files hold the first file it reads or changes, or none, so name a brief's files
  in the subagent's prompt. A call that names no file takes a brief only if a single one is free;
- a subagent has one brief. When that closes, it can't take another: start a new subagent;
- when a task's check fails while a builder's brief for it is open, `goal__check` tells the lead which
  subagent has that brief, and whether it can still make calls. A subagent with no brief is told to stop;
- only the subagents of the chat that wrote a brief can take it, so `goal__read` shows a chat only its
  own open briefs;
- its budget is the brief's, which can't be more than its role's, and its tools are its role's;
- it may check only its own brief's task;
- at most four briefs are open at once. A brief closes when `goal__check` passes its task, or when the
  lead closes it with `goal__close_brief`. The task's tests passing in `code__run_check` marks the task
  done but leaves the brief open, since its builder may have more to write.

`aegis.py goal status` shows every open brief, whichever chat wrote it.

The guard also checks for the three ways multi-agent work commonly fails (the MAST groups), refuses
the call, and counts each time one fires on the goal (`aegis.py goal status` shows the counts):
- **Specification:** a brief without files or a budget, a brief for a task already done, a brief from
  a subagent, or a subagent with no brief.
- **Misalignment:** a second writing subagent (a builder) given files that overlap an open writing
  brief, a subagent changing a file outside its brief's files (or a change whose files can't be
  told, such as resetting the workspace), or a subagent checking a task that isn't its brief's.
- **Verification:** any attempt to mark a task done other than its check passing, and a proof that
  passes by proving something else: one that dropped or changed a statement its task keeps, or rests
  on an axiom beyond Lean's three standard ones (a new `axiom`, or `native_decide`).

Changes still wait for your approval wherever the policy says so, and a researcher's lookup taints the whole tree, so after one the builders' changes
wait for you too.

**Goals that outlive a chat.** For work longer than one chat, write a goal: an objective, tasks each
with a check, and a budget ([an example](examples/goal.toml)). The guard keeps it in its own data, not
in the workspace, so it survives `down`, `up` and every new chat, and nothing the agent edits changes
it.

```bash
python aegis.py goal new docs/examples/goal.toml   # prints its ID, such as g-1a2b3c
python aegis.py goal status g-1a2b3c                # tasks, their last checks, budget left, the log
python aegis.py goal extend g-1a2b3c --hours 4      # or --tool-calls, --rounds
python aegis.py goal list
python aegis.py trace g-1a2b3c                      # the whole run as one JSONL file (design/trace.md)
```

Then ask in a new chat: "Work on goal g-1a2b3c." The agent reads it with `goal__read`, which shows
the progress log earlier chats left, adds to the log with `goal__note`, and runs a task's check with
`goal__check`. A task is done only when its check passes; there is no other way to mark it, and a
check that fails later reopens it. Running the task's test file, or its whole folder, with
`code__run_check` counts too: the guard then records the task's check itself. Each chat that reads
the goal is a round, and every tool call it makes counts against the goal's budget; when the hours,
calls or rounds are spent, the guard stops those chats until you extend it. A `proof` task should
list the lines it must `keep`: its theorems' statements, copied from the file. The check fails if
any of them is gone or changed (comments, spacing and line breaks don't count, and a proof may start
anywhere after the `:=`), and Lean is asked which axioms each kept theorem rests on, so a proof
can't pass by proving an easier statement, or by assuming what it was asked to prove. With those
lines the guard can also tell the agent when its theorems are proved and only one the task doesn't
need still fails, and to delete that one. A note written by a chat that had read untrusted content
marks the chat that reads it as having read untrusted content too.

**If something is held for approval.** When a chat has read untrusted content (GitHub, if you've
enabled it), the guard holds its next change and the agent tells you. Decide from a terminal:

```bash
python aegis.py pending
python aegis.py approve <id>
python aegis.py deny <id>
```

`pending` shows how long each call has waited. An approval is for that exact call, once, in that chat. It
belongs to the chat, so you can close OpenCode, open it again and continue. It expires a day after the call
was held, used or not (`approvals.expire_after_minutes` in `config/policy.yaml`; 0 means never), and when
the guard restarts, as `python aegis.py up` can do. In a client without the Aegis chat plugin it also ends
when the connection closes. Approving an expired call says why it expired; the agent can ask again.

`pending` also says which of a held call's arguments carry text from untrusted content, and from
where. If the agent copied a page into a change, you'll see it there. A tool rule can use
`approval: when_carrying` to hold only such calls; read
[per-value taint](design/per-value-taint.md) first, since it misses changes the content caused
without copying it.

**When the circuit breaker steps in.** You never have to unlock it.

- **A loop is refused one call at a time.** If the agent repeats a call that failed, or cycles
  through the same calls, the guard refuses that one call. It tells the agent to change something
  first, and every other tool keeps working.
- **A chat pauses after five failed or refused calls in a row, or 80 calls since your last
  message.** The agent is asked to tell you what it tried. Your next message in the chat resumes
  it, with a fresh budget, and so does your answer when the agent asks you a question. This needs
  the Aegis chat plugin, which `python aegis.py opencode` and `python aegis.py acp` load. A call you approve with `python aegis.py approve` runs even while its chat is paused.
- **Other clients have no chat plugin.** Their whole connection shares one breaker, and
  `python aegis.py reset <session>` (the ID is in `python aegis.py status`) resumes it.
- **A chat keeps its state across restarts.** `python aegis.py down` and `up`, or restarting
  OpenCode, leave a chat as it was: still marked as having read untrusted content, still paused
  if it was. The guard keeps this in its data volume, for chats changed in the last 30 days
  (`sessions.keep_days` in `config/policy.yaml`; 0 keeps nothing). It needs the chat plugin;
  a connection without it starts afresh.

The terminal interface works the same way: `python aegis.py opencode ../my-project`. The launcher
gives it a server of its own (`--standalone`), so it doesn't attach to a background service started
without the Aegis token, such as the desktop app's. It shows the Aegis status messages.

### GitHub (optional)

Agents can read a repository's issues, pull requests and files through the guard, from GitHub's hosted
MCP server. Your own account is enough. Give the guard its own token, not the one your `gh` or OpenCode
uses:

1. On GitHub, create a [fine-grained token](https://github.com/settings/personal-access-tokens/new) with
   an expiry date. Under **Only select repositories**, pick only those the agents should see.
2. Set **Contents**, **Issues** and **Pull requests** to read-only.
3. In `.env`, set `AEGIS_GITHUB_ENABLED=true` and `GITHUB_PAT` to the token. Then run
   `python aegis.py up --no-build`.

Other people write issues and pull requests, so the agent sees only a quarantined extraction of each, and
the chat counts as having read untrusted content: its next change waits for you. Every write to GitHub
waits for approval in any chat, and deleting a file or forking isn't offered at all. With a read-only
token, GitHub refuses a write even if you approve it. The extraction is a summary by the local model, so
open the issue yourself when its exact words matter.

## 8. The OpenCode desktop app and other clients

**The OpenCode desktop app works with Aegis once it's started with the right environment
(below).** A pill above each chat's message box shows that chat's Aegis status: "Aegis: clean", or
that it has read untrusted content, has calls waiting for approval, is paused, or is running low on
calls. Its menu lists each, with the calls left before your next message. It reads the guard every
4 seconds while a chat is open.

The pill is the status plugin's window part, `.opencode/plugins/aegis-status/gui-experimental.js`.
The app loads it from `OPENCODE_CONFIG_DIR` with the other Aegis plugins, so your own OpenCode config
stays as it is. OpenCode marks this kind of plugin part experimental, and a later version may change
it. `docs/validation/desktop_check.py` checks it on the version Aegis is checked with
([evidence](validation/desktop-status-2026-12-18-windows11-rtx4070/README.md)).

In 0.3 every request through the app seemed to hang. The
[cause](validation/opencode2-service-2026-11-27-windows11/README.md) is that the app starts
OpenCode's background service itself, and the service reads `AEGIS_CLIENT_TOKEN` from its own
environment, not from yours. Without the token the guard refuses the connection, the agent has no
Aegis tools, and it keeps trying without finishing.

To make the app see the Aegis config and the token, they have to be in the environment the app
starts with. On Windows that means user environment variables, set once in PowerShell:

```powershell
python aegis.py env    # prints the three values for this checkout
[Environment]::SetEnvironmentVariable("OPENCODE_CONFIG", "<value printed above>", "User")
[Environment]::SetEnvironmentVariable("OPENCODE_CONFIG_DIR", "<value printed above>", "User")
[Environment]::SetEnvironmentVariable("AEGIS_CLIENT_TOKEN", "<value printed above>", "User")
```

Then quit the app completely, including its background `opencode-cli` process (check Task
Manager), and start it again. Undo it by setting each variable to `$null` the same way.

What you get in the app ([evidence](validation/opencode2-plugins-2026-11-27-windows11/README.md)):
- **Per-chat guard sessions.** A forked chat shares its source's guard session. A subagent gets a
  session of its own inside its parent's tree (see "Subagents in the guard" below).
- **The Aegis lockdown, including code mode.** The code-mode tool `execute` runs the agents'
  JavaScript. Inside it, `fetch` is refused, because the config denies `webfetch`. OpenCode's own
  code-mode tools, such as creating Git worktrees, are turned off by name, and so are automations.
- **The status pill**, above. The terminal interface shows the same status as toasts, from the
  plugin's terminal part, and at start says whether calls are waiting for approval.

A separate check drives the app's bundled CLI the way its background service does, and runs the
status pill's code the way the app's windows do: `docs/validation/desktop_check.py`. It isn't part of
the release run, because it needs the app installed. The [evidence](validation/desktop-status-2026-12-18-windows11-rtx4070/README.md) records a passing run on
OpenCode 2.4.4.

The token in a user environment variable can be read by any program you run, as
`.aegis/tokens.env` can.

**IDEs that speak the Agent Client Protocol (ACP)** start their agent as a command and talk to it
over its input and output. In the IDE's settings for an external agent, set the command to `python`
and its arguments to the full path of `aegis.py` in this checkout, then `acp`:

```text
python C:\path\to\aegis-local\aegis.py acp
```

That runs `opencode acp` with the Aegis config, plugins and token, in your project's folder as the
IDE gives it. What you get:

- **The agent's questions as forms in the IDE**, if the IDE supports ACP form elicitation. Your
  answer resumes a paused chat, as your next message does. Declining a question stops the turn. An
  IDE without forms never shows the question; the agent is told to go on without an answer.
- **None of the IDE's own MCP servers.** An IDE sends the MCP servers configured in it with each
  session, and OpenCode would connect them, local commands included. Their tools wouldn't go
  through the guard, so the Aegis plugin `aegis-mcp.ts` removes every MCP server but the guard
  before OpenCode connects. MCP servers in your own OpenCode config are removed the same way, in
  every client.
- **No status display.** Use `python aegis.py status` and `python aegis.py pending`.

`evals/acp.py` checks this on OpenCode 2.4.4 by driving `aegis.py acp` as an IDE would; it hasn't
been tried in a particular IDE yet.

**Adding Aegis as "just a provider" gives you the models without the protection.** Any client that
takes an OpenAI-compatible endpoint can use the router, including the desktop app's
Settings > Providers > Connect custom provider:

| Field | Value |
|---|---|
| Base URL | `http://127.0.0.1:4000/v1` |
| API key | any non-empty text; the router is loopback-only and doesn't check it |
| Models | `aegis-reasoner` (tier 1), `aegis-fast` (tier 0) |

But that's only the models. The client's own tools (shell, file edits, web access) still act
directly on your machine, without the guard, the sandbox, or approvals. Use it for chat. For work
on code, use `python aegis.py opencode` or `--web`, which load the full Aegis config.

## 9. Check that it works

The eval suite runs the Builder on small broken projects through everything you just set up, and
checks the results with the projects' own tests:

```bash
python evals/run.py run --fixtures calc,pace --runs 1
```

Both should come back `fixed` in about a minute each. If they do, the models, router, guard,
sandbox, `workspace prepare`, and OpenCode are all working. See [evals/README.md](../evals/README.md)
for more.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `doctor` can't find llama-server or a model | Check the paths in `.env`; use full paths |
| A tier never becomes healthy | Read `.aegis/logs/tier0.log` or `tier1.log`; usually the model doesn't fit in GPU memory: use a smaller quantization |
| `up` says the container stack failed | `docker compose logs`; the guard refuses to start without the tokens `aegis.py` generates, so start it with `aegis.py up`, not plain `docker compose` |
| `aegis.py opencode` refuses your OpenCode | It needs 2.x; install 2.4.4 as in step 2 |
| The browser keeps asking for a password | Choose **Use password**; the password is `OPENCODE_SERVER_PASSWORD` in `.aegis/tokens.env` |
| The agent says the workspace is empty | Run `python aegis.py workspace load <path>` first |
| Tests fail with `ModuleNotFoundError` | Run `python aegis.py workspace prepare` |
| On Linux, containers can't reach the models | See the Linux notes in [PLATFORMS.md](PLATFORMS.md#linux-notes) |
| Anything else | `python aegis.py status`, then the guard's view: every call is in its audit ledger |
