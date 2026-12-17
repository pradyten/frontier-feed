"""The curated lane in the night (requirements §4, §8 steps 1 and 3; #55).

Expert commentary, editor picks and expert blogs (`sources` in config) and the community sources
(HF Daily Papers, Hacker News) become Signals on the papers they link to. Links come from the item
(S4's rule); unlinked items are counted, with no LLM fallback (#55: no budget). Linked papers the
firehose doesn't hold are looked up (arXiv API, OpenAlex by DOI) and get their group from metadata
like any other paper. A signal only counts for a paper that was recent when the item appeared
(`signals.link_max_age_days`).

Moved from spikes/s4_selection.py (cmd_ingest), where it was measured on the S4 week.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date

from . import filters
from .ingest import arxiv, community, crossref, feeds
from .models import Candidate, norm_doi

log = logging.getLogger(__name__)


def signals(http, cfg: dict, day_from: date, day_to: date, oa=None) -> tuple[list, Counter]:
    """[((kind, id), Signal)] from the feeds and community sources in the window."""
    stats: Counter = Counter()
    items = feeds.collect(http, cfg["sources"], day_from, day_to, stats, defaults=cfg["curated"], oa=oa)
    stats["feed_items_unlinked"] = sum(1 for i in items if not i.refs)
    refs = [(r, feeds.to_signal(i)) for i in items for r in i.refs]
    cc = cfg["community"]
    refs += community.hf_daily(http, day_from, day_to)
    refs += community.hn_stories(http, day_from, day_to, cc["hn_domains"], cc["hn_min_points"])
    for _, s in refs:
        stats[f"signals:{s.source}"] += 1
    return refs, stats


def attach(cands: list[Candidate], refs: list, cfg: dict, http, oa) -> tuple[list[Candidate], Counter]:
    """Attach signals to the candidates they link to, looking up papers the list lacks.
    Returns the candidates (lookups appended) and counts."""
    stats: Counter = Counter()
    index = {k: c for c in cands for k in c.keys()}
    missing_arxiv, missing_doi = set(), set()
    for (kind, ident), _ in refs:
        if f"{kind}:{ident}" not in index:
            (missing_arxiv if kind == "arxiv" else missing_doi).add(ident)
    looked: list[Candidate] = []
    if missing_arxiv:
        try:
            looked += arxiv.lookup(http, sorted(missing_arxiv))
        except Exception as e:                                  # noqa: BLE001 - a source never fails the run
            stats[f"lookup_failed:arxiv:{type(e).__name__}"] += 1
    for doi in sorted(missing_doi):
        c = oa.by_doi(doi)
        if c:
            c.doi = c.doi or doi
            looked.append(c)
    if looked:
        topics = oa.topics_for_arxiv([c.arxiv_id for c in looked if c.arxiv_id and not c.topic_ids])
        for c in looked:
            t = topics.get(c.arxiv_id) if c.arxiv_id else None
            if t:
                c.topic_ids, c.topic_subfields = list(t[0]), list(t[1])
            for k in c.keys():
                index.setdefault(k, c)
    stats["looked_up"] = len(looked)
    for (kind, ident), sig in refs:
        c = index.get(f"{kind}:{ident}")
        if c is None:
            stats["unresolved"] += 1
        elif not filters.signal_fresh(c, sig.seen, cfg):
            stats["linked_old"] += 1
        elif not any(s.source == sig.source and s.url == sig.url for s in c.signals):
            c.signals.append(sig)
            stats["attached"] += 1
    # Retractions for papers that didn't come from an OpenAlex list (lists drop retracted works)
    dois = sorted({norm_doi(c.doi) for c in looked if c.doi and not c.doi.lower().startswith("10.48550/")})
    bad = crossref.retracted(http, dois) if dois else set()
    for c in looked:
        if c.doi and norm_doi(c.doi) in bad:
            c.is_retracted = True
    stats["retracted"] = sum(c.is_retracted for c in looked)
    return cands + looked, stats


# ---- silent sources (found by the first Dev run: two sources gave nothing, unnoticed) -------
HEALTH_KEY = "curated/source_health.json"
SILENT = "Curated source silent"


def _silent_tonight(name: str, stats: Counter) -> tuple[bool, list[str]]:
    """Whether a source gave nothing usable tonight, and the error tags seen. Silent: no items, or
    items of which none linked a paper while fetches failed (article pages refused). A source
    that answered with items that simply link no paper (Quanta, Spectrum often) isn't silent."""
    items = stats.get(f"feed_items:{name}", 0)
    linked = stats.get(f"feed_linked:{name}", 0)
    errs = sorted(k.split(":", 2)[2] for k in stats
                  if k.startswith((f"source_error:{name}:", f"page_fetch_failed:{name}:")))
    return (items == 0 or (linked == 0 and bool(errs))), errs


def source_health(storage, cfg: dict, night: str, stats: Counter, alert=None, clear=None) -> list[str]:
    """Count, per enabled curated source, the nights in a row it gave nothing usable, and alert
    once a source reaches its limit (`zero_alert_nights` on the source, else
    `curated.zero_alert_nights`). A source that gives items again has its alert closed (only if
    its streak had reached the limit, so no alert was open otherwise). Counted once per night, so
    a stage that runs ingestion twice doesn't double-count; but a night first counted silent
    becomes healthy if a later run that night gets items. A source not measured tonight (the
    curated lane failed, or no `feed_items:<name>` count) isn't counted either way. Returns the
    titles of the alerts opened or kept open."""
    from . import alerts
    alert = alert or alerts.open_issue
    clear = clear or alerts.close_issues
    state, etag = storage.get_json("job", HEALTH_KEY)
    state = state or {}
    default = int(cfg["curated"]["zero_alert_nights"])
    lane_failed = any(k.startswith("curated_failed:") for k in stats)
    titles = []
    for spec in feeds.enabled(cfg["sources"]):
        name = spec["name"]
        row = state.setdefault(name, {"zero_nights": 0, "last_night": None, "last_items_night": None})
        if lane_failed or f"feed_items:{name}" not in stats:
            continue                             # not measured tonight: neither silent nor healthy
        silent, errs = _silent_tonight(name, stats)
        title = f"{SILENT}: {name}"
        limit = int(spec.get("zero_alert_nights", default))
        counted_silent = row["last_night"] == night and row["last_items_night"] != night
        if row["last_night"] != night or (counted_silent and not silent):
            prev = row["zero_nights"]
            row["last_night"] = night
            if silent:
                row["zero_nights"] += 1
            else:
                # healthy tonight (a night counted silent earlier tonight is taken back)
                row["zero_nights"] = 0
                row["last_items_night"] = night
                if prev >= limit:
                    clear(title, f"Night {night}: {name} gave items again.")
        if silent and row["zero_nights"] >= limit:
            why = ("errors tonight: " + ", ".join(errs)) if errs else "no errors: the source answered with no items"
            alert(title, f"Night {night}: curated source `{name}` has given no usable items for "
                         f"{row['zero_nights']} nights in a row (limit {limit}; last items: "
                         f"{row['last_items_night'] or 'never recorded'}). Last night's {why}. "
                         "Blocked from GitHub's runners, a changed page, or a source that stopped "
                         "publishing: check the source, then fix or disable it in config/pipeline.yaml.",
                  labels=("bug",))
            titles.append(title)
    for gone in set(state) - {s["name"] for s in feeds.enabled(cfg["sources"])}:
        state.pop(gone)                          # removed or disabled sources stop counting
    storage.put_json("job", HEALTH_KEY, state, **({"if_match": etag} if etag else {"if_none_match": True}))
    return titles
