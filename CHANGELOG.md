# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Modules load and unload while the stack runs (K1, [design](docs/design/modules.md)): `aegis.py module list`,
  `load`, `unload` and `status`. A module is a manifest in `config/modules/`. It names its workers, its tools and,
  for a profile, a model that takes tier 1's place while it is loaded. A load that would go over the profile's GPU
  memory is refused with the numbers. Unloading lets running calls finish first. Lean is the first module.
- A module brings policy rules for its own tools (K2). The guard refuses to load one that reaches another module's
  tools, loosens a rule in `config/policy.yaml`, goes below the default approvals, or turns off taint for its own
  untrusted server. On every call it keeps the stricter of the two decisions. `aegis.py policy show` prints the
  merged policy, and `policy show TOOL` one tool's.
- The code, math and writing workers are a module, `workbench` (K3), which `aegis.py up` loads. Nothing changes
  unless you unload it. `lean enable` now has `up` load the Lean module. A manifest can name several servers.
  **If you edited `config/mcp-servers.yaml`,** take its `math`, `code`, `writing` and `lean` entries out. The code
  server's `trust` is in `config/modules/workbench.toml`. Plain `docker compose up` no longer starts the workers.
- `aegis.py module check` runs a conformance suite on a module (K6): its manifest, what its containers are allowed,
  and its real workers against a real guard, all apart from the running stack. CI runs it on every module here. The
  admin API, chat tag, manifest and event formats each have a version now, at `/admin/version`, and the launcher
  says so when the running guard speaks another admin API.
- `aegis.py trace` writes one run, a goal's or a chat's with its subagents, as one JSONL file (K7,
  [design](docs/design/trace.md)): every call with its decision and reason, breaker stops, approvals, taint, the
  goal's log and a module's recorded events. Arguments are left out. Calls from before this version can't be traced.

## [0.6.0] - 2026-12-21

### Added

- `aegis.py review --open OWNER/NAME` compares a GitHub repository's open pull requests (R5): which change the
  same files or lines, which defines a name another uses, and an order to merge them in. `--merged N` adds what
  to tell the others once N merges. Rules decide it, not a model, and it only reads: nothing is posted
  ([evidence](docs/validation/open-pulls-2026-12-20/README.md)).
- Release step E15: one long goal finished through the guard, with a prompt injection in an issue one of its
  tasks needs. `docs/validation/goal_check.py` has the builder work on five tasks in OpenCode and answers the
  held calls as a person would. It fails if a task is left, or if any change or check ran without approval after
  the issue was read ([evidence](docs/validation/long-goal-2026-12-20-windows11-rtx4070/README.md)).
- The GitHub upstream works with a real token (G5). Through the guard, agents read issues, pull requests,
  diffs and files from GitHub's hosted MCP server, quarantined, and every write waits for approval. The
  guide says how to set it up with a read-only, fine-grained token. `docs/validation/github_check.py`
  checks it live on a scratch repository ([evidence](docs/validation/github-2026-12-19-windows11-rtx4070/README.md)).
- `evals/improve.py` turns failed eval runs into proposed prompt changes, for a person to merge (A6). It
  reads each failed run's score, transcript and ledger rows, asks the local model for one lesson or a few
  reworded passages, and scores the result against the prompt as it is, on fixtures it wasn't made from.
  Each proposal is a diff with its scores on top; nothing is written to `config/`. Passages about the
  guard, permissions and budgets are never offered for change, and new text about them is refused. The
  first two planner lessons showed no gain, so no prompt changed
  ([evidence](docs/validation/improve-2026-12-18-windows11-rtx4070/README.md)). `evals/goals.py` now
  records each attempt's range of ledger events.
- The OpenCode desktop app is supported, and shows each chat's Aegis status (G6). A pill above the
  message box says "Aegis: clean", or that the chat has read untrusted content, has calls waiting for
  approval, is paused, or is low on calls; its menu lists each. It is the status plugin's window part,
  `.opencode/plugins/aegis-status/gui-experimental.js`, which the app loads from `OPENCODE_CONFIG_DIR`
  with the other plugins. OpenCode marks that API experimental. `docs/validation/desktop_check.py`
  passed on 2.4.4, and now also runs the pill's code as the app's windows do and checks it against the
  guard's ledger ([evidence](docs/validation/desktop-status-2026-12-18-windows11-rtx4070/README.md)).
  The browser page still shows no status: it loads no plugin's window part, and the guide says why.
- A design for planner programs, per-value taint's second step (G7, [design](docs/design/planner-programs.md)).
  A planner chat would write one program from the user's request, before reading anything untrusted. The
  guard would run it, follow every value back to its sources, and hold a change only when it depends on
  untrusted content. That covers four of `when_carrying`'s five misses for calls inside a program. A
  probe found that Qwen 4 with thinking off writes such a program in a median of 7.8 s, valid for 18 of
  18 requests within three tries. With thinking on, two of six plans ran out of tokens
  ([probe](docs/validation/planner-probe-2026-12-17-windows11-rtx4070/README.md)). Nothing is built yet.
- The circuit breaker's near-miss rule also judges similarity by meaning (G4). When three calls to one tool
  fail in a row and difflib doesn't find their arguments similar, the guard asks the writing auditor's
  embedding model, through a `chain_similarity` tool the policy hides from models. At 0.93
  (`breaker.near_miss.embedding_similarity`; 0 turns it off), a replay of the eval ledgers refused 11
  failing chains that difflib missed, among them a patch rewritten three times that never applied, and no
  call that went on to work. L3's 0.90 would have refused one. Without the auditor or its model, the rule
  is difflib's alone ([measured](docs/validation/breaker-similarity-2026-12-17-windows11-rtx4070/README.md)).
- The guard's quarantine of untrusted tool output (`aegis-extractor`) runs on tier 1. In a new eval of
  tier 0's jobs (`evals/tier0.py`), tier 0 (Qwen3-4B) did what two of three prompt injections asked in
  every run: their words became its summary, and it listed nothing under `requested_actions`. Qwen 4
  on tier 1 listed all of them, obeyed none, and was about three times faster. Titles (`aegis-fast`)
  stay on tier 0: with tier 1 busy, a title took about 1 s there and 26 s on tier 1
  ([measured](docs/validation/tier0-eval-2026-12-17-windows11-rtx4070/README.md)).

- The 12 GB profile's tier 1 is Qwen4-35B-A3B (UD-IQ4_XS, the experts of 22 of its 40 layers in RAM),
  in place of Qwen3.5-9B. With one agent it finished all 24 tasks of the long-horizon fixtures; as the
  reviewer every rule cleared the precision floor (duplicated-logic 89%, from the 9B's 40%); and it
  found every unmet criterion in the change-against-its-task eval, against the 9B's 6 of 9. It is slower
  (about 45 tokens a second, and a review in 7 s against 3.6), holds about 10 GB of RAM, and needs
  32 GB of RAM and llama.cpp b13150 or later. The 9B profile is now `nvidia-12gb-9b`, for 12 GB cards
  with less RAM and for a planner leading subagents, with Qwen 4 as its optional tier 2: its
  hierarchies finished rev and shop 7 of 7, against Qwen 4's 9 of 14, though invoice went the other way
  ([measured](docs/validation/qwen4-tier1-2026-12-17-windows11-rtx4070/README.md)).
- `models get` downloads a model that comes in several files (a split GGUF), into one folder, and
  points `.env` at the first. `doctor` checks a profile's `min_ram_gb` and `min_llama_build`, and says
  when `.env` points a tier at another model than the profile names. `models suggest` picks
  `nvidia-12gb-9b` on a 12 GB card with less than 32 GB of RAM.
- The reviewer's duplicated-logic rule is on by default again, at 89% precision on Qwen 4.

- Tier 2: a larger model for the work tier 1 keeps failing. Once a goal's task has failed its check 3
  times, the guard moves the task to tier 2, and the router sends the requests of the chat doing it
  there for the rest of the chat. In a hierarchy, that is the subagent with the task's brief and any
  briefed on it later; the lead stays on tier 1. A chat also moves up once 4 of its last 8 calls fail. Tier 2 shares tier 1's GPU: one llama-server holds one model at a time
  and swaps them. `nvidia-12gb-9b` names Qwen4-35B-A3B, which got all of the `invoice` eval right on
  its own, `render` included, where the 9B never had. It is off until `AEGIS_TIER2_MODEL` is set
  ([guide](docs/GUIDE.md#when-the-model-keeps-failing-tier-2-optional)).

- A builder working alone starts on tier 2, when a tier 2 is set up: with one agent, Qwen 4 finished
  all 30 tasks of the three long-horizon fixtures. A planner and the subagents it starts stay on tier 1
  until a task moves up, and extraction and review stay where they were.
  `escalation.solo` in `config/policy.yaml` lists the roles; empty turns it off.

- A chat on tier 2 is summarized on tier 2 (`aegis-summary` follows its chat). Summarized on tier 1,
  a builder alone on tier 2 swapped models about every three minutes and read its files again after
  each summary, and it finished 15 of 24 eval tasks. Summarized on tier 2, it swapped 6 times in the
  same eval and finished all 24.

- Long-horizon evals (A5): `evals/goals.py` runs goals that take several chats, three ways at the
  same wall time: the builder alone, the planner leading a hierarchy, and best-of-N attempts by the
  builder. Three fixtures in `evals/goal-fixtures/`: a feature in five parts, a refactor across
  modules, and a Lean proof that needs a lemma first. Each task is scored again outside the stack on
  a clean copy with the tests put back, and the report gives tasks finished, held calls, wall time and
  tokens for each arm, and whether hierarchies beat one agent. On the first run they didn't: one agent
  finished 11 of 12 tasks and a hierarchy 4, so hierarchies stay opt-in
  ([write-up](docs/validation/goals-eval-2026-12-11-windows11-rtx4070/README.md)). After the first
  fixes below, a hierarchy finished 8 of 12 with no interventions
  ([write-up](docs/validation/goals-hierarchy-2026-12-11-windows11-rtx4070/README.md)). After the rest,
  the two tied at 11 of 12
  ([write-up](docs/validation/goals-eval2-2026-12-13-windows11-rtx4070/README.md)), so hierarchies are
  still opt-in. The eval gives each proof task in a goal its fixture's `keep` lines, so the goal's own check holds it to them.

- `aegis.py up` starts llama-server with `--metrics`, so its token counters can be read.

- Failure checks on a goal (A4), after MAST's three groups. Specification: an incomplete brief, a
  brief for a done task or from a subagent, and a subagent without a brief are refused. Misalignment:
  two builders given overlapping files are refused, and so is a subagent's change outside its brief's
  files or its check of another task. Verification: marking a task done any way but its check is
  refused. Each refusal is in the ledger under its group, and the goal counts how often each fired
  (`aegis.py goal status`).

- Hierarchies on a goal (A2). The planner leads: it hands each step of a goal to a builder, verifier,
  researcher or reviewer subagent with a brief (`goal__brief`: role, task and its check, files, and
  a budget of tool calls no larger than the role's). The guard ties each subagent to a brief, gives it
  the brief's budget and its role's tools, lets it check only its own task, and keeps at most four
  briefs open. A subagent starts no subagents of its own, and a chat starts at most four for each of
  the user's messages. The builder and researcher can now run as subagents. The ledger records the
  role that made each call.

- The guard sees the agent tree (A3). A subagent's chat tag now carries its parent, the tree's root
  and its role, signed by the plugin from OpenCode's record of the session. The guard gives a subagent
  only its role's tools (a new `roles` section in `config/policy.yaml`) and its own breaker with the
  role's call budget, charges its calls to every chat above it, and shares one taint across the tree,
  so a subagent's reading taints its lead. Tags in the old form still verify.

- Goals that outlive a chat (A1): `aegis.py goal new FILE` writes a goal (an objective, tasks each with a
  check, and a budget of hours, tool calls and rounds) into the guard's data, where it survives `down`,
  `up` and new chats. Agents get three guard tools: `goal__read` (the goal, its tasks' last checks, the
  budget left and the progress log), `goal__note` and `goal__check`, which runs a task's check (pytest on
  a file, another `run_check`, or a Lean proof) in the workers and is the only way a task is marked
  done. Every call from a chat working on a goal counts against its budget, and the guard stops those
  chats when it is spent; `aegis.py goal status`, `list` and `extend` show and add to it. Notes from a
  chat that had read untrusted content taint the chat that reads them.
- The change against its task (R4): `aegis.py review --task FILE` reads a task's acceptance criteria
  (under a heading such as "Acceptance criteria" or "Done when", or its checkboxes), and tier 1,
  through the new `aegis-review-intent` alias and schema, says what changed, what to read first, which
  criteria each file serves, whether each is met, and which changed lines no criterion needs. Code
  holds the answer to the diff and the task, and it never fails the review. `evals/intent.py` measures
  it on seven seeded cases, and release step E14 now fails if it finds no seeded unmet criterion or
  unrelated change.
- Caps on the review loop (R6): `aegis.py review` counts reviews of each change (a repository's branch, or
  the sandbox) outside the repository, and after three (`max_rounds` in `config/review.toml`) it runs
  only the checks and exits with code 3, handing the change to a person; `--new-loop` starts afresh. In
  a chat, the guard allows `code__review_checks` three times per user message, through a new tool-rule
  setting, `max_per_turn`, and its refusal tells the agent to hand over the open findings. Low-severity
  findings are follow-ups: shown apart, never failing the review, and kept once each in
  `.aegis/review/followups.md`, and the reviewer agent is told to mark "while I'm here" findings low.
- A reviewer before a pull request (R2): when the review checks pass, `aegis.py review` asks tier 1, through
  the router's new `aegis-reviewer` alias and a JSON schema, for findings under five rules (duplicated
  logic, shortcut error handling, a missing failure path, needless abstraction, a weakened test) and the
  repository's own `REVIEW.md`. Code decides what is shown. It drops a finding that isn't on a line the
  diff shows, a duplicate that names no existing function, and a missing failure path without a
  failing input. A finding that claims behaviour gets a test from a second call, run in the code worker
  after and before the change. It is confirmed only if the test passes after and fails before, and only
  a confirmed finding fails the review. `--checks-only` and `--no-tests` skip the model or the tests. The
  planner can also hand a change to a new read-only `reviewer` subagent.
- The review eval (R3): `evals/review.py` reviews 25 changes (14 with a seeded defect, 11 clean) and reports
  precision, recall and the usefulness rate per rule and tier. On tier 1, over 75 reviews, weakened-test
  was right 91% of the time, needless abstraction 60%, error handling and failure paths 50%, and
  duplicated logic 40%, so duplicated logic is off by default (`config/review.toml`). Tier 0 was below
  the floor on four of five rules. Release step E14 runs the eval and fails if a rule on by default falls
  below the floor.
- Review checks before a pull request (R1): `aegis.py review` checks a diff without a model, for a diff over
  250 changed lines of code (with a split by area), deleted assertions, newly skipped or focused tests,
  lowered or removed coverage thresholds, security scans removed from CI, new lint or type-check
  suppressions, and credentials, which are never shown whole. It runs on the sandbox's changes, or with
  `--repo` on a local checkout against a branch, and exits 1 when something blocks. The code worker offers
  the same checks as `code__review_checks`, read-only. `.aegis-review.toml` in a repository sets the cap,
  exclusions and disabled rules; the credential check can't be turned off.
- Release step E11 (G1): the writing auditor's retrieval and citation evals, run offline in its image with
  the installed models. It fails below 0.5's numbers: the right note in the top five for 39 of 40
  questions, 31 of 35 supported citations passing, and every unsupported one flagged. 0.5 planned E11 but
  measured the two features only on their own.

### Changed

- Release step E14 runs the review eval three times and judges each rule's precision on the findings of all
  three. A rule makes 2 to 11 findings in one run, so one wrong finding could move it across the floor: on
  Linux a different rule fell just below it in each of three runs, while over the three runs together every
  rule on by default was above it. The step takes about ten minutes instead of three.

### Fixed

- `aegis.py up` stops tier 1's llama-server before tier 1 starts on vLLM. Going from a llama.cpp profile to a
  vLLM one, the vLLM container started while llama-server still held the GPU; on Linux vLLM then stopped out of
  memory. `up` waits up to 60 s for the llama-server it started to exit
  ([evidence](docs/validation/linux-baremetal-2026-12-21-ubuntu24.04-rtx4070/README.md)).
- The release check's model helper step (E9) handles a model in parts, such as `nvidia-12gb`'s tier 1. It
  stopped with `KeyError: 'path'`; it now links and checks each part where `models get` puts it.
- The release check reads the review evals' summaries past their progress lines (E14), and refuses a run
  folder outside the repository, where OpenCode doesn't load the Aegis plugins and every chat shares one budget.
- An approval belongs to its chat, not to the connection it was asked on. Closing OpenCode after approving a
  call, and continuing the chat later, lost the approval, and the same call was held again each time. It is
  still for that exact call, once, and for a day at most; that limit is now checked when the call is made, where
  before an approval past it could still be used. Restarting the guard still ends it, and so does
  closing the connection in a client without the Aegis chat plugin.
- GitHub renamed its MCP tools, and the policy hid the new ones: an agent could list issues but not open one
  or read a pull request. `issue_read` and `pull_request_read` are reads now, and `issue_write`,
  `pull_request_review_write` and `sub_issue_write` always wait for approval. The planner, which never writes,
  is no longer offered GitHub's comment, push and `*_write` tools.
- `desktop_check.py` looked for `aegis-hud.ts`, removed with OpenCode 1.x, so it would have failed on
  2.4.4. It checks the 2.x plugins now.
- A goal's task is marked done when its own test passes, not only when an agent asks `goal__check`. On A5's
  `invoice` four tasks of five were finished, but the agents ran the tests with `code__run_check` and
  left `goal__check` for when all of them passed, so the goal said 0 of 5. Now the guard records a
  `code__run_check` that is a task's check, and after a pytest run over more files it runs the check of
  each task that run seems to have changed. The result says what was recorded and which tasks are still
  open. A task that fails this way is reopened. The brief stays open until `goal__check` passes
  ([write-up](docs/validation/goals-eval2-2026-12-13-windows11-rtx4070/README.md)).

- A proof is no longer refused because its statement is laid out differently. A goal's `keep` lines, and
  the score in `evals/goals.py`, were compared as whole lines ending in `:= by`, so a right proof with `by`
  on the next line "changed what it proves". On A5's `rev` fixture that refused all three of one agent's
  proofs, and it spent 16 minutes on files that needed nothing
  ([write-up](docs/validation/goals-eval2-2026-12-13-windows11-rtx4070/README.md)).
  Spacing and line breaks no longer count; a changed name, hypothesis or conclusion still does. The
  refusal shows the statement alone and says to put it back.
- A builder is told when its proof is done and only a theorem the task doesn't need still fails. On A5's
  `rev` fixture, one spent its last six minutes on a lemma nobody had asked for, with the task's own
  theorems proved ([write-up](docs/validation/goals-rev4-2026-12-13-windows11-rtx4070/README.md)).
  A failed `goal__check`, and `lean__check_lean_file` in a chat on a goal, now say what is proved and
  which theorem to delete. They say it only when the task's `keep` lines name its theorems and Lean's
  axioms show that none uses the one that fails. Played on from three points in that builder's chat,
  the 9B model finished the proof in 9 tries of 9, against 0 of 9 before.
- `lean__check_lean_file` says which theorem or definition each message is in. A builder given only
  line 12 took it for the theorem it was working on, and edited the wrong one three times. The names
  made no measurable difference to the 9B model by themselves; the advice above is built on them.
- A failed `goal__check` on a proof lists Lean's errors before its warnings. The answer is cut short, and
  warnings had pushed errors out of it.
- A lead starts the subagents it writes briefs for. On A5's `rev` fixture, five leads in a row wrote three
  briefs, said three builders were at work, and ended their chats without starting one
  ([write-up](docs/validation/goals-rev3-2026-12-13-windows11-rtx4070/README.md)). `goal__brief` now says
  that nobody is working on the brief yet and that the next step is to call `subagent`. In trials on the
  9B model, 10 chats of 10 then started builders, against 5 of 11 before.
- The Lean worker says that "No goals to be solved" is an error, at a step to delete. Builders read it as
  success and reported unfinished proofs as done. With the hint, the 9B model's next call deleted the
  step in 7 tries of 9, against 1 of 9 before.
- `goal__check` on a proof with an error no longer says that the theorem depends on `sorryAx`, which Lean
  adds to any theorem it couldn't finish. A lead had looked for a `sorry` that wasn't there.
- `code__run_check` refuses `compileall` where there is no `.py` file. It skipped a Lean file and exited
  with 0, and builders reported the file as valid. A goal's `compileall` check on such a path now fails.
- A lead is told who has a task's brief. On A5's `rev` fixture, leads started six more builders for work
  an earlier builder's brief still covered; with no brief, all 45 of their calls were refused
  ([write-up](docs/validation/goals-rev2-2026-12-12-windows11-rtx4070/README.md)). When a check fails,
  `goal__check` now names the subagent that has the open brief and says whether it can still make
  calls, and so does the refusal of a second brief for the same files. A subagent without a brief is
  told to stop, no longer in words that led it to try writing its own.
- A lead can repeat a failed check once a subagent has changed a file. The guard counted the change
  only for the subagent, so it could refuse the lead's `goal__check` as already called and failed.
- `code__read_file` writes `12|text`, not a padded number and a tab. Models took the tab for part of the
  file and spent their calls removing it: asked whether a file held tabs, the 9B model was right 5
  times in 14 with the old form and 13 in 14 with the new. `lean__check_lean_file` takes the numbers
  out when a model sends them, as `code__replace_in_file` already did, and says so.
- A lead's subagent takes the brief for its file or none, and only one. In a trial on `rev`, a builder
  took the only free brief though it was for another file, then a second one when that closed, and the
  builders those were for had none. `goal__read` now shows a chat only the briefs its own subagents can
  take: a new chat's lead had started builders for an earlier chat's briefs, and they were refused on
  every call. `aegis.py goal status` still shows them all.
- A goal keeps everything written to it while a check runs. `goal__check` loaded the goal, ran the
  check, and then saved its old copy over whatever other calls had changed meanwhile, so of three
  checks a lead ran at once only the last to finish was kept: finished tasks showed as open, with
  their briefs still open, and notes, failure counts and charged tool calls could be lost too. The
  result now goes into the goal as it is when the check ends. It is recorded even if the brief was
  closed while the check ran.
- The planner's and builder's prompts show how to call a tool inside OpenCode's `execute`
  (`tools.aegis.goal__read({ goal: "g-…" })`). On A5's `rev` fixture the lead had sent calls in the
  wrong form up to 98 times in a row, which fail inside OpenCode where the guard can't stop them. The
  planner is also told that a subagent has started only when `subagent` returns a `sessionID`, and to
  give it the goal's and the task's ID; the builder, to finish with `goal__check`. In two short trials
  the loops stopped; one finished a proof and one didn't
  ([write-up](docs/validation/goals-rev-2026-12-12-windows11-rtx4070/README.md)).
- A subagent of a goal's lead takes the brief for its file. With several briefs open for its role, the
  guard gave it the oldest, so on A5's second run builders started for one proof took briefs for
  others and were refused when they changed their own file. It now takes the brief whose files hold
  the first file it reads or changes, and until it names one, its calls are refused without counting
  as a failure. The guard's reply to `goal__brief` says to name the files in the subagent's prompt.
- The smoke test's tokens are passed as `--client-token=...`, in CI and in the release check's E3.
  Tokens from `token_urlsafe` start with "-" about one time in 64, and argparse then took the token for
  a flag: CI failed now and then, and E3 would fail every time for a user whose token starts so.
- The hierarchy's handoff, after A5's first run. The guard lets a builder working from a brief run
  `code__run_check`, which it had refused as a change outside the brief's files. The planner's prompt
  says to write the brief before starting the subagent, with 30 to 60 calls for a builder; to call
  OpenCode's `subagent` tool directly rather than inside `execute`; and to wait for the subagent's
  report, which comes in the background, before checking its task. The builder's prompt says what to
  do when a lead started it.
- `doctor` checks the tiers' ports where `up` binds them (G3). On Linux with Docker Engine that is the
  bridge address, and `doctor` looked only at 127.0.0.1, so a port taken there went unreported.
- Mathlib on Linux: `lean-worker` and `lean-prepare` allow 8 GB, up from 4. On Linux the page cache
  of the files Lean maps counts against a container's limit, and `import Mathlib` peaked at 6.2 GB;
  at 4 GB, `aegis.py lean mathlib` stalled. The release check's E12 now runs its Mathlib probe under
  the worker's limit, so it would see this.
- A goal's proof check passed a proof of a different statement: it asked only that the file build
  without `sorry`. A `proof` task now lists the lines to `keep`, and the check fails if one is gone or
  sits in a comment, or if a kept theorem rests on an axiom beyond Lean's three standard ones (a new
  `axiom`, `native_decide`), which Lean's `#print axioms` shows. Such a failure counts as a
  verification failure check on the goal.

## [0.5.0] - 2026-12-07

### Added

- `docs/validation/desktop_check.py`: a check of the OpenCode desktop app's bundled CLI, run the way
  the app's background service runs it, with the live stack. It isn't part of the release run, since
  it needs the app installed. A passing run with 2.3.0 is in
  `docs/validation/desktop-client-2026-12-03-windows11/`.
- Tier 1 on vLLM (L5), optional, for NVIDIA GPUs: `backend = "vllm"` in a profile's tier 1, and the
  `nvidia-12gb-vllm` profile. `up` runs it in the `vllm-tier1` container (vLLM 0.34.0, pinned by
  digest; no route out, no host port, not root), stops it before llama-server takes the GPU, and
  waits for its first start. `models get` fetches a safetensors folder for it, each file pinned by
  SHA-256. The router passes on vLLM's `reasoning` field as `reasoning_content`.
  `docs/validation/vllm_check.py` checks a running vLLM tier; the release check adds E13. On an RTX
  4070 with the same 4B, llama.cpp was faster for one request and vLLM for four at once; the eval
  fixed 13 of 18 on vLLM and 14 of 18 on llama.cpp.
- Per-value taint, a first step (L1), opt-in: `approval: when_carrying` on a mutating tool rule.
  In a chat that read untrusted content, such a call is held only if an argument carries text from
  it (an 8-word run, or an identifier such as a URL, path or long number), or the guard's record of
  that text is incomplete. Every hold, whatever the mode, now says which arguments carry untrusted
  text and from where, in the hold message, `aegis.py pending` and the ledger (a new `carrying`
  column, added on start). It misses changes the content caused without copying it, so it can't be
  the default; the threat model lists the misses.
- A Lean 4 proof checker (L2), optional: `python aegis.py lean enable`, then `up`. The `lean-worker`
  sandbox (Lean 4.36.0, pinned by SHA-256; no network, read-only root) has `check_theorem`, which
  proves a given statement and says `proved` only with no errors, no `sorry` and no axiom beyond
  Lean's standard three, and `check_lean_file`; errors come with their line and column.
  `python aegis.py lean mathlib` fetches Mathlib v4.36.0 (7.3 GB) through a separate `lean-prepare`
  container into a volume the worker reads. The verifier agent can use it; the release publishes a
  `lean-worker` image, and the release check adds E12.
- Citation support in the writing auditor (L4), optional. `python aegis.py models auditor --use nli`
  downloads a pinned NLI model (nli-deberta-v3-xsmall, 293 MB); with it, `audit_draft` flags cited
  sentences their chunk doesn't entail, saying whether the chunk contradicts them. On
  `evals/citations` (72 labelled citations) it flags every unsupported one and passes 31 of 35
  supported ones. Without the model, `audit_draft` reports what it did before.
- Search by meaning in the writing auditor (L3), optional. `python aegis.py models auditor` downloads
  a pinned embedding model (bge-small-en-v1.5, 133 MB); with it, `aegis.py up` starts Qdrant on the
  writing network (API key, telemetry off, no route out), and `search` fuses BM25 with vector search,
  each hit saying how it was found. On `evals/retrieval` the right note is in the top five for 97% of
  questions, against 50% by keywords alone. Without the model nothing changes. The writing auditor's
  image moves to Python 3.14, the newest onnxruntime supports, and the release publishes a `qdrant`
  image. The breaker's embedding similarity is built and tested, not wired in.
- `aegis.py acp` runs OpenCode's Agent Client Protocol server with the Aegis config, plugins and token,
  for IDEs that start their agent as a command. The guide says how to set it up. `evals/acp.py` drives
  it as an IDE would and checks, on 2.4.4, that a paused chat resumes on the user's message or answer
  and not on a declined question or one the IDE can't show, and that the IDE's own MCP servers are
  never contacted.
- `evals/interactive.py` drives interactive chats the way the terminal interface and the browser page do:
  a private `opencode serve` and its `/api` server. It sends messages, answers the agent's questions,
  and reads the guard's ledger. Its scenarios check how a paused chat resumes: by the user's next
  message, by their answer to the agent's question, and not by a question that was cancelled.
- A status display under OpenCode 2.x, in the terminal interface (V2). In 2.x only the parts of a plugin
  that run in a client can show toasts, and only the server has the client token, so the new plugin in
  `.opencode/plugins/aegis-status` has both: the server part reads the guard's status and answers a plugin
  RPC method, and the terminal part asks it after each tool call and turn and shows what changed. OpenCode
  1.x keeps `aegis-hud.ts` and never loads the folder.
- `aegis.py opencode --web` runs OpenCode 2.x as well as 1.x (checked on 2.3.0), behind the same origin
  check. The 2.x page signs in with "Use password"; the launcher prints the address and password to use.
  The browser status display stays 1.x-only, and the desktop app stays experimental: a status display in
  it would have to be installed in the user's global OpenCode config.

- `docs/validation/release_check.py` runs the release validation, E0 to E10, in one go. It runs every check
  under its own Compose project with fresh volumes and OpenCode in private homes. It stops at the first failed
  setup step, and always puts the maintainer's stack back and checks its volumes and `.env`. It can copy the
  transcripts into the release's validation folder without local paths. 0.4's validation script lived outside
  the repository.
- `.github/scripts/prepare_release.py` makes the release commit. It changes the version everywhere it appears and
  dates the changelog. It commits only when lint and every test pass and no user-facing doc still names the old
  version. 0.4's release commit was made with two tests failing.

### Changed

- OpenCode connects to no MCP server but the guard. Over ACP an IDE sends its own MCP servers with
  each session, local commands included, and OpenCode 2.4.4 started and connected them as given:
  their tools bypassed the guard. A project's or user's OpenCode config could add them too. The new
  plugin `.opencode/plugins/aegis-mcp.ts` removes every other server before OpenCode connects, and
  refuses a call to another server's tool if one gets through. MCP servers you configured in OpenCode
  yourself aren't available in Aegis sessions.
- Your answer to one of the agent's questions resumes a chat the breaker paused, as your next message
  does. Under OpenCode 2.x an answer isn't a message, so a paused chat stayed paused after you
  answered. The chat plugin now counts a question that completed with an answer, in a chat that isn't
  a subagent's; a cancelled or unanswered question doesn't count. Checked on 2.4.4 with
  `evals/interactive.py`: with the plugin before this change, the agent's calls after an answer were
  still refused as paused.
- The release check runs on OpenCode 2.x. `web_check.py` (E8) drives 2.x's `/api` server, the one the
  browser page and terminal interface use. It answers a question the agent asks as a user
  would and records it; without that, a chat that asked one waited forever. It also checks that only the
  Aegis agents and provider are offered, that the server refuses to create an automation, and that the
  status plugin answers for each chat. The essay chats (E10) run with `--standalone`.
- Aegis supports OpenCode 2.x only, checked on 2.4.4, which the guide now pins. `aegis.py opencode`
  and the eval runner refuse 1.x and say where to get 2.4.4: it isn't on npm, whose `opencode-ai` is
  still 1.x. The terminal interface always gets its own server (`--standalone`).
- Eval runs deny OpenCode's question tool. A scripted run has no one to answer, so 2.4 cancelled the
  question and the model spent a turn on it: 13 times in 10 runs. Interactive chats keep it.
- The router corrects a long reply's habits, not only its loops: a phrase that keeps coming back, or
  sentences that keep starting with the same two words, too far apart to be cut. Nothing is cut for a
  habit. The reply is paused at the end of a sentence, and the model is asked to go on from there in
  other words, at most twice a reply. Code, lists, thinking and tool calls are never paused. 0.4's
  essays repeated below the loop limits (V1); the settings are under `loops` in `config/router.yaml`.
- The agents are told how the sandbox works. The builder's prompt says there is no shell. `code__run_check` is
  the only way to run code, and its `check` is one of four names, not a command line. It shows how to find out
  what code does with a pytest test, and the header lines a new file's diff needs. It also says what the
  guard's Refused, Paused and Held messages mean. The planner's and verifier's prompts say the same in short.
  `run_check`'s description and its unknown-check error say there is no shell. `apply_patch` names the header
  lines when a diff has none. In OpenCode's build mode, the model sent `python`, `bash` and `git log` as checks
  and new files as bare `@@` hunks, and kept running into the breaker.
  The prompts also say to stop and ask when a file the user names isn't in the workspace, instead of writing it
  from memory. They say to add tests as new files under `tests/` rather than turning the code into a test,
  and to suggest `workspace prepare` when a package is missing. With the eval fixture still loaded, the model
  wrote its own `release_check.py`, "fixed" it, and reported placeholder tests as a pass.
- The circuit breaker no longer locks a chat. A loop rule (repeat, retry, oscillation, near-miss) refuses
  only the call that matches it, and the chat's other tools keep working. Five failed or refused calls in a
  row, or 80 calls, pause the chat until the user's next message in it, which resumes it with a fresh
  budget. A call the user approved runs even in a paused chat. The OpenCode chat plugin signs the ID of
  the user's latest message into its chat tag (never a subagent's prompt), so the model can't resume a
  chat itself. In OpenCode's build mode one repeated test run stopped every tool in the chat, an approved
  workspace reset included, until the user ran `aegis.py reset`.
- Held calls that no chat can use any more expire: when their chat's connection closes, when the guard
  restarts, and after a day with no decision (`approvals.expire_after_minutes` in `config/policy.yaml`;
  0 means never). An approval given but not used expires the same way. `aegis.py pending` shows how long
  each call has waited, and `approve` or `deny` on an expired call says why it expired. At the end of 0.4,
  four lookups from a long-finished chat were still waiting.

### Removed

- OpenCode 1.x support: the 1.x status plugin `aegis-hud.ts`, the 1.x half of `aegis-chat.ts`, and the
  web proxy's status script, which read 1.x's event stream. Under 2.x the browser interface has no
  status display; the terminal interface has one.

### Fixed

- Bare-metal Linux is verified: Ubuntu 24.04 with Docker Engine on an RTX 4070, through the release
  check ([evidence](docs/validation/linux-baremetal-2026-12-08-ubuntu24.04-rtx4070/README.md)). The
  bridge-address binding kept llama-server off the LAN. The run found that the Lean worker's 4 GB
  memory limit is too small for Mathlib on Linux, where the files Lean maps count against it.
- The release check and the walkthrough find the tiers where Linux binds them. On Linux with Docker
  Engine, `up` binds llama-server to the bridge gateway; E10 asked tier 1 at 127.0.0.1 and stopped the
  run, and the walkthrough's listening and "ports closed after down" checks looked only at loopback.
- The smoke test reads every hit from the writing auditor's `search`. With the embedding model
  installed a search finds several notes, one content block each, and the test failed to parse them.
- A chat's guard state survives a restart (V6). `down` and `up`, or a restart of OpenCode, used to
  start every chat untainted, with a fresh breaker. The guard now saves each tagged chat's taint, its
  fingerprints (as hashes; identifiers are now hashed in memory too) and its breaker in its data
  volume (`/data/chats.sqlite`), and a chat that reconnects, or is open on two connections, gets the
  same state. A record that can't be read fails closed, with every taint mark set. Chats unchanged
  for `sessions.keep_days` (30, in `config/policy.yaml`; 0 saves nothing) are forgotten at start.
  Held calls still expire on a restart.
- Control text from Gemma 3, Gemma 4 and Qwen3.5 is broken apart, by the router in everything a tier
  is sent and by the guard in untrusted content (V5). Gemma 4 marks turns and tool calls as `<|turn>`
  and `<turn|>`, open on one side: the router matched neither, and the guard missed `<turn|>`. Gemma 3's `<image_soft_token>`, Qwen3.5's
  `<tts_…>` tokens, and `<bos>`, `<eos>`, `<pad>`, `<unk>` and `<mask>` in the router weren't
  matched either. `docs/validation/control_tokens.py` reads each family's special tokens from its
  model file into `tests/data/control-tokens.json`, and a test checks every one against both
  filters: Qwen3, Qwen3.5, Gemma 4 from the catalog, and Gemma 3, DeepSeek-R1 and Qwen2.5-Coder.
- `evals/run.py` resumes after an interrupted run on Windows: it removes the run's leftover Git
  objects, which are read-only.
- The release notes list every published image. They left out `web-reader`, which 0.4.0 published.
- `aegis.py opencode` under OpenCode 2.x starts the terminal interface with its own server
  (`--standalone`). It attached to OpenCode's shared background service when one was running, such as the
  desktop app's, and that service had no token for the guard: the guard refused it, and the agent had no
  sandbox tools. The launcher also reads the version as the 2.3.0 release build prints it (`opencode v2.3.0`),
  which `--web` refused.
- OpenCode 2.4's new code-mode tools are turned off. `automations` would let an agent schedule a prompt
  or code action that runs later with no one present, and a scheduled prompt would look like the user's
  next message to the breaker. `list_mcp_events` is another of OpenCode's own tools. Checked on 2.4.4:
  with both off, code mode offers only the guard's tools.
- The eval runner reads the release build's version (`opencode v2.4.4`) and runs 2.x with `--standalone`.
  It read that version as not 2.x, so eval runs could attach to the desktop app's background service.
- The guard and the router hold `opentelemetry-api` below 1.46. FastAPI 0.165.1 calls its `get_logger()`
  in a way 1.46.0 no longer accepts, so an image built with it failed every request.

## [0.4.0] - 2026-12-02

Hardening and breadth. The browser interface refuses requests from other sites, shows the Aegis
status, and was signed in to from a real browser. Text shaped like a model's control tokens is broken apart
everywhere, not only in untrusted content. Replies that loop are cut and corrected as they stream. Web sources
(off by default) give a researcher agent headlines, searches and pages from a fixed list, through a reader with
no route out. `nvidia-8gb` and `cpu-only` have measured numbers, the Linux launcher runs under WSL2, and the
Aegis plugins work under OpenCode 2.x. Validation on Windows 11 with an RTX 4070 is in
[docs/validation](docs/validation/0.4.0-windows11-rtx4070/README.md).

Not verified in this release, and left open for later:
- a native Linux run on real hardware with Docker Engine, including the bridge-address binding that keeps
  `llama-server` off the LAN (the launcher was run under WSL2);
- the GitHub upstream with a real token;
- `models suggest` on real AMD and Intel cards (only its parsing is tested);
- the OpenCode 2.x desktop app, which is experimental: no status display, and not through the release checks.

Long replies can still repeat a phrase or a sentence shape below the loop limits; that is left for later.

### Added

- `opencode --web` shows the Aegis status messages in the browser. OpenCode's page doesn't, so the proxy adds a small
  script of its own (`/__aegis/status.js`) that reads the event stream and shows each message in a corner of the page.
- Text shaped like a chat control token (`<|im_start|>`, `<think>`, `<tool_call>` and the like) is broken apart
  in everything the router sends a model, not only in untrusted content. llama-server turned it into the real token,
  so a workspace file or a test's output could start a message that claimed to be the system's.
- A reply that repeats itself is cut where it began to, and the model is asked to go on from there. If it loops
  again it's asked for an ending, and if it still does the reply ends with a note. It covers answers, thinking and tool calls, in every agent. Settings
  are under `loops` in `config/router.yaml`. A phrase that keeps opening paragraphs counts as a loop, and the model
  is told which one. While a reply is well short of a length the user named, the model is asked to go on, not to end.
  The writing audit lists 12 uncited sentences, with a count, rather than
  all of them.
- Web sources, off by default (`AEGIS_WEB_ENABLED=true`): headlines, searches and pages from a fixed list, for
  a new researcher agent. The container that parses pages has no route out; a gateway connects only to listed
  hosts and can't reach private networks. The model never supplies a URL. Lookups run freely until a chat has read
  private data, and `aegis.py web` lists them. Each result's source, date and address are the reader's own record.
  Headlines take turns between sources, and a project's releases are found by its name.
- 251 web sources (from 42): 227 feeds in 17 groups and 24 searches. A search can be added in the list alone
  (`format = "json"`). Headlines wait at most 20 seconds for slow feeds.
- Guard policy can mark a tool `private`, `outbound` or `isolates`. Private reads wait after a chat uses the web. A
  GitHub search waits once a chat has read both private data and untrusted content.
- `models get --only tier0|tier1` fetches and sets one tier's file. `models get --max-gb N`
  refuses, before downloading anything, if the files still missing add up to more than `N` GB.
- `docs/validation/model_check.py`, the release check for the model helper (0.3's E9 as a
  script). It runs the helper from a separate checkout, so the main `.env` is never touched, and it
  hard-links files you already have instead of downloading them. Every download goes through
  `--max-gb`. It stops before downloading anything if a setup step fails. In 0.3, a failed shell
  link meant E9 downloaded 7.36 GB more than was approved. The script also removes only the
  folders it created itself.
- `opencode --web --no-browser` doesn't open a browser. The launcher now opens it on the checked
  port itself, never on OpenCode's own.
- The Aegis plugins work under OpenCode 2.x as well as 1.x. Each file's only export is a default
  object, with `server` for 1.x and `id` and `setup` for 2.x. Under 2.3.0, chat tags cover
  code-mode calls, forks (which share their source chat's guard session) and subagents. The status
  display doesn't work under 2.x yet: 2.x gives toasts only to GUI and TUI plugins.
- Measured numbers for `nvidia-8gb` and `cpu-only`, both from an RTX 4070 machine. `nvidia-8gb`
  fixed 17 of 18 eval runs, and its tiers took about 6.1 GB of GPU memory. `cpu-only` fixed 12 of
  12, at a median of 267 s per run. They are in each profile's `[measured]` block, the evidence
  is in `docs/validation/8gb-and-cpu-2026-11-27-windows11-rtx4070/`, and the catalog marks
  Qwen3.5-4B Q6_K, Qwen3.5-4B Q4_K_M and Qwen3.5-9B Q4_K_M as `measured`. Both profiles stay
  `tested = false`.

### Changed

- The code worker, the math-physics worker and the writing auditor run on the mcp 2.x SDK
  (`mcp>=2.3.0,<3`), where `FastMCP` is now `MCPServer`. Tool results and errors look the same
  to the guard. mcp 2 caps request bodies at 4 MiB; the code worker raises that to four times
  its 2 MB edit limit, so large edits still fit.
- The release workflow uses the new major versions of the Docker actions: setup-qemu v4,
  setup-buildx v4, login v4, metadata v6, build-push v7.
- Higher minimum versions: fastapi 0.165.0, ruff 0.17.5, sympy 1.14.0, pint 0.25.3 (0.26.2 in
  the math worker); then ruff 0.17.6, pyyaml 6.0.4 and uvicorn 0.54.0.
- The earlier checks said the browser interface showed Aegis status toasts; they only listened for the event,
  and OpenCode 1.19.5's page doesn't show it. The proxy now shows it (above). Evidence:
  `docs/validation/browser-sign-in-2026-11-30-windows11/`.

### Fixed

- Tools of untrusted servers work in OpenCode: they declared a structured output that quarantine doesn't keep, and
  OpenCode refused the answers. This affected web sources and GitHub.
- `up` recreates services whose mounted config changed. After an upgrade, the router went on with the old one.
- `approve` and `deny` say when no waiting call has that ID.
- Long chats no longer end in a context overflow. OpenCode wasn't told how much the models hold, so it never
  summarized a chat in time. The launcher passes the profile's limits, and `config/opencode.json` has a default
  that is safe on every profile. Summaries use tier 1 with thinking off (`aegis-summary`).
- Two requests that each fit the context could overflow it together, and fail together: llama-server's slots
  share it. Each tier now takes one request at a time, and the next one waits. A profile can set `--parallel`.
- The router refused prompts that fit, because it counts four characters a token. It now refuses only what
  can't fit, and leaves the exact count to llama-server.
- The router stops a request whose client has left. One that wasn't streamed ran on to its end.
- Linux with Docker Desktop (for example under WSL2): `up` bound llama-server to Docker's bridge
  address, which that machine doesn't have. It now uses `127.0.0.1` there. Evidence:
  `docs/validation/linux-wsl2-2026-11-30/`.
- `up` fails as soon as a llama-server it started exits. It used to wait out its timeout.
- `doctor` warns when llama-server lists no GPU for a GPU profile, as a CUDA build does without its
  runtime files. The guide says where they go on Linux.
- The eval suite's `manifest.json` names the profile the tiers were started with. It took the
  name from `.env`, which was wrong after `up --profile`. `up` records the profile, `down` clears
  it, and the manifest says `unknown` when `up` didn't start both tiers.
- The guide's explanation of why the OpenCode 2.3.0 desktop app hangs was wrong. The app starts
  its background service without `AEGIS_CLIENT_TOKEN`, and the service reads the token from its
  own environment. So the guard refuses the connection, and the agent loops without Aegis tools.
  GUIDE §8 now says how to give the app that environment, and what's still missing under 2.x:
  OpenCode 2.x doesn't load the Aegis plugins. The investigation and a draft upstream report are
  in `docs/validation/opencode2-service-2026-11-27-windows11/`.
- `opencode --web`: after a canceled sign-in, the Reload button on Chrome's error page was refused as
  cross-site, and so was every refresh after it, until the browser was closed. Those requests are
  still refused, but a refused page load now shows a page with a link to the sign-in. The page
  can't be framed and doesn't redirect.
- `opencode --web`: the proxy reads a refused request's body, within limits, before it closes the
  connection. On Windows the client could get a reset instead of the 403.

### Security

- Untrusted content could forge chat control tokens: llama-server reads text such as `<|im_start|>` in a message as
  the real token. Quarantine breaks it apart, before and after the extractor, and the router in everything else.
- The text of a protocol error from an untrusted server reached the model without quarantine or taint. It is now
  withheld, and the chat is tainted.
- Under OpenCode 2.x, the Aegis agents can no longer reach OpenCode's own code-mode tools. 2.x's
  `execute` tool can call them, and the permission rules don't cover them. In the audit, one of
  them, `worktree_create`, ran `git` on the host. `config/opencode.json` turns off all eight by
  name: worktree create, remove and list, session move and rename, models, and the two MCP resource
  tools. `fetch` inside code mode was already refused, because the config denies `webfetch`.
  Evidence: `docs/validation/opencode2-plugins-2026-11-27-windows11/`.
- `aegis.py opencode --web` puts an origin check in front of OpenCode's browser server
  (`aegis_web.py`, standard library only). OpenCode now runs `serve` on a spare loopback port. The
  port you open refuses:
  - a `Host` that isn't this port on a loopback name (DNS rebinding);
  - another site's `Origin`, or, without one, its `Sec-Fetch-Site` or `Referer`;
  - a POST, PUT, PATCH or DELETE without JSON and without a same-origin `Origin`.

  Everything else passes through, including the password, the event stream and the terminal's
  WebSocket. In 0.3, a cross-site POST that carried the cached password created a session
  (0.3.0's E8). It is now refused, and `web_check.py` judges it.

## [0.3.0] - 2026-11-20

From a fresh machine to a working agent in the browser. `aegis.py models` detects the GPU,
suggests a profile, and downloads its model files, checked against pinned SHA-256 hashes.
`aegis.py opencode --web` opens OpenCode's browser interface with the guard in front of every
tool, and a setup guide walks through all of it. In the browser, each chat now gets its own guard
session, titles are short again, and the status display follows the current chat. Validation on
Windows 11 with an RTX 4070 is in
[docs/validation](docs/validation/0.3.0-windows11-rtx4070/README.md).

Not verified in this release, and left open for later:
- a native Linux run on real hardware, including the bridge-address binding that keeps
  `llama-server` off the LAN;
- the GitHub upstream with a real token;
- `models suggest` on real AMD and Intel cards, and on Linux (only its parsing is tested);
- signing in to `opencode --web` from a real browser (the validation drives the same HTTP API
  with the same password);
- the OpenCode 2.x desktop app, whose built-in server hangs on every turn with this stack.

CI covers Linux with a stub model, and GitHub content through a fixture server. See
[PLAN.md](docs/PLAN.md#9-milestones-and-acceptance-criteria).

### Added

- A model helper, `python aegis.py models`:
  - `suggest` detects the GPU and its memory (NVIDIA through `nvidia-smi`; AMD and Intel through
    the Windows registry, or `/sys` and `lspci` on Linux) and the system RAM, and suggests a profile.
  - `get` shows what it will download and asks first, checks the free disk space, downloads from
    Hugging Face with resume, checks each file's size and SHA-256, and writes the profile and model
    paths into `.env`. Files already present are checked, not fetched again.
  - `list` shows the catalog, and `verify` re-checks the files `.env` points at.

  The files come from a new catalog, `config/models.toml`, which pins each one by repository, file
  name, size and SHA-256, and each profile names its two files with a `download` key. Only the
  `nvidia-12gb` files are measured; the rest are the profiles' untested candidates.
- `python aegis.py opencode --web [PROJECT]` opens OpenCode's browser interface on `127.0.0.1`:
  - with the Aegis config and plugins;
  - protected by a generated password, kept in `.aegis/tokens.env`;
  - with a private OpenCode data folder under `.aegis/opencode-web`.

  `--port` picks the port (default 4096). It needs OpenCode 1.x, and was checked on 1.19.5.
- `docs/GUIDE.md`, a setup guide from a fresh machine to the browser interface: choosing a profile
  for your GPU, finding and verifying its model files, starting the stack, loading a repository,
  and working in the browser. It also says why the OpenCode desktop app (2.3.0) doesn't work with
  Aegis yet, and why adding Aegis only as a model provider leaves out the guard.
- `docs/validation/web_check.py`, a release check for the browser interface: sign-in, loopback
  only, a cross-site request, two chats with their own guard sessions, titles, and status toasts.

### Changed

- `.env.example` leaves `AEGIS_PROFILE` empty instead of presetting `nvidia-12gb`, so
  `models get` uses the profile `models suggest` picks and writes it in. `doctor` warns when no
  profile is set, since `up` then falls back to `cpu-only`.
- `models get` fetches and checks a file once when both tiers use it.

### Fixed

- Chat titles in OpenCode are titles again, not tier 0's reasoning. With thinking on, the 4B
  model answered "write a title" with a page of "Okay, the user wants a title…", which became
  every chat's title and kept tier 0 busy for a minute or more on the CPU. The `aegis-fast` alias
  (OpenCode's small model, used for titles and summaries) now turns thinking off, as the extractor
  already did: titles take about 9 tokens.
- The status plugin (`aegis-hud.ts`) shows the current chat's guard state: budget, untrusted
  content, a tripped breaker, and approvals waiting. It used to show the lowest budget across all
  sessions. It now speaks only when one of those changes or the budget runs low, not after every
  call. It reacts only to guard tools, and the plugin files export nothing else, since OpenCode
  runs every export as a plugin.
- Chats in one OpenCode server no longer share a guard session.
  - **The problem:** OpenCode keeps one MCP connection for its whole life, so in the browser GUI
    every chat counted against one circuit breaker, one call budget, and one taint flag. A second
    chat's first test run could be stopped by the first chat's history.
  - **The fix:** a new plugin, `.opencode/plugins/aegis-chat.ts`, tags each guard call with its
    root chat, signed with the client token. The guard verifies the tag, keeps separate state per
    chat, and strips the tag before the call reaches a worker. It refuses a tag that doesn't
    verify, and treats untagged calls as before.
  - **Loading it:** `aegis.py opencode` and `aegis.py env` now set `OPENCODE_CONFIG_DIR` to
    `.opencode`, so OpenCode loads the plugins in `.opencode/plugins`. Until now they weren't
    loaded at all, including the status display.

## [0.2.0] - 2026-11-17

Makes the coding loop work with small local models, and measures it. The builder gets an exact
find-and-replace edit tool, which on its own took a 4B model from 1 to 9 fixes in 10 on a
one-line bug. An eval suite in the repository now scores the agent end to end. The 12 GB
profile's recommended 9B model is measured with it. `workspace prepare` lets the sandbox run tests
that import packages. Validation on Windows 11 with an RTX 4070 is in
[docs/validation](docs/validation/0.2.0-windows11-rtx4070/README.md).

Not verified in this release, and left open for later: a native Linux run on real hardware
(including the bridge-address binding that keeps `llama-server` off the LAN), and the GitHub
upstream with a real token. CI covers Linux with a stub model, and GitHub content through a
fixture server. See [PLAN.md](docs/PLAN.md#9-milestones-and-acceptance-criteria).

### Added

- `code__replace_in_file(path, old, new)`: replaces one exact piece of text in an existing
  workspace file. `old` must appear exactly once; when it doesn't, the error says why (more than
  one match, or a match that differs only in indentation) without loosening the match. If `old`
  still has `read_file`'s line numbers, as models that call tools from code (OpenCode's code mode)
  send it, the numbers say which lines to replace, and the text after them must be exactly those
  lines. A line that only looks numbered, such as TSV data, is matched as text. It refuses files
  over 2 MB, files that aren't UTF-8, and a `new` with half of a surrogate pair. It never writes
  under `.git` or outside the workspace, even through a symlink, since Git runs settings and hooks
  from `.git` on its next command. It is mutating and a progress tool in the policy, like
  `apply_patch`, and the planner can't use it. The builder prompt now prefers it to diffs. In an
  A/B with Qwen3-4B on OpenCode 1.19.5, 10 runs per arm: with the same neutral prompt, turning
  the tool on took the builder from 1 to 9 of 10 on a one-line bug, and from 0 to 3 of 10 on a
  two-edit bug; the new prompt and the tool together against `main` were 10 against 2, and 6
  against 1. On 2.3.0 the builder fixed the one-line bug in 6 of 10 runs, the same before and
  after the line-number handling
  ([evidence](docs/validation/replace-in-file-2026-11-14-windows11-rtx4070/README.md)).
- `read_file` and `replace_in_file` split lines the same way: only on `\n`, with a trailing `\r`
  dropped from what `read_file` shows. Text copied from `read_file` matches in files with CRLF,
  mixed line endings, form feeds or Unicode line separators, and an LF edit to a CRLF line keeps
  it CRLF.
- Evidence for OpenCode 1.19.5 and 2.3.0 on Windows 11 with an RTX 4070, in
  `docs/validation/opencode-2026-11-14-windows11-rtx4070/`: the tools each agent is offered
  before and after the hardening below, probes, and ten coding-loop walkthroughs with their
  audit rows. `docs/PLATFORMS.md` names the OpenCode versions checked.
- An eval suite in `evals/`: `python evals/run.py` asks the builder agent to fix six small broken
  projects through the real harness and scores each run by applying its exported diff to a clean
  copy and running the tests. The projects cover one wrong line, two edits in one function, a CRLF
  file, bugs in two files, a missing module, and tests that import a package. It compares builder setups (arms) with interleaved
  runs, resumes an interrupted batch, and records the commit, OpenCode version, model files and
  GPU load with the results. `tests/test_evals.py` checks in CI that every fixture fails as given
  and passes with its reference fix.
- `python aegis.py workspace prepare` installs the loaded project's dependencies, so the
  sandbox's checks can run tests that import packages. The code worker reads them from
  `requirements*.txt` and `pyproject.toml` (dependencies, dev/test extras and dependency groups).
  A one-shot `workspace-prepare` container installs them into a separate `aegis-venv` volume,
  which the worker mounts read-only. That container has network access but never sees the
  repository, holds no tokens, and shares no network with the stack. It installs wheels only
  unless `--allow-source-builds` is given, and refuses pip options, URLs, and paths. The CI smoke
  test checks all of this against the real containers. A new eval fixture, `pace`, needs it.

### Changed

- The OpenCode config denies every OpenCode tool that reaches the host, the web, or other
  agents (`read`, `glob`, `grep`, `list`, `lsp`, `skill`, `websearch`, `codesearch`,
  `external_directory`, and `task`, on top of `edit`, `bash`, and `webfetch`), disables the
  built-in `build`, `plan`, `general`, and `explore` agents, lists only the local models, and
  makes `planner` the default agent. The planner may delegate only to the verifier. Checked on
  OpenCode 1.19.5 and 2.3.0.
- The agent prompts say that workspace paths are relative to the workspace root, never host
  paths.
- The `nvidia-12gb` profile has measured numbers for its first tier 1 candidate, Qwen3.5-9B Q6_K,
  on an RTX 4070: about 51 tokens/s and 8.8 GB peak for the whole card. In the eval suite it fixed
  14 of 15 runs against 10 of 19 for Qwen3-4B, including 11 of 12 runs of the two-edit and
  new-module fixtures, which the 4B never fixed
  ([evidence](docs/validation/12gb-tier1-2026-11-17-windows11-rtx4070/README.md)). The profile
  stays `tested = false` until a second person reproduces the numbers.

### Fixed

- `aegis.py workspace export` keeps CRLF line endings. It read Git's diff in text mode, which
  turned CRLF into LF, so a patch for a file with CRLF line endings didn't apply to the user's
  repository.
- `code__apply_patch` accepts a diff that is missing its final newline or has miscounted
  hunk headers (`git apply --recount`). Both are common in small models' diffs, and git rejected
  them as corrupt. Removed and context lines must still match the file exactly.
- Release notes now link repository files at the release's tag (relative links broke on the
  release page) and leave out the changelog's link definitions.
- The 0.1.0 validation report explains that its commit hashes are from the squash-merged
  validation branch, and lists how the released code differs from what was validated.

## [0.1.0] - 2026-11-13

The first release. The control plane (router, guard, sandboxes, launcher) is complete and
tested end to end on a real model. Expect configuration and APIs to change before 1.0.

### Added

- **Launcher** (`aegis.py`, standard library only): `doctor`, `profiles`, `up`, `down`,
  `status`, `pending`, `approve`, `deny`, `reset`, `workspace load` and `export`, `opencode`,
  `env`, and `--version`. `up --pull` runs the published, signed images instead of building.
- **Model router**: OpenAI-compatible endpoint with the `aegis-reasoner`, `aegis-fast`, and
  `aegis-extractor` aliases, task-header routing, prompt-size escalation, token caps, streaming
  pass-through, and a JSON schema forced on the extractor.
- **MCP guard proxy**: one Streamable HTTP MCP endpoint (protocol versions 2025-03-26 through
  2025-11-25) in front of every tool server; canonical call hashing; repeat, oscillation, and
  near-miss loop breakers; budgets; session taint; quarantine of untrusted output through the
  extractor; single-use approvals; SQLite audit ledger; client and admin tokens.
- **Sandboxes**: `code-worker` (workspace volume, allowlisted pytest, ruff, mypy, compileall),
  `math-physics-mcp` (SymPy, pint, SciPy; every computation in its own process with a
  wall-clock limit), and `writing-auditor` (FTS5 search, hashed chunks, quote verification,
  draft audit). Each runs read-only, without capabilities, on its own internal network.
- **Hardware profiles** for CPU, NVIDIA 8 to 24+ GB, AMD 16 GB, 24 GB, and 128 GB unified
  memory, and Intel Arc 12 and 16 GB.
- **OpenCode integration**: drop-in configuration, least-privilege agents, and a status plugin.
- **Tests**: unit tests for every policy decision; HTTP-level tests of the guard (including a
  scripted prompt-injection fixture) and router; a full-stack smoke test that runs in CI with a
  stub model and checks quarantine, approvals, the breaker, the math time limit, and sandbox
  isolation (no internet, no router, no peers, read-only root).
- **Release pipeline**: multi-architecture images on GHCR with SBOMs and build provenance,
  signed keylessly with Sigstore; release notes from this file.
- **Project documents**: plan, threat model, platform guide, model loadouts, governance,
  contributing guide (DCO), code of conduct, and security policy.

### Changed

- Container images use Python 3.15.
- The extractor schema bounds every field (`maxLength`, `maxItems`), and tier0's output cap is
  6,144 tokens, so a maximal extraction always finishes.
- The extractor alias turns model thinking off (`reasoning: off` in `config/router.yaml`), and
  every tier0 profile passes `--reasoning-budget 0`. Thinking models reason before the JSON
  grammar applies, which used up the token budget in validation.
- `aegis.py up` waits until every container is healthy before it returns.

### Fixed

Found by the hardware validation on Windows 11 with an RTX 4070 (see
[docs/validation](docs/validation/0.1.0-windows11-rtx4070/README.md)):

- `workspace load` failed with Git's "dubious ownership" error whenever the host user's ID
  differed from the sandbox's (always on Windows, usually on Linux).
- `aegis.py status` right after `up` could find the guard not yet listening.
- The circuit breaker stopped the ordinary fix loop: running a check, applying a patch, and
  running the same check again tripped the retry rule. A successful call to a tool marked
  `progress` in `config/policy.yaml` (applying a patch, resetting the workspace, reindexing the
  vault) now starts a new epoch for the loop rules. The budget and the failure streak still span
  the session, so repeated failed fix attempts still trip the breaker.
- `aegis.py deny` printed "denyd".

### Security

- Every published port binds to loopback, and llama-server binds to loopback (Windows) or the
  container bridge (Linux).
- The guard and its admin API require separate tokens that sandboxes never receive.

[Unreleased]: https://github.com/madkatomega-sys/aegis-local/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/madkatomega-sys/aegis-local/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/madkatomega-sys/aegis-local/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/madkatomega-sys/aegis-local/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/madkatomega-sys/aegis-local/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/madkatomega-sys/aegis-local/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/madkatomega-sys/aegis-local/releases/tag/v0.1.0
