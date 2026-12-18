"""Card bundles: the contract between the nightly job and the phone (implementation plan section 3).

`build_card` turns the V7 card stage's output (a parsed, checked card from `cards.parse` and
`cards.checks`) plus paper metadata and the pick into one card in the shape of
`schemas/card.schema.json`. `check_bundle` validates a bundle against the schema and checks what
JSON Schema can't express: word caps with their tolerance, citation spans, dates, unique ids.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from functools import lru_cache
from urllib.parse import quote

from jsonschema import Draft202012Validator

from .cards.checks import CAP_FIELD, _limit
from .cards.parse import as_card
from .config import ROOT

SCHEMA_VERSION = "1"
SCHEMA_FILE = ROOT / "schemas" / "card.schema.json"
SLIDE_FIELDS = {"idea": "IDEA", "how": "HOW", "result": "RESULT"}
CONCEPT_SLIDES = ("hook", "idea", "how", "result")
LIMITS_FIELD = "LIMITS"            # cards.claims.FIELD: sentences the claims check added (#38)


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def card_id(paper: dict) -> str:
    """Stable id from the paper's primary key: arXiv ID > DOI > OpenAlex ID."""
    if paper.get("arxiv_id"):
        key = "arxiv:" + re.sub(r"v\d+$", "", paper["arxiv_id"].strip())
    elif paper.get("doi"):
        key = "doi:" + normalise_doi(paper["doi"])
    elif paper.get("openalex_id"):
        key = "openalex:" + paper["openalex_id"].strip().rsplit("/", 1)[-1].upper()
    else:
        raise ValueError("a card needs an arXiv ID, a DOI or an OpenAlex ID")
    return "c1-" + hashlib.sha256(key.encode()).hexdigest()[:16]


def normalise_doi(doi: str) -> str:
    """'https://doi.org/10.1/ABC', 'doi:10.1/abc' and '10.1/abc' are one DOI."""
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", doi.strip(), flags=re.I).lower()


def concept_id(name: str, wikipedia_title: str | None) -> str:
    if wikipedia_title:
        return "wikipedia:" + wikipedia_title.strip().replace(" ", "_")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    # a name with no ASCII letters or digits (e.g. "π") still gets a stable id
    return "slug:" + (slug or "h-" + hashlib.sha256(name.strip().encode()).hexdigest()[:12])


def wikipedia_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + quote(title.strip().replace(" ", "_"))


# Document titles in the card call are labels for the writer (cards.documents); the phone shows
# the plain title: the paper's title, the outlet, or the Wikipedia article (attribution).
_TITLE = [(re.compile(r"^BACKGROUND: .* \(Wikipedia: (.+)\)$"), r"\1"),
          # the claims check's citations into a limitations section the card's documents don't hold
          # (#38): its own document, so start/end are offsets into that section, not the paper
          (re.compile(r"^PAPER LIMITATIONS SECTION: (.+)$"), r"\1 (limitations section)"),
          (re.compile(r"^EXPERT COMMENTARY \((.+)\)$"), r"\1"),
          (re.compile(r"^PAPER: (.+)$"), r"\1"),
          (re.compile(r"^PAPER METADATA$"), "Paper metadata")]


def doc_title(label: str) -> str:
    for rx, repl in _TITLE:
        if rx.match(label):
            return rx.sub(repl, label)
    return label


def _citations(cites: list[dict], kinds: list[str], doc_urls: list[str | None]) -> list[dict]:
    """Char-location citations in the card shape, without repeats (a text block's citations are
    given to every sentence it overlaps, so a sentence can collect the same passage twice)."""
    out, seen = [], set()
    for c in cites:
        if c.get("type", "char_location") != "char_location":
            raise ValueError(f"unexpected citation type {c.get('type')!r}")
        i = c["document_index"]
        key = (i, c["start_char_index"], c["end_char_index"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"doc_kind": kinds[i], "doc_title": doc_title(c.get("document_title") or ""),
                    "doc_url": doc_urls[i], "start": c["start_char_index"], "end": c["end_char_index"],
                    "cited_text": c["cited_text"]})
    return out


def _sentences(parsed: dict, field: str, kinds: list[str], doc_urls: list[str | None]) -> list[dict]:
    """A field's shipped sentences. The claims check's added sentences (field LIMITS, #38) carry
    their role (claims_note | limitation) so the phone can set them apart."""
    out = []
    for s in parsed["sentences"]:
        if s["field"] != field or s.get("deleted"):
            continue
        if s.get("verdict") not in ("supported", "partial"):
            # only passed cards are built: a sentence the checks didn't pass must never ship
            raise ValueError(f"{field} sentence has verdict {s.get('verdict')!r}; build only cards that passed")
        sent = {"text": s["text"].strip(), "citations": _citations(s["citations"], kinds, doc_urls),
                "support": s["verdict"]}
        if s.get("inherited"):
            sent["inherited"] = True
        if s.get("role"):
            sent["role"] = s["role"]
        out.append(sent)
    return out


def _key(name: str) -> str:
    return " ".join(name.lower().replace("-", " ").split())


def claims_record(claims: dict) -> dict:
    """The card's `claims` record from `cards.claims.decide()`'s result (#38). Counts and flags only."""
    return {"verdict": claims["verdict"], "downgrade": claims["downgrade"],
            "limitations_stated": claims["limitations_stated"], "limitations_shown": claims["limitations_shown"]} \
        | ({"unverified_claim": True} if claims.get("unverified_claim") else {})


def build_card(*, parsed: dict, kinds: list[str], doc_urls: list[str | None], paper: dict, pick: dict,
               evidence_level: str, concepts: list[dict], statuses: dict[str, str], stats: dict,
               rewritten: bool, gate_model: str, hook_model: str, prompt_version: str, created: date,
               retention_days: int = 90, figure: dict | None = None, key_statement: str | None = None,
               claims_note: str | None = None, claims: dict | None = None) -> dict:
    """One card from a checked V7 card.

    parsed: the card after the span check, the uncited rule and the trim (deleted sentences are
        left out). kinds / doc_urls: per document index, from `cards.documents.build`.
    paper: title, authors (list), venue, year, url and at least one of arxiv_id / doi / openalex_id.
    pick: group, subfield, type, lane, why_kind, why_reason, criticism, prior_score, topics,
        abstract_only, expert_coverage ([{outlet, url}]).
    concepts: [{name, wikipedia_title | None}] the background used; statuses: {name: full|reminder|skip}.
    claims: `cards.claims.decide()`'s result (#38): sets claims_note, the card's `claims` record and
        the ranking downgrade (prior score minus its penalty). Never build a card it says to drop.
        kinds / doc_urls must then come from `claims.extend_docs`.
    """
    if claims and claims["action"] not in ("keep", "downgrade"):
        raise ValueError(f"the claims check says {claims['action']}; don't build this card")
    shaped = as_card(parsed, {})                        # the V7 doors parsing (connects, questions)
    wiki = {_key(c["name"]): c.get("wikipedia_title") for c in concepts}
    status = {_key(k): v for k, v in statuses.items()}
    card_concepts, seen = [], set()
    for name, slide in parsed.get("explains", []):
        if slide not in CONCEPT_SLIDES:                 # the writer named a slide that doesn't exist
            continue
        cid = concept_id(name, wiki.get(_key(name)))
        if cid in seen:
            continue
        seen.add(cid)
        card_concepts.append({"id": cid, "name": name, "slide": slide,
                              "status_used": status.get(_key(name), "full")})
    authors = list(paper.get("authors") or [])
    p = {"title": paper["title"], "authors": authors[:3], "et_al": len(authors) > 3,
         "venue": paper.get("venue") or "", "year": paper.get("year"), "url": paper["url"]}
    for k in ("arxiv_id", "doi", "openalex_id"):
        if paper.get(k):
            p[k] = paper[k]
    slides = [{"kind": "hook", "headline": _sentences(parsed, "HEADLINE", kinds, doc_urls),
               "line": _sentences(parsed, "LINE", kinds, doc_urls)}]
    slides += [{"kind": k, "sentences": _sentences(parsed, f, kinds, doc_urls)} for k, f in SLIDE_FIELDS.items()]
    limits = _sentences(parsed, LIMITS_FIELD, kinds, doc_urls)     # the limits block (#38), own cap
    if limits:
        slides[3]["limits"] = limits
    prior = float(pick.get("prior_score") or 0.0)
    if claims:
        claims_note = claims["note"]
        if claims["downgrade"]:
            prior = round(prior - claims["penalty"], 3)   # rounded only here: 4.1 - 1.0 != 3.1 in floats
    slides.append({"kind": "doors", "connects": shaped["doors"]["connects_to"],
                   "questions": shaped["doors"]["open_questions"],
                   "source": {"text": shaped["doors"]["source"], "url": paper["url"],
                              "expert_coverage": list(pick.get("expert_coverage") or [])}})
    return {
        "schema_version": SCHEMA_VERSION, "id": card_id(paper), "paper": p,
        "group": pick["group"], "subfield": pick.get("subfield"), "type": pick.get("type", "paper"),
        "lane": pick["lane"], "why_picked": {"kind": pick["why_kind"], "reason": pick["why_reason"]},
        "evidence": {"level": evidence_level, "criticism": pick.get("criticism")},
        "claims_note": claims_note, "abstract_only": bool(pick.get("abstract_only")),
        "prior_score": prior,
        "created": created.isoformat(), "expires": (created + timedelta(days=retention_days)).isoformat(),
        "figure": figure, "key_statement": key_statement, "slides": slides, "concepts": card_concepts,
        "topics": list(pick.get("topics") or []),
        "checks": {"span_supported": int(stats.get("span_supported", 0)),
                   "span_partial": int(stats.get("span_partial", 0)),
                   "uncited_attached": int(stats.get("uncited_attached", 0)),
                   "uncited_deleted": int(stats.get("uncited_deleted", 0)),
                   "trimmed_slides": int(stats.get("trim_slides", 0)),
                   "rewritten": rewritten, "gate_model": gate_model, "hook_model": hook_model},
        "prompt_version": prompt_version,
    } | ({"claims": claims_record(claims)} if claims else {})


def make_bundle(cards: list[dict], run_date: date) -> dict:
    return {"schema_version": SCHEMA_VERSION, "run_date": run_date.isoformat(), "cards": cards}


def slide_words(card: dict) -> dict[str, int]:
    """Words per capped part, keyed like `cards.word_caps` (headline, line, idea, how, result)."""
    hook = card["slides"][0]
    words = {"headline": hook["headline"], "line": hook["line"]}
    words |= {s["kind"]: s["sentences"] for s in card["slides"][1:4]}
    return {k: len(" ".join(x["text"] for x in v).split()) for k, v in words.items()}


def _describe(e) -> str:
    """A schema error without the offending value: the nightly job logs these, and card text must
    never reach a log. Messages that name only keys are kept as they are."""
    where = "/".join(str(p) for p in e.absolute_path) or "(root)"
    if e.validator in ("required", "additionalProperties"):
        return f"{where}: {e.message}"
    return f"{where}: fails {e.validator} {json.dumps(e.validator_value, default=str)[:80]}"


def check_bundle(bundle: dict, caps: dict[str, int], tolerance: float, limits_cap: int | None = None) -> list[str]:
    """Everything wrong with a bundle; [] when it's fine to publish.

    caps / tolerance: `cards.word_caps` and `cards.cap_tolerance` from config. A slide may run to
    floor(cap × (1 + tolerance)) words, the same limit the trim uses.
    limits_cap: the limits block's own cap (`claims.limits_block_words`, #38; config when None).
    The block is filled to fit, so it gets no tolerance, and it never counts against the result."""
    if limits_cap is None:
        from .config import load
        limits_cap = load()["claims"]["limits_block_words"]
    errors = [_describe(e) for e in
              sorted(_validator().iter_errors(bundle), key=lambda e: list(map(str, e.absolute_path)))]
    if errors:                                          # the checks below assume the schema's shape
        return errors
    if set(caps) != set(CAP_FIELD):
        errors.append(f"word caps must cover {sorted(CAP_FIELD)}, got {sorted(caps)}")
    ids = set()
    for n, card in enumerate(bundle["cards"]):
        where = f"cards/{n} ({card['id']})"
        if card["id"] in ids:
            errors.append(f"{where}: duplicate id")
        ids.add(card["id"])
        for k, w in slide_words(card).items():
            if k in caps and w > _limit(caps[k], tolerance):
                errors.append(f"{where}: {k} has {w} words, over {_limit(caps[k], tolerance)} "
                              f"(cap {caps[k]} + {tolerance:.0%})")
        if any("limits" in sl for sl in card["slides"][1:3]):
            errors.append(f"{where}: a limits block is only allowed on the result slide")
        lw = len(" ".join(s["text"] for s in card["slides"][3].get("limits", [])).split())
        if lw > limits_cap:
            errors.append(f"{where}: limits block has {lw} words, over its cap {limits_cap}")
        if card["expires"] <= card["created"]:
            errors.append(f"{where}: expires is not after created")
        for slide in card["slides"][:4]:
            for part in ("headline", "line", "sentences", "limits"):
                for s in slide.get(part, []):
                    for c in s["citations"]:
                        if c["end"] <= c["start"]:
                            errors.append(f"{where}: {slide['kind']} citation span {c['start']}-{c['end']} is empty")
    return errors
