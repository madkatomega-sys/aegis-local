# Replies that repeat themselves

The maintainer reported essayist chats that loop on the same phrases. Measured on the same model, with no tools, the
essayist's prompt, and no repetition control on the model server.

| | |
|---|---|
| Date | 2026-12-01 |
| Machine | Windows 11 Pro 26300, RTX 4070 12 GB, llama.cpp b12361 CUDA, Qwen3.5-9B Q6_K, profile `nvidia-12gb` |

## Before

A long essay on the sea, then "Keep going" four times; and a 5,000-word essay with "Don't search", then "Continue".

| Reply | What happened |
|---|---|
| Sea, 1st | ended in a page of "It is the silence of the (word)." |
| Sea, 2nd and 3rd | 26% and 25% of the words repeated, mostly lines that differ by one word; 34% of the 3rd copied from before |
| Sea, 4th and 5th | 38% and 39% repeated, both ran to the 8,192-token limit |
| 5,000 words, 1st and 2nd | no answer. The thinking looped ("Wait, I need to make sure I don't violate...") to the limit |
| Another essay, asked to have no repetition | a passage of over 60 words given twice |

The thinking loop argued about the prompt, which demanded citations that the user had declined.

## After

The same chats through the router. Runs differ, so these are small numbers.

| Reply | Repeated within it | Copied from earlier replies |
|---|---|---|
| Sea, 1st, 2nd, 3rd | 0%, 2%, 1% | 0%, 1%, 3% |
| Through OpenCode 1.19.5, 1st and two "Keep going" | 3%, 9%, 7% | not measured |
| 5,000 words | 0%. It reached the limit with 1,794 words, after long thinking (12% repeated) | |

No reply ran on in a loop. The sea essay's first three replies needed five corrections between them.

Two versions failed on the way. Repetition penalties on the retry made the model run words together ("thesalt"), so
none are used. And comparing a reply only with itself let "Keep going. Same voice, another 2000 words." copy 2,600 words of
the one before, so a request that only asks for more now counts earlier replies as said.

## False alarms

| Text | Tripped |
|---|---|
| 198 of this project's files, as replies (code in a fence) and as tool arguments | 0 |
| 31 documentation files from installed packages, as replies | 1, a list of unit definitions |
| 700 standard-library files in a fence, and as tool arguments | 0 and 0 |

## Limits

- A list of 12 or more lines that begin with the same four words is taken for a loop, outside a fenced block.
- A reworded loop is cut later than an exact one, so some of it is seen.
- A request that isn't recognised as only asking for more may still copy an earlier reply: rewriting and expanding
  have to.
- A chat that already holds a loop may go on with it. Start a new one.
- Style can still be repetitive below these limits. This stops loops; it doesn't improve the writing.
- Tool calls are passed on only once whole. A dropped call was tested with made-up replies, not seen live.
- The essayist with indexed notes wasn't tested: the test stack's index was empty, and it said so.

## Correction, 2026-12-01

On the maintainer's stack, "Keep going" through `opencode run` copied 17 to 31% of the reply before it (three chats), one
run of 657 words. That command puts a message in quotation marks, so the rule for asking for more didn't see one. With
quotes ignored, three chats copied 5 to 10%, in short runs, and none ran on.
