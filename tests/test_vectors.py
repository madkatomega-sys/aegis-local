"""The writing auditor's search by meaning: fusion, sync with the vector store, and the Qdrant client.

A small fake embedder stands in for the ONNX model: words that mean the same thing share a
dimension, so "automobile" finds a note about cars that never says the word.
"""

import json
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest
from vectors import MemoryStore, QdrantStore, point_id

from vault import VaultIndex, fuse

CONCEPTS = {
    "car": 0, "cars": 0, "automobile": 0, "vehicle": 0, "engine": 0,
    "dog": 1, "dogs": 1, "puppy": 1, "canine": 1,
    "money": 2, "savings": 2, "bank": 2, "budget": 2,
    "halting": 3, "program": 3, "programs": 3, "procedure": 3,
    "tape": 4, "instructions": 4, "data": 4,
}  # fmt: skip


class FakeEmbedder:
    id = "fake-embedder"
    dimensions = 6
    query_prefix = ""

    def __init__(self):
        self.embedded: list[str] = []

    def embed(self, texts, query=False):
        if not query:
            self.embedded.extend(texts)
        rows = []
        for text in texts:
            v = np.zeros(self.dimensions, dtype=np.float32)
            for word in re.findall(r"\w+", text.lower()):
                v[CONCEPTS.get(word, 5)] += 1
            rows.append(v / max(np.linalg.norm(v), 1e-12))
        return np.vstack(rows)


def write_vault(root, notes):
    root.mkdir(parents=True, exist_ok=True)
    for name, text in notes.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


NOTES = {
    "cars.md": "# Cars\n\nThe engine needs an oil change every year.\n",
    "dogs.md": "# Dogs\n\nA puppy sleeps most of the day.\n",
    "money.md": "# Money\n\nKeep three months of savings in the bank.\n",
}


@pytest.fixture
def hybrid(tmp_path):
    embedder, store = FakeEmbedder(), MemoryStore()
    index = VaultIndex(tmp_path / "index.sqlite", embedder, store)
    vault = write_vault(tmp_path / "vault", NOTES)
    counts = index.rebuild(vault)
    return index, embedder, store, vault, counts


def test_fusion_rewards_agreement_and_keeps_order():
    assert fuse([["a", "b", "c"], ["b", "c", "d"]]) == ["b", "c", "a", "d"]
    assert fuse([["x"], []]) == ["x"]
    assert fuse([[], []]) == []


def test_search_by_meaning_finds_a_note_without_the_word(hybrid):
    index, *_ = hybrid
    hits = index.search("automobile")  # no note says "automobile"
    assert hits[0]["uri"] == "vault://cars.md" and hits[0]["match"] == "meaning"
    assert "oil change" in hits[0]["snippet"]


def test_a_chunk_found_both_ways_comes_first(hybrid):
    index, *_ = hybrid
    hits = index.search("puppy")
    assert hits[0]["uri"] == "vault://dogs.md" and hits[0]["match"] == "both"
    assert "[puppy]" in hits[0]["snippet"]  # the keyword search's snippet, with the match marked


def test_keyword_only_search_is_unchanged_without_a_model(tmp_path):
    index = VaultIndex(tmp_path / "index.sqlite")
    assert index.rebuild(write_vault(tmp_path / "vault", NOTES)) == {"files": 3, "chunks": 3}
    assert index.vectors == "off"
    assert index.search("automobile") == []
    hit = index.search("puppy")[0]
    assert set(hit) == {"chunk_id", "uri", "heading", "snippet"}


def test_rebuild_embeds_each_chunk_once(hybrid):
    index, embedder, store, vault, counts = hybrid
    assert counts == {"files": 3, "chunks": 3, "embedded": 3, "removed": 0, "vectors": "ready"}
    assert len(embedder.embedded) == 3 and embedder.embedded[0].startswith("Cars\n")  # heading included
    assert index.rebuild(vault)["embedded"] == 0  # nothing changed: nothing embedded again
    assert len(embedder.embedded) == 3


def test_sync_follows_changed_and_deleted_notes(hybrid):
    index, embedder, store, vault, _ = hybrid
    (vault / "dogs.md").write_text("# Dogs\n\nA canine needs a walk.\n", encoding="utf-8")
    (vault / "money.md").unlink()
    counts = index.rebuild(vault)
    assert counts["embedded"] == 1 and counts["removed"] == 2  # the new dog chunk; old dog and money gone
    with index.lock:
        ids = {r[0] for r in index.db.execute("SELECT chunk_id FROM chunks")}
    assert set(store.contents()) == ids


def test_a_lost_store_is_rebuilt(hybrid):
    index, embedder, store, *_ = hybrid
    store.points.clear()
    assert index.sync() == {"embedded": 3, "removed": 0}
    assert index.search("automobile")[0]["uri"] == "vault://cars.md"


def test_a_stale_vector_is_skipped_until_the_next_sync(hybrid):
    index, embedder, store, *_ = hybrid
    store.upsert([("0123456789abcdef", "x", embedder.embed(["automobile engine"])[0])])
    hits = index.search("automobile")
    assert "0123456789abcdef" not in [h["chunk_id"] for h in hits]
    assert index.sync()["removed"] == 1


class BrokenStore(MemoryStore):
    def search(self, vector, limit):
        raise OSError("qdrant is down")

    def contents(self):
        raise OSError("qdrant is down")


def test_search_falls_back_to_keywords_when_the_store_fails(tmp_path):
    index = VaultIndex(tmp_path / "index.sqlite", FakeEmbedder(), BrokenStore())
    counts = index.rebuild(write_vault(tmp_path / "vault", NOTES))
    assert counts["chunks"] == 3 and counts["vectors"].startswith("error: OSError")  # the index itself is fine
    hits = index.search("puppy")
    assert hits[0]["uri"] == "vault://dogs.md" and "match" not in hits[0]


def test_the_limit_holds_after_fusion(hybrid):
    index, *_ = hybrid
    assert len(index.search("engine puppy savings", limit=2)) == 2


# -- Qdrant over REST --------------------------------------------------------------------------


class FakeQdrant(BaseHTTPRequestHandler):
    """Enough of Qdrant's REST API for the client, checking the API key on every request."""

    key = "secret"
    collections: dict[str, dict[str, dict]] = {}
    seen: list[tuple[str, str]] = []

    def _reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self):
        FakeQdrant.seen.append((self.command, self.path))
        if self.headers.get("api-key") != FakeQdrant.key:
            return self._reply(403, {"status": "forbidden"})
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else {}
        path = self.path.split("?")[0]
        cols = FakeQdrant.collections
        if path == "/collections" and self.command == "GET":
            return self._reply(200, {"result": {"collections": [{"name": n} for n in cols]}})
        match = re.fullmatch(r"/collections/(\w+)(/points(?:/(\w+))?)?", path)
        name, points, action = match.group(1), match.group(2), match.group(3)
        if not points:
            if self.command == "PUT":
                cols[name] = {}
            else:
                cols.pop(name, None)
            return self._reply(200, {"result": True})
        stored = cols[name]
        if action is None:  # upsert
            for p in body["points"]:
                stored[p["id"]] = p
            return self._reply(200, {"result": {"status": "completed"}})
        if action == "delete":
            for i in body["points"]:
                stored.pop(i, None)
            return self._reply(200, {"result": {"status": "completed"}})
        if action == "scroll":
            ids = sorted(stored)
            start = ids.index(body["offset"]) if "offset" in body else 0
            page = ids[start : start + body["limit"]]
            following = ids[start + body["limit"]] if start + body["limit"] < len(ids) else None
            items = [{"id": i, "payload": stored[i]["payload"]} for i in page]
            return self._reply(200, {"result": {"points": items, "next_page_offset": following}})
        if action == "query":
            q = np.array(body["query"])
            scored = sorted(stored.values(), key=lambda p: -float(np.array(p["vector"]) @ q))[: body["limit"]]
            items = [
                {"id": p["id"], "score": float(np.array(p["vector"]) @ q), "payload": p["payload"]} for p in scored
            ]
            return self._reply(200, {"result": {"points": items}})
        return self._reply(404, {})

    do_GET = do_PUT = do_POST = do_DELETE = _handle  # noqa: N815

    def log_message(self, *args):
        pass


@pytest.fixture
def qdrant():
    FakeQdrant.collections, FakeQdrant.seen = {"chunks_old_model": {}, "unrelated": {}}, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeQdrant)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_qdrant_prepare_makes_this_models_collection_and_drops_other_models(qdrant):
    store = QdrantStore(qdrant, "secret", "bge-small-en-v1.5", 6)
    store.prepare()
    assert set(FakeQdrant.collections) == {"chunks_bge_small_en_v1_5", "unrelated"}


def test_qdrant_round_trip_with_paging(qdrant, monkeypatch, tmp_path):
    monkeypatch.setattr("vectors.PAGE", 2)  # several pages of scroll, upsert and delete
    store = QdrantStore(qdrant, "secret", "fake-embedder", 6)
    store.prepare()
    embedder = FakeEmbedder()
    index = VaultIndex(tmp_path / "index.sqlite", embedder, store)
    vault = write_vault(tmp_path / "vault", {**NOTES, "more.md": "# More\n\nA vehicle.\n\nA dog.\n"})
    assert index.rebuild(vault)["embedded"] == 5
    assert len(store.contents()) == 5
    assert index.search("automobile")[0]["match"] == "meaning"
    (vault / "more.md").unlink()
    assert index.rebuild(vault)["removed"] == 2
    assert len(store.contents()) == 3


def test_qdrant_needs_its_key(qdrant):
    store = QdrantStore(qdrant, "wrong", "m", 6)
    with pytest.raises(OSError):
        store.prepare()


def test_point_ids_are_stable_uuids():
    assert point_id("0123456789abcdef") == point_id("0123456789abcdef")
    assert str(uuid.UUID(point_id("0123456789abcdef"))) == point_id("0123456789abcdef")  # a valid UUID
    assert point_id("a") != point_id("b")


def test_common_words_do_not_rank_notes(tmp_path):
    index = VaultIndex(tmp_path / "index.sqlite")
    index.rebuild(write_vault(tmp_path / "vault", NOTES))
    assert index.search("what is the best for my car") == index.search("car")  # only "car" counts
    assert [h["uri"] for h in index.search("an")] == ["vault://cars.md"]  # only common words: they count
