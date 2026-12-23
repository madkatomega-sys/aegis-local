"""Fail a pull request that credits an AI assistant. Standard library only.

    python .github/scripts/check_attribution.py OWNER/REPO NUMBER

It reads the pull request through GitHub's API (token in GH_TOKEN) and looks at its title,
description, branch name and commits. A squash merge copies the commits' trailers into main, where
they can't be taken out again without rewriting its history.

Only attribution counts: a co-author or sign-off line, a "generated with" footer, a session link, the
assistant as a commit's author, or its branch prefix. Naming Claude or Anthropic in a sentence is
fine, and so is a person called Claude.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

# The assistant's name as tools write it: alone, or with a product or model after it.
NAME = r"claude(?:[ -](?:code|opus|sonnet|haiku|fable|\d)[^<\n]*)?"
EMAIL = r"[^<>\s]*@anthropic\.com"
MARKS = (
    (
        "a co-author or sign-off line",
        re.compile(
            rf"^\W*(?:co-authored|signed-off|assisted|generated)-by:\s*(?:{NAME}\s*(?:<|$)|.*{EMAIL})", re.I | re.M
        ),
    ),
    (
        'a "generated with" footer',
        re.compile(
            r"\b(?:generated|created|written|made) (?:with|by|using) \[?claude(?: code)?\b(?:\]|\W*$)", re.I | re.M
        ),
    ),
    ("a session link", re.compile(r"^\W*claude-session:|https://claude\.ai/code/", re.I | re.M)),
)


def marks(text: str | None) -> list[str]:
    """The kinds of attribution in a text."""
    return [kind for kind, pattern in MARKS if pattern.search(text or "")]


def problems(pull: dict, commits: list[dict]) -> list[str]:
    """What has to go. Names the place and the kind, never the text: it isn't ours, and logs are public."""
    found = [f"the title has {kind}" for kind in marks(pull["title"])]
    found += [f"the description has {kind}" for kind in marks(pull["body"])]
    if pull["head"]["ref"].lower().startswith("claude/"):
        found.append("the branch name starts with claude/")
    for item in commits:
        sha, commit = item["sha"][:7], item["commit"]
        found += [f"commit {sha} has {kind}" for kind in marks(commit["message"])]
        for role in ("author", "committer"):
            who = commit.get(role) or {}
            if re.fullmatch(EMAIL, who.get("email") or "", re.I) or re.fullmatch(NAME, who.get("name") or "", re.I):
                found.append(f"commit {sha} has the assistant as its {role}")
    if len(commits) != pull["commits"]:
        found.append(f"only {len(commits)} of {pull['commits']} commits could be read; split the pull request")
    return found


def get(path: str):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "attribution-check"}
    if token := os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com/repos/{path}", headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not re.fullmatch(r"[\w.-]+/[\w.-]+", argv[0]) or not argv[1].isdecimal():
        print(__doc__)
        return 2
    path = f"{argv[0]}/pulls/{argv[1]}"
    pull, commits = get(path), []
    for page in (1, 2, 3):  # GitHub lists at most 250
        batch = get(f"{path}/commits?per_page=100&page={page}")
        commits += batch
        if len(batch) < 100:
            break
    found = problems(pull, commits)
    for problem in found:
        print(f"::error::{problem}")
    if found:
        print("This repository doesn't credit AI assistants. CONTRIBUTING.md says how to take it out.")
        return 1
    print(f"No attribution in the title, description, branch name or {len(commits)} commit(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
