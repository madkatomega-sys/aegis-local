# Where embeddings run

Status: **decided** by the maintainer: the models run in the writing auditor with ONNX Runtime
(option A), and vectors go in Qdrant. **Built** in L3; what it measured is below.

Two items in the 0.5 plan need a model that turns text into numbers
([PLAN §9](../PLAN.md#the-plan-for-05-grounded-answers-and-a-second-backend)):

- **L3**: hybrid search in the writing auditor (BM25 and vectors, combined), and embedding
  similarity for the circuit breaker.
- **L4**: an NLI checker that scores whether a cited chunk supports the sentence that cites it.
  It needs a different kind of model (a classifier, not an embedder), but it runs in the same
  place, so this decision covers it too.

## What must stay true

1. **The writing sandbox keeps no route out.** `sandbox-writing` is an `internal: true` network.
   Nothing added for L3 or L4 may give the auditor, or anything it can reach, a path to the
   router, the host or the internet.
2. **Models are files the maintainer downloads on purpose.** No container fetches a model at
   start. Each file has a pinned size and SHA-256 in the catalog, like the GGUF models
   (`aegis.py models`), and is mounted read-only.
3. **Off unless present.** With no embedding model, the auditor works as it does today (BM25
   only). With no NLI model, `audit_draft` skips the support score.
4. **CPU is enough.** The GPU belongs to the chat models. A personal vault is thousands of
   chunks, not millions.

## The options

### A. ONNX Runtime inside the writing auditor (chosen)

The auditor loads a small ONNX model with `onnxruntime` and `tokenizers`, embeds chunks when it
indexes, and embeds the query when it searches. L4's NLI model is another ONNX file run the same
way.

- **Isolation:** unchanged. No new container, no new network.
- **One runtime for both** L3 and L4.
- **The catch: Python 3.15.** Every Aegis image uses `python:3.15-slim`. `onnxruntime` 1.32.0
  publishes wheels for CPython 3.11 to 3.14 only; `tokenizers` 0.23.3 has an abi3 wheel that
  covers 3.15, and `numpy` 2.5.5 has 3.15 wheels. So the auditor's image would pin
  `python:3.14-slim` until `onnxruntime` ships 3.15 wheels. The other images stay on 3.15.
  Building `onnxruntime` from source in the image is not worth its build time.
- **Memory:** the auditor's limit goes from 1 GB to about 2 GB with both models loaded.

### B. A llama.cpp server container on the writing network

A `llama-server --embedding` container (CPU) joins `sandbox-writing` only, serving a GGUF
embedding model. The auditor calls it over that network.

- **Isolation:** kept, if the container is on `sandbox-writing` only and nothing else.
- **No wheel problem:** the auditor stays on 3.15 and calls HTTP.
- **The catch: no NLI.** llama.cpp serves embeddings and rerankers, not three-way entailment
  classifiers. L4 would need option A anyway, or a reranker's relevance score standing in for
  "supports", which answers a different question.
- One more image to pull, verify and keep updated.

### C. A third host llama-server, reached through the router

**Rejected.** The router lives on the control network. Giving the auditor a way to reach it
breaks rule 1: a prompt injected into a note could then reach a model endpoint that can reach
other things.

## Where vectors are stored: Qdrant (decided)

The maintainer chose Qdrant from the start, so the auditor never has to move off a store it has
outgrown. Qdrant is built for vector search: an HNSW index that stays fast at millions of
vectors, payload filtering, quantization, and fusion in its Query API.

The auditor's own SQLite (vectors as BLOBs, scored with numpy) was the alternative. It was
simpler: one file, one transaction, nothing new to isolate, and fast enough for a vault of tens
of thousands of chunks. It was set aside because its search time grows with the vault and a move
later would mean rebuilding the store.

### What Qdrant costs, and how each cost is handled

- **Two stores.** BM25 stays in the auditor's SQLite (FTS5), so text and vectors live in two
  places. SQLite is the source of truth; Qdrant is an index derived from it. Each Qdrant point
  carries the chunk's id and a hash of its text. Indexing writes SQLite first, then Qdrant; at
  start and after each `index_vault`, the auditor compares ids and hashes and re-embeds whatever
  differs, and deletes points whose chunk is gone. A lost Qdrant volume is rebuilt, not restored.
- **Fusion is still ours.** Qdrant fuses its own searches, but BM25 is in SQLite, so the auditor
  combines the two rankings with reciprocal rank fusion. Moving keyword search into Qdrant as
  sparse vectors is possible later and not part of L3.
- **One more service.** The image is pinned by digest. It joins `sandbox-writing` only, with a
  memory limit and its own volume. Telemetry is turned off explicitly
  (`QDRANT__TELEMETRY_DISABLED=true`), although the network would block it anyway. An API key,
  generated per install like the other tokens, is required even on the internal network.
- **No client library.** The auditor calls Qdrant's REST API with the standard library, so no
  `qdrant-client`, `grpcio` or `pydantic` in the image, and no wheel questions for them.
- **Off unless present.** With no embedding model, Qdrant is not started and search is BM25 only.
- **Tests.** Qdrant can't reach anything outside its network (the same check as the sandboxes).
  Sync: delete a chunk, change a chunk, wipe the Qdrant volume; each time search results match a
  fresh index.

The auditor still talks to a small `VectorStore` interface (add, delete by chunk, nearest *k*),
so tests can use an in-memory store and the sync logic is tested without a container.

## Models (downloads, each needs the maintainer's yes)

| Use | Model | License | File | Size |
|---|---|---|---|---|
| Embeddings | `BAAI/bge-small-en-v1.5` (384 dimensions) | MIT | `onnx/model.onnx` + `tokenizer.json` | 133 MB |
| Embeddings, smaller | `sentence-transformers/all-MiniLM-L6-v2` | Apache-2.0 | `onnx/model.onnx` + `tokenizer.json` | 90 MB |
| Embeddings, many languages | `intfloat/multilingual-e5-small` | MIT | the quantized (qint8) ONNX file | 118 MB |
| NLI (L4) | `cross-encoder/nli-deberta-v3-xsmall` | Apache-2.0 | `onnx/model.onnx` + tokenizer | 284 MB |
| NLI, larger | `cross-encoder/nli-deberta-v3-small` | Apache-2.0 | `onnx/model.onnx` + tokenizer | 568 MB |
| Embeddings under B | `Qwen/Qwen3-Embedding-0.6B-GGUF` | Apache-2.0 | `Qwen3-Embedding-0.6B-Q8_0.gguf` | 639 MB |

Defaults under A: `bge-small-en-v1.5` and `nli-deberta-v3-xsmall`, 417 MB together. Sizes are
from Hugging Face at the time of writing; the catalog pins the exact bytes and hash when a file
is added.

## The breaker

The near-miss rule judged similarity by difflib's ratio on the canonical arguments, with a
threshold of 0.92. Embedding similarity catches a loop that rewords its arguments each time.

**Decision (G4): on, at 0.93, from the ledger.** The guard doesn't load a model. When a failing
streak is there and difflib hasn't already decided it, the guard asks the auditor's
`chain_similarity` tool over the connection it already has. The policy hides that tool from
models. A pair counts as similar when difflib or embeddings say so. If the auditor can't answer,
the rule is difflib's alone, so a safety check never waits on the writing sandbox. Without a
policy setting the threshold is 0, which is off; the shipped policy sets 0.93.

**Measured in G4** ([write-up](../validation/breaker-similarity-2026-12-17-windows11-rtx4070/README.md)):
the replay found 44 points in the eval ledgers where the rule judged a chain with every argument
known. difflib refused 3 of them; embeddings at 0.93 refused those 3 and 11 more. In all 14 the
third call had failed. At L3's suggested 0.90, embeddings would also have refused one call that
went on to work; its score was 0.927, which set the threshold.

**Measured in L3** (bge-small-en-v1.5 on the canonical arguments of three-call chains,
`tests/test_breaker.py`): reworded repeats of the same request score 0.92 to 0.98 by embeddings and
0.64 to 0.93 by difflib; calls for different things score 0.67 to 0.73 by embeddings. One reworded
step scored 0.919, so an embedding threshold must sit at about 0.90, not difflib's 0.92. At 0.90,
embeddings catch every reworded chain in the tests that difflib misses, and leave the different
requests alone.

## Search, as measured in L3

Speed: 151 chunks a second on one CPU thread, so a 2,000-chunk vault embeds in about 13 seconds
on first start, and after that only new or changed chunks are embedded.

Recall, on `evals/retrieval` (20 short notes, 40 questions; half use the note's words, half ask
in other words), run in the auditor's image with no network:

| Search | Questions | Right note first | In the top five | MRR |
|---|---|---|---|---|
| Keywords | note's words | 1.00 | 1.00 | 1.00 |
| Keywords | other words | 0.00 | 0.00 | 0.00 |
| Hybrid | note's words | 1.00 | 1.00 | 1.00 |
| Hybrid | other words | 0.50 | 0.95 | 0.68 |

Two things came out of measuring. First, common words in the query (`my`, `the`, `won't`) made the
keyword ranking noise, and fusion gave the noise an equal vote: hybrid first-place was 0.30 for
questions in other words until those words stopped counting. Second, the search by meaning alone
puts the right note first for 0.90 of those questions; fusion lowers that to 0.50, because a
single shared word (a note that says "monthly" for a question about monthly finances) ties with
the meaning ranking's first place. Weighting the meaning ranking higher would fix these 40
questions, but they were written for this eval; it stays at plain RRF until real use says
otherwise.

## Citation support, as measured in L4

`nli-deberta-v3-xsmall` on `evals/citations`: 72 citations over the retrieval notes, 35 supported
(restated closely or in other words) and 37 not (a changed number or fact, a contradiction, a claim
the chunk doesn't make, the wrong chunk, the wrong note). Rates are of supported citations that pass
and unsupported ones that are flagged, at an entailment threshold of 0.5:

| Premise | Supported pass | Unsupported flagged | Right |
|---|---|---|---|
| The whole chunk | 0.83 | 1.00 | 0.92 |
| The best of the chunk and its windows of up to three sentences | 0.89 | 1.00 | 0.94 |

The auditor uses the windows at 0.5. Thresholds from 0.5 to 0.6 score the same; below 0.5 the
first unsupported citations pass (two contradictions score 0.44 and 0.47). The supported citations
it misses need arithmetic ("twice as much brown as green" for "one part green to two parts brown")
or a subject from the sentence before ("a cold one takes a year"). About 0.13 s a citation on one
CPU thread. The `contradicted` verdict takes the strongest contradiction of any window; it is right
for most changed facts, but also fires on some citations of an unrelated chunk.

## Decision

**A, with Qdrant.** ONNX Runtime in the writing auditor keeps the sandbox exactly as isolated as
it is and serves L3 and L4 with one runtime; Qdrant joins the writing network as the vector
store. The costs are one image on Python 3.14 for a while, and one more service on the writing
network, with the sync and isolation tests above.

## What this does not decide

- Search speed at 20,000 to 500,000 chunks. L3 measured embedding speed (above), not search over
  large collections.
- The chunk size for embeddings. The auditor's chunks are up to 1,500 characters, and bge-small
  reads 512 tokens, so the end of a very long chunk is cut off; the test notes didn't reach that.
