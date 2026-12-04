# Prompts

Prompts are code: versioned files, changed only by PR, and every change runs the card eval
(see `CLAUDE.md`). Never edit a locked version in place; add a new version file.

| File | Status | Notes |
|---|---|---|
| `card_v6.txt` | Draft 2026-12-03, locks after eval | Replaces v4. v5 plus two example cards (pilot cards 4 and 5). Same `{READER_PROFILE}` placeholder |
| `card_v5.txt` | Intermediate, never locked | Kept for eval comparison |
| `card_v4.txt` | Superseded 2026-12-03 | `{READER_PROFILE}` is filled from `config/reader_profile.local.yaml` (falls back to the example with a warning) |

Planned: triage prompt, faithfulness-check prompt, card JSON output schema (with source-passage
references per claim, see `docs/architecture-brief.md` §8–9).
