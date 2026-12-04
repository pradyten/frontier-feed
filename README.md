# frontier-feed

A personal, Instagram-style swipe feed of vetted, genuinely interesting research papers across
tech, physics and maths, for an Android phone.

- One paper per screen; swipe up for the next, sideways for depth (idea → how it works → what it
  shows → where it leads).
- Frontier papers, still-relevant classics and reviews, rotating across fields so the feed never
  narrows.
- Vetted by expert coverage, citation signals and an LLM triage; every card is checked against its
  paper before it ships.
- One tap hands a paper to Claude for a deep dive.

Status: planning done, building. See `docs/requirements.md`, `docs/architecture-brief.md` and
`docs/DECISIONS.md`.

Stack: Kotlin + Jetpack Compose (Android), Python + Postgres/pgvector (backend), Claude Haiku and
Sonnet (triage and cards), local embeddings.

Licence: MIT.
