"""The deterministic review checks (services/sandboxes/code-worker/review.py) and `aegis.py review`."""

import importlib.util
import json
import subprocess
import sys

import pytest

import aegis


@pytest.fixture
def rv(repo_root):
    path = repo_root / "services" / "sandboxes" / "code-worker" / "review.py"
    spec = importlib.util.spec_from_file_location("review_checks_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def diff(path: str, removed: list[str] = (), added: list[str] = (), start: int = 1) -> str:
    """A one-hunk Git diff of `path`."""
    body = [f"-{x}" for x in removed] + [f"+{x}" for x in added]
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -{start},{len(removed)} +{start},{len(added)} @@\n" + "\n".join(body) + "\n"
    )


def rules(findings) -> list[str]:
    return [f.rule for f in findings]


# -- reading a diff --------------------------------------------------------------------------------


def test_parse_numbers_lines_in_their_own_file(rv):
    text = (
        "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
        "@@ -10,3 +10,3 @@ def mean(values):\n"
        "     total = sum(values)\n-    return total / (len(values) + 1)\n+    return total / len(values)\n"
        "     # done\n"
        "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,2 @@\n"
        "+x = 1\r\n+y = 2\r\n"
        "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n"
        "--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-z = 3\n"
        "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n"
    )
    calc, new, gone, logo = rv.parse(text)
    assert (calc.path, calc.removed[0].number, calc.added[0].number) == ("calc.py", 11, 11)
    assert [(x.number, x.text) for x in new.added] == [(1, "x = 1"), (2, "y = 2")]  # CRLF diffs too
    assert gone.path == "gone.py" and gone.removed[0].text == "z = 3"
    assert logo.binary


def test_a_removed_line_that_starts_with_dashes_is_a_removed_line(rv):
    (sql,) = rv.parse(diff("q.sql", removed=["-- old comment"], added=["-- new comment"]))
    assert sql.removed[0].text == "-- old comment" and sql.added[0].text == "-- new comment"


# -- each rule -------------------------------------------------------------------------------------


def test_a_small_diff_passes_and_a_large_one_is_split_by_area(rv):
    small = diff("src/app/a.py", added=[f"x{i} = {i}" for i in range(200)])
    assert rv.review(small) == []
    large = (
        small + diff("src/lib/b.py", added=[f"y{i} = {i}" for i in range(80)]) + diff("README.md", added=["x"] * 500)
    )
    (finding,) = rv.review(large)
    assert finding.rule == "diff-size" and finding.severity == "block"
    assert "280 changed lines" in finding.message  # the README isn't code
    assert finding.message.index("src/app (200)") < finding.message.index("src/lib (80)")


def test_blank_lines_and_excluded_paths_dont_count(rv):
    text = diff("src/a.py", added=["x = 1", ""] * 200) + diff("generated/big.py", added=["z"] * 400)
    assert rv.review(text, rv.Settings(max_changed_lines=250, exclude=("generated/**",))) == []
    assert rules(rv.review(text, rv.Settings(max_changed_lines=150, exclude=("generated/**",)))) == ["diff-size"]


def test_assertions_removed_from_a_test_block(rv):
    weakened = diff("tests/test_calc.py", removed=["    assert mean([2, 4]) == 3", "    assert mean([]) == 0"],
                    added=["    assert mean([2, 4])"])  # fmt: skip
    (finding,) = rv.review(weakened)
    assert (finding.rule, finding.path, finding.line) == ("deleted-assertion", "tests/test_calc.py", 1)
    # Rewriting an assertion keeps the count, and the same lines outside a test file aren't checked.
    assert rv.review(diff("tests/test_calc.py", removed=["    assert a == 1"], added=["    assert a == 2"])) == []
    assert rv.review(diff("src/calc.py", removed=["    assert ready"])) == []
    js = diff("web/cart.test.ts", removed=["  expect(total).toBe(3);"])
    assert rules(rv.review(js)) == ["deleted-assertion"]


@pytest.mark.parametrize(
    "line",
    ["@pytest.mark.skip(reason='flaky')", "@pytest.mark.xfail", "    pytest.skip('later')", "@unittest.skip('x')",
     "it.skip('adds', () => {", "describe.only('cart', () => {", "xit('works', () => {", "    t.Skip()"],
)  # fmt: skip
def test_newly_skipped_or_focused_tests_block(rv, line):
    (finding,) = rv.review(diff("tests/test_x.py", added=[line]))
    assert finding.rule == "skipped-test" and finding.severity == "block"


@pytest.mark.parametrize(
    ("path", "removed", "added", "found"),
    [
        ("pyproject.toml", ["fail_under = 90"], ["fail_under = 80"], "lowered from 90 to 80"),
        ("setup.cfg", ["addopts = --cov-fail-under=85"], ["addopts = --cov"], "removed"),
        ("jest.config.js", ["    lines: 80,"], ["    lines: 60,"], "lowered from 80 to 60"),
        ("pyproject.toml", ["fail_under = 80"], ["fail_under = 90"], None),
    ],
)
def test_a_coverage_threshold_lowered_or_removed_blocks(rv, path, removed, added, found):
    findings = rv.review(diff(path, removed=removed, added=added))
    if found is None:
        assert findings == []
    else:
        (finding,) = findings
        assert finding.rule == "lowered-threshold" and found in finding.message


def test_a_security_scan_removed_from_ci_blocks(rv):
    workflow = ".github/workflows/ci.yml"
    (finding,) = rv.review(diff(workflow, removed=["      - run: bandit -r src", "      - run: pytest"],
                                added=["      - run: pytest"]))  # fmt: skip
    assert finding.rule == "removed-scan" and "bandit" in finding.message
    # Moved within the workflow is fine, and the word in application code isn't a CI change.
    assert rv.review(diff(workflow, removed=["  - run: bandit -r src"], added=["  - run: bandit -r src lib"])) == []
    assert rv.review(diff("src/scan.py", removed=["# run bandit"])) == []


def test_new_suppressions_are_reported_to_judge_not_blocked(rv):
    text = diff("src/a.py", added=["import os  # noqa: F401", "x: int = f()  # type: ignore[assignment]"])
    text += diff("web/a.ts", added=["// @ts-ignore", "/* eslint-disable no-console */"])
    findings = rv.review(text)
    assert rules(findings) == ["suppression"] * 4 and {f.severity for f in findings} == {"warn"}
    # A line that only moved isn't new.
    assert rv.review(diff("src/a.py", removed=["import os  # noqa: F401"], added=["import os  # noqa: F401"])) == []


@pytest.mark.parametrize(
    ("line", "what"),
    [
        ('AWS_KEY = "AKIA' + 'IOSFODNN7EXAMPL3"', "AWS"),  # split, so this file holds no key
        ("token: ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8", "GitHub"),
        ("-----BEGIN RSA " + "PRIVATE KEY-----", "private key"),
        ('client_secret = "' + "9f8e7d6c5b4a39281706f5e4d3c2b1a0" + '"', "hard-coded"),
    ],
)
def test_credentials_block_and_are_never_shown_whole(rv, line, what):
    (finding,) = rv.review(diff("src/settings.py", added=[line]))
    assert finding.rule == "secret" and what in finding.message
    secret = line.split('"')[1] if '"' in line else line.split()[-1]
    assert secret not in finding.evidence and "(redacted)" in finding.evidence
    assert finding.evidence.isascii()


@pytest.mark.parametrize(
    "line",
    ['password = "changeme-changeme-123"', 'api_key = "${API_KEY_FROM_ENVIRONMENT}"', 'token = "aaaaaaaaaaaaaaaaaaaa"',
     'API_KEY = "your-api-key-goes-here"'],
)  # fmt: skip
def test_placeholders_are_not_credentials(rv, line):
    assert rv.review(diff("src/settings.py", added=[line])) == []


# -- settings and the command -----------------------------------------------------------------------


def test_settings_can_disable_rules_but_never_the_secret_check(rv, tmp_path):
    path = tmp_path / ".aegis-review.toml"
    path.write_text('max_changed_lines = 10\ndisable = ["suppression", "secret"]\n', encoding="utf-8")
    settings = rv.load_settings(path)
    assert settings.max_changed_lines == 10 and settings.disable == ("suppression",)
    path.write_text('disable = ["no-such-rule"]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="unknown rules"):
        rv.load_settings(path)
    path.write_text("max_lines = 3\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown settings"):
        rv.load_settings(path)
    assert rv.load_settings(tmp_path / "missing.toml") == rv.Settings()


def test_the_command_exits_1_only_when_something_blocks(rv, tmp_path, capsys):
    warn = tmp_path / "warn.diff"
    warn.write_text(diff("a.py", added=["x = 1  # noqa"]), encoding="utf-8")
    assert rv.main(["--diff", str(warn)]) == 0
    assert "[warn] suppression at a.py:1" in capsys.readouterr().out
    block = tmp_path / "block.diff"
    block.write_text(diff("tests/test_a.py", added=["@pytest.mark.skip"]), encoding="utf-8")
    assert rv.main(["--diff", str(block), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)[0]["rule"] == "skipped-test"


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_aegis_review_checks_a_local_branch_without_touching_its_index(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "switch", "-q", "-c", "feature")
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "weaken")
    (repo / "new.py").write_text("x = 1\n", encoding="utf-8")  # untracked
    assert aegis.main(["review", "--repo", str(repo), "--base", "main"]) == 1
    out = capsys.readouterr().out
    assert "deleted-assertion at tests/test_a.py:2" in out
    assert "1 untracked file(s)" in out
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout.strip() == "?? new.py"  # still untracked: the index wasn't changed
    assert aegis.main(["review", "--repo", str(repo)]) == 0  # nothing uncommitted since HEAD


def test_the_worker_offers_the_checks_as_a_read_only_tool(code_worker_tools, repo_root):
    import yaml

    assert "review_checks" in code_worker_tools
    # A rule of its own for the round cap (R6), read-only like the code__* catch-all.
    policy = yaml.safe_load((repo_root / "config" / "policy.yaml").read_text(encoding="utf-8"))
    (rule,) = [r for r in policy["tools"] if r["match"] == "code__review_checks"]
    assert rule == {"match": "code__review_checks", "mutating": False, "private": True, "max_per_turn": 3}
    dockerfile = (repo_root / "services" / "sandboxes" / "code-worker" / "Dockerfile").read_text(encoding="utf-8")
    assert "review.py" in dockerfile


def test_skip_markers_inside_strings_are_not_skips(rv):
    text = diff(
        "tests/test_tool.py", added=['CASES = ["@pytest.mark.skip", "it.skip(x)"]', "    note = 'pytest.skip(1)'"]
    )
    assert rv.review(text) == []


def test_excluding_a_path_doesnt_hide_a_credential(rv):
    line = 'TOKEN = "ghp_' + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8" + '"'
    text = diff("generated/settings.py", added=[line, "@pytest.mark.skip"])
    assert rules(rv.review(text, rv.Settings(exclude=("generated/**",)))) == ["secret"]
