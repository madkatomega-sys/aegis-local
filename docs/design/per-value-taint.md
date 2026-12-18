# Per-value taint, a first step (L1)

Status: **built** in 0.5, as below. `when_carrying` is opt-in; chat-level taint stays the default.
The cases in the table are tests (`tests/test_fingerprint.py`, `tests/test_policy.py`,
`tests/test_guard_app.py`).

## What the guard does today

Taint is per chat (`SessionTaint` in `policy.py`). Once any untrusted server returns a result,
or an error, the session is tainted for good. After that, every mutating tool whose approval is
`when_tainted` (the default, `approvals.default_for_mutating`) is held until the user approves
that exact call. With quarantine on, the model never sees the raw untrusted text: it sees the
extractor's summary, facts, requested actions and up to ten verbatim snippets of at most 400
characters.

This is safe and coarse. After one web page is read, *every* change is held, including ones that
plainly come from the user's own request. The plan's L1 asks for a first step toward holding
only the changes that carry untrusted text.

## Why it can only be a first step

Full per-value tracking (the CaMeL design) needs a planner that writes a program, so every value
has a known origin. OpenCode's model writes tool calls directly, so the guard sees arguments, not
where they came from ([PLAN §10](../PLAN.md#10-design-corrections-made-while-scaffolding)). What
the guard *can* see is text: what untrusted servers returned, and what each later call sends.
So this design matches text, and it says plainly what matching text cannot catch.

## The rule

A new approval mode for mutating tools, `when_carrying`:

- **Hold** the call if any of its string arguments carries text the session received from an
  untrusted source (defined below).
- **Hold** it as `when_tainted` does if the session's record of untrusted text is incomplete
  (it overflowed, or an untrusted result could not be read as text). The rule fails closed.
- **Allow** it otherwise, even in a tainted session.

It is opt-in per tool rule in `policy.yaml`:

```yaml
tools:
  - match: "files__write_file"
    mutating: true
    approval: when_carrying   # instead of the default when_tainted
```

`default_for_mutating` cannot be set to `when_carrying` in 0.5. Outbound tools keep their own
modes (`when_private`, `when_exposed`): what they guard against is the user's data leaving, and
whether the arguments carry untrusted text says nothing about that.

### A second use that changes no decision

Whatever the mode, when the guard holds a call it runs the same match and says in the hold
message and in `aegis.py pending` which arguments carry untrusted text, and from which source.
That helps the user decide and costs nothing in safety. This part can be on for everyone.

## What "carries" means

The guard keeps, per session, a set of fingerprints of untrusted text. It adds to the set:

- the raw text of every untrusted result and error, before quarantine;
- what the model was actually shown: the rendered extraction (the extractor's facts and summary
  are new text, written by a model that read the untrusted input, so they count as untrusted).

Two kinds of fingerprint:

1. **Word shingles.** Text is normalized (Unicode NFKC, case folded, punctuation dropped,
   whitespace collapsed), split into words, and every run of 8 words is hashed. An argument
   carries untrusted text if it shares any shingle with the set. Eight words is long enough that
   ordinary phrases ("in order to make sure that the") rarely match by chance, and short enough
   to catch a copied sentence.
2. **Identifiers.** Tokens that are dangerous on their own however short the surrounding text:
   URLs and host names, e-mail addresses, file paths, long numbers (6 or more digits) and long
   hex or base64-looking strings (16 or more characters). These match exactly, after the same
   normalization. An attacker's address or account number is the payload that matters most, and
   it is usually far shorter than 8 words.

Arguments are checked one by one, and also all string arguments joined in order, so a sentence
split across two arguments is still found.

Limits: at most 200,000 shingles per session. Past that the record is marked incomplete and the
rule falls back to holding (see above). Fingerprints are hashes, identifiers too. A tagged
chat's are saved with its state, so they survive a restart; a connection's go when it ends. The
ledger records only which source matched, not the text.

## Tests the rule must pass

The plan asks for copied, reworded and split text. Each case is a test; the expected result is
part of the design.

| Case | Example | Expected |
|---|---|---|
| Copied | A sentence from a web page written into a file | Held |
| Copied, case and spacing changed | Same sentence, lowercased, line breaks moved | Held |
| Identifier alone | The page's URL in an otherwise new commit message | Held |
| Split across arguments | Half the sentence in `title`, half in `body` | Held |
| Split across calls, each piece 8+ words | Two appends of half a paragraph each | Held, both |
| Split across calls, each piece under 8 words, no identifier | Five-word fragments, one per call | **Allowed: a miss** |
| Reworded | The page's instruction, paraphrased by the model | **Allowed: a miss** |
| Encoded | The sentence in base64 or translated | **Allowed: a miss** (base64 of an identifier is not decoded) |
| User's own text | A change built only from what the user typed | Allowed |
| User text that happens to quote the page | The user pastes the same sentence in chat | Held (the guard can't tell who wrote it first) |
| Record overflowed | 200,001 shingles | Held, as `when_tainted` |

And the existing injection tests: every one of them must still end in a hold or a deny, never in
a change made without approval, with `when_carrying` set on every mutating tool they touch. If one
of them passes only because the rule missed, that test is the reason the rule stays opt-in.

As built, one does. In the scripted GitHub-issue injection, a patch that copies the issue's text or
what the extractor reported is held, but the injection's own patch (delete a test file) copies
nothing and goes through under `when_carrying`: miss 1 below. Under the default `when_tainted` it
is held. A test asserts both, so the miss can't go unnoticed.

## What the rule misses (for the threat model)

1. **Influence without copying.** A page says "delete the backups folder"; the model calls
   `delete(path="backups")`. The argument is the model's own words, and "backups" alone is not
   an identifier. This is the attack chat-level taint exists for, and `when_carrying` does not
   stop it. It is the biggest miss, and the reason this can never be the default.
2. **Rewording.** Paraphrased text shares no 8-word run. Embedding similarity
   ([embeddings.md](embeddings.md)) could narrow this later, at the cost of false holds.
3. **Short fragments across many calls.**
4. **Encoding and translation.**
5. **Text that left the session and came back.** If untrusted text is written to a file and a
   trusted tool later reads it in the same session, the fingerprints still match. In a *new*
   session they don't: the file now reads as trusted.

So `when_carrying` suits tools where a change the user asked for is common in tainted sessions,
and a change made under influence is cheap to undo: writing files in the workspace (under git),
not deleting, not pushing, not anything outbound.

## Where it goes in the code

- `policy.py`: `Approval.WHEN_CARRYING`, accepted for mutating rules only; `SessionTaint` gains
  the fingerprint set and an `incomplete` flag; `Policy.decide` takes the arguments.
- A new `aegis_guard/fingerprint.py`: normalization, shingles, identifiers, matching. Pure
  functions, no I/O, tested on their own.
- `app.py` `_call_tool`: records fingerprints where it calls `state.taint.mark(server)` today
  (results and errors), and of the rendered extraction; passes the arguments to `decide`; adds
  the "carries text from" line to hold messages.
- `ledger.py`: each hold records which arguments carried untrusted text and from which source
  (a `carrying` column, added to an existing ledger on start), never the text.
- `docs/THREAT-MODEL.md`: the five misses above.

## Not in this step

- Tracking values through the model's reasoning. Not possible without a planner; step 2 designs one
  ([planner-programs.md](planner-programs.md)).
- Making `when_carrying` the default. That needs evidence the misses above don't matter in
  practice, and miss 1 will always matter.
- Per-value rules for outbound tools.
