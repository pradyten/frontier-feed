"""arXiv firehose via OAI-PMH (arXivRaw), plus id lookups via the arXiv API.

Verified 2026-12-05 (info.arxiv.org/help/oa, help/api/tou):
- base https://oaipmh.arxiv.org/oai; sets cs, math, physics (all physics archives), eess.
- datestamps are the last metadata change; harvesting by submission date isn't supported, and the
  `arXiv` format's <created> is not the v1 date. arXivRaw carries every version's date, so a paper
  is new in the window when its v1 date falls inside it.
- at most one request every 3 s, one connection.

Re-checked 2026-12-17 (#78): the 3 s / one-connection rule (help/api/tou) covers OAI-PMH; the
resumptionToken "no longer counts total items in list, or cursor, and expires daily" (help/oa).
Neither page says anything about 503s or Retry-After; oaipmh.arxiv.org intermittently answers
ListRecords with 503 "first byte timeout" for some date ranges, so the nightly harvest is
resumable (`harvest_units`): one unit per (set, datestamp day), progress saved after every page.

Hardening after #78's review: a 200 whose body isn't XML (an HTML error page, a cut-off body)
counts as a failed run (`ParseError`), like a 503; a resumption token that keeps failing (or gets a
4xx) is dropped so the next run restarts that day instead of resending it until the unit is given up.
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime

from ..http import Http, HttpError, describe
from ..models import Candidate, norm_arxiv

log = logging.getLogger(__name__)
OAI = "https://oaipmh.arxiv.org/oai"
API = "https://export.arxiv.org/api/query"
NS = {"oai": "http://www.openarchives.org/OAI/2.0/", "raw": "http://arxiv.org/OAI/arXivRaw/",
      "atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
MIN_INTERVAL = 3.1   # seconds between arXiv requests (default; config arxiv_oai.min_interval_s)
TOKEN_MAX_FAILED_RUNS = 2   # default; config arxiv_oai.token_max_failed_runs
OAI_HOST = "oaipmh.arxiv.org"


class OaiError(RuntimeError):
    """An OAI-PMH <error> other than noRecordsMatch; `code` is the protocol's error code."""

    def __init__(self, code: str | None):
        super().__init__(f"OAI error {code}")
        self.code = code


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


class UnitStore:
    """Where a resumable harvest keeps its progress (see night.HarvestStore for the job bucket).
    progress: {"units": {"<set>/<day>": unit}}; records: the unit's candidates so far."""

    def load(self) -> dict: ...
    def save(self, progress: dict) -> None: ...
    def load_records(self, unit: str) -> list[Candidate]: ...
    def save_records(self, unit: str, records: list[Candidate]) -> None: ...


def new_unit() -> dict:
    return {"status": "pending", "token": None, "token_date": None, "pages": 0, "failed_runs": 0,
            "token_failed_runs": 0, "restarts": 0, "last_error": None}


def harvest_units(http: Http, sets: list[str], stamp_days: list[date], day_from: date, day_to: date,
                  store: UnitStore, today: date, stop_at: float | None = None,
                  clock=time.monotonic, token_max_failed_runs: int = TOKEN_MAX_FAILED_RUNS) -> dict:
    """Resumable harvest: one unit per (set, datestamp day), from=until=that day (OAI-PMH datestamps
    have day granularity, so a day is the smallest range). Papers whose v1 date is in
    [day_from, day_to] are kept, page by page, with the resumptionToken and the day it was issued.

    - A unit already done is not fetched again; a pending unit with a token continues from it.
    - A token issued on an earlier day is treated as expired (arXiv: tokens expire daily), and an
      OAI `badResumptionToken` restarts the unit too: the unit's partial records are dropped and
      its day is fetched from the start.
    - A unit whose request still fails after the per-host retries (or whose 200 isn't parseable
      XML) counts a failed run and stays pending; the harvest moves on to the next unit (one bad
      page no longer stops the others).
    - A failed run that used a resumption token counts against the token too: after a 4xx, or
      after `token_max_failed_runs` failing runs in a row on tokens, the token is dropped and the
      next run restarts the unit's day (its partial records stay until a page replaces them).
    - Nothing new starts after `stop_at` (time.monotonic()), and retries don't sleep past it.

    Returns the progress dict; the caller decides when a still-pending unit is given up."""
    progress = store.load() or {}
    units = progress.setdefault("units", {})
    for s in sets:
        for d in stamp_days:
            uid = f"{s}/{d.isoformat()}"
            u = units.setdefault(uid, new_unit())
            if u["status"] != "pending":
                continue
            if stop_at is not None and clock() >= stop_at:
                return progress
            _run_unit(http, s, d, uid, u, day_from, day_to, store, progress, today, stop_at, clock,
                      token_max_failed_runs)
    return progress


def _run_unit(http, s, d, uid, u, day_from, day_to, store, progress, today, stop_at, clock,
              token_max_failed_runs: int = TOKEN_MAX_FAILED_RUNS) -> None:
    fresh = {"verb": "ListRecords", "metadataPrefix": "arXivRaw", "set": s,
             "from": d.isoformat(), "until": d.isoformat()}
    if u["token"] and u["token_date"] == today.isoformat():
        records, params = store.load_records(uid), {"verb": "ListRecords", "resumptionToken": u["token"]}
    else:
        if u["token"]:                       # issued on an earlier day: expired (help/oa)
            u["restarts"] += 1
        records, params, u["token"] = [], fresh, None
    restarted = False
    try:
        while True:
            xml = http.get(OAI, params=params, give_up_at=stop_at)
            try:
                page, token = parse_list_records(xml)
            except OaiError as e:
                if e.code == "badResumptionToken" and "resumptionToken" in params and not restarted:
                    restarted, records, params, u["token"] = True, [], fresh, None
                    u["restarts"] += 1
                    continue
                raise
            records.extend(c for c in page if c.published and day_from <= c.published <= day_to)
            u["pages"] += 1
            u["token_failed_runs"] = 0
            if token:
                u["token"], u["token_date"] = token, today.isoformat()
                params = {"verb": "ListRecords", "resumptionToken": token}
            else:
                u.update(status="done", token=None, token_date=None)
            store.save_records(uid, records)      # records first: progress never points past them
            store.save(progress)
            if not token:
                return
            if stop_at is not None and clock() >= stop_at:
                return                             # budget spent mid-unit: resume from the token
    except (HttpError, OaiError, ET.ParseError) as e:
        u["failed_runs"] += 1
        u["last_error"] = error_name(e)
        if "resumptionToken" in params:
            u["token_failed_runs"] = u.get("token_failed_runs", 0) + 1
            client_error = isinstance(e, HttpError) and e.status is not None and 400 <= e.status < 500 \
                and e.status != 429
            if client_error or u["token_failed_runs"] >= token_max_failed_runs:
                # a token the server keeps refusing: restart the day next run, don't resend it
                u.update(token=None, token_date=None, token_failed_runs=0)
                u["restarts"] += 1
        store.save(progress)
        log.info("arxiv unit %s: %s (failed runs %d)", uid, u["last_error"], u["failed_runs"])


def error_name(e: BaseException) -> str:
    """A unit's error as it may be logged: never a message (a ParseError's could quote the body)."""
    if isinstance(e, HttpError):
        return describe(e)
    if isinstance(e, OaiError):
        return f"OaiError:{e.code}"
    return type(e).__name__


def parse_list_records(xml: str) -> tuple[list[Candidate], str | None]:
    root = ET.fromstring(xml)
    err = root.find("oai:error", NS)
    if err is not None:
        if err.get("code") == "noRecordsMatch":
            return [], None
        raise OaiError(err.get("code"))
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
