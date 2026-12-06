"""Stage 4: free filters (no model calls), and the community nomination rule.

Each filter returns a reason string or None; the run log counts items per reason.
Filters that need judgement (the interfaces rule when metadata can't decide, junk) stay with triage.
"""

from __future__ import annotations

from .models import TIER_COMMUNITY, Candidate


def free_filter_reason(c: Candidate, cfg: dict) -> str | None:
    scope = cfg["scope"]
    if c.is_retracted:
        return "retracted"
    if c.withdrawn:
        return "withdrawn"
    if not c.title.strip():
        return "no_title"
    pub = c.publisher.lower()
    if pub and any(b.lower() in pub for b in scope.get("publisher_blocklist") or []):
        return "publisher_blocklist"
    venue = c.venue.lower()
    if venue and any(b.lower() in venue for b in scope.get("venue_blocklist") or []):
        return "venue_blocklist"
    if c.categories:
        out = tuple(scope.get("arxiv_out_of_scope_primary") or [])
        in_scope = tuple(s + "." for s in scope["arxiv_sets"]) + _PHYSICS_ARCHIVES
        if c.categories[0].startswith(out) and not any(x.startswith(in_scope) for x in c.categories):
            return "out_of_scope_category"
    return None


def interfaces_candidate(c: Candidate, cfg: dict) -> bool:
    """Primary category outside scope but cross-listed in: triage must confirm the interfaces rule."""
    out = tuple(cfg["scope"].get("arxiv_out_of_scope_primary") or [])
    return bool(c.categories) and c.categories[0].startswith(out)


def signal_fresh(c: Candidate, seen, cfg: dict) -> bool:
    """A curation signal counts only for a paper that was recent when the item appeared
    (`link_max_age_days`); undated papers or items are given the benefit of the doubt."""
    if not c.published or not seen:
        return True
    return (seen - c.published).days <= cfg["signals"]["link_max_age_days"]


def nominated(c: Candidate, cfg: dict) -> bool:
    """Does the curated lane nominate this item? Tiers 1-4 nominate alone; community signals need
    `community_min_sources` distinct community sources (requirements §4: capped, can't nominate alone)."""
    if any(s.tier < TIER_COMMUNITY for s in c.signals):
        return True
    community = {s.source for s in c.signals if s.tier == TIER_COMMUNITY}
    return len(community) >= cfg["signals"]["community_min_sources"]


def lane(c: Candidate, cfg: dict) -> str | None:
    """curated | firehose | None (community-only and not in the harvest: held, counted)."""
    if nominated(c, cfg):
        return "curated"
    if c.in_firehose:
        return "firehose"
    return None


# Physics archives that sit outside the "physics." prefix in arXiv's category names.
_PHYSICS_ARCHIVES = ("astro-ph", "cond-mat", "gr-qc", "hep-", "math-ph", "nlin", "nucl-", "quant-ph",
                     "physics")
