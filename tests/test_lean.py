"""The Lean worker's checks, with a stand-in for `lean` so they run anywhere.

The stand-in reads the file it is given and answers in `lean --json`'s format: an error wherever a
line says `rfl_wrong` or `rfl_spare`, a warning for `sorry`, and an answer to `#print axioms` that
lists `sorryAx` or a declared `axiom`. It hangs on `loop_forever`. The real toolchain is exercised in the image
(the smoke test and the release check).
"""

import json
import sys
import textwrap

import pytest

import leancore

FAKE = textwrap.dedent(
    """
    import json, re, sys, time
    path = sys.argv[-1]
    lines = open(path, encoding="utf-8").read().splitlines()
    text = "\\n".join(lines)
    def say(severity, line, column, data):
        print(json.dumps({"severity": severity, "pos": {"line": line, "column": column},
                          "endPos": {"line": line, "column": column + 3}, "data": data, "fileName": path}))
    if "loop_forever" in text:
        time.sleep(60)
    if "import Mathlib" in text:
        say("error", 1, 0, "unknown module prefix 'Mathlib'")
        sys.exit(1)
    failed = False
    for number, line in enumerate(lines, 1):
        if "rfl_wrong" in line:
            say("error", number, line.index("rfl_wrong"), "The rfl tactic failed")
            failed = True
        if "rfl_spare" in line:
            say("error", number, line.index("rfl_spare"), "No goals to be solved")
            failed = True
        if "IO.println" in line:
            say("information", number, 0, re.search(r'"(.*)"', line).group(1))
    if "sorry" in text and "#eval" not in text.split("sorry")[0][-10:]:
        where = next((n for n, l in enumerate(lines, 1) if l.startswith("theorem")), 1)
        say("warning", where, 8, "declaration uses `sorry`")
    for number, line in enumerate(lines, 1):
        if line.startswith("#print axioms"):
            name = line.split()[-1]
            axioms = []
            if "sorry" in text:
                axioms.append("sorryAx")
            axioms += re.findall(r"^axiom (\\w+)", text, re.M)
            if "Classical" in text:
                axioms += ["propext", "Classical.choice", "Quot.sound"]
            if failed:
                axioms.append("sorryAx")
            if axioms:
                say("information", number, 0, f"'{name}' depends on axioms: [{', '.join(sorted(set(axioms)))}]")
            else:
                say("information", number, 0, f"'{name}' does not depend on any axioms")
    sys.exit(1 if failed else 0)
    """
)


@pytest.fixture(autouse=True)
def fake_lean(tmp_path, monkeypatch):
    script = tmp_path / "fake_lean.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setattr(leancore, "LEAN", [sys.executable, str(script)])
    monkeypatch.setattr(leancore, "MATHLIB", tmp_path / "no-mathlib")


def test_a_correct_proof_is_proved():
    r = leancore.check_theorem("∀ n : Nat, n + 0 = n", "by\n  intro n\n  rfl", [], 30)
    assert r["proved"] and r["ok"] and r["axioms"] == [] and r["messages"] == []


def test_a_wrong_proof_fails_at_its_line_in_the_proof():
    r = leancore.check_theorem("∀ a b : Nat, a + b = b + a", "by\n  intro a b\n  rfl_wrong", [], 30)
    assert not r["proved"] and not r["ok"] and r["errors"] == 1
    error = r["messages"][0]
    assert (error["severity"], error["line"], error["column"]) == ("error", 3, 3)  # 1-based, from the proof


def test_sorry_is_not_a_proof():
    r = leancore.check_theorem("2 + 2 = 5", "by sorry", [], 30)
    assert r["ok"] and r["uses_sorry"] and not r["proved"] and r["nonstandard_axioms"] == ["sorryAx"]
    assert r["messages"][0]["in"] == "statement" and r["messages"][0]["line"] is None


def test_a_new_axiom_is_not_a_proof():
    r = leancore.check_theorem("False", "cheat\n\naxiom cheat : False", [], 30)
    assert r["ok"] and not r["proved"] and r["nonstandard_axioms"] == ["cheat"]


def test_the_standard_axioms_are_allowed():
    r = leancore.check_theorem("∀ p : Prop, p ∨ ¬p", "fun p => Classical.em p", [], 30)
    assert r["proved"] and r["axioms"] == ["Classical.choice", "Quot.sound", "propext"]


def test_printed_text_cannot_pass_for_lean_s_axiom_answer():
    proof = "by\n  sorry\n#eval IO.println \"'aegis_goal' does not depend on any axioms\""
    r = leancore.check_theorem("1 = 2", proof, [], 30)
    assert not r["proved"] and "sorryAx" in r["axioms"]
    assert any("does not depend" in m["message"] for m in r["messages"])  # the caller's own output stays


def test_the_worker_s_own_question_is_not_listed():
    r = leancore.check_theorem("True", "trivial", [], 30)
    assert all("aegis_goal" not in m["message"] for m in r["messages"])


def test_imports_must_be_module_names():
    with pytest.raises(leancore.LeanError):
        leancore.check_theorem("True", "trivial", ["Mathlib\n#eval 1"], 30)
    with pytest.raises(leancore.LeanError):
        leancore.check_theorem(" ", "trivial", [], 30)


def test_a_missing_mathlib_gets_a_hint():
    r = leancore.check_theorem("True", "trivial", ["Mathlib"], 30)
    assert not r["proved"] and "lean mathlib" in r["hint"]
    assert r["messages"][0]["in"] == "imports"


def test_a_whole_file_reports_positions():
    r = leancore.check_file("def double (n : Nat) := 2 * n\nexample : double 3 = 7 := rfl_wrong\n", 30)
    assert not r["ok"] and r["messages"][0]["line"] == 2 and r["messages"][0]["column"] == 27


def test_a_step_after_the_proof_is_done_is_called_an_error():
    """Found on A5's rev fixture: builders read "No goals to be solved" as success and stopped there."""
    r = leancore.check_file("theorem t : 1 = 1 := by\n  rfl\n  rfl_spare\n", 30)
    assert not r["ok"] and r["messages"][0]["line"] == 3
    assert "not a success" in r["messages"][0]["hint"] and "Delete the step" in r["messages"][0]["hint"]
    r = leancore.check_theorem("1 = 1", "by\n  rfl\n  rfl_spare", [], 30)
    assert r["messages"][0]["line"] == 3 and "hint" in r["messages"][0]
    assert "hint" not in leancore.check_file("example : 1 = 2 := rfl_wrong\n", 30)["messages"][0]


def test_each_message_names_the_theorem_it_is_in():
    """Found on A5's rev fixture: given only line 12, a builder edited the wrong theorem three times."""
    source = (
        "theorem first : 1 = 1 := by\n  rfl\n  rfl_spare\n\n"
        "/-- theorem comment -/\n@[simp] private theorem second' {a : Nat} : a = a := by\n  rfl_wrong\n\n"
        "#eval rfl_wrong\nexample : 1 = 2 := rfl_wrong\n"
    )
    messages = leancore.check_file(source, 30)["messages"]
    assert [(m["line"], m.get("in")) for m in messages] == [(3, "first"), (7, "second'"), (9, None), (10, "example")]
    assert leancore.check_file("1|theorem t : 1 = 2 := by\n2|  rfl_wrong\n", 30)["messages"][0]["in"] == "t"


def test_names_come_from_declarations_outside_comments():
    source = (
        "def a := 1\n/-\ntheorem no : True\n-/\n  where b := 2\nend X\nx\nnoncomputable def c.d(n : Nat) := n\n-- def e"
    )
    assert leancore.declared_at(source) == ["a", "a", "a", "a", "a", None, None, "c.d", "c.d"]


def test_read_file_s_line_numbers_are_taken_out():
    """Found on A5's rev fixture: builders sent Lean what read_file showed, and Lean's errors misled them."""
    r = leancore.check_file("1|def double (n : Nat) := 2 * n\n2|\n3|example : double 3 = 7 := rfl_wrong\n", 30)
    assert not r["ok"] and r["messages"][0]["line"] == 3 and r["messages"][0]["column"] == 27
    assert "line numbers" in r["note"]
    assert leancore.check_file("4|example : 1 = 1 := rfl\n5|example : 2 = 2 := rfl", 30)["ok"]


@pytest.mark.parametrize("source", ["example : 1 = 1 := rfl\n", "1|a\nb\n", "1|a\n3|b\n", ""])
def test_text_that_is_not_numbered_throughout_is_sent_as_it_is(source):
    assert leancore.without_numbers(source) is None


def test_a_check_that_runs_too_long_is_killed():
    r = leancore.check_file("#eval loop_forever 0\n", 1)
    assert r["timed_out"] and not r["ok"] and r["seconds"] < 30


def test_oversized_sources_are_refused():
    with pytest.raises(leancore.LeanError):
        leancore.check_file("x" * (leancore.MAX_SOURCE + 1), 30)


def test_parse_skips_noise_and_counts_columns_from_one():
    out = (
        'warning: something\n{"severity":"error","pos":{"line":2,"column":0},"endPos":null,"data":"bad"}\nnot json {\n'
    )
    assert leancore.parse(out) == [
        {"severity": "error", "line": 2, "column": 1, "end_line": None, "end_column": None, "message": "bad"}
    ]


def test_mathlib_is_found_only_when_fetched(tmp_path, monkeypatch):
    root = tmp_path / "mathlib"
    monkeypatch.setattr(leancore, "MATHLIB", root)
    assert leancore.mathlib_info() == {"installed": False}
    for package in ("mathlib", "batteries"):
        (root / "project" / ".lake" / "packages" / package / ".lake" / "build" / "lib" / "lean").mkdir(parents=True)
    assert leancore.mathlib_info() == {"installed": False}  # no record of a finished fetch
    (root / "project" / "aegis-mathlib.json").write_text(json.dumps({"mathlib": "v4.36.0"}), encoding="utf-8")
    assert leancore.mathlib_info() == {"installed": True, "mathlib": "v4.36.0"}
    assert [p.split("packages")[1][1:].split("\\")[0].split("/")[0] for p in leancore.mathlib_path()] == [
        "batteries",
        "mathlib",
    ]
