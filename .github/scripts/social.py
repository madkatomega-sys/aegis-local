"""Drafts for the project's X account, kept next to the work they describe. Standard library only.

    social.py draft 0.7.0              start a release's post from its changelog section
    social.py draft docs/validation/X  start a result's post from its write-up
    social.py check [FILE ...]         check length and format, and each number against the evidence
    social.py pending                  list the newest release and write-ups that no post cites
    social.py sync [--dry-run]         open an issue for each post that is due (.github/workflows/social.yml)

Nothing here posts anything. `sync` opens a GitHub issue with the text and a compose link, and a
person presses Post. docs/social/README.md has the format and the reasons.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_notes import REPO  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
POSTS = "docs/social/posts"
LABEL = "social"
LIMIT = 280
KEYS = {"evidence", "release", "media", "alt"}
TODO = "TODO"

URL = re.compile(r"https?://\S*[^\s.,;:!?)\]]")
# X also links some bare names, such as "aegis.py" (.py is a country's domain), and then counts 23.
BARE_DOMAIN = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
URL_WEIGHT = 23
# Code points that weigh 1 in X's twitter-text configuration; every other one weighs 2.
LIGHT = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


class BadPost(Exception):
    """The post file can't be used as it is."""


@dataclass
class Post:
    name: str
    parts: list[str]
    evidence: list[str]
    meta: dict[str, str] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return f"Post to X: {self.name}"


def weight(text: str) -> int:
    """The length X counts. Where the exact rule is complicated (joined emoji, bare domains), it errs high."""
    total = 0

    def link(match: re.Match[str]) -> str:
        nonlocal total
        total += URL_WEIGHT
        return ""

    def bare(match: re.Match[str]) -> str:
        nonlocal total
        total += max(URL_WEIGHT, len(match.group(0)))
        return ""

    rest = BARE_DOMAIN.sub(bare, URL.sub(link, text))
    return total + sum(1 if any(low <= ord(c) <= high for low, high in LIGHT) else 2 for c in rest)


def parse(name: str, text: str) -> Post:
    """A header of `key: value` lines between `---` lines, then the posts of the thread, separated by `---`."""
    blocks = re.split(r"^---[ \t]*$", text.replace("\r\n", "\n"), flags=re.M)
    if len(blocks) < 3 or blocks[0].strip():
        raise BadPost("needs a header between two --- lines, then the text")
    meta = {}
    for line in blocks[1].strip().splitlines():
        key, colon, value = line.partition(":")
        if not colon or key.strip() not in KEYS or not value.strip():
            raise BadPost(f"header line {line!r}: expected one of {', '.join(sorted(KEYS))}, then a value")
        meta[key.strip()] = value.strip()
    evidence = [item.strip() for item in meta.get("evidence", "").split(",") if item.strip()]
    if not evidence:
        raise BadPost("the header names no evidence")
    parts = [block.strip() for block in blocks[2:]]
    for number, part in enumerate(parts, 1):
        if not part:
            raise BadPost(f"post {number} is empty")
        if TODO in part:
            raise BadPost(f"post {number} still says {TODO}")
        if weight(part) > LIMIT:
            raise BadPost(f"post {number} is {weight(part)} characters as X counts them; the limit is {LIMIT}")
    return Post(name, parts, evidence, meta)


def load(root: Path) -> list[Post]:
    posts = []
    for path in sorted((root / POSTS).glob("*.md")):
        try:
            posts.append(parse(path.stem, path.read_text(encoding="utf-8")))
        except BadPost as exc:
            raise BadPost(f"{path.name}: {exc}") from exc
    return posts


def _numbers(text: str) -> set[str]:
    return {number.replace(",", "") for number in NUMBER.findall(text)}


def doubts(root: Path, post: Post) -> list[str]:
    """What a person should look at before posting: missing evidence, and numbers the evidence doesn't have."""
    found, known = [], set()
    for name in post.evidence:
        path = root / name
        if path.is_file():
            known |= _numbers(path.read_text(encoding="utf-8"))
        else:
            found.append(f"evidence file {name} doesn't exist")
    said = _numbers(URL.sub("", "\n".join(post.parts)))
    found += [f"{number} isn't in the evidence" for number in sorted(said - known)]
    for path_named in re.findall(rf"https://github\.com/{REPO}/(?:blob|tree)/main/([^\s#?)]+)", "\n".join(post.parts)):
        if not (root / path_named).exists():
            found.append(f"the link to {path_named} is broken")
    return found


def issue_body(root: Path, post: Post) -> str:
    lines = []
    for doubt in doubts(root, post):
        lines.append(f"> [!WARNING]\n> Check before posting: {doubt}.\n")
    compose = f"https://x.com/intent/tweet?text={quote(post.parts[0], safe='')}"
    if len(post.parts) == 1:
        lines.append(f"**[Open it in X's composer]({compose})**, read it, and press Post.\n")
    else:
        lines.append(
            f"A thread of {len(post.parts)}. **[Open the first post in X's composer]({compose})**, then add each "
            "of the others with the composer's **+** button, and post them together.\n"
        )
    if "media" in post.meta:
        lines.append(f"**Attach:** {post.meta['media']}\n")
    if "alt" in post.meta:
        lines.append(f"**Alt text:**\n\n````text\n{post.meta['alt']}\n````\n")
    for number, part in enumerate(post.parts, 1):
        lines.append(f"**{number} of {len(post.parts)}** ({weight(part)}/{LIMIT})\n\n````text\n{part}\n````\n")
    links = ", ".join(f"[{name}](https://github.com/{REPO}/blob/main/{name})" for name in post.evidence)
    lines.append(f"**Evidence:** {links}\n")
    lines.append(f"Close this issue once it's posted, with the post's link. Source: `{POSTS}/{post.name}.md`.")
    return "\n".join(lines)


# -- what there is to write about -------------------------------------------------------------


def changelog_entries(root: Path, version: str) -> list[str]:
    """The first sentence of each entry in a version's changelog section, with its heading."""
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|^\[|\Z)", text, re.M | re.S)
    if not match:
        raise BadPost(f"CHANGELOG.md has no section for {version}")
    entries, heading = [], ""
    for block in re.split(r"^(?=### |- )", match.group(1), flags=re.M):
        flat = " ".join(block.split())
        if flat.startswith("### "):
            heading = flat[4:]
        elif flat.startswith("- "):
            entries.append(f"{heading}: {re.split(r'(?<=[.:]) (?=[A-Z`])', flat[2:])[0]}")
    return entries


def pending(root: Path) -> list[str]:
    """The newest release, and the write-ups its changelog section or "Unreleased" links to, if no post has them."""
    posts = load(root)
    cited = {name for post in posts for name in post.evidence}
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = list(re.finditer(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M))
    recent = changelog[: versions[1].start()] if len(versions) > 1 else changelog
    released = {post.meta.get("release") for post in posts}
    found = [f"release {match.group(1)}" for match in versions[:1] if match.group(1) not in released]
    for name in dict.fromkeys(re.findall(r"\]\((docs/validation/[^)#]+/README\.md)", recent)):
        if name not in cited and (root / name).is_file():
            found.append(f"{name}: {(root / name).read_text(encoding='utf-8').splitlines()[0].lstrip('# ')}")
    return found


def draft(root: Path, subject: str) -> Path:
    """Write a starting file for a release or a write-up. `check` refuses it until its TODO is replaced."""
    if re.fullmatch(r"\d+\.\d+\.\d+", subject):
        name, header = f"v{subject}", f"release: {subject}\nevidence: CHANGELOG.md"
        link = f"https://github.com/{REPO}/releases/tag/v{subject}"
    else:
        folder = Path(subject).resolve() if Path(subject).is_absolute() else (root / subject).resolve()
        folder = folder.parent if folder.name == "README.md" else folder
        if not (folder / "README.md").is_file() or not folder.is_relative_to(root.resolve()):
            raise BadPost(f"{subject} is neither a version nor a folder in the repository with a README.md")
        evidence = (folder / "README.md").relative_to(root.resolve()).as_posix()
        name, header = folder.name, f"evidence: {evidence}"
        link = f"https://github.com/{REPO}/blob/main/{evidence}"
    path = root / POSTS / f"{name}.md"
    if path.exists():
        raise BadPost(f"{path.name} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{header}\n---\n{TODO}: what happened, in plain words.\n\n{link}\n", "utf-8", newline="\n")
    return path


# -- opening issues ---------------------------------------------------------------------------


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout


def due(root: Path, published: list[str], existing: set[str]) -> list[tuple[str, str]]:
    """The issues to open, as (title, body). `published` is the published stable versions, newest first."""
    posts = load(root)
    issues = [
        (post.title, issue_body(root, post))
        for post in posts
        if post.title not in existing and ("release" not in post.meta or post.meta["release"] in published)
    ]
    if published and published[0] not in {post.meta.get("release") for post in posts}:
        title = f"Write the X post for {published[0]}"
        if title not in existing:
            entries = "\n".join(f"- {entry}" for entry in changelog_entries(root, published[0]))
            body = (
                f"{published[0]} is out and `{POSTS}/` has no post for it. Start one with "
                f"`python .github/scripts/social.py draft {published[0]}`, or close this to skip it.\n\n"
                f"What the changelog has:\n\n{entries}"
            )
            issues.append((title, body))
    return issues


def sync(root: Path, dry_run: bool, run: Callable[..., str] = gh) -> int:
    releases = json.loads(
        run("release", "list", "--repo", REPO, "--limit", "100", "--json", "tagName,isDraft,isPrerelease")
    )
    published = [r["tagName"].removeprefix("v") for r in releases if not r["isDraft"] and not r["isPrerelease"]]
    listed = run(
        "issue", "list", "--repo", REPO, "--label", LABEL, "--state", "all", "--limit", "1000", "--json", "title"
    )
    issues = due(root, published, {issue["title"] for issue in json.loads(listed)})
    if issues and not dry_run:
        run("label", "create", LABEL, "--repo", REPO, "--force", "--description", "A post for the project's X account")
    for title, body in issues:
        if dry_run:
            print(f"would open: {title}\n\n{body}\n")
        else:
            print(run("issue", "create", "--repo", REPO, "--label", LABEL, "--title", title, "--body", body).strip())
    if not issues:
        print("nothing is due")
    return 0


def check(root: Path, files: list[str]) -> int:
    paths = [Path(name) for name in files] or sorted((root / POSTS).glob("*.md"))
    bad = 0
    for path in paths:
        try:
            post = parse(path.stem, path.read_text(encoding="utf-8"))
            problems = doubts(root, post)
        except (BadPost, OSError) as exc:
            problems = [str(exc)]
        else:
            print(f"{path.name}: {', '.join(f'{weight(part)}/{LIMIT}' for part in post.parts)}")
        for problem in problems:
            print(f"  {path.name}: {problem}")
        bad += bool(problems)
    return 1 if bad else 0


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("draft").add_argument("subject", help="a version, or a write-up's folder")
    commands.add_parser("check").add_argument("files", nargs="*")
    commands.add_parser("pending")
    commands.add_parser("sync").add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # a Windows console may not be able to print an emoji
    try:
        if args.command == "draft":
            path = draft(root, args.subject)
            print(f"wrote {path.relative_to(root).as_posix()}")
            if path.stem == f"v{args.subject}":
                print("\n".join(f"- {entry}" for entry in changelog_entries(root, args.subject)))
            return 0
        if args.command == "check":
            return check(root, args.files)
        if args.command == "pending":
            print("\n".join(pending(root)) or "nothing is waiting for a post")
            return 0
        return sync(root, args.dry_run)
    except BadPost as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
