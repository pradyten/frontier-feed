"""eval/claims_eval.py (#38): a paper whose text can't be fetched is skipped, never a crash; the
report lists it with its reason and warns when a set's coverage is low. No network, no API."""

import sys
from collections import Counter
from pathlib import Path

import pytest
import requests

EVAL = Path(__file__).resolve().parents[2] / "eval"
sys.path.insert(0, str(EVAL))
import claims_eval as cev  # noqa: E402  (requests and pypdf are dev dependencies)


def http_error(status, url):
    resp = requests.Response()
    resp.status_code, resp.url = status, url
    return requests.HTTPError(f"{status} Client Error: Forbidden for url: {url}", response=resp)


PAPERS = [{"id": "c1", "set": "challenged", "source": "pdf:https://blocked.example.org/a.pdf"},
          {"id": "c2", "set": "challenged", "source": "arxiv:2401.00001"},
          {"id": "n1", "set": "normal", "source": "arxiv:2401.00002"},
          {"id": "n2", "set": "normal", "source": "arxiv:2401.00003"}]


@pytest.fixture
def world(monkeypatch):
    calls = Counter()

    def load_paper(p):
        if p["id"] == "c1":
            raise http_error(403, "https://blocked.example.org/a.pdf")
        if p["id"] == "n2":
            raise requests.ConnectionError("connection reset")
        return {"text": "x" * 5000, "meta": {}}

    def prepare(client, p, state, usage):
        calls["prepare"] += 1
        return {"docs": [{"source": {"data": "ABSTRACT\nA.\n\n[RESULTS]\nR."}, "title": "PAPER: t"}],
                "kinds": ["paper", "metadata"], "system": "s", "extraction": "pypdf", "how": "x"}
    monkeypatch.setattr(cev.ce, "load_paper", load_paper)
    monkeypatch.setattr(cev.v7, "prepare", prepare)
    monkeypatch.setattr(cev, "limitations_for", lambda p, e, k: "")
    return calls


def test_unfetchable_papers_are_recorded_and_skipped_not_a_crash(world, monkeypatch):
    R = {}
    cev.stage_inputs(None, PAPERS, R, {}, lambda: None)
    assert R["c1"]["unavailable"] == "403@blocked.example.org" and "input" not in R["c1"]
    assert R["n2"]["unavailable"] == "ConnectionError@arxiv.org"
    assert world["prepare"] == 2                                   # no model call for skipped papers
    # later stages never see them
    sent = []
    monkeypatch.setattr(cev.v7, "run_batch", lambda client, reqs: sent.extend(reqs) or {})
    cev.stage_cards(None, PAPERS, R, lambda: None)
    assert sorted(r["custom_id"] for r in sent) == ["c2-card", "n1-card"]
    R["c2"]["card"] = R["n1"]["card"] = {"parsed": {"sentences": []}, "stats": {}}
    sent.clear()
    cev.stage_claims(None, PAPERS, R, ["claude-haiku-5-5"], lambda: None, lambda: 5.0)
    assert sorted(r["custom_id"].split("-")[0] for r in sent) == ["c2", "n1"]


def test_empty_text_is_unavailable(world, monkeypatch):
    monkeypatch.setattr(cev.ce, "load_paper", lambda p: {"text": "  tiny  ", "meta": {}})
    R = {}
    cev.stage_inputs(None, PAPERS[1:2], R, {}, lambda: None)
    assert R["c2"]["unavailable"] == "empty@arxiv.org" and world["prepare"] == 0


def test_a_rerun_tries_an_unavailable_paper_again(world, monkeypatch):
    R = {"c2": {"usage": {}, "set": "challenged", "models": {}, "unavailable": "403@arxiv.org"}}
    cev.stage_inputs(None, PAPERS[1:2], R, {}, lambda: None)
    assert "unavailable" not in R["c2"] and "input" in R["c2"]


def test_report_lists_skipped_papers_and_warns_below_the_coverage_bar(world):
    R = {}
    cev.stage_inputs(None, PAPERS, R, {}, lambda: None)
    rep = cev.report(PAPERS, R, ["claude-haiku-5-5"])
    assert "c1 unavailable (403@blocked.example.org)" in rep and "n2 unavailable (ConnectionError@arxiv.org)" in rep
    assert "only 1 of 2 challenged papers" in rep and "only 1 of 2 normal papers" in rep
    assert "Warning" not in cev.report(PAPERS, R, ["claude-haiku-5-5"], min_coverage=0.5)
