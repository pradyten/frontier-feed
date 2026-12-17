"""S5 (#35) parsers against hand-written fixtures in each API's documented shape (tests/fixtures/s5;
placeholder text only), plus the as-of signal rebuild and the OpenReview reader."""

import json
from datetime import date
from pathlib import Path

from spikes import s5_cohorts as co
from spikes import s5_judge as jd
from spikes import s5_signals as sg

FX = Path(__file__).parent / "fixtures" / "s5"
S5 = __import__("yaml").safe_load((Path(__file__).resolve().parents[2] / "config" / "s5.yaml").read_text())


def load(name):
    return json.loads((FX / name).read_text())


def test_arxiv_feed_keeps_v1_date_categories_authors_and_total():
    recs, total = co.parse_feed((FX / "arxiv_feed.xml").read_text())
    assert total == 2 and len(recs) == 2
    c = recs[0]["c"]
    assert c["arxiv_id"] == "2501.00001"                 # version stripped
    assert c["published"] == "2025-01-14"                # <published> = v1, not <updated>
    assert c["categories"] == ["cs.RO", "cs.LG"]         # primary first
    assert c["title"] == "A Placeholder Title Across Lines"
    assert c["doi"] == "10.1000/journal.123"
    assert recs[0]["authors"][0] == {"name": "Ada Example", "affiliations": ["Example Institute"]}
    assert recs[1]["authors"] == [{"name": "Cy Test", "affiliations": []}]


def test_arxiv_day_query_syntax():
    q = co.day_query(["cs.RO", "quant-ph"], date(2025, 1, 13))
    assert q == "(cat:cs.RO OR cat:quant-ph) AND submittedDate:[202501130000 TO 202501132359]"


def test_s2_batch_aligns_with_ids_and_skips_nulls():
    ids = ["ARXIV:2501.00001", "ARXIV:9999.99999", "DOI:10.1/x"]
    out = sg.parse_s2_batch(ids, load("s2_batch.json"))
    assert set(out) == {"ARXIV:2501.00001", "DOI:10.1/x"}
    assert out["ARXIV:2501.00001"]["influentialCitationCount"] == 1
    assert "International Conference on Learning Representations" in out["ARXIV:2501.00001"]["venues"]
    assert out["ARXIV:2501.00001"]["citations"] is None            # not requested
    assert out["DOI:10.1/x"]["citations"] == ["2025-02-01", None]


def test_s2_citations_page():
    rows, nxt = sg.parse_s2_citations(load("s2_citations.json"))
    assert rows == [("2025-03-01", True), (None, False)] and nxt == 2
    assert sg.parse_s2_citations({"offset": 0, "data": []}) == ([], None)


class FakeHttp:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, params=None, **kw):
        self.calls.append(("GET", url, params))
        for k, v in self.routes.items():
            if k in url:
                return v(params) if callable(v) else v
        raise AssertionError(url)

    def post(self, url, params=None, json_body=None, **kw):
        self.calls.append(("POST", url, params, json_body))
        return self.routes["POST " + url.rsplit("/", 1)[-1]](params, json_body)


def test_s2_citation_dates_blocks_by_citation_load_and_pages_big_papers():
    s5 = {"signals": {"s2_citation_block": 5, "s2_citations_page": 2, "s2_citations_max": 100}}
    summary = {"A": {"citationCount": 3}, "B": {"citationCount": 2}, "C": {"citationCount": 4},
               "D": {"citationCount": 7}, "E": {"citationCount": 0}}
    blocks = []

    def batch(params, body):
        blocks.append(list(body["ids"]))
        assert params["fields"] == "citations.publicationDate"
        return [{"paperId": i, "citationCount": summary[i]["citationCount"],
                 "citations": [{"publicationDate": "2025-02-01"}] * summary[i]["citationCount"]} for i in body["ids"]]

    pages = {0: {"offset": 0, "next": 2, "data": [{"citingPaper": {"publicationDate": "2025-03-01"}}] * 2},
             2: {"offset": 2, "data": [{"citingPaper": {"publicationDate": None}}]}}
    h = FakeHttp({"POST batch": batch, "/citations": lambda p: pages[p["offset"]]})
    out = sg.S2(h, s5, api_key="k").citation_dates(summary)
    assert all(sum(summary[i]["citationCount"] for i in b) <= 5 for b in blocks)   # block load cap
    assert sorted(i for b in blocks for i in b) == ["A", "B", "C"]                # D too big, E uncited
    assert len(out["A"]) == 3 and out["D"] == ["2025-03-01", "2025-03-01", None]
    assert "E" not in out


def test_openalex_work_parse():
    w = sg.parse_openalex_work(load("openalex_work.json"))
    assert w["id"] == "W100" and w["doi"] == "10.48550/arxiv.2501.00001"
    assert w["cited_by_count"] == 42 and w["pct_top10"] is True and w["pct_value"] == 0.97
    assert [l["name"] for l in w["venue_locations"]] == ["Nature Physics", "Neural Information Processing Systems"]
    assert w["journal_dois"] == ["10.1000/journal.123"]


def test_hf_reuse_dates_and_404():
    h = FakeHttp({"/papers/2501.00001": load("hf_paper.json"), "/models": load("hf_models.json")})
    r = sg.hf_reuse(h, "2501.00001")
    assert r["models"] == ["2025-02-10T12:00:00.000Z", "2025-06-01T08:30:00.000Z"]
    assert r["datasets"] == [] and r["spaces"] == 5
    listing = [c for c in h.calls if c[1].endswith("/models")][0][2]
    assert listing["filter"] == "arxiv:2501.00001" and listing["expand[]"] == "createdAt"
    assert not any(c[1].endswith("/datasets") for c in h.calls)        # no datasets: no listing call

    from frontier_feed.http import HttpError

    class H404(FakeHttp):
        def get(self, url, **kw):
            raise HttpError("HTTP 404: x")
    assert sg.hf_reuse(H404({}), "1")["listed"] is False


def test_crossref_batch_parses_dates_and_criticism():
    h = FakeHttp({"api.crossref.org": load("crossref_works.json")})
    out = sg.crossref_batch(h, ["10.1000/journal.123", "10.1000/other"])
    w = out["10.1000/journal.123"]
    assert w["published"] == "2025-06-03" and w["accepted"] == "2025-05-20"
    assert w["updates"] == [{"type": "correction", "date": "2025-09-01"},
                            {"type": "expression_of_concern", "date": "2025-10-01"}]
    assert w["container"] == "Nature Physics"
    assert out["10.1000/other"]["published"] == "2025-01-01"
    assert "doi:10.1000/journal.123,doi:10.1000/other" == h.calls[0][2]["filter"]


def test_event_ages_as_of_and_top_venue():
    sig = {"s2": {"cite_dates": ["2025-01-20", "2025-03-14"], "influential_dates": ["2025-03-14"],
                  "venues": ["International Conference on Learning Representations"]},
           "hf": {"models": ["2025-02-10T12:00:00.000Z"], "datasets": []},
           "crossref": {"published": "2025-06-03", "accepted": "2025-05-20",
                        "updates": [{"type": "correction", "date": "2025-09-01"},
                                    {"type": "retraction", "date": "2025-12-01"}]},
           "commentary": [{"tier": 1, "date": "2025-02-13"}, {"tier": 5, "date": "2025-01-15"}],
           "openalex": {"venue_locations": [{"name": "Nature Physics"}]}}
    ev = sg.event_ages(sig, date(2025, 1, 13), set())
    assert ev["cites"] == [7, 60] and ev["influential"] == [60]
    assert ev["reuse"] == [28] and ev["accepted"] == [127]                 # accepted date preferred
    assert ev["criticism"] == [322]                                        # corrections aren't criticism
    assert ev["commentary"] == [31] and ev["community"] == [2]
    assert sg.at_top_venue(sig, "ai_ml", S5["top_venues"])                  # ICLR via S2 venue
    assert sg.at_top_venue(sig, "quantum", S5["top_venues"])                # Nature Physics
    assert not sg.at_top_venue({"s2": {"venues": ["Workshop X"]}}, "ai_ml", S5["top_venues"])


def test_openreview_submissions_ratings_decisions_and_withdrawn():
    ic = S5["iclr"]
    notes = load("openreview_notes.json")["notes"]
    subs = [jd.parse_submission(n, ic) for n in notes]
    assert subs[2] is None                                                  # withdrawn
    a, b = subs[0], subs[1]
    assert a["ratings"] == [8.0, 6.0] and a["decision"] == "Accept (Oral)" and a["group"] == "robotics"
    assert b["ratings"] == [3.0] and b["group"] == "ai_ml"                  # directReplies also read
    assert jd.parse_rating("6: marginally above") == 6.0 and jd.parse_rating(None) is None


def test_openreview_client_logs_in_and_pages(monkeypatch):
    monkeypatch.setenv("OPENREVIEW_USERNAME", "u")
    monkeypatch.setenv("OPENREVIEW_PASSWORD", "p")
    ic = dict(S5["iclr"], page_size=2)
    page = load("openreview_notes.json")["notes"]
    seen = []

    class H(FakeHttp):
        def post(self, url, json_body=None, cache=True, **kw):
            assert url.endswith("/login") and json_body == {"id": "u", "password": "p"} and cache is False
            return {"token": "T", "user": {}}

        def get(self, url, params=None, headers=None, **kw):
            seen.append((params["offset"], headers))
            return {"notes": page[params["offset"]: params["offset"] + params["limit"]]}

    orv = jd.OpenReview(H({}), ic)
    assert orv.login()
    notes = list(orv.notes())
    assert len(notes) == 3 and [o for o, _ in seen] == [0, 2]
    assert seen[0][1] == {"Authorization": "Bearer T"}
    monkeypatch.delenv("OPENREVIEW_USERNAME")
    assert jd.OpenReview(H({}), ic).login() is False


def test_iclr_targets_top_share_within_field():
    ic = dict(S5["iclr"], min_reviews=1, top_share=0.25, negatives_per_positive=2,
              max_positives={"ai_ml": 10, "robotics": 10})
    subs = [{"jid": f"s{i}", "group": "ai_ml", "ratings": [float(i)], "decision": "Accept (Spotlight)" if i == 7 else "",
             "title": "t", "abstract": "a", "authors": [], "source_kind": "iclr", "target": "iclr"} for i in range(8)]
    out = jd.iclr_targets(subs, ic, 1)
    pos = {x["jid"] for x in out if x["positive"]}
    assert pos == {"s6", "s7"}
    assert len([x for x in out if not x["positive"]]) == 4
    assert [x["jid"] for x in out if x["positive_cut2"]] == ["s7"]


def test_harvest_refetches_an_empty_page_uncached():
    full = (FX / "arxiv_feed.xml").read_text()
    empty = full.split("<entry>")[0] + "</feed>"                       # totalResults 2, no entries
    calls = []

    class H:
        def get(self, url, params=None, cache=True, **kw):
            calls.append(cache)
            return empty if len(calls) == 1 else full
    recs = co.harvest_arxiv(H(), ["cs.RO"], [date(2025, 1, 14)], page=1000)
    assert len(recs) == 2 and calls == [True, False]
