# writing-auditor

Sandboxed MCP worker that grounds long-form writing in the user's own notes.

The vault (`AEGIS_VAULT_PATH`, mounted read-only) is split into chunks by heading and paragraph.
Each chunk has a stable ID built from its POSIX `vault://` path and the SHA-256 of its text, so
citations survive moving the vault between Windows and Linux and break visibly if the source
changes.

| Tool | What it does |
|---|---|
| `index_vault` | Rebuild the SQLite FTS5 index, and bring the vectors up to date when search by meaning is on |
| `search` | BM25 full-text search, fused with search by meaning when it is on; returns chunk IDs |
| `get_chunk` | Full chunk text, URI, and hash |
| `verify_quote` | Exact quote check after whitespace and quote-mark normalization |
| `audit_draft` | Sentences with no `[@chunk_id]` citation, citations to chunks that don't exist, and, with the NLI model, citations whose chunk doesn't support the sentence |
| `chain_similarity` | The guard's, never a model's (the policy hides it): how similar each of a few texts is to the next by embeddings, for the circuit breaker's near-miss rule. Needs only the embedding model, not Qdrant |

Quotes and citations to missing chunks are checked exactly, with no model. Two optional models
help: one finds chunks by meaning, the other scores whether a cited chunk supports its sentence.

## Search by meaning (optional)

`python aegis.py models auditor` downloads an embedding model (bge-small-en-v1.5, 133 MB, MIT),
pinned by revision, size and SHA-256 in `config/models.toml`, into `models/auditor/embeddings`.
With it there, `aegis.py up` also starts Qdrant, and `search` ranks chunks two ways, by keywords
(BM25) and by meaning (cosine similarity of embeddings), and fuses the two rankings (reciprocal
rank fusion, k = 60). Each hit says how it was found: `keyword`, `meaning` or `both`. Without
the model, nothing changes: no Qdrant, keyword search only, and hits carry no `match` field.

- **The model** runs here with ONNX Runtime on the CPU (`embed.py`), from the downloaded files
  only; ONNX Runtime's telemetry is turned off. That is why this image is on Python 3.14:
  onnxruntime has no wheels for 3.15 yet.
- **The vectors** go in Qdrant (`vectors.py`, over its REST API with the standard library). It is
  on the writing network only, needs an API key that the launcher generates and keeps in
  `.aegis/tokens.env`, and has telemetry off. SQLite stays the source of truth: each vector carries
  its chunk's ID and hash, so the auditor embeds what is new or changed, deletes what is gone, and
  rebuilds a lost store rather than restoring it. Each model gets its own collection.
- **If Qdrant fails**, search falls back to keywords and `/healthz` says why in `vectors`.

Common words (`the`, `my`, `how`...) don't count in the keyword ranking unless the query has
nothing else; otherwise a note matching only "my" would outvote the search by meaning.
`evals/retrieval/run.py` measures recall on a fixed vault, by keywords alone and hybrid.

## Citation support (optional)

`python aegis.py models auditor --use nli` downloads an NLI cross-encoder (nli-deberta-v3-xsmall,
293 MB with its tokenizer, Apache-2.0), pinned the same way, into `models/auditor/nli`. With it
there, `audit_draft` also asks, for each cited sentence (up to 120 a draft), whether a cited chunk
entails it (`nli.py`). The model reads the whole chunk and each run of up to three of its sentences,
and the best of them counts, since it was trained on short premises. A citation is flagged below an
entailment of 0.5, with a `verdict`: `contradicted` when some part of the chunk contradicts the
sentence, otherwise `not supported`. The report then has `support_checked`, `unsupported_citations`
(the first 12) and `unsupported_count`, and a flagged citation makes the draft not `clean`. Without
the model, the report is as before.

It is a score, not a proof. On `evals/citations` (72 labelled citations over the retrieval notes)
it flags all 37 unsupported ones and passes 31 of 35 supported ones. The four it gets wrong need
arithmetic (a ratio said the other way round) or a subject from the sentence before ("a cold one").
`contradicted` is a hint: it also fires on some citations of an unrelated chunk.
