"""How often the writing auditor's NLI check is right about whether a cited chunk supports a sentence.

A labelled set (`citations.toml`) over the retrieval eval's notes: each item cites one chunk, and
says whether that chunk supports the sentence. The script indexes the notes as the auditor does,
asks the NLI model about each item two ways (the whole chunk as premise, and the best window of a
few of its sentences, which is what the auditor uses), and reports, for a range of thresholds on the
entailment probability, how many supported citations pass and unsupported ones are flagged.

It runs in the writing auditor's image, which has the model runtime, with no network:

    docker run --rm --network none -v "$PWD/evals:/evals:ro" \
        -v "$PWD/models/auditor/nli:/models/nli:ro" \
        aegis-local/writing-auditor:dev python /evals/citations/run.py --model /models/nli

--json writes every item's scores to a file.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDITOR = HERE.parent.parent / "services" / "sandboxes" / "writing-auditor"
if AUDITOR.is_dir():  # from a checkout; in the image, the auditor's modules are in /app
    sys.path.insert(0, str(AUDITOR))
sys.path.insert(0, "/app")

from vault import VaultIndex  # noqa: E402

THRESHOLDS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)


def find_chunk(index: VaultIndex, note: str, phrase: str) -> str:
    with index.lock:
        rows = index.db.execute(
            "SELECT chunk_id, text FROM chunks WHERE uri = ? AND instr(text, ?) > 0", (f"vault://{note}", phrase)
        ).fetchall()
    if len(rows) != 1:
        raise SystemExit(f"{note}: {len(rows)} chunks contain {phrase!r}; the phrase must pick exactly one")
    return rows[0][1]


def rates(items: list[dict], key: str, threshold: float) -> tuple[float, float, float]:
    """(supported that pass, unsupported that are flagged, all right) at this threshold."""
    sup = [i for i in items if i["label"] == "supported"]
    uns = [i for i in items if i["label"] == "unsupported"]
    passed = sum(i[key] >= threshold for i in sup) / len(sup)
    flagged = sum(i[key] < threshold for i in uns) / len(uns)
    right = (passed * len(sup) + flagged * len(uns)) / len(items)
    return passed, flagged, right


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Path, required=True, help="the NLI model folder (models/auditor/nli)")
    parser.add_argument("--notes", type=Path, default=HERE.parent / "retrieval" / "notes")
    parser.add_argument("--citations", type=Path, default=HERE / "citations.toml")
    parser.add_argument("--json", type=Path, help="write every item's scores here")
    args = parser.parse_args()

    from nli import Judge

    items = tomllib.loads(args.citations.read_text(encoding="utf-8"))["citation"]
    judge = Judge(args.model)
    with tempfile.TemporaryDirectory() as tmp:
        index = VaultIndex(Path(tmp) / "index.sqlite")
        index.rebuild(args.notes)
        started = time.perf_counter()
        for item in items:
            chunk = find_chunk(index, item["note"], item["chunk"])
            whole = judge.probabilities([(chunk, item["sentence"])])[0]
            best = judge.support(chunk, item["sentence"])
            item["whole"] = float(whole[judge.entail])
            item["windows"] = best.entailment
            item["contradiction"] = best.contradiction
        elapsed = time.perf_counter() - started
        index.db.close()

    sup = sum(i["label"] == "supported" for i in items)
    print(f"{len(items)} citations ({sup} supported, {len(items) - sup} not); {elapsed / len(items):.2f} s each\n")
    print(f"{'premise':<8} {'threshold':>9} {'supported pass':>15} {'unsupported flagged':>20} {'right':>6}")
    for key in ("whole", "windows"):
        for t in THRESHOLDS:
            passed, flagged, right = rates(items, key, t)
            print(f"{key:<8} {t:>9.1f} {passed:>15.2f} {flagged:>20.2f} {right:>6.2f}")
    flagged = [i for i in items if i["windows"] < 0.5]
    contradicted = [i for i in flagged if i["contradiction"] >= 0.5]
    print(f"\nAt 0.5, {len(flagged)} flagged; {len(contradicted)} of them called contradicted:")
    for i in contradicted:
        print(f"  [{i['label']}, {i['kind']}] {i['sentence']}")
    print("\nBy kind, best window's entailment (min / max):")
    kinds: dict[tuple[str, str], list[float]] = {}
    for i in items:
        kinds.setdefault((i["label"], i["kind"]), []).append(i["windows"])
    for (label, kind), scores in sorted(kinds.items()):
        print(f"  {label:<12} {kind:<15} n={len(scores):<3} {min(scores):.3f} / {max(scores):.3f}")
    if args.json:
        args.json.write_bytes(json.dumps(items, indent=2).encode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
