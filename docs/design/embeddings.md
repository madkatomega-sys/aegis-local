# Where embeddings run

Status: **decided** by the maintainer: the models run in the writing auditor with ONNX Runtime
(option A), and vectors go in Qdrant.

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

The breaker already takes a pluggable `similarity` function; today it is difflib's ratio on
the canonical arguments, with a near-miss threshold of 0.92. Embedding similarity would catch a
loop that rewords its arguments each time.

**Decision: not yet.** The breaker is in the guard, and the guard should not load a model or
depend on the writing sandbox for a safety check. L3 adds an embedding similarity function and
tests it on reworded repeats; it stays off by default. Whether to turn it on is decided from
the ledger: if trips show loops that difflib missed, the guard gets the function, called through
the connection it already has to the auditor, with that tool hidden from the model's list.

## Decision

**A, with Qdrant.** ONNX Runtime in the writing auditor keeps the sandbox exactly as isolated as
it is and serves L3 and L4 with one runtime; Qdrant joins the writing network as the vector
store. The costs are one image on Python 3.14 for a while, and one more service on the writing
network, with the sync and isolation tests above.

## What this does not decide

- Measured speed. L3 times search at 20,000, 100,000 and 500,000 chunks, so the numbers in
  this file are measured, not assumed.
- The chunk size for embeddings (the auditor's chunks are up to 1,500 characters; bge-small
  reads 512 tokens, so long chunks are cut or split). L3 measures this on its test notes.
- The NLI threshold for "unsupported". L4 sets it from its labelled set.
