"""Add embedding scores to `replay.py`'s chains. Runs inside the writing auditor's container, with its
model: `docker exec -i <auditor> python -c "$(cat embed_pairs.py)" < chains.json > scored.json`."""

import json
import sys
from pathlib import Path

sys.path.insert(0, "/app")
from embed import Embedder  # noqa: E402

chains = json.load(sys.stdin)
embedder = Embedder(Path("/models/embeddings"))
for chain in chains:
    vectors = embedder.embed(chain["texts"])
    chain["embedding"] = [round(float(vectors[i] @ vectors[i + 1]), 3) for i in range(len(vectors) - 1)]
json.dump(chains, sys.stdout)
