"""arXiv firehose via OAI-PMH (arXivRaw), plus id lookups via the arXiv API.

Verified 2026-12-05 (info.arxiv.org/help/oa, help/api/tou):
- base https://oaipmh.arxiv.org/oai; sets cs, math, physics (all physics archives), eess.
- datestamps are the last metadata change; harvesting by submission date isn't supported, and the
  `arXiv` format's <created> is not the v1 date. arXivRaw carries every version's date, so a paper
  is new in the window when its v1 date falls inside it.
- at most one request every 3 s, one connection.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime

from ..http import Http
from ..models import Candidate, norm_arxiv

log = logging.getLogger(__name__)
OAI = "https://oaipmh.arxiv.org/oai"
API = "https://export.arxiv.org/api/query"
NS = {"oai": "http://www.openarchives.org/OAI/2.0/", "raw": "http://arxiv.org/OAI/arXivRaw/",
      "atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
MIN_INTERVAL = 3.1   # seconds between arXiv requests


def harvest(http: Http, sets: list[str], day_from: date, day_to: date, until: date | None = None,
            stamp_from: date | None = None):
    """New papers (v1 date in [day_from, day_to]) from each set. A datestamp is the record's
    *last* change, so a paper revised after the window carries a later stamp: datestamps are
    harvested from day_from up to `until` (default: today), and the v1 filter bounds the window.
    The nightly job harvests yesterday's stamps (stamp_from = until = yesterday) and keeps papers
    still at v1 whose v1 date is recent.
    Yields Candidates; the caller dedupes cross-listed papers."""
    until = until or date.today()
    for s in sets:
        params = {"verb": "ListRecords", "metadataPrefix": "arXivRaw", "set": s,
                  "from": (stamp_from or day_from).isoformat(), "until": until.isoformat()}
        pages = 0
        while True:
            xml = http.get(OAI, params=params)
            pages += 1
            records, token = parse_list_records(xml)
            for c in records:
                if c.published and day_from <= c.published <= day_to:
                    yield c
            if not token:
                break
            params = {"verb": "ListRecords", "resumptionToken": token}
        log.info("arxiv set %s: %d pages", s, pages)


def parse_list_records(xml: str) -> tuple[list[Candidate], str | None]:
    root = ET.fromstring(xml)
    err = root.find("oai:error", NS)
    if err is not None:
        if err.get("code") == "noRecordsMatch":
            return [], None
        raise RuntimeError(f"OAI error {err.get('code')}")
    out = []
    for rec in root.iterfind(".//oai:record", NS):
        header = rec.find("oai:header", NS)
        if header is not None and header.get("status") == "deleted":
            continue
        raw = rec.find(".//raw:arXivRaw", NS)
        if raw is not None:
            out.append(raw_to_candidate(raw))
    tok = root.find(".//oai:resumptionToken", NS)
    token = tok.text.strip() if tok is not None and tok.text and tok.text.strip() else None
    return out, token


def _text(el, path: str) -> str:
    x = el.find(path, NS)
    return re.sub(r"\s+", " ", x.text).strip() if x is not None and x.text else ""


def raw_to_candidate(raw) -> Candidate:
    v1, versions = None, 0
    for v in raw.iterfind("raw:version", NS):
        versions += 1
        if v.get("version") == "v1":
            d = _text(v, "raw:date")
            try:
                v1 = parsedate_to_datetime(d).date()
            except (TypeError, ValueError):
                v1 = None
    comments = _text(raw, "raw:comments")
    return Candidate(
        title=_text(raw, "raw:title"),
        source="arxiv",
        arxiv_id=norm_arxiv(_text(raw, "raw:id")),
        doi=_text(raw, "raw:doi") or None,
        abstract=_text(raw, "raw:abstract"),
        published=v1,
        categories=_text(raw, "raw:categories").split(),
        work_type="preprint",
        in_firehose=True,
        withdrawn=bool(re.search(r"\bwithdrawn\b", comments, re.I)),
        versions=max(1, versions),
    )


def lookup(http: Http, ids: list[str]) -> list[Candidate]:
    """Metadata for arXiv ids (papers linked from commentary), 100 per API call."""
    out = []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        xml = http.get(API, params={"id_list": ",".join(chunk), "max_results": len(chunk)})
        out.extend(parse_atom(xml))
    return out


def parse_atom(xml: str) -> list[Candidate]:
    root = ET.fromstring(xml)
    out = []
    for e in root.iterfind("atom:entry", NS):
        m = re.search(r"arxiv\.org/abs/(.+)$", _text(e, "atom:id"))
        if not m:
            continue
        pub = _text(e, "atom:published")
        prim = e.find("arxiv:primary_category", NS)
        cats = [prim.get("term")] if prim is not None else []
        cats += [c.get("term") for c in e.iterfind("atom:category", NS) if c.get("term") not in cats]
        out.append(Candidate(
            title=_text(e, "atom:title"), source="arxiv_lookup", arxiv_id=norm_arxiv(m.group(1)),
            doi=_text(e, "arxiv:doi") or None, abstract=_text(e, "atom:summary"),
            published=datetime.fromisoformat(pub.replace("Z", "+00:00")).date() if pub else None,
            categories=cats, work_type="preprint"))
    return out
