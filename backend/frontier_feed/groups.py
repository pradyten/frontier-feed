"""Focus-field groups from metadata (plan section 13; DECISIONS 2026-12-06 focus fields).

A paper's group comes from its arXiv categories and OpenAlex topics, never from a model
(requirements section 7). Papers that match no active group belong to a paused field and are dropped
here, before any LLM call. When several groups match, `fields.precedence` picks the more specific one.

Each group in `fields.active` matches when its first condition holds, any of:
- `arxiv`: one of the paper's arXiv categories (exact match, cross-lists included);
- `primary_subfields` / `primary_topics`: the OpenAlex primary topic's subfield / the primary topic;
- `any_topic_subfields`: any of the paper's OpenAlex topics is in one of these subfields;
and, if `with` is set, the paper also has one of `with.arxiv`'s categories or a topic in one of
`with.topic_subfields` (pharma and health: a health signal together with an AI signal).
"""

from __future__ import annotations

from datetime import date

from .models import Candidate


def active(cfg: dict) -> dict[str, dict]:
    return cfg["fields"]["active"]


def _first(g: dict, c: Candidate) -> bool:
    cats = set(c.categories)
    if cats & set(g.get("arxiv") or []):
        return True
    if c.topic_ids:
        if c.topic_subfields[0] in set(g.get("primary_subfields") or []):
            return True
        if c.topic_ids[0] in set(g.get("primary_topics") or []):
            return True
    return bool(set(c.topic_subfields) & set(g.get("any_topic_subfields") or []))


def _with(g: dict, c: Candidate) -> bool:
    w = g.get("with")
    if not w:
        return True
    return bool(set(c.categories) & set(w.get("arxiv") or [])
                or set(c.topic_subfields) & set(w.get("topic_subfields") or []))


def matches(c: Candidate, cfg: dict) -> list[str]:
    """Every active group the paper matches, in precedence order."""
    groups = active(cfg)
    return [name for name in cfg["fields"]["precedence"]
            if name in groups and _first(groups[name], c) and _with(groups[name], c)]


def assign(c: Candidate, cfg: dict) -> str | None:
    """The paper's group, or None (a paused field: drop it)."""
    m = matches(c, cfg)
    return m[0] if m else None


def scope_check(group: str, cfg: dict) -> str | None:
    """The scope the junk filter checks for this group (metadata can't), or None."""
    return (active(cfg).get(group) or {}).get("scope_check")


def name(group: str, cfg: dict) -> str:
    return (active(cfg).get(group) or {}).get("name", group)


# ---- OpenAlex queries (journal lane and preprint servers) ---------------------------------------
def _or(xs) -> str:
    return "|".join(str(x) for x in xs)


def journal_filters(cfg: dict, day_from: date, day_to: date, by: str = "publication") -> dict[str, str]:
    """One OpenAlex /works filter per active group for the journal lane (journal articles whose
    primary topic is the group's; groups with `journals: false` have none), each group's
    `journal_also` filters (key "<group>:<name>"), plus "preprints" for
    medRxiv and bioRxiv when a group asks (#50). `by` = "publication" (publication_date) or
    "created" (when OpenAlex added the work: the nightly window, since journals publish with a
    lag)."""
    when = (f"from_{by}_date:{day_from},to_{by}_date:{day_to}")
    journal = f"{when},type:article,primary_location.source.type:journal"
    out = {}
    for gname, g in active(cfg).items():
        if g.get("journals", True) is False:
            continue        # no journal lane (AI and ML, PR #66): arXiv and the curated lane only
        parts = []
        if g.get("primary_subfields"):
            parts.append(f"primary_topic.subfield.id:{_or(g['primary_subfields'])}")
        if g.get("primary_topics"):
            parts.append(f"primary_topic.id:{_or(g['primary_topics'])}")
        if g.get("any_topic_subfields"):
            # journal lane: the health subfield must be the primary topic's (plan section 13)
            parts.append(f"primary_topic.subfield.id:{_or(g['any_topic_subfields'])}")
        for p in parts:
            f = f"{journal},{p}"
            if (g.get("with") or {}).get("topic_subfields"):
                f += f",topics.subfield.id:{_or(g['with']['topic_subfields'])}"
            out[gname if len(parts) == 1 else f"{gname}:{p.split(':')[0]}"] = f
        for xname, x in (g.get("journal_also") or {}).items():
            # an extra filter, e.g. pharma and health's AI-primary articles with a health topic
            # (DECISIONS 2026-12-16); assign() puts them in the group like any other match
            out[f"{gname}:{xname}"] = (f"{journal},primary_topic.subfield.id:{_or(x['primary_subfields'])}"
                                       f",topics.subfield.id:{_or(x['topic_subfields'])}")
    pre = [(n, g) for n, g in active(cfg).items() if g.get("preprints")]
    if pre and cfg["fields"].get("preprint_sources"):
        srcs = _or(cfg["fields"]["preprint_sources"])
        for gname, g in pre:
            subs = g.get("any_topic_subfields") or g.get("primary_subfields") or []
            f = f"{when},primary_location.source.id:{srcs},topics.subfield.id:{_or(subs)}"
            if (g.get("with") or {}).get("topic_subfields"):
                f += f",topics.subfield.id:{_or(g['with']['topic_subfields'])}"
            out["preprints" if len(pre) == 1 else f"preprints:{gname}"] = f
    return out
