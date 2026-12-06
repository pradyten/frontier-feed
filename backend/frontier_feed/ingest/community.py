"""Community signals (tier 5): Hugging Face Daily Papers and Hacker News.

Checked 2026-12-05: huggingface.co/api/daily_papers?date=YYYY-MM-DD works for past dates (empty at
weekends; listing date can trail the paper's date). HN Algolia search_by_date with
restrictSearchableAttributes=url and created_at_i numeric filters; hitsPerPage up to 1000.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone

from ..http import Http, HttpError
from ..models import TIER_COMMUNITY, Signal
from .feeds import extract_refs

log = logging.getLogger(__name__)
HF = "https://huggingface.co/api/daily_papers"
HN = "https://hn.algolia.com/api/v1/search_by_date"


def hf_daily(http: Http, day_from: date, day_to: date) -> list[tuple[tuple[str, str], Signal]]:
    out = []
    d = day_from
    while d <= day_to:
        try:
            items = http.get(HF, params={"date": d.isoformat()}, expect_json=True)
        except HttpError as e:
            log.warning("hf %s failed: %s", d, e)
            items = []
        for it in items or []:
            pid = (it.get("paper") or {}).get("id")
            if pid:
                up = (it.get("paper") or {}).get("upvotes") or 0
                out.append((("arxiv", pid), Signal(TIER_COMMUNITY, "hf", f"https://huggingface.co/papers/{pid}",
                                                   d, float(up))))
        d += timedelta(days=1)
    return out


def hn_stories(http: Http, day_from: date, day_to: date, domains: list[str],
               min_points: int) -> list[tuple[tuple[str, str], Signal]]:
    lo = int(datetime.combine(day_from, time(0), timezone.utc).timestamp())
    hi = int(datetime.combine(day_to + timedelta(days=1), time(0), timezone.utc).timestamp())
    out = []
    for dom in domains:
        try:
            res = http.get(HN, params={"tags": "story", "query": dom, "restrictSearchableAttributes": "url",
                                       "numericFilters": f"created_at_i>={lo},created_at_i<{hi}",
                                       "hitsPerPage": 1000}, expect_json=True)
        except HttpError as e:
            log.warning("hn %s failed: %s", dom, e)
            continue
        for h in res.get("hits", []):
            if (h.get("points") or 0) < min_points or not h.get("url"):
                continue
            refs = extract_refs(f'<a href="{h["url"]}"></a>', [])
            seen = datetime.fromtimestamp(h["created_at_i"], timezone.utc).date()
            for r in refs[:1]:
                out.append((r, Signal(TIER_COMMUNITY, "hn",
                                      f"https://news.ycombinator.com/item?id={h['objectID']}",
                                      seen, float(h.get("points") or 0))))
    return out
