# Prompts

Prompts are code: versioned files, changed only by PR, and every change runs the card eval
(see `CLAUDE.md`). Never edit a locked version in place; add a new version file.

| File | Status | Notes |
|---|---|---|
| `card_v4.txt` | Locked 2026-12-01; replaced by v7 (2026-12-06) | `{READER_PROFILE}` is filled from `config/reader_profile.local.yaml` (falls back to the example with a warning) |
| `card_v7.txt` | **Locked 2026-12-06** (#24, #45) | v5 principles without the evidence-level sentence (set in code), concept background, concept statuses (`{CONCEPT_STATUS}`), per-field summary (`{FIELD_SUMMARY}`), Citations documents, labelled-line output with `EXPLAINS`. Checks and gate prompts live in `backend/frontier_feed/cards/checks.py`; eval `eval/v7_eval.py` |
| `claims_v1.txt` | Draft (#38) | Claims vs evidence and stated limitations, per card. Structured output; schema and quote locating in `backend/frontier_feed/cards/claims.py`; its eval is `eval/claims_eval.py` (#38) |
| `triage_v1.txt` | Draft (S4, #28) | Haiku triage. No reader profile: "interesting" is judged field-neutrally. Output schema in `backend/frontier_feed/triage.py`; its eval is the S4 report |

The faithfulness-check, uncited-rule and gate prompts are in `backend/frontier_feed/cards/checks.py`; changing them runs the card eval too.
