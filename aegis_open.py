"""Open pull requests that collide (R5 in docs/PLAN.md), for `aegis.py review --open OWNER/NAME`.

It reads a repository's open pull requests from GitHub and says which change the same files, and which
change the same lines; which defines a name another uses; an order to merge them in; and, with `--merged N`,
what to tell the others once that one merges.

Rules decide all of it, no model: pull requests are other people's text, and here they are only compared and
printed. Every request is a GET to api.github.com, so nothing is written to GitHub. A note is text for a
person to post, or not.

What it can't see: a name is matched by its spelling, in added lines, so a use through another name is missed
and two unrelated things with one name look connected. Only top-level definitions outside tests count. Line
numbers are those of the commit each pull request started from, so "the same lines" is a good guess, not a
merge, when they started from different ones. GitHub leaves the patch out for binary and very large
files, and then only the file counts. The order is a suggestion.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from itertools import combinations
from typing import Any

API = "https://api.github.com"
MAX_PULLS = 100  # the newest open ones; the report says when there are more
MAX_FILES = 3000  # GitHub lists no more than this for one pull request
PAGE = 100
MIN_NAME = 4  # shorter names (`run`, `x`) match by chance too often

_REPO = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}$")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")
_WORD = re.compile(r"[A-Za-z_$][\w$]*")
# Where a line defines a name another file could use: Python, JavaScript/TypeScript, Go, Rust, and constants.
# Only at the start of a line: an indented one is a method or a local, which no other file imports.
_DEFINES = (
    re.compile(r"^(?:async\s+)?def\s+(\w+)"),
    re.compile(r"^(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:class|interface|enum|struct|trait)\s+(\w+)"),
    re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?function\*?\s+([\w$]+)"),
    re.compile(r"^export\s+(?:const|let|var|type)\s+([\w$]+)"),
    re.compile(r"^func\s+(?:\([^)]*\)\s*)?(\w+)"),
    re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|type|const|static)\s+(\w+)"),
    re.compile(r"^([A-Z][A-Z0-9_]*)\s*(?::[^=]+)?=(?!=)"),
)
_TEST_FILE = re.compile(r"(?:^|/)(?:tests?|__tests__)/|(?:^|/)test_[^/]*$|[._]test\.[^/]*$|_test\.go$")
_PROSE = (".md", ".rst", ".txt", ".adoc")  # a name mentioned in a document isn't a use
_COMMENT = re.compile(r"^\s*(?:#|//|\*|/\*)")


class GitHubError(Exception):
    """GitHub couldn't be read; the message is for the user."""


class NotFoundError(GitHubError):
    """GitHub has no such thing, or the token can't see it."""


@dataclass
class Change:
    """One file in a pull request."""

    path: str
    previous: str = ""  # its name before a rename
    touched: set[int] = field(default_factory=set)  # the base's lines it changes, or inserts next to
    whole: bool = False  # the file is added or deleted, or GitHub gave no patch for a changed one
    defines: set[str] = field(default_factory=set)  # names its added lines define and its removed lines don't
    uses: set[str] = field(default_factory=set)  # every other name in its added lines

    @property
    def names(self) -> set[str]:
        return {self.path, self.previous} - {""}


@dataclass
class Pull:
    number: int
    title: str
    base: str
    head: str
    merged: bool = False
    changes: list[Change] = field(default_factory=list)

    def defines(self) -> set[str]:
        return set().union(*(c.defines for c in self.changes))

    def uses(self) -> set[str]:
        return set().union(*(c.uses for c in self.changes)) - self.defines()


@dataclass
class Overlap:
    first: int
    second: int
    files: list[str]
    same_lines: list[str]  # the files where both change the same lines, or lines next to each other


@dataclass
class Dependency:
    first: int  # merge this one first
    then: int
    names: list[str]  # what `first` defines and `then` uses; empty when `then` is stacked on it


@dataclass
class Result:
    repo: str
    pulls: list[Pull]
    overlaps: list[Overlap]
    dependencies: list[Dependency]
    order: list[int]
    cycle: list[int]
    more: bool = False  # there are open pull requests past MAX_PULLS


# -- reading GitHub ----------------------------------------------------------------------------------


class _SameHost(urllib.request.HTTPRedirectHandler):
    """GitHub redirects a renamed repository within its API. Anywhere else, the token would go along."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if not newurl.startswith(f"{API}/"):
            raise GitHubError("GitHub redirected to another host; not followed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def reader(token: str = "") -> Callable[[str], Any]:
    """A function that GETs a path of GitHub's API and returns its JSON. There is no way to send anything."""
    opener = urllib.request.build_opener(_SameHost)

    def get(path: str) -> Any:
        request = urllib.request.Request(f"{API}{path}", method="GET")  # noqa: S310 - API is a constant https URL
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("User-Agent", "aegis-local")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with opener.open(request, timeout=30) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NotFoundError("GitHub says not found: check the name, and that GITHUB_PAT can read it") from None
            if exc.code == 401:
                raise GitHubError("GitHub refused GITHUB_PAT: it may have expired") from None
            if exc.code in (403, 429):
                raise GitHubError(
                    "GitHub refused the request (403 or 429): the token can't read pull requests, or the hourly "
                    "limit is used up (it is low without a GITHUB_PAT)"
                ) from None
            raise GitHubError(f"GitHub answered {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise GitHubError(f"couldn't read GitHub: {exc}") from None

    return get


def check_repo(name: str) -> str:
    if not _REPO.match(name):
        raise ValueError(f"not a GitHub repository name: {name!r} (use OWNER/NAME)")
    return name


def _pages(get: Callable[[str], Any], path: str, limit: int) -> list[Any]:
    """Every item of a listing, up to `limit`."""
    items: list[Any] = []
    joined = "&" if "?" in path else "?"
    for page in range(1, limit // PAGE + 1):
        got = get(f"{path}{joined}per_page={PAGE}&page={page}")
        items += got
        if len(got) < PAGE:
            break
    return items


def read_change(item: dict[str, Any]) -> Change:
    patch = item.get("patch") or ""
    status = item.get("status", "")
    change = Change(item["filename"], item.get("previous_filename") or "")
    change.whole = status in ("added", "removed") or (not patch and status != "renamed")
    added: list[str] = []
    removed: list[str] = []
    line = 0
    for text in patch.splitlines():
        hunk = _HUNK.match(text)
        if hunk:
            # An empty range (`-0,0`, or `-7,0`) names the line before the insertion.
            line = int(hunk.group(1)) + (hunk.group(2) == "0")
        elif text.startswith("+"):
            added.append(text[1:])
            change.touched |= {line - 1, line}
        elif text.startswith("-"):
            removed.append(text[1:])
            change.touched.add(line)
            line += 1
        elif not text.startswith("\\"):
            line += 1
    if not _TEST_FILE.search(change.path):  # a helper in a test file is for that file
        change.defines = _defined(added) - _defined(removed)
    words = {w for text in added if not _COMMENT.match(text) for w in _WORD.findall(text)}
    if not change.path.lower().endswith(_PROSE):
        change.uses = {w for w in words if len(w) >= MIN_NAME} - _defined(added)
    return change


def _defined(lines: list[str]) -> set[str]:
    found = {m.group(1) for text in lines for pattern in _DEFINES if (m := pattern.match(text))}
    # A test is called by its runner, and a dunder by the language: neither is something to wait for.
    return {n for n in found if len(n) >= MIN_NAME and not n.startswith(("__", "test_", "Test")) and n != "main"}


def read_pull(get: Callable[[str], Any], repo: str, data: dict[str, Any]) -> Pull:
    files = _pages(get, f"/repos/{repo}/pulls/{int(data['number'])}/files", MAX_FILES)
    return Pull(
        int(data["number"]), plain(data["title"]), data["base"]["ref"], _branch(data),
        bool(data.get("merged_at")), [read_change(f) for f in files],
    )  # fmt: skip


def _branch(data: dict[str, Any]) -> str:
    """The head's branch, or nothing when it's in another repository: there it can share a name with one here."""
    head, base = data["head"], data["base"]
    ours = (head.get("repo") or {}).get("full_name") == (base.get("repo") or {}).get("full_name")
    return head["ref"] if ours else ""


def read_open(get: Callable[[str], Any], repo: str) -> tuple[list[Pull], bool]:
    """The open pull requests, oldest first, and whether there are more than were read."""
    found = _pages(get, f"/repos/{repo}/pulls?state=open&sort=created&direction=desc", MAX_PULLS)
    pulls = [read_pull(get, repo, data) for data in found]
    return sorted(pulls, key=lambda p: p.number), len(found) >= MAX_PULLS


def base_file_words(get: Callable[[str], Any], repo: str, base: str) -> Callable[[str], set[str]]:
    """A function that gives every name in a file as the base branch has it, reading each file once."""
    seen: dict[str, set[str]] = {}

    def words(path: str) -> set[str]:
        if path not in seen:
            where = f"/repos/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(base, safe='')}"
            try:
                text = base64.b64decode(get(where).get("content") or "").decode("utf-8", "replace")
            except NotFoundError:
                text = ""  # the pull request adds it
            seen[path] = set(_WORD.findall(text))
        return seen[path]

    return words


# -- comparing ---------------------------------------------------------------------------------------


def overlap(a: Pull, b: Pull) -> Overlap | None:
    files: list[str] = []
    same: list[str] = []
    for one in a.changes:
        for two in b.changes:
            if not one.names & two.names:
                continue
            files.append(two.path)
            if one.whole or two.whole or one.touched & two.touched:
                same.append(two.path)
    return Overlap(a.number, b.number, sorted(set(files)), sorted(set(same))) if files else None


def dependency(first: Pull, then: Pull, base_words: Callable[[str], set[str]] | None = None) -> Dependency | None:
    """`then` needs `first`: it is stacked on its branch, or it uses a name only `first` defines.

    With `base_words` (a file's names on the base branch), a name a file of `then` already held there isn't
    counted: that file used it before `first` came along."""
    if first.head and then.base == first.head:
        return Dependency(first.number, then.number, [])
    wanted = first.defines() & then.uses()
    if base_words and wanted:
        known = set().union(*(base_words(c.previous or c.path) for c in then.changes if c.uses & wanted))
        wanted -= known
    return Dependency(first.number, then.number, sorted(wanted)) if wanted else None


def merge_order(numbers: list[int], dependencies: list[Dependency]) -> tuple[list[int], list[int]]:
    """Each pull request after the ones it needs, the oldest first where nothing decides; and those that need
    each other in a circle, which have no order."""
    needs = {n: {d.first for d in dependencies if d.then == n} for n in numbers}
    order: list[int] = []
    while ready := sorted(n for n in numbers if n not in order and needs[n] <= set(order)):
        order.append(ready[0])
    return order, [n for n in numbers if n not in order]


def compare(repo: str, pulls: list[Pull], more: bool = False,
            base_words: Callable[[str, str], set[str]] | None = None) -> Result:  # fmt: skip
    overlaps = [o for a, b in combinations(pulls, 2) if (o := overlap(a, b))]
    dependencies = []
    for a in pulls:
        for b in pulls:
            if a is b:
                continue
            words = (lambda path, base=b.base: base_words(base, path)) if base_words else None
            if found := dependency(a, b, words):
                dependencies.append(found)
    order, cycle = merge_order([p.number for p in pulls], dependencies)
    return Result(repo, pulls, overlaps, dependencies, order, cycle, more)


def notes(merged: Pull, others: list[Pull]) -> dict[int, str]:
    """For each open pull request that `merged` affects, a note its author could be sent."""
    found = {}
    for other in others:
        if other.number == merged.number:
            continue
        said = []
        shared = overlap(merged, other)
        if shared and shared.same_lines:
            said.append(f"it changes the same lines of {_files(shared.same_lines)}, so expect a conflict")
        elif shared:
            said.append(f"it also changes {_files(shared.files)}, in other places")
        needed = dependency(merged, other)
        if needed and needed.names:
            said.append(f"it defines {_names(needed.names)}, which this one uses")
        elif needed:
            said.append("this one was built on its branch, so its base needs to change")
        if said:
            when = "has merged" if merged.merged else "merges first"
            found[other.number] = (
                f"#{merged.number} {when}: {'; '.join(said)}. Update this branch and run its checks again."
            )
    return found


# -- the report --------------------------------------------------------------------------------------


def plain(text: str) -> str:
    """A title on one line, without control or direction-changing characters a terminal would act on."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())[:100]


def _files(paths: list[str]) -> str:
    shown = ", ".join(plain(p) for p in paths[:5])
    return shown + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def _names(names: list[str]) -> str:
    return ", ".join(f"`{n}`" for n in names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def report(result: Result) -> str:
    count = len(result.pulls)
    lines = [f"{result.repo}: {count} open pull request{'' if count == 1 else 's'}"]
    if result.more:
        lines.append(f"  only the newest {MAX_PULLS} were read")
    lines += [f"  #{p.number} {p.title} ({len(p.changes)} file{'' if len(p.changes) == 1 else 's'})"
              for p in result.pulls]  # fmt: skip
    if count < 2:
        return "\n".join([*lines, "nothing to compare"])
    lines += ["", "overlaps:"]
    for o in result.overlaps:
        lines.append(f"  #{o.first} and #{o.second}: {_files(o.files)}"
                     + (f" (the same lines in {_files(o.same_lines)}: expect a conflict)" if o.same_lines
                        else " (different lines)"))  # fmt: skip
    if not result.overlaps:
        lines.append("  none: no two change the same file")
    lines += ["", "what needs what:"]
    for d in result.dependencies:
        why = f"uses {_names(d.names)}, which #{d.first} defines" if d.names else f"is based on #{d.first}'s branch"
        lines.append(f"  #{d.then} {why}")
    if not result.dependencies:
        lines.append("  nothing found")
    lines += ["", "suggested merge order: " + (", ".join(f"#{n}" for n in result.order) or "none")]
    if result.cycle:
        lines.append(f"  no order for {', '.join(f'#{n}' for n in result.cycle)}: they need each other, or wait on "
                     "ones that do")  # fmt: skip
    return "\n".join(lines)


def notes_report(merged: Pull, found: dict[int, str]) -> str:
    state = "has merged" if merged.merged else "hasn't merged yet"
    lines = ["", f"notes for the others (#{merged.number} {state}; nothing is posted):"]
    lines += [f"  for #{number}: {text}" for number, text in found.items()]
    return "\n".join(lines if found else [*lines, "  none: no open pull request is affected"])


def as_json(result: Result, found: dict[int, str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "repo": result.repo,
        "pulls": [{"number": p.number, "title": p.title, "base": p.base, "files": [c.path for c in p.changes]}
                  for p in result.pulls],
        "overlaps": [asdict(o) for o in result.overlaps],
        "dependencies": [asdict(d) for d in result.dependencies],
        "order": result.order,
        "cycle": result.cycle,
        "more": result.more,
    }  # fmt: skip
    if found is not None:
        out["notes"] = {str(number): text for number, text in found.items()}
    return out


def run(repo: str, token: str = "", merged: int | None = None, get: Callable[[str], Any] | None = None
        ) -> tuple[Result, Pull | None, dict[int, str] | None]:  # fmt: skip
    """Read and compare a repository's open pull requests; with `merged`, the notes for the others."""
    check_repo(repo)
    get = get or reader(token)
    pulls, more = read_open(get, repo)
    readers: dict[str, Callable[[str], set[str]]] = {}

    def base_words(base: str, path: str) -> set[str]:
        return readers.setdefault(base, base_file_words(get, repo, base))(path)

    result = compare(repo, pulls, more, base_words)
    if merged is None:
        return result, None, None
    one = next((p for p in pulls if p.number == merged), None)
    one = one or read_pull(get, repo, get(f"/repos/{repo}/pulls/{int(merged)}"))
    return result, one, notes(one, pulls)
