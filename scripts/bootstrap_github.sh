#!/usr/bin/env bash
# One-time GitHub setup: labels, milestones, initial issues.
# Needs the GitHub CLI signed in (gh auth login). Safe to re-run: labels are upserted,
# existing milestones are skipped; issues are created only if missing by title.
set -euo pipefail
REPO="${REPO:-pradyten/frontier-feed}"

label() { gh label create "$1" --repo "$REPO" --color "$2" --description "$3" --force; }
label from-product   "5536E6" "Work decided in the product channel"
label needs-decision "E0482B" "Blocked on a product decision"
label bug            "B0245A" "Something is broken"
label eval           "0F9B6E" "Card quality / prompt evaluation"
label spike          "D98E04" "Short experiment to settle a technical choice"

milestone() {
  if ! gh api "repos/$REPO/milestones?state=all" --jq '.[].title' | grep -qxF "$1"; then
    gh api "repos/$REPO/milestones" -f title="$1" -f description="$2" >/dev/null
    echo "milestone: $1"
  fi
}
milestone "M0 Card check"           "Run the locked v4 prompt through Sonnet; confirm or flag"
milestone "M1 Pipeline + bare feed" "Ingestion to cards to API, plus a minimal Android feed"
milestone "M2 Full app"             "Carousel, Saved, Explore, offline cache, prefetch"
milestone "M3 Ranking"              "Affinity model, rotation, exploration, decay"
milestone "M4 Polish"               "Gestures, figures, maths rendering, faithfulness edge cases"

issue() { # title milestone labels body
  if ! gh issue list --repo "$REPO" --state all --search "in:title \"$1\"" --json title --jq '.[].title' | grep -qxF "$1"; then
    gh issue create --repo "$REPO" --title "$1" --milestone "$2" --label "$3" --body "$4"
  fi
}

issue "M0: Run the Sonnet card check (spike S0)" "M0 Card check" "from-product,eval" \
"Run \`eval/cards_eval.py\` (see its header) on the 15-paper set with the locked \`prompts/card_v4.txt\` and Sonnet 5.5.

- Needs \`config/reader_profile.local.yaml\` (owner provides it; gitignored).
- p11 (Nature) and p12 (bioRxiv) may block scripts; if skipped, download the PDF manually and use \`file:<path>\`.
- Report: how many cards parsed, any failures, and \`eval/out/cards.html\` for the owner to skim. Do not commit outputs.
- p13-p15 were carded in the pilot; note any obvious differences.

Done when the owner has skimmed the cards and the product channel confirms or revises the prompt."

issue "Spike S1: text extraction path" "M1 Pipeline + bare feed" "from-product,spike" \
"See \`docs/architecture-brief.md\` (Spikes, component 6). Compare arXiv HTML, arXiv LaTeX source and 2-3 PDF parsers on ~20 papers across fields (include maths-heavy papers and journal PDFs). Criteria: equations preserved as LaTeX, section boundaries, figure captions, CPU time on a small VPS, licence. Read PaperScroll (MIT) first. Write findings into \`docs/implementation-plan.md\`."

issue "Spike S2: local embedding model" "M1 Pipeline + bare feed" "from-product,spike" \
"See \`docs/architecture-brief.md\` (Spikes, component 11). Test 2-3 small models on near-duplicate detection (preprint vs journal version) and related-paper retrieval. Criteria: accuracy, CPU speed, memory."

issue "Spike S3: server-side maths to SVG" "M2 Full app" "from-product,spike" \
"See \`docs/architecture-brief.md\` (Spikes, component 10). Render a sample of real paper equations to SVG. Criteria: correctness, speed, SVG size."

issue "Write docs/implementation-plan.md" "M1 Pipeline + bare feed" "from-product" \
"After S1 and S2: component designs, card JSON schema (slides, source-passage refs, why-picked tag, character limits), Postgres schema, API contract, Android architecture, build order with acceptance criteria per milestone. The product channel reviews it against \`docs/requirements.md\` before M1 work starts."

echo "Done. Optional: protect main (Settings > Branches) to require PRs and green CI."
