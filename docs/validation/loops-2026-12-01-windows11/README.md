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

## Repeated paragraph patterns, 2026-12-01

After that, one reply of 5,071 words opened about 40 paragraphs with "There is a particular way the sea holds …". No
rule tripped: no exact repeat passed 43 words, and the openings were too far apart for the pattern rule. Now the same six
words, in one sentence of a paragraph, are a loop the eighth time they come back, each within 200 words of the last. The
model is told which phrase it was. After a cut, half as many are allowed. Lists, tables, headings, quotes, code, thinking
and tool arguments aren't watched for this.

| Text | Before | Now |
|---|---|---|
| That reply, replayed | all 25,275 characters | cut at 5,701 |
| Another looping reply, replayed | cut at 6,771 | cut at 5,594 |
| The other replayed replies (10 of them, 5 without a loop) | | cut at the same place, or not at all |
| False alarms, 69 of this project's Markdown files | 0 | 0 |
| False alarms, 31 documentation files from installed packages | 1 | 1 |
| Trips, 244 captured outputs (`.txt`: logs, which do repeat) | 43 | 44 |

Five chats through OpenCode 1.19.5, each an essay and a "Keep going", on a separate router: the rule cut three times in
ten replies. The most any six words came back in one reply was 11 times. Repeated within a reply: 0 to 5%. Copied from
the essay before: 0, 4, 42, 7 and 8%. The 42% is of a reply of 87 words: the model began by copying its essay, twice,
and the second cut asks for an ending. That rule isn't new.

- Eight paragraphs or lines of a poem that deliberately share six words, close together, are taken for a loop.
- The measure is of words. A reply can still be repetitive in its ideas, or its sentence shapes.

## Replies cut short, 2026-12-01

A second cut asked only for an ending, so "Keep going. Same voice, another 2000 words." could come back as 87 words, when
the model began by copying its essay twice. Now a reply under 80% of a length the user named is gone on with, up to six
times. If it gets nowhere (under 40 new words between cuts) it's asked for something new, and earlier replies are
shortened to their last 120 words so that there is less to copy; after three such cuts it is ended. After a cut only whole
sentences are sent, so none is left unfinished before a note or an ending. A reply that is already long enough stops without a
note.

The same request through OpenCode 1.19.5, on a separate router ("before" includes the two chats on the stack):

| | Chats | Words in the "Keep going" reply | Copied |
|---|---|---|---|
| Before | 7 | 87, 746, 751, 1,519, 1,532, 1,769, 2,296 | 0 to 42% |
| Now | 8 | 1,712, 1,955, 2,041, 2,068, 2,178, 2,241, 2,899, 3,296 | 0 to 6% |

Repeated within those replies: 0 to 7%, but 17% in the longest, with one phrase 15 times and up to 41% in its worst
400 words. One of them, and one first essay, got stuck and were asked for something new. One ended with a note, though long enough; that was
before the last two changes (an ending, too, is asked for with less to copy, and no note if long enough), which three
of the eight chats had.

- A length is read from the user's latest message ("2000 words", from 100 up), and not from one over 1,500 characters.
- Without a named length, a reply that loops twice is still ended.
