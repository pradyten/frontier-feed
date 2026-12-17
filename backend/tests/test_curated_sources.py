"""Curated-lane sources added in #51 (AI in pharma and health): config shape and parsing.

Nature Medicine and NMI News & Views come from OpenAlex (`openalex_commentary`, tested in
test_curated_health.py); Doctor Penguin was dropped (owner decision 2026-12-17, #82).
"""


from frontier_feed import config
from frontier_feed.ingest import feeds

HEALTH_SOURCES = {
    "nm_news_views": (1, "S203256638", "10.1038/s41591"),
    "natmachintell_news_views": (1, "S2912241403", "10.1038/s42256"),
}
# Held or rejected on #51 (owner decision 2026-12-16): must not be configured.
NOT_ADDED = ["nejm", "jamanetwork", "thelancet", "nbt/", "/nrd", "npjdigitalmed", "erictopol", "buttondown",
             "doctorpenguin"]


def _sources():
    return config.load()["sources"]


def test_source_specs_shape():
    specs = _sources()
    names = [s["name"] for s in specs]
    assert len(names) == len(set(names)), "source names must be unique (signals are keyed on them)"
    for s in specs:
        assert s["kind"] in feeds.KINDS
        assert s["tier"] in {1, 2, 4}
        if s["kind"] == "rss":
            assert ("url" in s) != ("urls" in s)
        else:
            assert s["openalex_source"].startswith("S") and s["doi_prefix"].startswith("10.")
    # no source points the job at nature.com pages (owner decision 2026-12-17)
    for s in specs:
        assert "nature.com" not in s.get("url", "") + " ".join(s.get("urls", [])), s["name"]
    assert names.count("doctor_penguin") == 0


def test_health_sources_configured():
    by_name = {s["name"]: s for s in _sources()}
    for name, (tier, source, prefix) in HEALTH_SOURCES.items():
        s = by_name[name]
        assert (s["tier"], s["kind"], s["openalex_source"], s["doi_prefix"]) == \
            (tier, "openalex_commentary", source, prefix)
        assert s.get("enabled", True) and s["work_type"] == "other" and s["max_refs"] == 1   # newest reference only (decision 2026-12-17)


def test_held_and_rejected_sources_absent():
    urls = " ".join(s.get("url", "") + " ".join(s.get("urls", [])) for s in _sources()).lower()
    for marker in NOT_ADDED:
        assert marker not in urls, marker


NV_ARTICLE_SELF = """<html><body><p>Commentary text.
<a href="https://doi.org/10.1038/s41591-026-00001-1">Cite this article</a>
<a href="/articles/s41591-026-00001-1">permalink</a>
<a href="https://www.nature.com/articles/s41591-026-09999-9">companion Article</a></p></body></html>"""


def test_commentary_never_counts_its_own_doi():
    url = "https://www.nature.com/articles/s41591-026-00001-1"
    refs = feeds.extract_refs(NV_ARTICLE_SELF, ["d41586"], url)
    assert refs == [("doi", "10.1038/s41591-026-09999-9")]
    # a page that links only to itself yields no ref at all
    only_self = '<a href="https://doi.org/10.1038/s41591-026-00001-1">cite</a>'
    assert feeds.extract_refs(only_self, ["d41586"], url) == []
