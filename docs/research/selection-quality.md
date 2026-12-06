# Selection quality: can a new paper's importance be judged on day 0?

Research note behind DECISIONS 2026-12-05 "Selection: don't judge importance on day 0".
Question: how should the pipeline keep junk and hype out and put important papers first, when
the reader can judge interest but not quality?

## Findings

**1. Day-0 importance is noisy for everyone, experts included.**
- NeurIPS ran the same submissions through two independent committees. They disagreed on 23% of
  papers in 2021 (25% in 2014); about half the accepted list would change on a re-run.
  ([Beygelzimer et al. 2023](https://arxiv.org/abs/2306.03262))
- Seven years after the 2014 experiment, accepted papers' review scores did not correlate with
  their later citations. ([Cortes and Lawrence 2021](https://arxiv.org/abs/2109.09774))

**2. LLM quality judgements are weak alone, better with averaging and comparison, and biased.**
- One ChatGPT score per paper correlated weakly with expert judgement (r ≈ 0.28). The average
  of 15 runs reached r ≈ 0.51. ([Thelwall 2024](https://arxiv.org/abs/2402.05519))
- Across 34 fields of the UK REF, ChatGPT scores correlated positively with expert quality
  proxies, often more than citations did. Correlations are modest.
  ([Thelwall 2025](https://export.arxiv.org/pdf/2504.04464))
- Predicting review outcomes from titles and abstracts ranged from weak to none, depending on the
  venue. ([Thelwall and Yaghi](https://arxiv.org/abs/2411.09763))
- A comparison of LLM review setups found abstract-only input beat full-paper summaries, and none
  beat an always-reject baseline on accuracy. Setup and target matter.
  ([Huang and Zhou](https://arxiv.org/pdf/2610.41391))
- Pairwise comparison aggregated over many pairs beat per-paper rating at identifying high-impact
  papers. It drifted toward less novel topics and prestigious institutions.
  ([NeurIPS 2025](https://arxiv.org/abs/2506.11343))
- Showing author identity changed LLM reviewers' decisions for identical papers (prestige bias).
  ([Howell et al.](https://arxiv.org/abs/2509.15122); [Justice in Judgment](https://arxiv.org/abs/2509.13400))
- Benchmarks of LLM novelty judgements show plausible reasoning but unreliable verdicts.
  ([RINoBench](https://arxiv.org/abs/2603.10303); [SchNovel](https://arxiv.org/abs/2409.16605))

**3. Independent expert attention is the strongest early signal.**
- F1000Prime recommendations predict later citations. Papers rated "exceptional" were in the top
  10% most cited about 73% of the time, against 10% at random.
  ([Bornmann 2014](https://arxiv.org/abs/1404.0359); [Waltman and Costas](https://arxiv.org/abs/1303.3875))
- Social attention (altmetrics) correlates with later citations, but weakly and unevenly.
  ([Thelwall et al. 2013](https://pmc.ncbi.nlm.nih.gov/articles/PMC3665624))
- Upvote-ranked feeds (HF Daily Papers) favour headline topics and face upvote-gaming
  allegations. ([casrai guide](https://casrai.org/guides/huggingface-papers))

**4. Hype is easier to catch with the full text.**
- LLMs detect spin in abstracts above chance (~0.67 accuracy on average), with wide variance.
  ([Caught in the Web of Words](https://arxiv.org/abs/2502.07963))
- Checking claims against the paper's own evidence (claims vs evidence) is a defined task with
  promising results. ([RIGOURATE](https://arxiv.org/abs/2601.04350))

**5. From S4 (#28), measured:**
- Haiku's hype flag flipped on 9% of repeat runs at identical scores; field labels flipped on 21%.
- The reader would open most of the top picks, so interest-matching is not the hard part; quality is.

## Conclusions (opinion, adopted)
1. Don't rest importance on one day-0 judgement. Let time and independent signals do most of the
   work (the proven lane), and admit fresh papers only on strong evidence.
2. Use expert picks as the main day-0 signal; treat community upvotes as weak and capped.
3. When a model judges, hide authors, average several judgements, compare within a field, and do
   it only on a short-list.
4. Judge hype on the full text, at the card stage.
5. Evaluate selection against later outcomes and blind expert agreement, not the reader's expertise.

## Open, for S5
- How fast signals build up per field, hence each field's window and bar.
- Whether the day-0 judge, blind to the curated label, ranks expert picks highly.
- Backtest caveat: models may already know which older papers became famous. Control for this
  (weeks close to or after the model's training cutoff; titles and authors hidden).
