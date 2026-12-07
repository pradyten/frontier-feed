"""The card call's input: separate Citations documents (T2, #19), so every citation's
document_index says paper / metadata / commentary / background."""

from __future__ import annotations


def _doc(title: str, text: str) -> dict:
    return {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": text},
            "title": title, "citations": {"enabled": True}}


def build(meta: dict, key_text: str, commentary: tuple[str, str] | None,
          background: list[dict]) -> tuple[list[dict], list[str]]:
    """Documents and the kind of each, in order.

    meta: title, authors, published, journal_ref, abstract.
    key_text: the paper's key sections (extract.key_sections).
    commentary: (outlet, text) or None.
    background: [{"concept", "source": {"title", "text"} | None}] (concept background, T1).
    """
    paper = (f"ABSTRACT\n{meta['abstract']}\n\n" if meta.get("abstract") else "") + key_text
    metadata = (f"Title: {meta.get('title') or '(see the paper)'}\n"
                f"Authors: {meta.get('authors') or '-'}\n"
                f"First posted: {meta.get('published') or '-'}\n"
                f"Journal reference: {meta.get('journal_ref') or 'none listed'}")
    docs = [_doc(f"PAPER: {meta.get('title') or ''}".strip(), paper), _doc("PAPER METADATA", metadata)]
    kinds = ["paper", "metadata"]
    if commentary and commentary[1]:
        docs.append(_doc(f"EXPERT COMMENTARY ({commentary[0]})", commentary[1]))
        kinds.append("commentary")
    for b in background:
        if b.get("source"):
            docs.append(_doc(f"BACKGROUND: {b['concept']} (Wikipedia: {b['source']['title']})",
                             b["source"]["text"]))
            kinds.append("background")
    return docs, kinds


def system_prompt(template: str, profile: str, field_summary: str, concept_status: str) -> str:
    return (template.replace("{READER_PROFILE}", profile)
            .replace("{FIELD_SUMMARY}", field_summary)
            .replace("{CONCEPT_STATUS}", concept_status))


def card_params(model: str, max_tokens: int, effort: str, system: str, docs: list,
                extra_turns: list | None = None) -> dict:
    content = docs + [{"type": "text", "text": "Write the card for this paper."}]
    return {"model": model, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": content}] + (extra_turns or []),
            "output_config": {"effort": effort}}
