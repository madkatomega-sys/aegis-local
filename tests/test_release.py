"""The release helper refuses mismatched tags and finds the changelog section."""

import importlib.util

import pytest

import aegis


@pytest.fixture
def release(repo_root):
    spec = importlib.util.spec_from_file_location(
        "release_notes", repo_root / ".github" / "scripts" / "release_notes.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_matching_tag_publishes(release, capsys):
    release.check("tag", f"v{aegis.VERSION}")
    assert capsys.readouterr().out.split() == [f"version={aegis.VERSION}", "publish=true"]


def test_release_candidate_tag_publishes(release, capsys):
    release.check("tag", f"v{aegis.VERSION}-rc.1")
    assert f"version={aegis.VERSION}-rc.1" in capsys.readouterr().out


def test_mismatched_tag_is_refused(release):
    with pytest.raises(SystemExit):
        release.check("tag", "v9.9.9")


def test_branch_run_is_a_dry_run(release, capsys):
    release.check("branch", "main")
    assert "publish=false" in capsys.readouterr().out


def test_notes_include_changelog_and_images(release):
    notes = release.notes(aegis.VERSION)
    assert "### Added" in notes
    assert f"ghcr.io/madkatomega-sys/aegis-local/mcp-guard-proxy:{aegis.VERSION}" in notes
    assert "cosign verify" in notes


def test_notes_leave_out_the_changelog_link_definitions(release):
    notes = release.notes(aegis.VERSION)
    assert "[Unreleased]:" not in notes
    assert f"[{aegis.VERSION}]:" not in notes


def test_relative_links_point_at_the_tagged_files(release):
    section = (
        "See [the report](docs/validation/report.md#result), [the guide](./docs/PLATFORMS.md),\n"
        "[the spec](https://semver.org/), [mail](mailto:a@example.com), and [below](#fixed).\n"
        "\n"
        "[0.1.0]: https://github.com/madkatomega-sys/aegis-local/releases/tag/v0.1.0\n"
    )
    page = release.for_release_page(section, "0.2.0-rc.1")
    blob = "https://github.com/madkatomega-sys/aegis-local/blob/v0.2.0-rc.1"
    assert f"[the report]({blob}/docs/validation/report.md#result)" in page
    assert f"[the guide]({blob}/docs/PLATFORMS.md)" in page
    assert "[the spec](https://semver.org/)" in page
    assert "[mail](mailto:a@example.com)" in page
    assert "[below](#fixed)" in page
    assert "[0.1.0]:" not in page
    assert page.endswith("[below](#fixed).")


def test_every_relative_changelog_link_exists(release, repo_root):
    blob = f"https://github.com/madkatomega-sys/aegis-local/blob/v{aegis.VERSION}/"
    notes = release.notes(aegis.VERSION)
    paths = [m.group(1).split("#")[0] for m in release.LINK_TARGET.finditer(notes)]
    for path in [p.removeprefix(blob) for p in paths if p.startswith(blob)]:
        assert (repo_root / path).exists(), path


# -- prepare_release.py: the release commit --------------------------------------------------------


@pytest.fixture
def prep(repo_root):
    spec = importlib.util.spec_from_file_location(
        "prepare_release", repo_root / ".github" / "scripts" / "prepare_release.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tree(prep, repo_root, tmp_path):
    """A copy of every file the release changes, with something under Unreleased and a line of prose
    that names the current version, as the guide's "This guide is for release ..." does."""
    import shutil

    for name in [*prep.VERSION_FILES, *prep.TAG_FILES, "CHANGELOG.md"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(repo_root / name, tmp_path / name)
    log = tmp_path / "CHANGELOG.md"
    log.write_text(
        log.read_text(encoding="utf-8").replace("## [Unreleased]\n", "## [Unreleased]\n\n### Added\n\n- A thing.\n"),
        encoding="utf-8",
    )
    guide = tmp_path / "docs" / "GUIDE.md"
    old = prep.current_version(tmp_path)
    guide.write_text(guide.read_text(encoding="utf-8") + f"\nThis guide is for release {old}.\n", encoding="utf-8")
    return tmp_path


def edit_prose_by_hand(prep, root, old: str, new: str) -> None:
    """What the maintainer does before the release commit: every line of prose that names the old
    version now names the new one. The lines the script changes itself are left to it."""
    forms = [form.format(v=old) for form in prep.TAG_FILES.values()]
    for name in prep.PROSE_FILES:
        path = root / name
        lines = path.read_text(encoding="utf-8").split("\n")
        lines = [line if any(f in line for f in forms) else line.replace(old, new) for line in lines]
        path.write_text("\n".join(lines), encoding="utf-8")


def next_version(prep, root) -> tuple[str, str]:
    old = prep.current_version(root)
    major, minor, _ = (int(p) for p in old.split("."))
    return old, f"{major}.{minor + 1}.0"


def test_bump_changes_every_place_that_names_the_version(prep, tree):
    old, new = next_version(prep, tree)
    prep.bump(tree, old, new, "2027-01-02")
    assert prep.current_version(tree) == new
    assert f'version = "{new}"' in (tree / "pyproject.toml").read_text(encoding="utf-8")
    for name in ("services/mcp-guard-proxy/aegis_guard/__init__.py", "services/model-router/aegis_router/__init__.py"):
        assert f'__version__ = "{new}"' in (tree / name).read_text(encoding="utf-8")
    assert f"--branch v{new}" in (tree / "README.md").read_text(encoding="utf-8")
    assert f"mcp-guard-proxy:{new}" in (tree / "SECURITY.md").read_text(encoding="utf-8")
    log = (tree / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [Unreleased]\n\n## [{new}] - 2027-01-02\n\n### Added\n\n- A thing.\n" in log
    assert f"[Unreleased]: https://github.com/madkatomega-sys/aegis-local/compare/v{new}...HEAD\n" in log
    assert f"[{new}]: https://github.com/madkatomega-sys/aegis-local/compare/v{old}...v{new}\n" in log


@pytest.mark.parametrize("new", ["0.0.1", "1.0", "next"])
def test_bump_refuses_a_version_that_isnt_newer_or_isnt_one(prep, tree, new):
    with pytest.raises(prep.Refused):
        prep.bump(tree, prep.current_version(tree), new, "2027-01-02")


def test_bump_refuses_when_nothing_is_unreleased(prep, tree, repo_root):
    import shutil

    shutil.copy(repo_root / "CHANGELOG.md", tree / "CHANGELOG.md")
    text = (tree / "CHANGELOG.md").read_text(encoding="utf-8")
    start = text.index("## [Unreleased]\n") + len("## [Unreleased]\n")
    (tree / "CHANGELOG.md").write_text(text[:start] + "\n" + text[text.index("## [", start) :], encoding="utf-8")
    old, new = next_version(prep, tree)
    with pytest.raises(prep.Refused, match="nothing under"):
        prep.bump(tree, old, new, "2027-01-02")


class FakeGit:
    def __init__(self, status: str = "") -> None:
        self.status = status
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, root, *args: str) -> str:
        self.calls.append(args)
        return self.status if args[0] == "status" else ""


def test_a_commit_is_made_only_when_every_check_passes(prep, tree):
    old, new = next_version(prep, tree)
    edit_prose_by_hand(prep, tree, old, new)
    git = FakeGit()
    assert prep.prepare(tree, new, "2027-01-02", commit=True, checks=lambda root: [], git_run=git) == 0
    assert ("add", "--update") in git.calls
    assert ("commit", "-s", "-m", f"Release {new}") in git.calls


def test_a_failing_test_suite_stops_the_commit(prep, tree):
    _, new = next_version(prep, tree)
    git = FakeGit()
    assert prep.prepare(tree, new, "2027-01-02", commit=True, checks=lambda root: ["pytest"], git_run=git) == 1
    assert not [c for c in git.calls if c[0] == "commit"]


def test_prose_that_still_names_the_old_version_stops_the_commit(prep, tree, capsys):
    old, new = next_version(prep, tree)
    git = FakeGit()
    assert prep.prepare(tree, new, "2027-01-02", commit=True, checks=lambda root: [], git_run=git) == 1
    assert not [c for c in git.calls if c[0] == "commit"]
    assert f"still name {old}" in capsys.readouterr().out


def test_untracked_files_stop_it_before_anything_changes(prep, tree):
    old, new = next_version(prep, tree)
    with pytest.raises(prep.Refused, match="untracked"):
        prep.prepare(tree, new, "2027-01-02", commit=True, checks=lambda root: [], git_run=FakeGit("?? stray.txt\n"))
    assert prep.current_version(tree) == old


def test_the_notes_list_every_image_the_workflow_publishes(release, repo_root):
    import re

    workflow = (repo_root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert set(release.SERVICES) == set(re.findall(r"^\s*- service: (\S+)", workflow, re.M))
