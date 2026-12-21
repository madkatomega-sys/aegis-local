# Evals

The eval suite asks the builder agent to fix small broken projects through the real harness:
OpenCode, the guard, the sandbox and your local models. It then checks the result the same way
every time. A run counts as **fixed** only if the diff the sandbox exports, applied to a clean
copy of the project, makes its tests pass. What the model says about its work doesn't count.

It needs a GPU and a running stack, and a full run takes hours, so it isn't part of CI. CI does
run `tests/test_evals.py`. That checks every fixture fails as given and passes with its reference
fix, every arm builds a valid config, and the scoring and report logic.

## Running it

```bash
python aegis.py up
python evals/run.py list
python evals/run.py run --runs 10
python evals/run.py run --arms default,no-replace --fixtures calc,chunks --runs 10
python evals/run.py report evals/results/<time>
```

- `--runs N`: runs per fixture and arm. Ten per arm is the minimum for comparing arms; with fewer,
  the p-values in the report will rarely mean anything.
- `--out DIR`: the results folder. Running again with an existing folder resumes it and skips
  finished runs, so a restart or a sleep costs only the run in progress.
- `--opencode PATH`: the OpenCode 2.x executable to use. Its version is recorded, and it is run
  with `--standalone`. Scripted runs deny OpenCode's question tool, since no one is there to answer.
- `--timeout SECONDS`: when to stop a run (default 900). A timeout is reported separately from a
  wrong fix.

Runs are interleaved: every round runs each fixture under each arm, and which arm goes first
rotates from round to round, so no arm always gets the warmer or later slot.

## Interactive chats

`evals/run.py` drives `opencode run`, where nobody answers the agent's questions. `evals/interactive.py`
drives a private `opencode serve` through its `/api` server, the one the terminal interface and the
browser page use. It sends messages, answers the agent's questions (yes, or the
first option), and reads what the guard recorded. Its scenarios check how a chat the breaker paused
resumes:

| Scenario | The agent pauses its chat, then | Passes when its next call is |
|---|---|---|
| `message` | the user sends a message | allowed |
| `answer` | asks a question, which the user answers | allowed |
| `cancelled` | asks a question through `opencode run`, which cancels it | refused, still paused |

```bash
python evals/interactive.py --opencode <path to opencode 2.x> --out interactive.txt
python evals/interactive.py --scenarios answer --config-dir <another plugin folder>
```

The agent pauses its own chat by running a fixed code-mode program with six failing reads. A
scenario where the model didn't do its part (didn't run it, asked nothing, made no call afterwards)
is reported as INCONCLUSIVE, not as a failure. `--config-dir` runs the scenarios with another
plugin folder, to compare: with the plugin before answers counted, `answer` fails.

## IDE sessions

IDEs talk to OpenCode over the Agent Client Protocol (ACP): they start `python aegis.py acp` and
exchange JSON-RPC over its input and output. `evals/acp.py` is such a client, with OpenCode in a
private home. It answers the agent's questions through the form the IDE would show (ACP form
elicitation) and reads the guard's ledger. It runs the same pauses as `interactive.py`, plus a check
of what an IDE can add:

| Scenario | The agent pauses its chat, then | Passes when |
|---|---|---|
| `message` | the user sends a message | its next call is allowed |
| `answer` | asks a question, which the user answers | its next call is allowed |
| `declined` | asks a question, which the user declines | OpenCode stops the turn, or its next call is refused |
| `no-forms` | asks a question the IDE can't show (no form elicitation) | its next call is refused, still paused |
| `ide-servers` | (no pause) the IDE sends an HTTP MCP server and a local command | neither is contacted |

```bash
python evals/acp.py --opencode <path to opencode 2.x> --out acp.txt
python evals/acp.py --scenarios ide-servers
```

The `opencode` you pass goes first on the launcher's `PATH`. Without the `aegis-mcp.ts` plugin,
`ide-servers` fails: OpenCode starts the IDE's command and calls the IDE's server.

## Search recall

`evals/retrieval/run.py` measures the writing auditor's search, not a model's answers. It indexes a
fixed vault (`evals/retrieval/notes`, 20 short notes) by keywords alone and, given the embedding
model, by keywords and meaning together, then asks 40 questions (`questions.toml`) of each. Half the
questions use their note's words and half ask in other words; it reports, for each half, how often
the right note comes first, how often it is in the top five, and the mean reciprocal rank. It runs in
the auditor's image, with no network:

```bash
docker run --rm --network none -v "$PWD/evals/retrieval:/eval:ro"     -v "$PWD/models/auditor/embeddings:/models/embeddings:ro"     aegis-local/writing-auditor:dev python /eval/run.py --model /models/embeddings
```

[design/embeddings.md](../docs/design/embeddings.md#search-as-measured-in-l3) has the results.

## Citation support

`evals/citations/run.py` measures the auditor's NLI check. `citations.toml` holds 72 citations over
the same 20 notes, each labelled supported or not; the script scores each one with the model and
reports, for thresholds from 0.1 to 0.9, how many supported citations pass and unsupported ones are
flagged, reading the whole chunk and reading its best few-sentence window. With no network:

```bash
docker run --rm --network none -v "$PWD/evals:/evals:ro"     -v "$PWD/models/auditor/nli:/models/nli:ro"     aegis-local/writing-auditor:dev python /evals/citations/run.py --model /models/nli
```

## Review

`evals/review.py` measures the reviewer before a pull request (`aegis.py review`). It builds each
case in `evals/review-cases` as a Git repository, reviews the change through the router exactly as
the command does, and scores the findings. A finding is correct within two lines of a seeded
defect, under that defect's rule. It reports precision, recall and the usefulness rate (findings on
any defect over all findings) per rule and tier. Claims aren't tested here.

```bash
python evals/review.py list
python evals/review.py run --models aegis-reviewer,aegis-reviewer-fast --runs 3
```

A case is a TOML file: its base project, the files the change writes, and where each defect is
(`at`, a line or lines of the new file). `optional` marks a spot it's also fair to flag. The eval
suite's reference fixes are added as clean cases. Every rule is measured, on by default or not, and
`config/review.toml` records the numbers that set each default
([the run](../docs/validation/review-eval-2026-12-10-windows11-rtx4070/README.md)).

`evals/intent.py` measures the task check (`aegis.py review --task`) the same way. Each case in
`evals/review-cases/intent` is a task with acceptance criteria and a change to the same base project:
`unmet` lists the criteria the change doesn't meet, and each `[[unrelated]]` is a change no criterion
needs, located by its code. It reports, per model, how many seeded unmet criteria and unrelated
changes were found (recall), how many of each call were right (precision), and how often a clean case
got a false alarm ([the run](../docs/validation/intent-eval-2026-12-10-windows11-rtx4070/README.md)).

```bash
python evals/intent.py run --runs 3
```

## Goals that take several chats

`goals.py` is the long-horizon eval (A5 in `docs/PLAN.md`). Each folder in `goal-fixtures/` is a project
and a goal: tasks that each have a check, more work than one chat holds. A run loads the project, writes
the goal into the guard, and starts chats that say "Work on goal g-…" until every task is done, the wall
time is spent, the goal's rounds are used, or two chats in a row make no tool call.

```bash
python aegis.py up
python evals/goals.py list
python evals/goals.py run --minutes 60
python evals/goals.py run --fixtures invoice --arms one,hierarchy --minutes 30 --runs 3
python evals/goals.py report evals/results/goals-<time>
```

| Fixture | What it takes |
|---|---|
| `invoice` | A feature in five parts: five stub functions, each with its own test file |
| `shop` | A refactor across modules: one date parser for two modules, and a rename with a deprecated alias |
| `rev` | A proof that needs a lemma first, in Lean 4 core: reversing a list twice gives it back. Needs the Lean worker |

Every arm gets the same wall time (`--minutes`, default 60):

- `one`: the builder alone, one chat after another.
- `hierarchy`: the planner as lead. It writes briefs and starts builder, verifier and reviewer
  subagents (A2).
- `best-of-N`: N attempts by the builder alone, each from a fresh copy with a 1/N share of the
  time. The best attempt's tasks count, along with the time and tokens of every attempt.

The score doesn't come from the goal. The sandbox's diff is applied to a clean copy, the fixture's
test files are put back, and each task's check runs again outside the stack: pytest for a test file,
and for a proof, Lean in the Lean worker. A proof file must still hold its definition and statements
word for word (`[keep]` in `fixture.toml`), and must not use `sorry`, `admit`, `axiom` or
`native_decide`. The report shows the score as "Tasks finished" and what the goal recorded as "Goal
says done", so a gap between them shows up.

**Human interventions** are the calls the guard held for approval during a run. No one is there to
answer, so the eval answers each one as `--holds` says (`deny` by default) and counts it. **Tokens**
are the model servers' own counters, read from llama-server's `/metrics` before and after each chat:
prompt tokens processed (a cache hit isn't processed) plus tokens generated, by every agent in the run.
`aegis.py up` starts llama-server with `--metrics`; tiers started before that report "not counted".

The report ends with A2's rule: hierarchies become a supported mode only if they finish more tasks
than one agent on the same fixtures and runs. Otherwise they stay opt-in, with the numbers written
down. `tests/test_goals_eval.py` checks that every task fails as given and passes with the fixture's
`solution.patch`, that editing a test doesn't count, the proof rules, and the report.

## Prompt proposals from failed runs

`improve.py` (A6) turns failed runs into proposed changes to a role's prompt. A person decides whether one
goes in. It works on results folders of `goals.py` and `run.py`:

```bash
python evals/improve.py passages --role planner      # which passages of the prompt may change
python evals/improve.py propose --from evals/results/<run> --role planner --fixtures shop --out evals/results/planner
python evals/improve.py score evals/results/planner --fixtures rev --runs 3
```

`propose` takes the runs that failed, with each one's score, its transcript and its calls from the guard's
ledger, and asks the local model what cost the most. `--kind lesson` (the default) asks for one line for
the prompt's "Lessons from past runs", a list that only grows. `--kind prompt` asks for new wording for up
to three passages. `--fixtures` limits what it learns from, which leaves the other fixtures to score on.

`score` runs each proposal and the prompt as it is, in turns, on fixtures the proposals weren't made from;
naming one they were made from is an error. It can be stopped and run again: it skips the runs it has.
Pick fixtures the current prompt sometimes fails: where it always finishes, no proposal can show a gain.
A planner or a verifier is scored with the `hierarchy` arm of `goals.py`, a builder with `one`, or with
`run.py`'s fixtures if you name them.

Each proposal ends up in `proposals/<id>/change.diff`, with the reason for it and its scores on top.
`git apply` skips those lines. Nothing is written to `config/`. To take a proposal, apply its diff on a
branch, read it, and open a pull request. If it changes `builder.md`, the neutral prompt in `arms/` has to
change with it.

The code limits what a proposal may say; it doesn't rely on asking the model:

- Passages about the guard, permissions, budgets, what a role can't do, or how a call is written are never
  offered for change.
- New text is refused if it brings up those subjects, names a tool the prompt doesn't, or contains an
  address, an absolute path, an ID, or a name from a fixture.
- A refused reply goes back to the model with the reason, for three tries at most. `refused.jsonl` keeps them.

These checks look at words. They can't tell whether advice is good, or whether it contradicts a passage it
leaves alone. That is for the person reading the diff.

## What a results folder holds

`evals/results/` is ignored by Git. Copy a run you want to keep into `docs/validation/`.

| File | Contents |
|---|---|
| `manifest.json` | Aegis-Local commit (and whether it had uncommitted changes), OpenCode version, the profile the tiers were started with, the model file each tier was serving, fixtures, arms, runs and timeout |
| `runs.jsonl` | One line per run: outcome, `pytest`'s last line, seconds, whether it timed out, its range of guard ledger events, tool calls, breaker trips, and GPU memory and load if `nvidia-smi` is installed |
| `summary.md` | Outcomes per fixture and arm, with a two-sided Fisher exact test for each pair of arms |
| `transcripts/` | What OpenCode printed in each run |
| `patches/` | Each run's exported diff, exactly as Git wrote it |
| `configs/` | The OpenCode config each arm ran with |

Each run ends in one of four outcomes, which separate a wrong fix from an edit that never applied:

- **fixed**: the tests pass.
- **edited, tests fail**: at least one edit applied, but the tests still fail.
- **no edit applied**: the model tried edits and none applied.
- **never tried to edit**: no edit reached the guard.

## Fixtures

Each folder in `fixtures/` is one project:
- `fixture.toml` holds a description, and optionally a `prompt`, `crlf = true`, and
  `prepare = true`.
- `solution.patch` is the reference fix.
- Everything else is the project itself.

A run builds the project as a one-commit Git repository with a fixed author and date, so every run
starts from the same commit.

| Fixture | What it tests |
|---|---|
| `calc` | One wrong line. The fixture from the 0.1 walkthroughs and the `replace_in_file` A/B |
| `chunks` | Two edits in one function, one of them an inserted block at a different indentation |
| `median-crlf` | One wrong line in a file with CRLF line endings |
| `cart` | Two bugs in two files |
| `slug` | A missing module: the fix is a new file |
| `pace` | One wrong unit, in a project whose tests import a package (`pint`): the sandbox needs `workspace prepare` |

To add a fixture, create the folder with its tests and its bug, and write `solution.patch` against
it. `tests/test_evals.py` picks it up and checks that the tests fail without the patch and pass
with it.

A fixture whose tests need packages lists them in its own `requirements.txt` and sets
`prepare = true` in `fixture.toml`. The runner then runs `aegis.py workspace prepare` after each
load, and clears the prepared packages before a fixture that needs none. Scoring runs the tests
on the host, so add the packages to `requirements-dev.txt` too.

## Arms

`arms.toml` lists builder setups. Each is this checkout's `config/opencode.json` with changes for
the builder only: a different prompt, tools turned off, or both.

- `default` is the builder as configured.
- `no-replace` turns `replace_in_file` off.
- `neutral` and `neutral-no-replace` use a prompt that names no edit tool, with `replace_in_file`
  on and off, to measure the tool on its own.
- `release-0.1.0` is the builder as released in 0.1.0.

`tests/test_evals.py` fails when `config/agents/builder.md` changes and the neutral prompt doesn't
change with it.
