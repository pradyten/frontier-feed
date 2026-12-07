"""Evidence level, set in code from metadata (DECISIONS 2026-12-05): the model never writes it.

T2 (#19): the model-written evidence sentence caused 8 of 18 first-attempt failures.
"""

from __future__ import annotations

PEER_REVIEWED, PREPRINT = "peer-reviewed", "preprint"


def evidence_level(meta: dict) -> str:
    """peer-reviewed when the metadata names a journal publication (arXiv journal_ref, a journal
    DOI, or an OpenAlex journal source); otherwise preprint. Contested/disputed come later from
    the criticism signals (requirements §5), not from here."""
    if (meta.get("journal_ref") or "").strip():
        return PEER_REVIEWED
    doi = (meta.get("doi") or "").lower()
    if doi and not doi.startswith("10.48550/"):        # 10.48550 = arXiv's own DOIs
        return PEER_REVIEWED
    if meta.get("venue_type") == "journal":
        return PEER_REVIEWED
    return PREPRINT
