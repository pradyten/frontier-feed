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


def signals(http, cfg: dict, day_from: date, day_to: date) -> tuple[list, Counter]:
    """[((kind, id), Signal)] from the feeds and community sources in the window."""
    stats: Counter = Counter()
    items = feeds.collect(http, cfg["sources"], day_from, day_to)
    stats.update(Counter(f"feed_items:{i.source}" for i in items))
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
