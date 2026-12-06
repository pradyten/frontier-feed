"""Adapter parsing tests on synthetic fixtures (no network, no real paper text)."""

from datetime import date

import pytest

from frontier_feed.http import Http, redact
from frontier_feed.ingest import arxiv, community, crossref, feeds, openalex

OAI_XML = """<?xml version="1.0"?>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>
<record><header><identifier>oai:arXiv.org:2611.00001</identifier></header><metadata>
<arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>2611.00001</id>
<version version="v1"><date>Tue, 17 Nov 2026 10:00:00 GMT</date></version>
<version version="v2"><date>Thu, 19 Nov 2026 10:00:00 GMT</date></version>
<title>A synthetic
  title</title><categories>quant-ph cs.IT</categories><comments>5 pages</comments>
<abstract>  Synthetic abstract.  </abstract></arXivRaw></metadata></record>
<record><header><identifier>oai:arXiv.org:1111.0886</identifier></header><metadata>
<arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>1111.0886</id>
<version version="v1"><date>Thu, 3 Nov 2011 10:00:00 GMT</date></version>
<title>Old</title><categories>math.NT</categories><comments>This paper has been withdrawn</comments>
<abstract>x</abstract></arXivRaw></metadata></record>
<record><header status="deleted"><identifier>oai:arXiv.org:2611.9</identifier></header></record>
<resumptionToken>tok123</resumptionToken>
</ListRecords></OAI-PMH>"""


def test_arxiv_raw_parse():
    recs, tok = arxiv.parse_list_records(OAI_XML)
    assert tok == "tok123" and len(recs) == 2
    a, b = recs
    assert a.arxiv_id == "2611.00001" and a.title == "A synthetic title"
    assert a.published == date(2026, 11, 17)          # v1 date, not the latest version
    assert a.categories == ["quant-ph", "cs.IT"] and a.in_firehose
    assert b.published == date(2011, 11, 3) and b.withdrawn


def test_arxiv_no_records():
    xml = ('<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
           '<error code="noRecordsMatch">none</error></OAI-PMH>')
    assert arxiv.parse_list_records(xml) == ([], None)


def test_openalex_work():
    w = {"id": "https://openalex.org/W123", "doi": "https://doi.org/10.1/ABC", "title": "T",
         "abstract_inverted_index": {"world": [1], "Hello": [0]}, "publication_date": "2026-11-18",
         "type": "article", "primary_topic": {"field": {"display_name": "Physics and Astronomy"},
                                              "subfield": {"display_name": "Optics"}},
         "primary_location": {"source": {"display_name": "J", "host_organization_name": "P"}},
         "locations": [{"landing_page_url": "https://arxiv.org/abs/2611.00005v1"}], "is_retracted": False}
    c = openalex.work_to_candidate(w, firehose=True)
    assert c.abstract == "Hello world" and c.doi == "10.1/ABC" and c.openalex_id == "W123"
    assert c.arxiv_id == "2611.00005" and c.topics == ["Physics and Astronomy", "Optics"]
    assert c.published == date(2026, 11, 18) and c.venue == "J"


def test_extract_refs():
    html = """<p><a href="https://doi.org/10.1103/PhysRevLett.137.123401">paper</a>
    <a href="https://journals.aps.org/prx/abstract/10.1103/PhysRevX.16.011001">x</a>
    <a href="https://physics.aps.org/articles/v19/170">own</a>
    <a href="https://doi.org/10.1103/Physics.19.170">own doi</a>
    <a href="https://arxiv.org/abs/2611.01234v2">pre</a>
    <a href="https://www.nature.com/articles/s41586-026-01234-5">nat</a>
    <a href="https://doi.org/10.1103/PhysRevLett.137.123401">dup</a></p>"""
    refs = feeds.extract_refs(html, ["10\\.1103/physics\\."])
    assert refs == [("doi", "10.1103/physrevlett.137.123401"), ("doi", "10.1103/physrevx.16.011001"),
                    ("arxiv", "2611.01234"), ("doi", "10.1038/s41586-026-01234-5")]


def test_crossref_retracted():
    res = {"message": {"items": [
        {"DOI": "10.1/A", "updated-by": [{"type": "retraction", "source": "retraction-watch"}]},
        {"DOI": "10.1/B", "updated-by": [{"type": "correction"}]},
        {"DOI": "10.1/C"}]}}
    assert crossref.retracted_in(res) == {"10.1/a"}


class FakeHttp:
    def __init__(self, payload):
        self.payload = payload

    def get(self, url, **kw):
        return self.payload


def test_hn_min_points_and_refs():
    payload = {"hits": [
        {"url": "https://arxiv.org/abs/2611.00009", "points": 120, "created_at_i": 1795000000, "objectID": "1"},
        {"url": "https://arxiv.org/abs/2611.00010", "points": 3, "created_at_i": 1795000000, "objectID": "2"}]}
    out = community.hn_stories(FakeHttp(payload), date(2026, 11, 16), date(2026, 11, 22), ["arxiv.org"], 20)
    assert [r for r, _ in out] == [("arxiv", "2611.00009")]
    assert out[0][1].tier == 5 and out[0][1].source == "hn"


def test_redact_drops_secrets():
    s = redact("https://api.openalex.org/works", {"api_key": "SECRET", "filter": "x"})
    assert "SECRET" not in s and "filter=x" in s


def test_http_cache_key_ignores_secret(tmp_path):
    h = Http(cache_dir=tmp_path)
    p1 = h._cache_path("GET", "https://a.org/x", {"api_key": "1", "q": "z"}, None)
    p2 = h._cache_path("GET", "https://a.org/x", {"api_key": "2", "q": "z"}, None)
    assert p1 == p2


def test_offline_miss_raises(tmp_path):
    from frontier_feed.http import HttpError
    with pytest.raises(HttpError):
        Http(cache_dir=tmp_path, offline=True).get("https://a.org/x", params={"api_key": "S"})


class RecordingHttp:
    def __init__(self, xml):
        self.xml, self.params = xml, []

    def get(self, url, params=None, **kw):
        self.params.append(params)
        return self.xml


def test_arxiv_harvest_keeps_papers_revised_after_window():
    """A paper with v1 in the window but revised later has a later datestamp: the harvest must
    run its datestamps up to the run date, and the v1 filter bounds the window."""
    h = RecordingHttp(OAI_XML.replace("<resumptionToken>tok123</resumptionToken>", ""))
    got = list(arxiv.harvest(h, ["physics"], date(2026, 11, 16), date(2026, 11, 22), until=date(2026, 12, 5)))
    assert h.params[0]["until"] == "2026-12-05" and h.params[0]["from"] == "2026-11-16"
    assert [c.arxiv_id for c in got] == ["2611.00001"]          # the 2011 paper is filtered out
