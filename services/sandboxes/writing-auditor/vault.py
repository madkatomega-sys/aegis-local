"""Vault indexing and citation checks for the writing auditor.

SQLite holds the chunks, and FTS5 ranks them by keywords (BM25). Notes are split into chunks by
heading and paragraph; every chunk gets a stable ID derived from its POSIX vault path and a
SHA-256 of its text, so a citation keeps meaning the same thing across machines and breaks
visibly if the source changes.

With an embedding model and a vector store, search also ranks chunks by meaning, and the two
rankings are combined by reciprocal rank fusion. The vectors are derived from SQLite: `sync`
embeds the chunks the store lacks and deletes the ones that are gone. No check depends on a
model: quotes and citations are checked against the text itself.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import sqlite3
import sys
import threading
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from embed import Embedder
    from nli import Judge
    from vectors import VectorStore

TEXT_SUFFIXES = {".md", ".markdown", ".txt"}
MAX_CHUNK_CHARS = 1500
CITE = re.compile(r"\[@([a-z0-9]{8,64})\]")
AUDIT_LISTED = 12
# With the NLI model: a citation passes when the best window of its chunk entails the sentence with at
# least this probability. Set from evals/citations: at 0.5 every unsupported citation in the set is
# flagged and 89% of supported ones pass.
SUPPORT_THRESHOLD = 0.5
SUPPORT_CHECKED = 120  # cited sentences checked per draft, at about a tenth of a second each
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")
CANDIDATES = 40  # each ranking's top results that go into the fusion
RRF_K = 60  # reciprocal rank fusion's usual constant
SNIPPET_CHARS = 200
EMBED_BATCH = 64
# Words too common to say what a query is about. Matching them ranks notes by noise, which in hybrid
# search outvotes the search by meaning; a query made only of them still searches for them.
STOPWORDS = frozenset({
    "a", "about", "after", "all", "also", "am", "an", "and", "any", "are", "as", "at", "be", "been", "before",
    "being", "but", "by", "can", "could", "did", "do", "does", "doing", "don", "for", "from", "had", "has", "have",
    "having", "he", "her", "here", "hers", "him", "his", "how", "i", "if", "in", "into", "is", "isn", "it", "its",
    "just", "me", "more", "most", "my", "no", "nor", "not", "of", "off", "on", "once", "only", "or", "other", "our",
    "ours", "out", "over", "own", "s", "same", "she", "should", "so", "some", "such", "t", "than", "that", "the",
    "their", "theirs", "them", "then", "there", "these", "they", "this", "those", "through", "to", "too", "under",
    "until", "up", "very", "was", "we", "were", "what", "when", "where", "which", "while", "who", "whom", "why",
    "will", "with", "won", "would", "you", "your", "yours",
})  # fmt: skip

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id TEXT PRIMARY KEY,
    uri TEXT NOT NULL,
    heading TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(chunk_id UNINDEXED, heading, text);
"""


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    uri: str
    heading: str
    sha256: str
    text: str


def normalize(text: str) -> str:
    """Normalization used when comparing quotes: Unicode NFKC, straight quotes, collapsed spaces."""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


def vault_uri(root: Path, path: Path) -> str:
    return "vault://" + str(PurePosixPath(*path.relative_to(root).parts))


def chunk_document(uri: str, text: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    heading = ""
    buffer: list[str] = []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        buffer.clear()
        while body:
            piece, body = body[:MAX_CHUNK_CHARS], body[MAX_CHUNK_CHARS:]
            digest = hashlib.sha256(piece.encode("utf-8")).hexdigest()
            chunk_id = hashlib.sha256(f"{uri}\n{digest}".encode()).hexdigest()[:16]
            chunks.append(Chunk(chunk_id, uri, heading, digest, piece))

    for line in text.splitlines():
        if line.startswith("#"):
            flush()
            heading = line.lstrip("#").strip()
        elif not line.strip():
            flush()
        else:
            buffer.append(line)
    flush()
    return chunks


def fuse(rankings: list[list[str]], k: int = RRF_K) -> list[str]:
    """Reciprocal rank fusion: each ranking adds 1 / (k + rank) to a chunk's score."""
    score: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            score[chunk_id] += 1.0 / (k + rank)
    return sorted(score, key=lambda chunk_id: (-score[chunk_id], chunk_id))


def embedding_text(heading: str, text: str) -> str:
    return f"{heading}\n{text}" if heading else text


class VaultIndex:
    def __init__(
        self,
        db_path: str | Path,
        embedder: Embedder | None = None,
        store: VectorStore | None = None,
        judge: Judge | None = None,
    ) -> None:
        self.db = sqlite3.connect(str(db_path), check_same_thread=False)
        self.judge = judge
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()  # the startup sync runs in its own thread
        self.embedder = embedder
        self.store = store
        self.vectors = "off" if embedder is None or store is None else "not synced yet"

    @property
    def by_meaning(self) -> bool:
        return self.embedder is not None and self.store is not None

    def rebuild(self, root: Path) -> dict[str, object]:
        with self.lock:
            counts: dict[str, object] = dict(self._rebuild(root))
        if self.by_meaning:
            # On failure `vectors` says what went wrong, and keyword search still works.
            with contextlib.suppress(Exception):
                counts.update(self.sync())
            counts["vectors"] = self.vectors
        return counts

    def _rebuild(self, root: Path) -> dict[str, int]:
        files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES)
        with self.db:
            self.db.execute("DELETE FROM chunks")
            self.db.execute("DELETE FROM chunks_fts")
            count = 0
            for path in files:
                uri = vault_uri(root, path)
                for chunk in chunk_document(uri, path.read_text(encoding="utf-8", errors="replace")):
                    self.db.execute(
                        "INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?)",
                        (chunk.chunk_id, chunk.uri, chunk.heading, chunk.sha256, chunk.text),
                    )
                    self.db.execute(
                        "INSERT INTO chunks_fts (chunk_id, heading, text) VALUES (?, ?, ?)",
                        (chunk.chunk_id, chunk.heading, chunk.text),
                    )
                    count += 1
        return {"files": len(files), "chunks": count}

    def sync(self) -> dict[str, int]:
        """Make the vector store match SQLite: embed the chunks it lacks, delete the ones that are gone."""
        if not self.by_meaning:
            return {}
        try:
            with self.lock:
                rows = self.db.execute("SELECT chunk_id, sha256, heading, text FROM chunks").fetchall()
            have = self.store.contents()
            todo = [r for r in rows if have.get(r[0]) != r[1]]
            gone = sorted(set(have) - {r[0] for r in rows})
            self.vectors = f"syncing: {len(todo)} chunks to embed"
            for start in range(0, len(todo), EMBED_BATCH):
                batch = todo[start : start + EMBED_BATCH]
                vectors = self.embedder.embed([embedding_text(r[2], r[3]) for r in batch])
                self.store.upsert([(r[0], r[1], v) for r, v in zip(batch, vectors, strict=True)])
            if gone:
                self.store.delete(gone)
        except Exception as exc:
            self.vectors = f"error: {type(exc).__name__}: {exc}"[:300]
            print(f"writing-auditor: vector sync failed: {self.vectors}", file=sys.stderr, flush=True)
            raise
        self.vectors = "ready"
        return {"embedded": len(todo), "removed": len(gone)}

    def get(self, chunk_id: str) -> Chunk | None:
        with self.lock:
            row = self.db.execute(
                "SELECT chunk_id, uri, heading, sha256, text FROM chunks WHERE chunk_id = ?", (chunk_id,)
            ).fetchone()
        return Chunk(*row) if row else None

    def search(self, query: str, limit: int = 8) -> list[dict[str, str]]:
        """By keywords (BM25), and by meaning too when vectors are on; the two rankings fused."""
        limit = max(1, min(limit, 25))
        keyword = self._by_keywords(query, CANDIDATES if self.by_meaning else limit)
        meaning = self._by_meaning(query, CANDIDATES)
        if meaning is None:
            return [{"chunk_id": r[0], "uri": r[1], "heading": r[2], "snippet": r[3]} for r in keyword[:limit]]
        snippets = {r[0]: r for r in keyword}
        found = {"keyword": {r[0] for r in keyword}, "meaning": set(meaning)}
        results = []
        for chunk_id in fuse([[r[0] for r in keyword], meaning]):
            if chunk_id in snippets:
                _, uri, heading, snippet = snippets[chunk_id]
            else:
                chunk = self.get(chunk_id)
                if chunk is None:  # a vector whose chunk is gone; the next sync removes it
                    continue
                uri, heading = chunk.uri, chunk.heading
                snippet = chunk.text[:SNIPPET_CHARS] + (" ..." if len(chunk.text) > SNIPPET_CHARS else "")
            how = [name for name in ("keyword", "meaning") if chunk_id in found[name]]
            match = "both" if len(how) == 2 else how[0]
            results.append({"chunk_id": chunk_id, "uri": uri, "heading": heading, "snippet": snippet, "match": match})
            if len(results) == limit:
                break
        return results

    def _by_keywords(self, query: str, limit: int) -> list[tuple[str, str, str, str]]:
        words = re.findall(r"\w+", query)
        terms = [t for t in words if len(t) > 1 and t.lower() not in STOPWORDS] or [t for t in words if len(t) > 1]
        if not terms:
            return []
        match = " OR ".join(f'"{t}"' for t in terms)
        with self.lock:
            return self.db.execute(
                "SELECT c.chunk_id, c.uri, c.heading, snippet(chunks_fts, 2, '[', ']', ' ... ', 24) "
                "FROM chunks_fts JOIN chunks c USING (chunk_id) WHERE chunks_fts MATCH ? "
                "ORDER BY bm25(chunks_fts) LIMIT ?",
                (match, limit),
            ).fetchall()

    def _by_meaning(self, query: str, limit: int) -> list[str] | None:
        """Chunk IDs nearest the query, or None when vectors are off or the store can't answer."""
        if not self.by_meaning or not query.strip():
            return None
        try:
            vector = self.embedder.embed([query], query=True)[0]
            return [chunk_id for chunk_id, _ in self.store.search(vector, limit)]
        except Exception as exc:  # keyword search still works
            print(f"writing-auditor: search by meaning failed: {exc}", file=sys.stderr, flush=True)
            return None

    def verify_quote(self, chunk_id: str, quote: str) -> dict[str, object]:
        chunk = self.get(chunk_id)
        if chunk is None:
            return {"verified": False, "reason": f"no chunk {chunk_id}"}
        found = normalize(quote) in normalize(chunk.text)
        return {
            "verified": found,
            "uri": chunk.uri,
            "sha256": chunk.sha256,
            "reason": "exact match after normalization" if found else "quote not found in chunk",
        }

    def audit_draft(self, draft: str) -> dict[str, object]:
        """Report sentences without a citation and citations that point nowhere, and, with the NLI
        model, citations whose chunks don't support their sentence."""
        uncited: list[str] = []
        unknown: list[str] = []
        to_check: list[tuple[str, list[Chunk]]] = []
        cited = 0
        for paragraph in draft.split("\n\n"):
            if paragraph.lstrip().startswith(("#", "```", ">")):
                continue
            for sentence in SENTENCE.split(paragraph.strip()):
                if not sentence.strip():
                    continue
                ids = CITE.findall(sentence)
                if not ids:
                    if "[unsourced]" not in sentence:
                        uncited.append(sentence.strip()[:200])
                    continue
                cited += 1
                chunks = [self.get(i) for i in dict.fromkeys(ids)]
                unknown.extend(i for i, c in zip(dict.fromkeys(ids), chunks, strict=True) if c is None)
                if all(c is not None for c in chunks):
                    to_check.append((sentence.strip(), [c for c in chunks if c is not None]))
        report: dict[str, object] = {
            "cited_sentences": cited,
            "uncited_sentences": uncited[:AUDIT_LISTED],  # not the whole draft over again
            "uncited_count": len(uncited),
            "unknown_citations": sorted(set(unknown)),
        }
        clean = not uncited and not unknown
        if self.judge is not None:
            unsupported = [u for u in (self._support(s, c) for s, c in to_check[:SUPPORT_CHECKED]) if u]
            report |= {
                "support_checked": min(len(to_check), SUPPORT_CHECKED),
                "unsupported_citations": unsupported[:AUDIT_LISTED],
                "unsupported_count": len(unsupported),
            }
            clean = clean and not unsupported
        report["clean"] = clean
        return report

    def _support(self, sentence: str, chunks: list[Chunk]) -> dict[str, object] | None:
        """None if one of the cited chunks supports the sentence; otherwise what to tell the writer."""
        claim = " ".join(CITE.sub("", sentence).split())
        assert self.judge is not None
        best = max((self.judge.support(c.text, claim) for c in chunks), key=lambda s: s.entailment)
        if best.entailment >= SUPPORT_THRESHOLD:
            return None
        return {
            "sentence": sentence[:200],
            "chunk_ids": [c.chunk_id for c in chunks],
            "verdict": "contradicted" if best.contradiction >= SUPPORT_THRESHOLD else "not supported",
            "entailment": round(best.entailment, 3),
        }
