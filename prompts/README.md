# Prompts

Prompts are code: versioned files, changed only by PR, and every change runs the card eval
(see `CLAUDE.md`). Never edit a locked version in place; add a new version file.

| File | Status | Notes |
|---|---|---|
| `card_v4.txt` | Locked 2026-12-01 | `{READER_PROFILE}` is filled from `config/reader_profile.local.yaml` (falls back to the example with a warning) |
| `triage_v1.txt` | Draft (S4, #28) | Haiku triage. No reader profile: "interesting" is judged field-neutrally. Output schema in `backend/frontier_feed/triage.py`; its eval is the S4 report |

Planned: faithfulness-check prompt, card JSON output schema (with source-passage
references per claim, see `docs/architecture-brief.md` §8–9).
