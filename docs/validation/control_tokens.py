"""Lists the tokens a model reads from text as its own control tokens, from a GGUF file's metadata.

    python docs/validation/control_tokens.py --out tests/data/control-tokens.json \\
        qwen3 Qwen3-4B-Q4_K_M.gguf path/to/Qwen3-4B-Q4_K_M.gguf  [family label path ...]

llama-server turns text into a special token wherever the text matches a token of type control,
user-defined or unknown (types 3, 4 and 2 in `tokenizer.ggml.token_type`). Those are the tokens the
router and the guard must break apart. This reads only the metadata at the start of each file, and
writes each family's tokens with the label given for where they were read from (never the path).
`tests/test_control.py` checks every token in the output against both filters.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path
from typing import BinaryIO

SPECIAL = (2, 3, 4)  # unknown, control, user-defined
SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
WANTED = ("general.architecture", "tokenizer.ggml.tokens", "tokenizer.ggml.token_type")


def _string(f: BinaryIO) -> str:
    (n,) = struct.unpack("<Q", f.read(8))
    return f.read(n).decode("utf-8", "replace")


def _value(f: BinaryIO, kind: int, keep: bool) -> object:
    if kind == 8:
        return _string(f)
    if kind != 9:
        fmt = "<" + SCALARS[kind]
        return struct.unpack(fmt, f.read(struct.calcsize(fmt)))[0]
    (item,) = struct.unpack("<I", f.read(4))
    (n,) = struct.unpack("<Q", f.read(8))
    if item == 8:
        items = [_string(f) for _ in range(n)]
        return items if keep else None
    size = struct.calcsize("<" + SCALARS[item])
    if not keep:
        f.seek(size * n, 1)
        return None
    return list(struct.unpack(f"<{n}{SCALARS[item]}", f.read(size * n)))


def special_tokens(path: Path) -> tuple[str, list[str]]:
    """The file's architecture, and its special tokens in vocabulary order."""
    meta: dict[str, object] = {}
    with path.open("rb") as f:
        if f.read(4) != b"GGUF":
            raise ValueError(f"{path.name}: not a GGUF file")
        _version, _tensors, count = struct.unpack("<IQQ", f.read(20))
        for _ in range(count):
            key = _string(f)
            (kind,) = struct.unpack("<I", f.read(4))
            meta[key] = _value(f, kind, key in WANTED)
    tokens, kinds = meta["tokenizer.ggml.tokens"], meta["tokenizer.ggml.token_type"]
    found = [t for t, k in zip(tokens, kinds, strict=True) if k in SPECIAL]  # type: ignore[arg-type]
    return str(meta.get("general.architecture", "")), found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("triples", nargs="+", help="family, label, path; repeated")
    args = parser.parse_args()
    if len(args.triples) % 3:
        parser.error("give a family, a label and a path for each file")
    families = {}
    for family, label, path in zip(*[iter(args.triples)] * 3, strict=True):
        arch, tokens = special_tokens(Path(path))
        families[family] = {"read_from": label, "architecture": arch, "tokens": tokens}
        print(f"{family}: {len(tokens)} special tokens")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"families": families}, ensure_ascii=False, indent=1) + "\n"
    args.out.write_bytes(text.encode("utf-8"))


if __name__ == "__main__":
    main()
