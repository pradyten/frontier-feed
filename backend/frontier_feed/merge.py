"""Stage 2: merge duplicates on exact keys (arXiv ID, DOI, OpenAlex ID).

Union-find over keys, so A(arxiv+doi) and B(doi+openalex) and C(openalex) end up as one item even
though A and C share no key directly. Near-duplicates by embedding are M3 (spike S2).
"""

from __future__ import annotations

from .models import Candidate


def merge(cands: list[Candidate]) -> list[Candidate]:
    parent = list(range(len(cands)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, c in enumerate(cands):
        for k in c.keys():
            if k in owner:
                a, b = find(i), find(owner[k])
                if a != b:
                    parent[max(a, b)] = min(a, b)
            else:
                owner[k] = i

    groups: dict[int, list[Candidate]] = {}
    for i, c in enumerate(cands):
        groups.setdefault(find(i), []).append(c)
    return [_fold(g) for g in groups.values()]


def _fold(group: list[Candidate]) -> Candidate:
    """One candidate from a group: first non-empty value wins, preferring firehose metadata
    (full abstract, categories) over a commentary adapter's thin record."""
    group = sorted(group, key=lambda c: (not c.in_firehose, not c.abstract))
    base = group[0]
    out = Candidate(title=base.title, source=base.source)
    for c in group:
        for attr in ("title", "arxiv_id", "doi", "openalex_id", "abstract", "published", "venue",
                     "work_type", "publisher", "venue_type", "group"):
            if not getattr(out, attr) and getattr(c, attr):
                setattr(out, attr, getattr(c, attr))
        for attr in ("categories", "topics", "topic_ids", "topic_subfields"):
            if not getattr(out, attr) and getattr(c, attr):
                setattr(out, attr, list(getattr(c, attr)))
        out.in_firehose |= c.in_firehose
        out.is_retracted |= c.is_retracted
        out.withdrawn |= c.withdrawn
        out.signals.extend(c.signals)
    out.source = "+".join(sorted({c.source for c in group}))
    return out
