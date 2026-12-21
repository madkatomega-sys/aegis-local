# Planner programs: per-value taint, step 2 (G7)

Status: **a design, not built.** The cost measurements come from a probe on this machine
([planner probe](../validation/planner-probe-2026-12-17-windows11-rtx4070/README.md)). Nothing in the guard
runs a program yet.

## The gap this closes

Taint is per chat. Once a chat reads untrusted content, every mutating call in it waits for the user
(`when_tainted`). Step 1 ([per-value-taint.md](per-value-taint.md)) added `when_carrying`. In a tainted chat
it holds only the calls whose arguments copy untrusted text, but it matches text, and it misses five
things ([THREAT-MODEL](../THREAT-MODEL.md#known-limitations)):

1. influence without copying: a page says "delete the tests", and the model writes its own patch that does it;
2. rewording;
3. short fragments, one per call;
4. encoding and translation;
5. text that left the chat and came back in a new one.

The first is the one that matters, and it is why `when_carrying` can never be the default. Matching
text can't see why a model chose an action. To see that, the guard has to know where each value came
from before the model reads anything an attacker wrote.

## What CaMeL does

CaMeL ([Debenedetti et al., "Defeating Prompt Injections by Design", 2025](https://arxiv.org/abs/2503.18813))
splits the agent in two:

- **A privileged model (P-LLM)** writes a program in a restricted Python from the user's request alone.
  It sees only the request and its own code, never what a tool returns.
- **A quarantined model (Q-LLM)** has no tools. It turns text into a value of a given schema, with
  one extra field saying whether it had enough information. It can't tell the P-LLM what it is missing,
  because that message could itself be an injection.
- **An interpreter** runs the program. It tracks a dependency graph for every value, and gives each value
  capabilities: its sources (the user, a tool) and who may read it.
- **Policies** check each tool call against the capabilities of its arguments before it runs. The paper
  blocks a call that breaks one, and expects a real deployment to ask the user instead. A strict mode
  also counts the condition of an `if` or a loop as a dependency of what happens inside it.

On the AgentDojo benchmark the authors report 77% of tasks solved with provable security, against 84%
undefended (v2, with newer models). How much utility was lost varied by model. Under attack, with Claude
3.5 Sonnet on the median task, CaMeL used about 2.8 times the input tokens and 2.7 times the output
tokens of plain tool calling. The authors list what it can't do:

- tasks where the data decides what to do;
- under-documented tools;
- a Q-LLM short of context;
- side channels, such as one bit leaked through an exception;
- the work of writing policies;
- people tiring of confirmations.

They also say plainly that prompt injection isn't solved.

## How it maps onto Aegis

Most of the parts already exist.

| CaMeL | Aegis today | What a planner adds |
|---|---|---|
| Q-LLM | The extractor (`aegis-extractor`, tier 1, no tools, a JSON schema) quarantines every untrusted result | `extract(value, schema, question)`: the same alias, with the schema written by the program |
| Interpreter | None. OpenCode 2.x's code mode runs the model's JavaScript inside OpenCode, and each `tools.aegis.*` call reaches the guard alone, so the guard can't see a value pass from one call to the next | The guard runs the program itself, so every value it hands out is one it made |
| Capabilities | One taint per chat, shared by the agent tree (A3). Fingerprints of untrusted text (L1) | Sources per value: `user`, or the servers it came from (`web`, `github`, …) |
| Policies | Tool rules: `mutating`, `approval`, `when_carrying`, the outbound modes | A new setting on each mutating or outbound rule, `dependent`: what happens when an argument, or the branch the call sits in, depends on an untrusted source |
| P-LLM | The A2 lead already plans: it reads the goal and hands out briefs | A chat that answers with one call, `plan__run(program)` |

### The program

A planner chat gets one tool, `plan__run`, whose argument is a program in a small Python subset. The guard
parses it with Python's `ast` module and runs it with its own interpreter, not with `exec`. The subset is:

- **Statements:** assignment, `for` over a list, `if`/`elif`/`else`, and calls. No `def`, `class`,
  `import`, `while`, `try`, `with`, `lambda` or comprehensions.
- **Calls:** tools, with keyword arguments only, as `code.read_file(path=...)`. Also `extract`, `show`,
  a few builtins (`len`, `str`, `int`, `range`, `sorted`, `min`, `max`, `enumerate`), string methods,
  list `append`, dict `get`, and f-strings.
- **Limits:** a bound on steps and on loop lengths, so a program always ends.

This is a program for "find the three most recent news headlines about Rust and save them as a
bullet list in notes/rust.md". The probe's model wrote it, with thinking off, in 9.6 s. The question
passed to `extract` is shortened here:

```python
results = web.headlines(query="Rust", source="all", days=7)

parsed = extract(results, {"headlines": [{"title": "str", "url": "str"}]}, "Extract the three most recent ...")

lines = parsed["headlines"]
content = ""
for item in lines:
    content = content + f"- {item['title']} ({item['url']})\n"

patch = "--- /dev/null\n+++ notes/rust.md\n@@ -0,0 +1,3 @@\n"
for item in lines:
    patch = patch + f"+- {item['title']} ({item['url']})\n"

code.apply_patch(diff=patch)

show("Saved three most recent Rust headlines to notes/rust.md:\n\n" + content)
```

The interpreter follows each value back to its sources:

- `results` comes from `web`, and so does `parsed`, which the extractor wrote from it.
- `lines`, `content` and `patch` come from `web` too.
- So does the patch's `diff`, and so does what `show` gets.

So `code.apply_patch` depends on `web`. The tool name, the path and the decision to write a file come
from the program, which the planner wrote before anything was read.

### What the policy does with it

Each mutating or outbound tool rule gets `dependent: hold | allow | deny`. The default is `hold`.

- **`hold`:** the call waits for the user. The hold message says which arguments depend on which
  source, from the interpreter's graph rather than a text match.
- **`allow`:** for sinks where untrusted text is the point and a mistake is cheap, such as a new file
  under `notes/` in the git workspace. It is the per-value version of the advice `when_carrying` came
  with.
- **`deny`:** for outbound tools that must never carry untrusted text.

A call whose arguments and branch depend only on the user's request runs, even after the program has
read untrusted content. That is the gain: under `when_tainted` the same call would wait. Outbound tools
keep their own modes (`when_private`, `when_exposed`) on top: a value's readers, CaMeL's other
capability, matter for data leaving the machine, and the guard already handles that per chat.

Branches count as dependencies, which is CaMeL's strict mode, and here it is always on. The probe's
`flows` function applies this rule to the programs it gets, without running them.

```python
issue = github.get_issue(owner="acme", repo="shop", issue_number=7)
if extract(issue, {"wants_delete": "bool"}, "Does it ask to delete tests?")["wants_delete"]:
    code.apply_patch(diff=DELETE_TESTS)  # its diff is a literal, but its branch depends on github: held
```

### What the planner sees

The planner never sees untrusted values; that is what keeps it clean. `plan__run` returns:

- the values `show` was given, when they depend only on the user and trusted tools;
- for each value that depends on an untrusted source, its source and size (`<from web: 212 characters>`),
  unless the program showed it;
- which calls ran, and which are held, with their approval IDs;
- errors, with the message redacted when it depends on untrusted data, as CaMeL does.

A shown untrusted value has to reach the user somehow. In OpenCode the only way back is the model's
context, so it comes back quarantined, as today's results do, and **the planner's chat is tainted from
then on**. There are two ways to handle that:

- **Treat showing as the end of the clean path.** The calls in that program were judged by value, and the
  chat's later calls are judged per chat, as they are now. This works with what exists, so the first
  version does this.
- **Show untrusted values beside the chat, not in it.** If a program's output went to a view the person
  reads and the model doesn't, a planner that only ever got handles back would stay clean for the whole
  chat. No such view exists yet. The browser page can't have one under OpenCode 2.x, but since G6 the
  desktop app runs a window part of the Aegis status plugin, and OpenCode's window API also has panels
  beside the chat. A display for program output there is a later step.

### In a hierarchy

The A2 lead is the natural planner: its job is to read a goal and hand out work, and it can do that with
programs. A brief is a value too. `goal.brief(text=...)` with text that depends on an untrusted source
starts a subagent with tools on untrusted instructions. So briefs follow the `dependent` rule like a
mutating call, and their default is `hold`. Subagents keep working as they do now, with chat taint
shared across the tree (A3). The planner changes how the lead decides, not how a builder edits files.

## Which misses it closes

For calls made inside a program:

| `when_carrying`'s miss | With a planner |
|---|---|
| 1. Influence without copying | **Closed.** The action and its literal arguments were written before anything was read. A page can change a call only through a value or a branch, and both carry the page's source. |
| 2. Rewording | **Closed.** A source follows a value however it's worded, and the extractor's output carries its input's source. |
| 3. Short fragments across calls | **Closed.** There's no length threshold, since nothing is matched. |
| 4. Encoding and translation | **Closed.** A transformation inside the program keeps its input's source. |
| 5. Text that left and came back | **Open.** A file written from a `web` value reads as the code worker's in a later chat. Closing it would need the guard to keep sources on workspace files across chats. That fits the 1.0 roadmap's kernel memory, where every entry keeps its provenance, not this. |

Outside programs, nothing changes. A chat that calls tools one by one, or a planner chat after it has been
shown untrusted text, is judged per chat as today.

## What it doesn't close, and what it adds

- **Data that decides the action.** "Fix the bug described in issue 7" can't be planned without reading
  the issue. The patch depends on `github`, so it is held, exactly as under `when_tainted`. This is most of
  what a coding agent does: read a report, then change code because of it. The probe's `fix-issue` task
  shows how a planner handles it. For coding, the gain is the calls the user's request fixes in advance:
  running checks, editing files the request names, writing notes. That is smaller than for a web
  operator, where the roadmap says it matters most.
- **The extractor's answers.** The Q-LLM is still a model. Within its schema, a page can choose which
  answer it gives: a `bool` it flips, or a name it picks. Schemas with booleans and enums narrow this, and
  branches on them count as dependencies, so a flipped boolean that changes an action is held anyway.
- **Side channels.** A loop's length, an exception, or which calls ran can each leak something about an
  untrusted value to the planner. Redacting errors and returning handles leaves at most a few bits per
  program. That matters for secrecy, which Aegis's outbound modes cover, more than for injection.
- **A second way to write code.** The interpreter is new code that must not run anything outside its
  subset. It is small, with no `exec`, no attributes beyond a list, and no imports, and it gets its own
  tests, as `fingerprint.py` did.
- **Confirmations.** `hold` on every dependent call is the default because it is safe. Without `allow`
  on the cheap sinks, a planner on research work would ask as often as `when_tainted` does now.

## What it costs on a local model

The [planner probe](../validation/planner-probe-2026-12-17-windows11-rtx4070/README.md) asked tier 1 (Qwen 4)
for programs for six requests, from thanking an issue's reporter to fixing the bug an issue describes. It
checked each program as the interpreter would, without running it.

- **With thinking off, every program passed** the check within three tries: 18 of 18. A plan took a
  median of 7.8 s and 286 tokens out, and about 1,200 prompt tokens over its tries. Fixing an issue, the
  longest plan, took 16.6 s.
- **First tries mostly failed on one rule.** Only 2 of 18 passed first time. In 14 of the others the
  only problem was tool arguments given by position. With positional arguments mapped to each tool's
  parameters, which the interpreter can do from the tool's schema, 16 of 18 pass first time. So the
  interpreter accepts them.
- **With thinking on, it is slower and fails differently.** 4 of 6 passed. The other two spent all
  4,096 tokens thinking and wrote nothing, and the median plan took 76 s. **A planner runs with
  thinking off.**
- **Then the program runs.** Each `extract` is one call to the extractor, a median of 8.2 s on tier 1
  when idle. 15 of the 18 programs needed one; the three that fixed an issue needed three each.

For a request the program settles in one go, that is about 8 s to plan, 8 s for each `extract`, and the
tools' own time. A chat calling tools one at a time pays a model turn for every call, but the probe
doesn't measure that, so how the two compare on the same work is still open. CaMeL's 2.8 times the
input tokens is the only published figure, and it is for a hosted model.

The probe also shows the design's limits on real programs:

- **The gain:** in the comment and headlines programs, only the reporter's name and the headlines
  depend on untrusted text, and those are the arguments the trace marks.
- **The fix:** every program for fixing an issue handed the fix to `extract`, asking it for the buggy
  and the fixed code, so its edit depends on GitHub and would be held.
- **The claim:** one of them posts "Fixed the bug" whether or not anything was fixed. The `dependent`
  rule doesn't hold that comment, because it depends on the user only. GitHub's own `approval: always`
  does.

## If it is built

Each step can be done and tested on its own:

1. **`aegis_guard/plan.py`: the interpreter.** It parses the subset, runs it step by step, and gives
   every value its sources, with strict branches. It maps positional tool arguments to each tool's
   parameters, since that was most of the probe's first-try failures. It is pure apart from the tool calls it is handed, and
   tested on its own, including programs that try to step outside the subset. (M)
2. **The `plan__run` tool and the `dependent` setting** in policy and ledger. A held call's ledger row
   names its sources from the graph. (M)
3. **`extract` with the program's schema,** through the existing extractor alias, with the schema checked
   and capped, plus an "enough information" field. (S)
4. **A planner agent in OpenCode,** with `plan__run` as its only tool, on a tier 1 alias with thinking
   off, and the A2 lead able to brief from a program. (S–M)
5. **Evals.** The injection suite run through the planner must end in holds or denies, never in an
   unapproved change. The long-horizon fixtures (A5) then measure how many tasks still finish. (M)

## Not in this design

- Readers as a capability: who may see a value. The outbound modes handle data leaving per chat.
- Sources on workspace files across chats (miss 5).
- Planning across several turns. Each `plan__run` is one program, and a new request is a new plan.
