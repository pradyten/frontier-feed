"""Data model shared by every pipeline stage.

A Candidate is one paper as seen by one source. Stage 2 (merge) folds candidates that share an
exact key (arXiv ID, DOI, OpenAlex ID) into one, keeping every source's signals.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

# Signal tiers from requirements §4. Lower number = stronger curation.
TIER_COMMENTARY = 1
TIER_EDITOR_PICK = 2
TIER_AWARD = 3
TIER_BLOG = 4
TIER_COMMUNITY = 5
TIER_NAMES = {
    TIER_COMMENTARY: "commentary",
    TIER_EDITOR_PICK: "editor_pick",
    TIER_AWARD: "award",
    TIER_BLOG: "blog",
    TIER_COMMUNITY: "community",
}


@dataclass
class Signal:
    """One curation signal pointing at a paper (an article, a pick, a post, an upvote list)."""
    tier: int
    source: str          # adapter name, e.g. "quanta", "hn"; one outlet counts once
    url: str = ""
    seen: date | None = None
    weight: float = 1.0  # e.g. HN points or HF upvotes, before capping


@dataclass
class Candidate:
    title: str
    source: str                          # adapter that produced it
    arxiv_id: str | None = None
    doi: str | None = None
    openalex_id: str | None = None
    abstract: str = ""
    published: date | None = None        # v1 submission date (arXiv) or publication date
    venue: str = ""
    categories: list[str] = field(default_factory=list)   # arXiv categories, primary first
    topics: list[str] = field(default_factory=list)       # OpenAlex field / subfield names
    # OpenAlex topics (#54): ids like "T10653" and their subfield ids like "1702", primary first
    topic_ids: list[str] = field(default_factory=list)
    topic_subfields: list[str] = field(default_factory=list)
    venue_type: str = ""                 # OpenAlex source type: journal, repository ...
    versions: int = 1                    # arXiv versions (a nightly harvest keeps v1-only papers)
    group: str = ""                      # focus-field group from metadata (groups.py), "" = none
    work_type: str = ""                  # article, review, preprint ...
    in_firehose: bool = False            # came from the arXiv / journal harvest
    signals: list[Signal] = field(default_factory=list)
    is_retracted: bool = False
    withdrawn: bool = False
    publisher: str = ""

    def keys(self) -> list[str]:
        out = []
        if self.arxiv_id:
            out.append("arxiv:" + norm_arxiv(self.arxiv_id))
        if self.doi:
            out.append("doi:" + norm_doi(self.doi))
        if self.openalex_id:
            out.append("openalex:" + self.openalex_id.rsplit("/", 1)[-1].upper())
        return out

    @property
    def key(self) -> str:
        ks = self.keys()
        return ks[0] if ks else "title:" + re.sub(r"\W+", " ", self.title.lower()).strip()


_ARXIV_VERSION = re.compile(r"v\d+$")


def norm_arxiv(s: str) -> str:
    s = s.strip()
    s = re.sub(r"^(arxiv:|https?://(export\.)?arxiv\.org/(abs|pdf|html)/)", "", s, flags=re.I)
    s = s.removesuffix(".pdf")
    return _ARXIV_VERSION.sub("", s)


def norm_doi(s: str) -> str:
    s = s.strip()
    s = re.sub(r"^(doi:|https?://(dx\.)?doi\.org/)", "", s, flags=re.I)
    return s.lower()
