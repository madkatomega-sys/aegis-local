"""Writing auditor MCP worker: search a read-only notes vault and check citations."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

from vault import VaultIndex

VAULT = Path(os.environ.get("AEGIS_VAULT", "/vault"))
INDEX = Path(os.environ.get("AEGIS_INDEX", "/data/index.sqlite"))
EMBEDDINGS = Path(os.environ.get("AEGIS_EMBEDDINGS", "/models/embeddings"))
NLI = Path(os.environ.get("AEGIS_NLI", "/models/nli"))
QDRANT_URL = os.environ.get("AEGIS_QDRANT_URL", "")
QDRANT_KEY = os.environ.get("AEGIS_QDRANT_KEY", "")
SYNC_ATTEMPTS = 60  # Qdrant may start after this worker: try for about five minutes
CHAIN_TEXTS = 8  # chain_similarity compares at most this many texts
CHAIN_CHARS = 4000  # and this much of each (the model reads 512 tokens)


def open_index() -> VaultIndex:
    """Search by meaning only with a whole model folder and a Qdrant to talk to (with its key);
    citation support only with the NLI model's folder."""
    judge = None
    if (NLI / "model.json").is_file():
        from nli import Judge

        judge = Judge(NLI)
    if not (EMBEDDINGS / "model.json").is_file() or not QDRANT_URL or not QDRANT_KEY:
        return VaultIndex(INDEX, judge=judge)
    from embed import Embedder
    from vectors import QdrantStore

    embedder = Embedder(EMBEDDINGS)
    store = QdrantStore(QDRANT_URL, QDRANT_KEY, embedder.id, embedder.dimensions)
    return VaultIndex(INDEX, embedder, store, judge)


def sync_in_background(index: VaultIndex) -> None:
    """Bring the vectors in line with the index at start, without holding up the health check."""

    def run() -> None:
        for _ in range(SYNC_ATTEMPTS):
            try:
                index.store.prepare()
                index.sync()
                return
            except Exception:  # noqa: S112 - `index.vectors` keeps the reason; try again
                time.sleep(5)
        print(f"writing-auditor: gave up syncing vectors: {index.vectors}", file=sys.stderr, flush=True)

    threading.Thread(target=run, name="vector-sync", daemon=True).start()


mcp = MCPServer("writing-auditor")
index = open_index()
if index.by_meaning:
    sync_in_background(index)
_embedder = None
_embedder_lock = threading.Lock()


def chain_embedder():
    """The index's embedding model, or the same model loaded on first use when search by meaning is off
    (no Qdrant): the guard's circuit breaker needs only the model. None when it isn't installed."""
    global _embedder
    if index.embedder is not None:
        return index.embedder
    with _embedder_lock:
        if _embedder is None and (EMBEDDINGS / "model.json").is_file():
            from embed import Embedder

            _embedder = Embedder(EMBEDDINGS)
    return _embedder


@mcp.tool()
def index_vault() -> dict[str, object]:
    """Rebuild the search index from the vault. Run after the user's notes change."""
    if not VAULT.is_dir():
        raise ToolError("no vault is mounted")
    return index.rebuild(VAULT)


@mcp.tool()
def search(query: str, limit: int = 8) -> list[dict[str, str]]:
    """Search the indexed notes by keywords, and by meaning when the embedding model is installed
    ("match" then says which found each result). Returns chunk IDs to cite as [@chunk_id]."""
    return index.search(query, limit)


@mcp.tool()
def get_chunk(chunk_id: str) -> dict[str, str]:
    """Return the full text, source URI, and SHA-256 of a chunk."""
    chunk = index.get(chunk_id)
    if chunk is None:
        raise ToolError(f"no chunk {chunk_id}")
    return {
        "chunk_id": chunk.chunk_id,
        "uri": chunk.uri,
        "heading": chunk.heading,
        "sha256": chunk.sha256,
        "text": chunk.text,
    }


@mcp.tool()
def verify_quote(chunk_id: str, quote: str) -> dict[str, object]:
    """Check that a quotation appears exactly (after whitespace and quote-mark normalization) in a chunk."""
    return index.verify_quote(chunk_id, quote)


@mcp.tool()
def audit_draft(draft: str) -> dict[str, object]:
    """Count sentences without a [@chunk_id] citation, list the first 12, and list citations that don't exist.
    With the NLI model installed, also list citations whose chunk doesn't support the sentence
    ("unsupported_citations"; rewrite the sentence or cite another chunk). Mark deliberate unsourced
    sentences with [unsourced]."""
    return index.audit_draft(draft)


@mcp.tool()
def chain_similarity(texts: list[str]) -> dict[str, object]:
    """The guard's, for its circuit breaker; its policy hides this tool from models. The cosine similarity
    of each text's embedding to the next one's."""
    if not 2 <= len(texts) <= CHAIN_TEXTS:
        raise ToolError(f"give 2 to {CHAIN_TEXTS} texts")
    embedder = chain_embedder()
    if embedder is None:
        raise ToolError("no embedding model is installed")
    vectors = embedder.embed([text[:CHAIN_CHARS] for text in texts])
    scores = [round(float(vectors[i] @ vectors[i + 1]), 4) for i in range(len(texts) - 1)]
    return {"model": embedder.id, "scores": scores}


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "vectors": index.vectors, "nli": index.judge.id if index.judge else "off"})


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8000, stateless_http=True, json_response=True)
