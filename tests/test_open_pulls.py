"""Open pull requests that collide (aegis_open.py, `aegis.py review --open`), with GitHub's answers canned."""

import base64
import io
import json
import urllib.error
import urllib.request

import pytest

import aegis
import aegis_open as ao

REPO = "someone/jobs"
SETTINGS = 'DEFAULTS = {"timeout": "30"}\n\n\ndef timeout_seconds(settings):\n    return 1\n'
DURATIONS = {
    "filename": "jobs/durations.py",
    "status": "added",
    "patch": '@@ -0,0 +1,4 @@\n+UNITS = {"s": 1}\n+\n+def parse_duration(text):\n+    return int(text[:-1])',
}
USES_IT = {
    "filename": "jobs/settings.py",
    "status": "modified",
    "patch": "@@ -1,3 +1,5 @@\n # Settings\n \n-DEFAULTS = {}\n"
    "+from jobs.durations import parse_duration\n+\n+DEFAULTS = {'a': 1}",
}


def far(path="jobs/settings.py", line=40):
    return {"filename": path, "status": "modified", "patch": f"@@ -{line},3 +{line},3 @@\n a\n-b\n+c\n d"}


def data(number, title="A change", head="", base="main", repo=REPO, merged_at=None):
    return {
        "number": number,
        "title": title,
        "base": {"ref": base, "repo": {"full_name": REPO}},
        "head": {"ref": head or f"branch-{number}", "repo": {"full_name": repo}},
        "merged_at": merged_at,
    }


class GitHub:
    """Answers the paths aegis_open asks for, and records them."""

    def __init__(self, pulls, files, contents=None, closed=()):
        self.pulls, self.files, self.contents = pulls, files, contents or {}
        self.closed, self.asked = {p["number"]: p for p in closed}, []

    def __call__(self, path):
        self.asked.append(path)
        route, _, query = path.partition("?")
        part = route.removeprefix(f"/repos/{REPO}/").split("/")
        page = int(dict(q.split("=") for q in query.split("&")).get("page", 1)) if query else 1
        window = slice((page - 1) * ao.PAGE, page * ao.PAGE)
        if part == ["pulls"]:
            return self.pulls[window]
        if part[0] == "pulls" and part[2:] == ["files"]:
            return self.files[int(part[1])][window]
        if part[0] == "pulls":
            return self.closed[int(part[1])]
        name = "/".join(part[1:])
        if name not in self.contents:
            raise ao.NotFoundError("not found")
        return {"content": base64.b64encode(self.contents[name].encode()).decode()}


def pull(number, *files, **more):
    return ao.read_pull(GitHub([], {number: list(files)}), REPO, data(number, **more))


# -- reading a patch -------------------------------------------------------------------------------


def test_a_patch_gives_the_lines_it_touches_and_the_names_it_defines_and_uses():
    change = ao.read_change(USES_IT)
    assert change.touched == {3, 4}  # line 3, and the insertion between it and line 4
    assert "parse_duration" in change.uses and change.defines == set()  # DEFAULTS was there before
    added = ao.read_change(DURATIONS)
    assert added.whole and added.defines == {"UNITS", "parse_duration"}


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("async def fetch_all(x):", "fetch_all"),
        ("class Schedule(Base):", "Schedule"),
        ("export default function renderPage() {", "renderPage"),
        ("export const maxItems = 3;", "maxItems"),
        ("func (s *Server) Handle(w io.Writer) {", "Handle"),
        ("pub(crate) async fn read_all() {", "read_all"),
        ("LIMIT: int = 3", "LIMIT"),
    ],
)
def test_definitions_in_several_languages(line, name):
    assert ao._defined([line]) == {name}


@pytest.mark.parametrize(
    "line", ["def run():", "def test_adds():", "def __init__(self):", "def main():", "LIMIT == 3", "    def helper(x):"]
)
def test_names_nothing_waits_for_are_not_definitions(line):
    assert ao._defined([line]) == set()


def test_a_comment_is_not_a_use():
    item = {"filename": "a.py", "status": "modified", "patch": "@@ -1 +1,2 @@\n a\n+# see parse_duration"}
    assert "parse_duration" not in ao.read_change(item).uses


def test_names_in_tests_and_documents_do_not_connect_pull_requests():
    def added(path, text):
        return ao.read_change({"filename": path, "status": "added", "patch": f"@@ -0,0 +1 @@\n+{text}"})

    for path in ("tests/util.py", "pkg/test_a.py", "src/a.test.ts", "pkg/a_test.go"):
        assert added(path, "def helper(x):").defines == set()
    assert added("pkg/latest.py", "def helper(x):").defines == {"helper"}
    assert added("docs/a.md", "call helper first").uses == set()


# -- comparing -------------------------------------------------------------------------------------


def test_same_lines_and_different_lines():
    same = ao.overlap(pull(1, USES_IT), pull(2, far(line=2)))
    assert (same.files, same.same_lines) == (["jobs/settings.py"], ["jobs/settings.py"])
    apart = ao.overlap(pull(1, USES_IT), pull(2, far()))
    assert (apart.files, apart.same_lines) == (["jobs/settings.py"], [])
    assert ao.overlap(pull(1, USES_IT), pull(2, far("docs/a.md"))) is None


def test_a_renamed_file_overlaps_under_its_old_name():
    renamed = {"filename": "jobs/config.py", "previous_filename": "jobs/settings.py", "status": "renamed"}
    assert ao.overlap(pull(1, renamed), pull(2, far())).files == ["jobs/settings.py"]


def test_a_changed_file_without_a_patch_counts_as_the_whole_file():
    binary = {"filename": "logo.png", "status": "modified"}
    assert ao.overlap(pull(1, binary), pull(2, binary)).same_lines == ["logo.png"]


def test_what_one_defines_and_the_other_uses():
    found = ao.dependency(pull(4, DURATIONS), pull(5, USES_IT))
    assert (found.first, found.then, found.names) == (4, 5, ["parse_duration"])
    assert ao.dependency(pull(5, USES_IT), pull(4, DURATIONS)) is None
    # One that brings its own definition doesn't wait for another's.
    assert ao.dependency(pull(4, DURATIONS), pull(5, USES_IT, DURATIONS)) is None


def test_a_name_the_base_already_uses_there_is_no_dependency():
    def words(path):
        return {"parse_duration"} if path == "jobs/settings.py" else set()

    assert ao.dependency(pull(4, DURATIONS), pull(5, USES_IT), words) is None


def test_a_pull_request_stacked_on_another_waits_for_it():
    below = pull(1, far("a.py"), head="feature")
    assert ao.dependency(below, pull(2, far("b.py"), base="feature")).names == []
    fork = pull(1, far("a.py"), head="feature", repo="other/jobs")  # the same branch name, in a fork
    assert ao.dependency(fork, pull(2, far("b.py"), base="feature")) is None


def test_the_order_puts_each_after_what_it_needs_and_names_a_circle():
    need = [ao.Dependency(7, 2, ["x"]), ao.Dependency(5, 7, ["y"])]
    assert ao.merge_order([2, 3, 5, 7], need) == ([3, 5, 7, 2], [])
    circle = [ao.Dependency(1, 2, ["x"]), ao.Dependency(2, 1, ["y"])]
    assert ao.merge_order([1, 2, 3], circle) == ([3], [1, 2])


# -- the whole command -----------------------------------------------------------------------------


@pytest.fixture
def github():
    newest_first = [data(6, "Docs"), data(5, "Retry delay"), data(4, "Durations")]
    files = {4: [DURATIONS, USES_IT], 5: [USES_IT], 6: [far("docs/units.md")]}
    return GitHub(newest_first, files, {"jobs/settings.py": SETTINGS})


def test_the_report_lists_overlaps_needs_and_an_order(github):
    result, merged, notes = ao.run(REPO, get=github)
    text = ao.report(result)
    assert "#4 and #5: jobs/settings.py (the same lines in jobs/settings.py: expect a conflict)" in text
    assert "#5 uses `parse_duration`, which #4 defines" in text
    assert text.endswith("suggested merge order: #4, #5, #6")
    assert (merged, notes) == (None, None)


def test_notes_for_the_others_when_one_merges(github):
    result, merged, notes = ao.run(REPO, merged=4, get=github)
    assert list(notes) == [5]
    assert "merges first" in notes[5] and "`parse_duration`" in notes[5] and "conflict" in notes[5]
    assert "nothing is posted" in ao.notes_report(merged, notes)
    assert ao.as_json(result, notes)["notes"] == {"5": notes[5]}


def test_notes_for_one_that_has_already_merged(github):
    done = data(3, merged_at="2026-12-19T00:00:00Z")
    github.closed, github.files[3] = {3: done}, [far("docs/units.md")]
    _, merged, notes = ao.run(REPO, merged=3, get=github)
    assert merged.merged and list(notes) == [6] and notes[6].startswith("#3 has merged:")
    github.files[3] = [far("nothing/else.md")]
    _, merged, notes = ao.run(REPO, merged=3, get=github)
    assert "no open pull request is affected" in ao.notes_report(merged, notes)


def test_every_page_of_files_is_read():
    many = [far(f"f{n}.py") for n in range(250)]
    assert len(ao.run(REPO, get=GitHub([data(1)], {1: many}))[0].pulls[0].changes) == 250


def test_a_title_cannot_send_the_terminal_anything():
    assert ao.plain("ok\x1b[31m\nred\u202e") == "ok [31m red"


# -- GitHub itself ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["jobs", "a/b/c", "../x", "a/..", "a/b?x=1", "a b/c", "https://github.com/a/b", ""])
def test_only_a_repository_name_is_taken(name):
    with pytest.raises(ValueError, match="OWNER/NAME"):
        ao.run(name, get=lambda path: pytest.fail("asked GitHub"))


def served(monkeypatch, answer):
    sent = []

    def http_open(self, request, *_, **__):
        sent.append(request)
        return answer(request)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", http_open)
    return sent


def test_every_request_is_a_get_to_github_with_the_token_in_a_header(monkeypatch):
    sent = served(monkeypatch, lambda request: io.BytesIO(json.dumps([]).encode()))
    ao.run(REPO, token="t0ken")
    assert sent and all(r.get_method() == "GET" and r.data is None for r in sent)
    assert all(r.full_url.startswith("https://api.github.com/repos/") and "t0ken" not in r.full_url for r in sent)
    assert sent[0].get_header("Authorization") == "Bearer t0ken"


@pytest.mark.parametrize(("code", "says"), [(404, "not found"), (401, "expired"), (403, "limit"), (500, "500")])
def test_githubs_refusals_are_explained_without_the_token(monkeypatch, code, says):
    def refuse(request):
        raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO(b""))

    served(monkeypatch, refuse)
    with pytest.raises(ao.GitHubError, match=says) as caught:
        ao.run(REPO, token="t0ken")
    assert "t0ken" not in str(caught.value)


def test_the_token_does_not_follow_a_redirect_to_another_host():
    request = urllib.request.Request("https://api.github.com/repos/a/b")
    handler = ao._SameHost()
    for elsewhere in ("https://example.com/x", "https://api.github.com.example.com/x", "http://api.github.com/x"):
        with pytest.raises(ao.GitHubError, match="another host"):
            handler.redirect_request(request, None, 301, "moved", {}, elsewhere)
    assert handler.redirect_request(request, None, 301, "moved", {}, "https://api.github.com/repositories/1")


# -- aegis.py review --open ------------------------------------------------------------------------


def test_the_command_prints_the_report_and_the_notes(monkeypatch, capsys, github):
    monkeypatch.setattr(ao, "reader", lambda token="": github)
    assert aegis.main(["review", "--open", REPO, "--merged", "4"]) == 0
    out = capsys.readouterr().out
    assert "suggested merge order: #4, #5, #6" in out and "for #5: #4 merges first" in out
    assert aegis.main(["review", "--open", REPO, "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["order"] == [4, 5, 6] and "notes" not in printed


@pytest.mark.parametrize("argv", [["--open", "nonsense"], ["--open", REPO, "--repo", "."], ["--merged", "4"]])
def test_the_command_refuses_what_makes_no_sense(monkeypatch, argv):
    monkeypatch.setattr(ao, "reader", lambda token="": pytest.fail("asked GitHub"))
    with pytest.raises(SystemExit):
        aegis.main(["review", *argv])
