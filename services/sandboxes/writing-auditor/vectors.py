"""Where the writing auditor keeps chunk vectors: Qdrant in the stack, or memory in tests and evals.

SQLite is the source of truth; a vector store is an index derived from it. Each point carries its
chunk's ID and the SHA-256 of its text, so the auditor can tell what is missing, changed or gone,
and a lost store is rebuilt rather than restored.

Qdrant is called over its REST API with the standard library: no client package, and the API key
in a header. It is on the writing network only, which has no route out.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterable
from typing import Protocol

import numpy as np

PAGE = 256


class VectorStore(Protocol):
    def contents(self) -> dict[str, str]:
        """chunk_id -> the SHA-256 of the text its vector was made from."""

    def upsert(self, items: list[tuple[str, str, np.ndarray]]) -> None:
        """(chunk_id, sha256, unit vector) for each chunk to add or replace."""

    def delete(self, chunk_ids: Iterable[str]) -> None: ...

    def search(self, vector: np.ndarray, limit: int) -> list[tuple[str, float]]:
        """The nearest chunks by cosine similarity, best first."""


class MemoryStore:
    """Exact search over vectors held in memory."""

    def __init__(self) -> None:
        self.points: dict[str, tuple[str, np.ndarray]] = {}

    def contents(self) -> dict[str, str]:
        return {chunk_id: sha for chunk_id, (sha, _) in self.points.items()}

    def upsert(self, items: list[tuple[str, str, np.ndarray]]) -> None:
        for chunk_id, sha, vector in items:
            self.points[chunk_id] = (sha, vector)

    def delete(self, chunk_ids: Iterable[str]) -> None:
        for chunk_id in chunk_ids:
            self.points.pop(chunk_id, None)

    def search(self, vector: np.ndarray, limit: int) -> list[tuple[str, float]]:
        scored = [(chunk_id, float(v @ vector)) for chunk_id, (_, v) in self.points.items()]
        return sorted(scored, key=lambda item: (-item[1], item[0]))[:limit]


def point_id(chunk_id: str) -> str:
    """Qdrant wants an integer or a UUID: a UUID derived from the chunk ID."""
    return str(uuid.UUID(hashlib.sha256(chunk_id.encode()).hexdigest()[:32]))


class QdrantStore:
    """One Qdrant collection per embedding model, named after it, so changing models starts afresh."""

    def __init__(self, url: str, api_key: str, model_id: str, dimensions: int, timeout: float = 30) -> None:
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.collection = "chunks_" + "".join(c if c.isalnum() else "_" for c in model_id)
        self.dimensions = dimensions

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(
            self.url + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"api-key": self.api_key, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - the writing network
            raw = response.read()
        return json.loads(raw) if raw else {}

    def prepare(self) -> None:
        """Create this model's collection if it's missing, and drop other models' collections."""
        names = [c["name"] for c in self._call("GET", "/collections")["result"]["collections"]]
        for name in names:
            if name.startswith("chunks_") and name != self.collection:
                self._call("DELETE", f"/collections/{name}")
        if self.collection not in names:
            vectors = {"size": self.dimensions, "distance": "Cosine"}
            self._call("PUT", f"/collections/{self.collection}", {"vectors": vectors})

    def contents(self) -> dict[str, str]:
        found: dict[str, str] = {}
        offset = None
        while True:
            body = {"limit": PAGE, "with_payload": True, "with_vector": False}
            if offset is not None:
                body["offset"] = offset
            result = self._call("POST", f"/collections/{self.collection}/points/scroll", body)["result"]
            for point in result["points"]:
                payload = point.get("payload") or {}
                if "chunk_id" in payload:
                    found[payload["chunk_id"]] = payload.get("sha256", "")
            offset = result.get("next_page_offset")
            if offset is None:
                return found

    def upsert(self, items: list[tuple[str, str, np.ndarray]]) -> None:
        for start in range(0, len(items), PAGE):
            points = [
                {"id": point_id(c), "vector": [float(x) for x in v], "payload": {"chunk_id": c, "sha256": s}}
                for c, s, v in items[start : start + PAGE]
            ]
            self._call("PUT", f"/collections/{self.collection}/points?wait=true", {"points": points})

    def delete(self, chunk_ids: Iterable[str]) -> None:
        ids = [point_id(c) for c in chunk_ids]
        for start in range(0, len(ids), PAGE):
            body = {"points": ids[start : start + PAGE]}
            self._call("POST", f"/collections/{self.collection}/points/delete?wait=true", body)

    def search(self, vector: np.ndarray, limit: int) -> list[tuple[str, float]]:
        body = {"query": [float(x) for x in vector], "limit": limit, "with_payload": True}
        result = self._call("POST", f"/collections/{self.collection}/points/query", body)["result"]
        return [(p["payload"]["chunk_id"], float(p["score"])) for p in result["points"] if p.get("payload")]


StoreError = (OSError, urllib.error.URLError, KeyError, ValueError)
