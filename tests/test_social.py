"""Posts for the X account fit its limit, cite their evidence, and open one issue each, when due."""

import importlib.util
import json
import sys

import pytest


@pytest.fixture
def social(repo_root):
    spec = importlib.util.spec_from_file_location("social", repo_root / ".github" / "scripts" / "social.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CHANGELOG = """# Changelog

## [Unreleased]

## [0.7.0] - 2027-01-10

### Added

- A watchdog stops an agent that
  makes no progress. It has a time to live ([speed](docs/validation/speed/README.md)).

## [0.6.0] - 2026-12-21

### Added

- Goals ([old](docs/validation/old/README.md)).
"""


@pytest.fixture
def repo(tmp_path, social):
    (tmp_path / social.POSTS).mkdir(parents=True)
    (tmp_path / "docs/validation/speed").mkdir(parents=True)
    (tmp_path / "docs/validation/speed/README.md").write_text("# Speed\n\n46 tokens/s, 1,467 tests\n", "utf-8")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, "utf-8")
    return tmp_path


def write(social, repo, name, text, header="evidence: docs/validation/speed/README.md"):
    (repo / social.POSTS / f"{name}.md").write_text(f"---\n{header}\n---\n{text}\n", "utf-8")


def test_the_repositorys_own_posts_are_well_formed(social, repo_root):
    """Only the format: evidence such as the README changes after a post is out, and that isn't an error."""
    assert social.load(repo_root)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("a" * 280, 280),
        ("see https://example.com/" + "a" * 200, 27),
        ("see https://example.com/a.", 28),
        ("Hello, world! \U0001f44b", 16),  # the example in X's documentation
        ("“quoted” – it’s", 15),
        ("日本", 4),
        ("run aegis.py", 27),  # X may link it
        ("0.6 at 24.04", 12),
    ],
)
def test_weight_counts_as_x_does(social, text, expected):
    assert social.weight(text) == expected


@pytest.mark.parametrize(
    "text, reason",
    [
        ("no header", "header"),
        ("---\nrelease: 0.7.0\n---\nHi", "evidence"),
        ("---\nevidense: x\n---\nHi", "header line"),
        ("---\nevidence: x\n---\n" + "a" * 281, "281"),
        ("---\nevidence: x\n---\nHi\n---\n", "post 2 is empty"),
        ("---\nevidence: x\n---\nTODO: write", "TODO"),
    ],
)
def test_a_malformed_post_is_refused(social, text, reason):
    with pytest.raises(social.BadPost, match=reason):
        social.parse("x", text)


def test_numbers_must_be_in_the_evidence(social, repo):
    write(social, repo, "a", "46 tokens/s and 1467 tests, not 47. https://example.com/99")
    assert social.doubts(repo, social.load(repo)[0]) == ["47 isn't in the evidence"]
    assert social.main(["check"], repo) == 1


def test_missing_evidence_and_broken_links_are_doubts(social, repo):
    write(social, repo, "a", f"https://github.com/{social.REPO}/blob/main/docs/gone.md", "evidence: nope.md")
    found = social.doubts(repo, social.load(repo)[0])
    assert any("nope.md" in doubt for doubt in found)
    assert any("docs/gone.md" in doubt for doubt in found)


def test_a_release_post_waits_for_its_release(social, repo):
    write(social, repo, "v0.7.0", "Out now.", "release: 0.7.0\nevidence: CHANGELOG.md")
    write(social, repo, "v0.6.0", "Goals.", "release: 0.6.0\nevidence: CHANGELOG.md")
    write(social, repo, "speed", "Fast.")
    titles = [title for title, _ in social.due(repo, ["0.6.0"], set())]
    assert titles == ["Post to X: speed", "Post to X: v0.6.0"]
    titles = [title for title, _ in social.due(repo, ["0.7.0", "0.6.0"], set(titles))]
    assert titles == ["Post to X: v0.7.0"]


def test_posts_without_a_release_are_due_before_any_release(social, repo):
    write(social, repo, "speed", "Fast.")
    write(social, repo, "v0.6.0", "Goals.", "release: 0.6.0\nevidence: CHANGELOG.md")
    assert [title for title, _ in social.due(repo, [], set())] == ["Post to X: speed"]


def test_a_release_without_a_post_asks_for_one_once(social, repo):
    [(title, body)] = social.due(repo, ["0.7.0", "0.6.0"], set())
    assert title == "Write the X post for 0.7.0"
    assert "Added: A watchdog stops an agent that makes no progress." in body
    assert "time to live" not in body and "Goals" not in body
    assert social.due(repo, ["0.7.0", "0.6.0"], {title}) == []


def test_the_issue_has_the_text_the_link_and_any_doubt(social, repo):
    write(social, repo, "a", "50% & more\n---\nSecond")
    body = social.issue_body(repo, social.load(repo)[0])
    assert "https://x.com/intent/tweet?text=50%25%20%26%20more)" in body
    assert "50 isn't in the evidence" in body
    assert "````text\nSecond\n````" in body


def test_draft_is_refused_until_written(social, repo):
    assert social.main(["draft", "0.7.0"], repo) == 0
    assert social.main(["draft", "0.7.0"], repo) == 2  # never overwrites
    with pytest.raises(social.BadPost, match="TODO"):
        social.load(repo)
    assert social.main(["draft", "../outside"], repo) == 2


def test_pending_lists_what_no_post_cites(social, repo):
    (repo / "docs/validation/old").mkdir()
    (repo / "docs/validation/old/README.md").write_text("# Older than the newest release\n", "utf-8")
    assert social.pending(repo) == ["release 0.7.0", "docs/validation/speed/README.md: Speed"]
    write(social, repo, "speed", "Fast.")
    assert social.pending(repo) == ["release 0.7.0"]


@pytest.mark.parametrize("dry_run", [True, False])
def test_sync_opens_issues_only_when_asked(social, repo, dry_run):
    write(social, repo, "speed", "Fast.")
    calls = []

    def run(*args):
        calls.append(args[:2])
        if args[:2] == ("release", "list"):
            return json.dumps(
                [
                    {"tagName": "v0.8.0-rc.1", "isDraft": False, "isPrerelease": True},
                    {"tagName": "v0.7.0", "isDraft": False, "isPrerelease": False},
                ]
            )
        return "[]" if args[:2] == ("issue", "list") else "url"

    social.sync(repo, dry_run, run)
    assert calls.count(("issue", "create")) == (0 if dry_run else 2)
