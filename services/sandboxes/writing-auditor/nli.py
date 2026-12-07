"""Does a cited chunk support the sentence that cites it? A small NLI model's answer, on the CPU.

The model is a folder that `python aegis.py models auditor --use nli` downloaded and checked:
`model.onnx`, `tokenizer.json`, and `model.json` (its id and its output labels, in order). Nothing is
fetched at run time; with no folder, `audit_draft` checks only that citations exist.

An NLI (natural language inference) model reads a premise and a hypothesis and says whether the
premise entails the hypothesis, contradicts it, or neither. Here the premise is the cited chunk and
the hypothesis is the sentence citing it. Models like this one were trained on short premises, so a
chunk is also read a few sentences at a time, and the window that supports the sentence best
counts: a chunk supports a sentence if any part of it does.

This is a score, not a proof. It catches a citation to the wrong chunk and a sentence that says
more than its source; it can be fooled by negations and numbers it doesn't attend to.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

MAX_TOKENS = 512
WINDOW = 3  # sentences of the chunk read together, besides the whole chunk
BATCH = 16
SENTENCE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Support:
    entailment: float  # 0 to 1: how sure the model is the chunk says this
    contradiction: float  # 0 to 1: the most any window of the chunk contradicts it
    window: str  # the part of the chunk that scored best


def windows(premise: str, size: int = WINDOW) -> list[str]:
    """The whole premise, and each run of up to `size` consecutive sentences in it."""
    sentences = [s.strip() for line in premise.splitlines() for s in SENTENCE.split(line) if s.strip()]
    found = [premise.strip()]
    for width in range(1, size + 1):
        for start in range(0, max(len(sentences) - width + 1, 0)):
            text = " ".join(sentences[start : start + width])
            if text not in found:
                found.append(text)
    return found


class Judge:
    def __init__(self, folder: Path, threads: int = 1) -> None:
        import onnxruntime
        from tokenizers import Tokenizer

        onnxruntime.disable_telemetry_events()  # no route out anyway; off here too
        info = json.loads((folder / "model.json").read_text(encoding="utf-8"))
        self.id: str = info["id"]
        labels: list[str] = info["labels"]
        self.entail, self.contradict = labels.index("entailment"), labels.index("contradiction")
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        # Cut the premise, never the sentence being checked.
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS, strategy="only_first")
        self.tokenizer.enable_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self.session = onnxruntime.InferenceSession(
            str(folder / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self.inputs = {i.name for i in self.session.get_inputs()}

    def probabilities(self, pairs: Sequence[tuple[str, str]]) -> np.ndarray:
        """One row per (premise, hypothesis): the probability of each label."""
        rows = [self._batch(pairs[i : i + BATCH]) for i in range(0, len(pairs), BATCH)]
        return np.vstack(rows) if rows else np.zeros((0, 3), dtype=np.float32)

    def support(self, premise: str, hypothesis: str) -> Support:
        """How well the best part of the premise supports the hypothesis."""
        parts = windows(premise)
        probs = self.probabilities([(part, hypothesis) for part in parts])
        best = int(np.argmax(probs[:, self.entail]))
        return Support(float(probs[best, self.entail]), float(probs[:, self.contradict].max()), parts[best])

    def _batch(self, pairs: Sequence[tuple[str, str]]) -> np.ndarray:
        encoded = self.tokenizer.encode_batch(list(pairs))
        feed = {
            "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64),
        }
        logits = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0].astype(np.float64)
        logits -= logits.max(axis=1, keepdims=True)
        exp = np.exp(logits)
        return (exp / exp.sum(axis=1, keepdims=True)).astype(np.float32)
