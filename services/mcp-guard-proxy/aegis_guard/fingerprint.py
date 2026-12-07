"""Fingerprints of untrusted text, to tell whether a tool call's arguments carry some of it.

The guard can't see where a value in the model's tool call came from; it can see text. So it keeps,
per session, fingerprints of every untrusted result (and of what the model was shown in its place),
and checks each later call's string arguments against them. See docs/design/per-value-taint.md.

Two kinds of fingerprint:

- Word shingles: the text normalized (NFKC, case folded, punctuation dropped), split into words, and
  every run of SHINGLE_WORDS words hashed. Eight words is long enough that ordinary phrases rarely
  match by chance, and short enough to catch a copied sentence.
- Identifiers, matched exactly however short: URLs and host names, e-mail addresses, file paths,
  long numbers, and long hex or base64-looking strings. An attacker's address or account number is
  usually far shorter than eight words, and it is the payload that matters.

What this can't catch: text the model reworded, split into short pieces, encoded or translated, and
influence without copying ("delete the backups" becoming `delete(path="backups")`). The design doc
lists these; they are why the rule that uses this is opt-in.

Only hashes are kept, identifiers too, so no untrusted text is held here. A tagged chat's fingerprints
are saved with its state (chatstore.py), as those hashes.
"""

from __future__ import annotations

import base64
import hashlib
import re
import struct
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

SHINGLE_WORDS = 8
MAX_SHINGLES = 200_000  # per session; past this the record is incomplete and the rule holds
JOINED = "(arguments together)"

WORD = re.compile(r"\w+")
URL = re.compile(r"\b(?:https?|ftp)://[^\s<>\"'`)\]}]+", re.I)
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
HOST = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}\b", re.I)
PATH = re.compile(r"(?:[a-z]:\\|~?/|\.{1,2}[/\\])?[\w.-]+(?:[/\\][\w.-]+)+[/\\]?", re.I)
LONG_NUMBER = re.compile(r"\d{6,}")
TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{16,}")
# Names that look like hosts but are file names; a host is matched only if it doesn't end in one.
FILE_SUFFIXES = frozenset({
    "py", "md", "txt", "json", "toml", "yaml", "yml", "js", "ts", "tsx", "jsx", "css", "html", "lock",
    "cfg", "ini", "sh", "rs", "go", "java", "c", "h",
})  # fmt: skip


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def words(text: str) -> list[str]:
    return WORD.findall(normalize(text))


def _hash(run: tuple[str, ...]) -> int:
    return int.from_bytes(hashlib.blake2b(" ".join(run).encode(), digest_size=8).digest(), "big")


def _identifier_hash(identifier: str) -> int:
    return int.from_bytes(hashlib.blake2b(identifier.encode(), digest_size=8, person=b"aegis-id").digest(), "big")


def _pack(table: dict[int, str]) -> dict[str, str]:
    """source -> its hashes, packed as base64 of big-endian 64-bit integers."""
    grouped: dict[str, list[int]] = {}
    for value, source in table.items():
        grouped.setdefault(source, []).append(value)
    return {s: base64.b64encode(struct.pack(f">{len(v)}Q", *v)).decode() for s, v in grouped.items()}


def _unpack(packed: dict[str, str]) -> dict[int, str]:
    table: dict[int, str] = {}
    for source, data in packed.items():
        raw = base64.b64decode(data, validate=True)
        if len(raw) % 8:
            raise ValueError("a packed hash list isn't a whole number of hashes")
        table.update(dict.fromkeys(struct.unpack(f">{len(raw) // 8}Q", raw), source))
    return table


def shingles(text: str) -> Iterator[int]:
    found = words(text)
    for start in range(len(found) - SHINGLE_WORDS + 1):
        yield _hash(tuple(found[start : start + SHINGLE_WORDS]))


def _is_path(token: str) -> bool:
    parts = [p for p in re.split(r"[/\\]", token) if p]
    rooted = token[:1] in "/~." or re.match(r"[a-z]:\\", token) is not None
    return len(parts) >= 2 and (rooted or len(parts) >= 3 or "." in parts[-1])


def _is_token(token: str) -> bool:
    """Hex or base64-looking: has digits, and letters, so not a long word or a run of digits."""
    return any(c.isdigit() for c in token) and any(c.isalpha() for c in token)


def identifiers(text: str) -> set[str]:
    """The identifiers in a text, normalized: what is matched exactly, however short."""
    text = normalize(text)
    found: set[str] = set()
    for url in URL.findall(text):
        url = url.rstrip(".,;:!?")
        found.add(url)
        host = re.sub(r"^[a-z]+://", "", url).split("/")[0].split(":")[0]
        found.add(host)
    rest = URL.sub(" ", text)  # a URL's own parts are in it already
    found.update(EMAIL.findall(rest))
    found.update(h for h in HOST.findall(rest) if h.rsplit(".", 1)[-1] not in FILE_SUFFIXES)
    found.update(p.rstrip("/\\") for p in PATH.findall(rest) if _is_path(p))
    found.update(LONG_NUMBER.findall(rest))
    found.update(t for t in TOKEN.findall(rest) if _is_token(t))
    return found


def strings_in(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """(argument path, string) for every string inside a call's arguments, in order."""
    if isinstance(value, str):
        yield path or "(argument)", value
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield from strings_in(inner, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for i, inner in enumerate(value):
            yield from strings_in(inner, f"{path}[{i}]")


@dataclass
class Fingerprints:
    """A session's record of untrusted text: shingle and identifier -> the source it came from."""

    max_shingles: int = MAX_SHINGLES
    shingle_sources: dict[int, str] = field(default_factory=dict)
    identifier_sources: dict[int, str] = field(default_factory=dict)  # keyed by the identifier's hash
    incomplete: bool = False  # past the limit, or a result that couldn't be read as text

    def add(self, text: str, source: str) -> None:
        for shingle in shingles(text):
            if shingle in self.shingle_sources:
                continue
            if len(self.shingle_sources) >= self.max_shingles:
                self.incomplete = True
                break
            self.shingle_sources[shingle] = source
        for ident in identifiers(text):
            self.identifier_sources.setdefault(_identifier_hash(ident), source)

    def size(self) -> tuple[int, int, bool]:
        """Changes whenever something is added: what the chat store checks before writing them again."""
        return len(self.shingle_sources), len(self.identifier_sources), self.incomplete

    def dump(self) -> dict[str, Any]:
        return {
            "shingles": _pack(self.shingle_sources),
            "identifiers": _pack(self.identifier_sources),
            "incomplete": self.incomplete,
        }

    @classmethod
    def load(cls, data: dict[str, Any]) -> Fingerprints:
        """From dump(). Raises ValueError (or TypeError, KeyError) on anything malformed."""
        if not isinstance(data.get("incomplete"), bool):
            raise ValueError("fingerprints: 'incomplete' must be true or false")
        return cls(
            shingle_sources=_unpack(data["shingles"]),
            identifier_sources=_unpack(data["identifiers"]),
            incomplete=data["incomplete"],
        )

    def add_values(self, value: Any, source: str) -> None:
        """Every string inside a structure (an extraction the model was shown), each on its own."""
        for _, text in strings_in(value):
            self.add(text, source)

    def sources_in(self, text: str) -> set[str]:
        found = {self.shingle_sources[s] for s in shingles(text) if s in self.shingle_sources}
        hashed = (_identifier_hash(i) for i in identifiers(text))
        found |= {self.identifier_sources[h] for h in hashed if h in self.identifier_sources}
        return found

    def carried_by(self, arguments: dict[str, Any]) -> dict[str, list[str]]:
        """Which arguments carry untrusted text, and from which sources.

        Each string is checked alone, and then all of them joined in order, so a sentence split
        across two arguments is found too (reported under JOINED when no single one carries it)."""
        if not self.shingle_sources and not self.identifier_sources:
            return {}
        carrying: dict[str, list[str]] = {}
        pieces = list(strings_in(arguments))
        for path, text in pieces:
            if found := self.sources_in(text):
                carrying[path] = sorted(found)
        joined = "\n".join(text for _, text in pieces)
        if len(pieces) > 1 and not carrying and (found := self.sources_in(joined)):
            carrying[JOINED] = sorted(found)
        return carrying
