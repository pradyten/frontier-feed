"""Spike S5 (#35): free signals, rebuilt as they stood at each age.

Sources and the documented behaviour each relies on (checked 2026-12-16):
- Semantic Scholar Graph API (api.semanticscholar.org/api-docs; key in the `x-api-key` header):
  POST /graph/v1/paper/batch takes <= 500 ids (ARXIV:<id>, DOI:<doi>) with `fields` in the query
  string and returns a list aligned with the ids (null for unknown ids); one call returns at most
  9,999 citations. GET /graph/v1/paper/{id}/citations: offset, limit <= 1000, fields such as
  `isInfluential,publicationDate`; the response is {offset, next?, data: [{isInfluential,
  citingPaper: {paperId, publicationDate}}]}. publicationDate can be null (only `year` is always set).
- OpenAlex works (help.openalex.org/data/works/attributes): cited_by_count; counts_by_year (yearly
  bins, zero years dropped, so not usable as-of); citation_normalized_percentile {value,
  is_in_top_1_percent, is_in_top_10_percent} by type, publication year and subfield; locations;
  `cites:<work id>` lists citing works. Singleton lookups are free, list calls $0.0001.
- Hugging Face Hub: GET /api/models and /api/datasets with filter=arxiv:<id> (the tag the Hub
  adds to repos whose card links the paper) and expand[]=createdAt. The repo's creation date
  stands in for when the link appeared (approximate). /api/papers/<id> gives current counts,
  including Spaces (no dates).
- Crossref works: `updated-by` [{type, updated: {date-parts}}] (criticism, dated);
  `published-online` / `issued` (journal acceptance stands in by its publication date).

Every signal is stored as event ages in days since v1, so any as-of count is a filter
(s5_stats.count_at) and the bar's first crossing is exact (s5_stats.first_crossing).
"""

from __future__ import annotations

import logging
import os
from datetime import date

from frontier_feed.http import HttpError

log = logging.getLogger("s5.signals")
GRAPH = "https://api.semanticscholar.org/graph/v1"
HF = "https://huggingface.co/api"
CROSSREF = "https://api.crossref.org/v1/works"
OA = "https://api.openalex.org"
S2_BATCH_FIELDS = "externalIds,citationCount,influentialCitationCount,publicationDate,venue,publicationVenue"


def s2_ident(c: dict) -> str | None:
    if c.get("arxiv_id"):
        return "ARXIV:" + c["arxiv_id"]
    if c.get("doi"):
        return "DOI:" + c["doi"]
    return None


def age(d: str | None, v1: date) -> int | None:
    if not d:
        return None
    try:
        return (date.fromisoformat(d[:10]) - v1).days
    except ValueError:
        return None


def partial_date(pd: dict | None) -> str | None:
    """Crossref partial date -> ISO (missing month/day -> 1)."""
    parts = ((pd or {}).get("date-parts") or [[None]])[0]
    if not parts or parts[0] is None:
        return None
    y, m, d = (list(parts) + [1, 1])[:3]
    return f"{int(y):04d}-{int(m or 1):02d}-{int(d or 1):02d}"


# ---- Semantic Scholar -------------------------------------------------------------------------------
def parse_s2_batch(ids: list[str], res: list) -> dict[str, dict]:
    """{s2 ident: summary}. The response is aligned with `ids`; null entries are unknown papers."""
    out = {}
    for sid, rec in zip(ids, res):
        if not rec:
            continue
        pv = rec.get("publicationVenue") or {}
        out[sid] = {"paperId": rec.get("paperId"), "citationCount": rec.get("citationCount") or 0,
                    "influentialCitationCount": rec.get("influentialCitationCount") or 0,
                    "venues": [v for v in [rec.get("venue"), pv.get("name")] if v],
                    "citations": [c.get("publicationDate") for c in rec.get("citations") or []]
                    if "citations" in rec else None}
    return out


def parse_s2_citations(page: dict) -> tuple[list[tuple[str | None, bool]], int | None]:
    """[(citing publicationDate, isInfluential)], next offset or None."""
    rows = [((d.get("citingPaper") or {}).get("publicationDate"), bool(d.get("isInfluential")))
            for d in page.get("data") or []]
    return rows, page.get("next")


class S2:
    def __init__(self, http, s5: dict, api_key: str | None = None):
        self.http, self.s5 = http, s5
        key = api_key or os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
        self.headers = {"x-api-key": key} if key else {}
        self.failed = 0

    def batch(self, ids: list[str], fields: str) -> dict[str, dict]:
        out = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            try:
                res = self.http.post(GRAPH + "/paper/batch", params={"fields": fields},
                                     json_body={"ids": chunk}, headers=self.headers, expect_json=True)
            except HttpError as e:
                log.warning("s2 batch failed: %s", str(e).split(":")[0])
                self.failed += 1
                continue
            out.update(parse_s2_batch(chunk, res))
        return out

    def citation_dates(self, summary: dict[str, dict]) -> dict[str, list[str | None]]:
        """Citing papers' dates for every paper with citations: nested `citations.publicationDate`
        in batch calls whose blocks hold <= s2_citation_block citations in total; papers bigger
        than a block are paged through /citations."""
        cap = self.s5["signals"]["s2_citation_block"]
        todo = sorted((sid for sid, s in summary.items() if s["citationCount"] > 0),
                      key=lambda s: summary[s]["citationCount"])
        out, block, load = {}, [], 0
        big = [s for s in todo if summary[s]["citationCount"] > cap]
        for sid in [s for s in todo if summary[s]["citationCount"] <= cap]:
            if load + summary[sid]["citationCount"] > cap or len(block) == 500:
                out.update(self._nested(block))
                block, load = [], 0
            block.append(sid)
            load += summary[sid]["citationCount"]
        if block:
            out.update(self._nested(block))
        for sid in big:
            out[sid] = [d for d, _ in self.citations(sid, "publicationDate")]
        return out

    def _nested(self, block: list[str]) -> dict[str, list]:
        res = self.batch(block, "citations.publicationDate")
        return {sid: r["citations"] or [] for sid, r in res.items()}

    def citations(self, sid: str, fields: str = "isInfluential,publicationDate") -> list[tuple[str | None, bool]]:
        sg = self.s5["signals"]
        out, offset = [], 0
        while offset is not None and offset < sg["s2_citations_max"]:
            try:
                page = self.http.get(f"{GRAPH}/paper/{sid}/citations", headers=self.headers, expect_json=True,
                                     params={"fields": fields, "offset": offset, "limit": sg["s2_citations_page"]})
            except HttpError as e:
                log.info("s2 citations failed: %s", str(e).split(":")[0])
                self.failed += 1
                break
            rows, offset = parse_s2_citations(page)
            out += rows
        return out


# ---- OpenAlex --------------------------------------------------------------------------------------
def parse_openalex_work(w: dict) -> dict:
    """Totals, the normalised percentile, and journal/conference locations with names."""
    cnp = w.get("citation_normalized_percentile") or {}
    locs = []
    for loc in w.get("locations") or []:
        src = loc.get("source") or {}
        if src.get("type") in ("journal", "conference"):
            locs.append({"name": src.get("display_name") or "", "type": src.get("type")})
    doi = (w.get("doi") or "").replace("https://doi.org/", "").lower() or None
    return {"id": (w.get("id") or "").rsplit("/", 1)[-1] or None, "doi": doi,
            "cited_by_count": w.get("cited_by_count") or 0,
            "pct_value": cnp.get("value"), "pct_top10": bool(cnp.get("is_in_top_10_percent")),
            "fwci": w.get("fwci"), "publication_date": w.get("publication_date"),
            "venue_locations": locs,
            "journal_dois": [d for d in [_loc_doi(l) for l in w.get("locations") or []
                                         if ((l.get("source") or {}).get("type") == "journal")] if d]}


def _loc_doi(loc: dict) -> str | None:
    url = (loc.get("landing_page_url") or "").lower()
    return url.split("doi.org/", 1)[1] if "doi.org/10." in url else None


OA_SELECT = "id,doi,cited_by_count,citation_normalized_percentile,fwci,publication_date,locations"


def openalex_works(oa, keys: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    """By DOI (arXiv papers by their DataCite DOI 10.48550/arxiv.<id>), 100 per list call."""
    out = {}
    dois = {}
    for kind, ident in keys:
        d = f"10.48550/arxiv.{ident}".lower() if kind == "arxiv" else ident.lower()
        dois[d] = (kind, ident)
    ds = sorted(dois)
    for i in range(0, len(ds), 100):
        chunk = ds[i:i + 100]
        data = oa._get("/works", filter="doi:" + "|".join(chunk), select=OA_SELECT, per_page=100)
        oa.list_calls += 1
        for w in data.get("results", []):
            p = parse_openalex_work(w)
            if p["doi"] in dois:
                out[dois[p["doi"]]] = p
    return out


def openalex_citing_dates(oa, work_id: str, max_pages: int = 3) -> list[str | None]:
    """Publication dates of works citing `work_id` (the S2 date cross-check)."""
    out, cursor, pages = [], "*", 0
    while cursor and pages < max_pages:
        data = oa._get("/works", filter=f"cites:{work_id}", select="id,publication_date",
                       per_page=100, cursor=cursor)
        oa.list_calls += 1
        pages += 1
        res = data.get("results", [])
        out += [w.get("publication_date") for w in res]
        if not res:
            break
        cursor = (data.get("meta") or {}).get("next_cursor")
    return out


# ---- Hugging Face ---------------------------------------------------------------------------------
def parse_hf_listing(items: list) -> list[str]:
    """createdAt of each repo in a /api/models or /api/datasets listing."""
    return [it.get("createdAt") for it in items or [] if it.get("createdAt")]


def hf_reuse(http, arxiv_id: str) -> dict:
    """{"models": [dates], "datasets": [dates], "spaces": n, "listed": bool}. One /api/papers
    call; the dated listings only when the paper has models or datasets."""
    try:
        p = http.get(f"{HF}/papers/{arxiv_id}", expect_json=True)
    except HttpError as e:
        if str(e).startswith("HTTP 404"):
            return {"models": [], "datasets": [], "spaces": 0, "listed": False}
        raise
    out = {"models": [], "datasets": [], "spaces": p.get("numTotalSpaces") or 0, "listed": True}
    for kind, n in (("models", p.get("numTotalModels")), ("datasets", p.get("numTotalDatasets"))):
        if n:
            items = http.get(f"{HF}/{kind}", params={"filter": f"arxiv:{arxiv_id}", "expand[]": "createdAt",
                                                     "limit": 1000}, expect_json=True)
            out[kind] = parse_hf_listing(items)
    return out


# ---- Crossref -------------------------------------------------------------------------------------
def parse_crossref_work(msg: dict) -> dict:
    pub = partial_date(msg.get("published-online")) or partial_date(msg.get("issued"))
    acc = partial_date(msg.get("accepted"))
    ups = [{"type": (u.get("type") or "").lower(), "date": partial_date(u.get("updated"))}
           for u in msg.get("updated-by") or []]
    return {"published": pub, "accepted": acc, "updates": ups,
            "container": (msg.get("container-title") or [""])[0]}


def crossref_batch(http, dois: list[str], chunk: int = 50) -> dict[str, dict]:
    """{doi: parsed} via list calls with several `doi:` filters (OR), as ingest/crossref.py does."""
    out = {}
    mailto = os.environ.get("CROSSREF_MAILTO")
    for i in range(0, len(dois), chunk):
        part = dois[i:i + chunk]
        params = {"filter": ",".join(f"doi:{d}" for d in part), "rows": len(part),
                  "select": "DOI,updated-by,published-online,issued,accepted,container-title"}
        if mailto:
            params["mailto"] = mailto
        try:
            res = http.get(CROSSREF, params=params, expect_json=True)
        except HttpError as e:
            log.warning("crossref failed for %d dois: %s", len(part), str(e).split(":")[0])
            continue
        for w in (res.get("message") or {}).get("items", []):
            out[(w.get("DOI") or "").lower()] = parse_crossref_work(w)
    return out


CRITICISM = {"retraction", "withdrawal", "removal", "expression_of_concern", "partial_retraction"}


# ---- as-of features --------------------------------------------------------------------------------
def event_ages(sig: dict, v1: date, top_venues: set[str]) -> dict[str, list[int]]:
    """Every signal as ages (days since v1). Undated events are left out (counted separately)."""
    def ages(dates):
        return sorted(a for a in (age(d, v1) for d in dates) if a is not None)
    s2 = sig.get("s2") or {}
    hf = sig.get("hf") or {}
    cr = sig.get("crossref") or {}
    acc = []
    if cr.get("accepted") or cr.get("published"):
        acc = ages([cr.get("accepted") or cr.get("published")])
    return {
        "cites": ages(s2.get("cite_dates") or []),
        "influential": ages(s2.get("influential_dates") or []),
        "commentary": ages([c["date"] for c in sig.get("commentary") or [] if c["tier"] < 5]),
        "reuse": ages((hf.get("models") or []) + (hf.get("datasets") or [])),
        "accepted": acc[:1],
        "criticism": ages([u["date"] for u in cr.get("updates") or [] if u["type"] in CRITICISM]),
        "community": ages([c["date"] for c in sig.get("commentary") or [] if c["tier"] == 5]),
    }


def at_top_venue(sig: dict, group: str, top_venues: dict) -> bool:
    """O3: an OpenAlex or Semantic Scholar venue name in the field's fixed list (or 'all')."""
    names = set((top_venues.get("all") or []) + (top_venues.get(group) or []))
    seen = [l["name"] for l in (sig.get("openalex") or {}).get("venue_locations") or []]
    seen += (sig.get("s2") or {}).get("venues") or []
    seen.append((sig.get("crossref") or {}).get("container") or "")
    return any(n.strip().lower() in names for n in seen if n)
