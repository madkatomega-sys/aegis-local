"""Text embeddings for the writing auditor, on the CPU with ONNX Runtime.

The model is a folder that `python aegis.py models auditor` downloaded and checked: `model.onnx`,
`tokenizer.json`, and `model.json` (its id, dimensions, and the prefix the model maker gives search
queries). Nothing is fetched at run time; with no folder, the auditor searches by keywords only.

A text's embedding is the model's first-token ([CLS]) vector, scaled to length 1, as the BGE models
are meant to be used, so the dot product of two embeddings is their cosine similarity.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import numpy as np

MAX_TOKENS = 512
BATCH = 16


class Embedder:
    def __init__(self, folder: Path, threads: int = 1) -> None:
        import onnxruntime
        from tokenizers import Tokenizer

        # ONNX Runtime has telemetry; the sandbox has no route out, and it's off here too.
        onnxruntime.disable_telemetry_events()
        info = json.loads((folder / "model.json").read_text(encoding="utf-8"))
        self.id: str = info["id"]
        self.dimensions: int = int(info["dimensions"])
        self.query_prefix: str = info.get("query_prefix", "")
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self.tokenizer.enable_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self.session = onnxruntime.InferenceSession(
            str(folder / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self.inputs = {i.name for i in self.session.get_inputs()}

    def embed(self, texts: Sequence[str], query: bool = False) -> np.ndarray:
        """One unit-length row per text. Queries get the model's search instruction in front."""
        if query and self.query_prefix:
            texts = [self.query_prefix + t for t in texts]
        rows = [self._batch(texts[i : i + BATCH]) for i in range(0, len(texts), BATCH)]
        return np.vstack(rows) if rows else np.zeros((0, self.dimensions), dtype=np.float32)

    def similarity(self, a: str, b: str) -> float:
        """Cosine similarity of two texts' embeddings, from -1 to 1 (in practice 0 to 1)."""
        first, second = self.embed([a, b])
        return float(first @ second)

    def _batch(self, texts: Sequence[str]) -> np.ndarray:
        encoded = self.tokenizer.encode_batch(list(texts))
        feed = {
            "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64),
        }
        output = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
        vectors = output[:, 0, :] if output.ndim == 3 else output
        return normalize(vectors.astype(np.float32))


def normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.maximum(norms, 1e-12)
