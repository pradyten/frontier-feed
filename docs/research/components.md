# Research: options per component

Written by the product channel, 2026-12-03. A survey of the realistic ways to build each part of
frontier-feed, so the implementation plan chooses from known options instead of the first idea.
**Nothing here is a decision**; decisions live in `DECISIONS.md`. ★ = worth testing first.

---

## 1. Card writing
| Option | Notes |
|---|---|
| Principles-only prompt | What v4/v5 were. Sonnet read density rules and ignored them. |
| ★ Principles + 3–5 diverse examples | Anthropic recommends 3–5 examples, relevant and varied enough that the model doesn't copy unintended patterns, wrapped in `<example>` tags. A 2026 scientific-simplification study found one-pass prompting with diverse demonstrations beat multi-stage pipelines. |
| ★ Rules with reasons | Claude generalises from the reason behind a rule ("fits one phone screen"), not from a bare limit. |
| Plan, then write | Choose the core result, concepts and the why before writing (discourse-planned lay summaries, TACL 2025). |
| Interview, then write | The model answers author-style questions about the paper, then writes from the answers (two-stage QA lay summarisation). |
| Draft, critique, revise | Self-Refine beats one-pass on human preference; models also favour their own text, and the bias grows in self-refinement loops. |
| ★ Revise only on failure | Refine only when a check fails, so good cards aren't degraded (LLM-ReSum). Matches "check, one rewrite". |
| Best-of-n + judge | 2–3× cost. |
| ★ Context in the input | Expert commentary, related work, why it matters. Likely a large part of why the pilot cards worked. |
| ★ Automatic prompt optimisation | DSPy GEPA / MIPROv2 against a calibrated judge (Shopify, Dropbox, Microsoft use cases). |
| Structured outputs | Guaranteed JSON; reported incompatible with Citations (verify on the direct API). |

## 2. Faithfulness
| Option | Notes |
|---|---|
| ★ Citations API while writing | Claims come back linked to exact passages; works with batch and prompt caching. |
| Haiku checks each claim afterwards | Current plan. |
| Local checker (MiniCheck) | GPT-4-level grounding checks at far lower cost; free on CPU; older models. |
| Atomic-claim decomposition | Most thorough, most calls. |

## 3. Judging and evaluation
| Option | Notes |
|---|---|
| Pointwise scores | Easy; scores cluster and drift. |
| ★ Pairwise comparison | Agrees better with human judgement; natural for "new prompt vs old". |
| ★ Judge calibrated on owner labels | The ~25 owner ratings from M0 are the seed set. |
| Code checks | Word caps, concept count (already in the eval). |
| ★ Live quality from gestures | See `architecture.md` §7. |

## 4. Text extraction
| Option | Notes |
|---|---|
| ★ arXiv HTML | ~75% of arXiv converts error-free today (target 90%); sections and maths preserved. |
| arXiv LaTeX source | Highest fidelity, messy to parse. |
| Docling (MIT) | Strong structure; one 2026 comparison found it drops display equations. |
| Marker | Top on benchmarks; GPL-3.0 with restricted model weights; GPU-hungry. Not vendorable. |
| MinerU | Strong on text and formulas; slow. |
| GROBID | Fast, section-aware, weak on maths. |
| PDF straight to Claude | No parser; more tokens. |
| Parser per paper (AdaParse) | Pick the parser by document type. |

## 5. Discovery and triage
| Option | Notes |
|---|---|
| Haiku on the abstract | Current plan. Abstract-only novelty judging is weak (~0.69 F1 for GPT-4o in GraphMind). |
| ★ Triage with related papers | Novelty judging improves when the model sees related work. |
| Fine-tuned impact predictor | Research-grade; extra work. |
| Perplexity as a surprise signal | Higher perplexity predicted more novel papers (2025 study); needs a local model. |
| Pairwise tournament | Relative ranking instead of absolute scores. |
| Community signals | HF Daily Papers API, Hacker News (Algolia), alphaXiv. AI-centric and popularity-driven. |
| ★ Semantic Scholar | Influential citations, recommendations, TLDRs (subset), free key at 1,000 requests / 5 min. |

## 6. Embeddings
| Option | Notes |
|---|---|
| ★ SPECTER2 | Built for scientific papers (9 tasks, 23 fields). |
| General models (bge, e5, nomic) | Good on MTEB, which doesn't predict scientific-task quality. |
| Semantic Scholar's precomputed embeddings | Zero compute. |

## 7. Ranking
| Option | Notes |
|---|---|
| Per-subfield affinity + rotation + exploration | Current plan. |
| Taste vector | One embedding that moves toward liked items; trivially runs on a phone. |
| ★ Readable interest profile | An LLM keeps a plain-language profile updated from gestures; inspectable and editable. PaperFlow's adaptive profile beat a static profile and a daily email in a small pilot; profile-based recommenders raise exposure to less-popular content. |
| Random within the quality bar | ArTok's approach; useful inside exploration slots. |
| Where it runs | Server, or on the phone (gesture data never leaves the device). |

## 8. Maths and figures
| Option | Notes |
|---|---|
| Server-side SVG | Current plan (spike S3). |
| ★ Native rendering on the phone | RaTeX (KaTeX-compatible, pure Rust, Compose Multiplatform bindings, MIT) or BetterText's Kotlin KaTeX port. Would remove S3. |
| WebView + KaTeX | Works everywhere; heavy. |
| Figures | arXiv HTML (plan), PDF cropping, or a vision model choosing the key figure. |

## 9. Backend and hosting
| Option | Notes |
|---|---|
| VPS + Postgres + API + cron | Current plan, ~$5–6/month. |
| ★ GitHub Actions nightly → private storage → phone | No server. Public repo: logs are public and cards must never be committed, so outputs go to private object storage and logs must not print card text. |
| Serverless functions + object storage | For on-demand generation if needed. |
| SQLite + sqlite-vec | Simpler than Postgres for one user. |

## 10. Android app
- Compose pagers, Room, WorkManager prefetch (plan).
- Deep dive in Claude: share intent (`ACTION_SEND` to `com.anthropic.claude`) works; verify whether a prefilled-chat link exists on Android.
- Prior art: PapersTok, PaperScroll, ArTok.

## Sources
- Anthropic docs: multishot prompting, Citations, structured outputs, pricing (platform.claude.com)
- Elsevier at CLEF 2026 SimpleText (ceur-ws.org Vol-4283)
- Explanatory Summarization with Discourse-Driven Planning, TACL 2025 (arXiv 2504.19339)
- Zero-shot lay summarisation, two-stage QA (arXiv 2501.05224)
- Prompt chaining vs stepwise refinement (arXiv 2406.00507); LLM-ReSum (arXiv 2604.25665); self-preference in revision (arXiv 2606.20093)
- DSPy GEPA (dspy.ai; arXiv 2507.19457); Dropbox Dash judge (dropbox.tech)
- MiniCheck (arXiv 2404.10774)
- Pairwise LLM judges (arXiv 2403.16950, 2412.05579)
- arXiv HTML coverage (ICMS 2026, Ginev et al.); PDF parser comparisons (marker-pdf on PyPI, READoc arXiv 2409.05137, CUHK SCRP blog 2026)
- AdaParse (arXiv 2505.01435); GraphMind (arXiv 2510.15706); perplexity and novelty (arXiv 2509.05591); newborn impact prediction (arXiv 2408.03934)
- Semantic Scholar API docs; SPECTER2 / SciRepEval (arXiv 2211.13308)
- Scholar Inbox (arXiv 2504.08385); PaperFlow (arXiv 2606.07454); generative user profiles (arXiv 2609.39043)
- RaTeX (github.com/erweixin/RaTeX), RaTeX-CMP, BetterText
- GitHub Actions as a scheduler (public-repo minutes, 60-day schedule pause, public logs)
