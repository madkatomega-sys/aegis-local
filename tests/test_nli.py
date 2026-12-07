"""The writing auditor's citation support check: windows of a chunk, and audit_draft with a judge.

A fake judge stands in for the NLI model: a window entails a sentence when it contains all of the
sentence's words, and contradicts it when it says "never" where the sentence doesn't (or the other
way round). The real model's accuracy is measured by evals/citations, not here.
"""

import re

import numpy as np
import pytest
from nli import Support, windows

import vault
from vault import VaultIndex

NOTES = {
    "starter.md": "# Starter\n\nFeed the starter twice a day. A cold starter needs feeding once a week.\n",
    "tyres.md": "# Tyres\n\nRoad tyres run at 80 to 100 PSI. Tubes slowly lose air.\n",
}


def words(text):
    return set(re.findall(r"\w+", text.lower()))


class FakeJudge:
    id = "fake-nli"
    entail, contradict = 1, 0

    def __init__(self):
        self.asked: list[tuple[str, str]] = []

    def probabilities(self, pairs):
        rows = []
        for premise, hypothesis in pairs:
            self.asked.append((premise, hypothesis))
            claim = words(hypothesis) - {"never"}
            if claim <= words(premise) and ("never" in words(premise)) != ("never" in words(hypothesis)):
                rows.append([0.9, 0.05, 0.05])
            elif words(hypothesis) <= words(premise):
                rows.append([0.02, 0.95, 0.03])
            else:
                rows.append([0.1, 0.1, 0.8])
        return np.array(rows, dtype=np.float32)

    def support(self, premise, hypothesis):
        parts = windows(premise)
        probs = self.probabilities([(p, hypothesis) for p in parts])
        best = int(np.argmax(probs[:, self.entail]))
        return Support(float(probs[best, self.entail]), float(probs[:, self.contradict].max()), parts[best])


@pytest.fixture
def judged(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    for name, text in NOTES.items():
        (root / name).write_text(text, encoding="utf-8")
    judge = FakeJudge()
    index = VaultIndex(tmp_path / "index.sqlite", judge=judge)
    index.rebuild(root)
    ids = {h["uri"].removeprefix("vault://"): h["chunk_id"] for h in index.search("starter tyres", limit=10)}
    return index, judge, ids


def test_windows_are_the_whole_chunk_then_runs_of_sentences():
    text = "One. Two. Three. Four."
    found = windows(text, size=2)
    assert found[0] == text
    assert found[1:5] == ["One.", "Two.", "Three.", "Four."]
    assert "Two. Three." in found and "One. Two. Three." not in found


def test_a_supported_citation_passes(judged):
    index, judge, ids = judged
    report = index.audit_draft(f"Feed the starter twice a day [@{ids['starter.md']}].")
    assert report["clean"] and report["support_checked"] == 1 and report["unsupported_count"] == 0
    assert judge.asked[0][1] == "Feed the starter twice a day ."  # the citation itself is not part of the claim


def test_a_sentence_its_chunk_does_not_say_is_flagged(judged):
    index, _, ids = judged
    report = index.audit_draft(f"Road tyres run at 150 PSI [@{ids['tyres.md']}].")
    assert not report["clean"] and report["unsupported_count"] == 1
    flagged = report["unsupported_citations"][0]
    assert flagged["verdict"] == "not supported" and flagged["chunk_ids"] == [ids["tyres.md"]]
    assert flagged["entailment"] < vault.SUPPORT_THRESHOLD


def test_a_contradicted_citation_says_so(judged):
    index, _, ids = judged
    report = index.audit_draft(f"A cold starter never needs feeding [@{ids['starter.md']}].")
    assert report["unsupported_citations"][0]["verdict"] == "contradicted"


def test_one_supporting_chunk_among_several_is_enough(judged):
    index, _, ids = judged
    report = index.audit_draft(f"Tubes slowly lose air [@{ids['starter.md']}][@{ids['tyres.md']}].")
    assert report["clean"]


def test_the_wrong_chunk_is_flagged(judged):
    index, _, ids = judged
    report = index.audit_draft(f"Tubes slowly lose air [@{ids['starter.md']}].")
    assert report["unsupported_count"] == 1


def test_unknown_citations_are_reported_not_judged(judged):
    index, judge, _ = judged
    report = index.audit_draft("Tubes slowly lose air [@0123456789abcdef].")
    assert report["unknown_citations"] == ["0123456789abcdef"] and report["support_checked"] == 0
    assert judge.asked == []


def test_the_number_of_checks_is_capped(judged, monkeypatch):
    index, _, ids = judged
    monkeypatch.setattr(vault, "SUPPORT_CHECKED", 3)
    draft = " ".join(f"Road tyres run at {n} PSI [@{ids['tyres.md']}]." for n in range(200, 210))
    report = index.audit_draft(draft)
    assert report["cited_sentences"] == 10 and report["support_checked"] == 3 and report["unsupported_count"] == 3


def test_without_the_model_the_report_is_unchanged(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "tyres.md").write_text(NOTES["tyres.md"], encoding="utf-8")
    index = VaultIndex(tmp_path / "index.sqlite")
    index.rebuild(root)
    chunk_id = index.search("tyres")[0]["chunk_id"]
    report = index.audit_draft(f"Road tyres run at 150 PSI [@{chunk_id}].")
    assert set(report) == {"cited_sentences", "uncited_sentences", "uncited_count", "unknown_citations", "clean"}
    assert report["clean"]
