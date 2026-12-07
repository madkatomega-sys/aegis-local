"""Recall of the writing auditor's search: keywords alone (BM25) against hybrid (BM25 + meaning).

A fixed vault (`notes/`, twenty short notes on everyday topics) and fixed questions
(`questions.toml`), each naming the note that answers it. Half the questions use the note's own
words; the other half ask the same kind of thing in other words. The script indexes the vault
twice, once by keywords only and once with the embedding model and an in-memory vector store, asks
every question of both, and reports, per kind of question, how often the right note comes first
(hit@1), how often it is in the top five (recall@5), and the mean reciprocal rank.

It runs in the writing auditor's image, which has the model runtime, with no network:

    docker run --rm --network none -v "$PWD/evals/retrieval:/eval:ro" \
        -v "$PWD/models/auditor/embeddings:/models/embeddings:ro" \
        aegis-local/writing-auditor:dev python /eval/run.py --model /models/embeddings

Without --model it reports keyword search only. --json writes the scores and every question's
ranking to a file.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDITOR = HERE.parent.parent / "services" / "sandboxes" / "writing-auditor"
if AUDITOR.is_dir():  # from a checkout; in the image, the auditor's modules are in /app
    sys.path.insert(0, str(AUDITOR))
sys.path.insert(0, "/app")

from vault import STOPWORDS, VaultIndex  # noqa: E402

TOP = 5


def load_questions(path: Path) -> list[dict[str, str]]:
    return tomllib.loads(path.read_text(encoding="utf-8"))["question"]


def shared_words(question: str, note: str) -> set[str]:
    """Content words a "meaning" question shares with its note; there should be none."""
    words = {w for w in re.findall(r"\w+", question.lower()) if w not in STOPWORDS}
    return words & set(re.findall(r"\w+", note.lower()))


def ranked_notes(index: VaultIndex, question: str) -> list[str]:
    """The notes the search returns, best first, each once (a note can have several chunks)."""
    notes: list[str] = []
    for hit in index.search(question, limit=25):
        note = hit["uri"].removeprefix("vault://")
        if note not in notes:
            notes.append(note)
    return notes


def score(ranks: list[int | None]) -> dict[str, float]:
    n = len(ranks)
    return {
        "hit@1": sum(r == 1 for r in ranks) / n,
        f"recall@{TOP}": sum(r is not None and r <= TOP for r in ranks) / n,
        "mrr": sum(1 / r for r in ranks if r) / n,
    }


def run(model: Path | None, notes: Path, questions: list[dict[str, str]]) -> dict[str, object]:
    modes: dict[str, VaultIndex] = {}
    with tempfile.TemporaryDirectory() as tmp:
        modes["keywords"] = VaultIndex(Path(tmp) / "keywords.sqlite")
        if model is not None:
            from embed import Embedder
            from vectors import MemoryStore

            modes["hybrid"] = VaultIndex(Path(tmp) / "hybrid.sqlite", Embedder(model), MemoryStore())
        report: dict[str, object] = {"notes": len(list(notes.glob("*.md"))), "questions": len(questions)}
        for name, index in modes.items():
            counts = index.rebuild(notes)
            if name == "hybrid" and counts.get("vectors") != "ready":
                raise SystemExit(f"vectors not ready: {counts.get('vectors')}")
            rows = []
            for q in questions:
                found = ranked_notes(index, q["text"])
                rank = found.index(q["note"]) + 1 if q["note"] in found else None
                rows.append({**q, "rank": rank, "top": found[:3]})
            kinds = sorted({q["kind"] for q in questions})
            report[name] = {
                "all": score([r["rank"] for r in rows]),
                **{k: score([r["rank"] for r in rows if r["kind"] == k]) for k in kinds},
                "rows": rows,
            }
            index.db.close()
    return report


def show(report: dict[str, object]) -> None:
    print(f"{report['notes']} notes, {report['questions']} questions\n")
    print(f"{'search':<10} {'questions':<10} {'hit@1':>6} {'recall@' + str(TOP):>9} {'mrr':>6}")
    for mode in ("keywords", "hybrid"):
        if mode not in report:
            continue
        for kind in ("keyword", "meaning", "all"):
            s = report[mode][kind]
            print(f"{mode:<10} {kind:<10} {s['hit@1']:>6.2f} {s[f'recall@{TOP}']:>9.2f} {s['mrr']:>6.2f}")
    worst = "hybrid" if "hybrid" in report else "keywords"
    misses = [r for r in report[worst]["rows"] if r["rank"] != 1]
    if misses:
        print(f"\nNot first by {worst} search:")
        for r in misses:
            print(f"  [{r['kind']}] {r['text']!r}: {r['note']} at {r['rank']}, top {r['top']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Path, help="the embedding model folder (models/auditor/embeddings)")
    parser.add_argument("--notes", type=Path, default=HERE / "notes")
    parser.add_argument("--questions", type=Path, default=HERE / "questions.toml")
    parser.add_argument("--json", type=Path, help="write the full report here")
    args = parser.parse_args()

    questions = load_questions(args.questions)
    for q in questions:
        if q["kind"] == "meaning":
            overlap = shared_words(q["text"], (args.notes / q["note"]).read_text(encoding="utf-8"))
            if overlap:
                print(f"warning: {q['text']!r} shares {sorted(overlap)} with {q['note']}", file=sys.stderr)
    report = run(args.model, args.notes, questions)
    show(report)
    if args.json:
        args.json.write_bytes(json.dumps(report, indent=2).encode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
