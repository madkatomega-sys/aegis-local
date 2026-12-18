# The breaker's embedding similarity, set from the eval ledgers (G4)

2026-12-17, Windows 11, RTX 4070 12 GB. The embedding model is the writing auditor's
bge-small-en-v1.5 (ONNX, on the CPU), the one L3 measured.

## What was asked

The near-miss rule refuses the third of three calls to one tool when the two before it failed and
each call's canonical arguments are similar to the next. Until now "similar" meant difflib's ratio
of 0.92 or more. L3 built an embedding version and tested it on six hand-written chains, and
suggested a threshold of 0.90. G4 asks two things. Would embeddings have caught loops in real runs
that difflib missed? And which threshold refuses none of the calls that went on to work?

## How

- **The ledger.** The guard's ledger holds every eval chat and goal run from 2026-11-20 to
  2026-12-17: 9,135 events in 596 sessions. It stores each call's digest, not its arguments.
- **Arguments.** The arguments came from the eval OpenCode store, which keeps the code each chat
  ran. [`scripts/replay.py`](scripts/replay.py) reads the literal arguments out of each `tools.aegis.<tool>(...)` call and
  matches them to ledger digests. That covers 7,486 of the 8,269 calls that were allowed or refused.
  The rest had arguments built in code (`${...}`, variables), which can't be recovered.
- **Replaying the rule.** The same script replays the near-miss rule over each session as the
  breaker runs it: the policy's progress tools start a new epoch, there is a window of 12, and a
  streak of 3. It records every point where the rule would judge a chain, meaning two failing calls
  to one tool and then a third call to it. There were 114 such points. 44 had all three calls'
  arguments; 70 lacked at least one, and are left out.
- **Scoring.** [`scripts/embed_pairs.py`](scripts/embed_pairs.py) ran inside the auditor container to score each pair with
  embeddings. difflib scored each pair in the guard's own code.
- **Ground truth.** The ledger records what the third call actually did. A third call that
  succeeded is one a refusal would have cost. A third call that failed would have been refused at
  no loss, and the refusal tells the model to change its approach.

Every chain is in [`chains.jsonl`](chains.jsonl), with the first 160 characters of each argument
string, both sets of scores, and the five calls that came next.

## Results

44 chains. In 7 of them the third call succeeded.

| Similar when | Chains refused | Third call had succeeded |
|---|---|---|
| difflib ≥ 0.92 (until now) | 3 | 0 |
| embeddings ≥ 0.90 (L3's suggestion) | 18 | **1** |
| embeddings ≥ 0.93 | 14 | 0 |
| embeddings ≥ 0.95 | 14 | 0 |
| embeddings ≥ 0.97 | 10 | 0 |

- **0.90 refuses a call that worked.** It was an edit to one block at line 86, then 87, then
  101, and the third went through. Its closer pair scored 0.927. No call that went on to work scored
  higher.
- **0.93 refuses 11 more chains than difflib, and none of them worked.** The difflib three are
  among the 14. The other 11 were all failing:
  - patches to `shop/dates.py`, rewritten each time and never applied (difflib 0.901, embeddings
    0.989);
  - patches to three `Rev/*.lean` files, none of which applied;
  - `run_check` with `lean`, `pytest` or `compileall` on Lean files, one file after another. In
    three of these chats the model then turned to the Lean worker's own tool, and that worked.
  - `run_check` on `tests/test_render.py` with line numbers added, failing each time.
- **Just under the line.** One loop scored 0.926: a replacement retried with spaces, then tabs, all
  failing. At 0.93 it is left to the failure streak, which pauses the chat after five failures in a
  row.

## What changed

- **The threshold.** `config/policy.yaml` sets `breaker.near_miss.embedding_similarity: 0.93`.
  A pair counts as similar when difflib or embeddings say so, so every chain difflib refused is
  still refused. Without a policy setting the value is 0, which is off.
- **When the guard asks.** It asks the auditor only when a failing streak is already there and
  difflib hasn't already decided the chain (`CycleBreaker.near_miss_chain`). In the ledger that was
  114 of 8,269 calls.
- **How it asks.** The auditor's new `chain_similarity` tool takes up to 8 texts and returns each
  one's cosine similarity to the next. The policy denies the tool to models, so it is never listed
  or callable. The guard calls it over the connection it already has.
- **When the auditor can't answer.** If the auditor is off, has no embedding model, errs, or takes
  more than 10 seconds, the rule falls back to difflib alone. The live guard's round trip took about
  0.1 s.
- **Live check.** In one chat, three failing reads of reworded paths ran through the live guard
  (`src/utils/parse_config.py`, `src/utils/config_parser.py`, `src/util/parse_configuration.py`).
  The third was refused as a near miss. Three failing reads of unrelated paths all ran.

## Limits

- **Missing chains.** 70 of the 114 decision points lacked arguments and are not in the count.
  Arguments built in code are more often reads of computed paths than retried edits, but that is
  not measured.
- **What "failed" proves.** A third call that failed would have cost nothing to refuse. That does
  not prove the refusal would have helped; the chat might have found its way out just as fast.
- **The margin.** The threshold sits close to the evidence: the closest call that worked scored
  0.927, and one loop scored 0.926. As the ledgers grow, the replay can be run again with the
  scripts here.
- **Which runs.** These are this project's own eval runs on this machine, mostly with Qwen3.5-9B and
  Qwen4-35B-A3B, on the eval fixtures. Other models and other work may loop differently.
