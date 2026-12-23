# Tuning rounds for the metric agent

Each round runs the hard-case set (`--set hard`: 69 gold questions over 10 papers that the writer
rules miss, so the rules score 0 by construction). The model runs locally on Tim's Mac (qwen3.5:9b
in Ollama at a 32k context) unless a row says otherwise. Every scored round goes into `ledger.jsonl`
with `--record <round>`, including its per-question outcomes.

## Method

- Change one thing per round. Changes under trial are switches (`--tweaks`, listed in
  `metric.TWEAKS`), so a later round can turn an earlier change off again.
- Compare a round with the round before it question by question:
  `uv run python -m kb.pipeline.agent.cli compare <before> <after>`. That prints the wins (questions
  only the new round gets right), the losses, and a two-sided sign test.
- Keep a change when it wins more questions than it loses and its paired wrong count does not rise. With about 60
  questions, a difference of a few questions is within run-to-run noise. Round r4b repeats r4 to
  measure that noise (`--repeat 1` asks again instead of replaying stored answers).
- A change that was tried and dropped stays in the table below, so it is not tried again unchanged.
- Harness fixes that stop a run from breaking (context limits, cache keys) are not trials. They are
  always on and are listed under "Fixes".
- Every change is tagged **general** (better tools, data or checks; should help any model) or
  **small-model** (a workaround for a 9B model's limits: short context, weak instruction following).
  Kept changes are rerun on a stronger model (DeepSeek V4 Pro via OpenRouter, after 23 Dec) on the
  hard and gold sets, one switch on and off, before they become defaults; a small-model workaround
  that costs a strong model points stays local-only.

## Rounds

| round | commit | setup | found | wrong | none | papers | decision |
| --- | --- | --- | --- | --- | --- | --- | --- |
| r1 | fff3facd | 4k context (Ollama default) | - | - | - | - | void: input cut off, every answer "none" |
| r2 | a01bbf34 | 32k context | - | - | - | 2 | void: papers 1-2 replayed 4k answers; paper 3 overflowed 32k and Ollama ran out of memory |
| r3 | e9cb9b2e | 32k, 6k-char results, half-context reading budget in characters, 15 turns | 0.189 [0.014, 0.467] | 0.220 | 0.591 | 8 of 10 | baseline (no per-question outcomes kept) |
| r4 (1st try) | d6979537 | fixes only | - | - | - | 2 | stopped: paper 3 (brca) prompt reached 32,863 tokens; the model's own reasoning and call arguments (~9k) were not in the budget |
| r4 | 566e3d63 | fixes only (whole-session budget) | 0.389 [0.125, 0.750] | 0.201 | 0.410 | 8 | new baseline; prompt peak 22,878 |
| r4b | 566e3d63 | r4 asked again (`--repeat 1`) | 0.255 [0.025, 0.556] | 0.139 | 0.606 | 9 | noise: vs r4 on 55 shared questions, 1 win, 3 losses (p 0.625) |
| r5 | 566e3d63 | + page-tables | 0.270 [0.051, 0.540] | 0.136 | 0.594 | 10 | vs r4: 3 wins, 4 losses (p 1.0); not separable from noise; dropped |
| r6 | 566e3d63 | + none-check | 0.237 [0.028, 0.511] | 0.147 | 0.616 | 8 | vs r4: 1 win, 4 losses (p 0.375); refusal loops (16 on two papers), then "none" anyway; dropped |
| r7 | 566e3d63 | + quote-moves | 0.357 [0.111, 0.635] | 0.080 | 0.563 | 9 | vs r4: 3 wins, 4 losses (p 1.0); dropped. Most wrong answers of any round (7): "count" for effective-number-of-groups |

Writer rules on the same 8 papers: found 0.000, wrong 0.125, none 0.875.

r3 failures (from transcripts): (1) tables that exist only as PDF page text: `find kind=table` and
`open table:Table N` fail and the model keeps retrying (4 papers); (2) after "context is nearly
full" the model kept calling reading tools and never recorded (2 papers); (3) "none" given without
a vocabulary search, and quotes cited at the wrong locator (3 refusals on one paper). Prompt peak
31,660 of 32,768 tokens: the reading budget counted characters, and spreadsheet grids cost far
more tokens per character than prose.

## Paid models through OpenRouter (22 Dec)

Same hard set (69 questions, 10 papers), workspace tools, Actions runs, entries in `ledger.jsonl`
(with per-question outcomes and the run id). Right and wrong are raw counts over all 69. Six
questions share their labels with a question of another metric, so 63 is the most any answer per
label can get.

| run | model | change | right | wrong | cost (all 10 papers) |
| --- | --- | --- | --- | --- | --- |
| 51006549803 | Sonnet 5.5 | none | 35 | 4 | $2.17 |
| 51009970639 | Sonnet 5.5 | majority of 3 | 37 | 4 | $6.22 |
| 51009973816 | Sonnet 5.5 | candidates | 35 | 6 | $2.04 |
| 51007366715 | DeepSeek V4 Pro | none | 41 | 4 | $2.45 (upper figure) |
| 51005508000 | DeepSeek V4.1 Flash | none | 45 | 5 | $0.41 |
| 51010791294 | DeepSeek V4.1 Flash | none, asked again | 34 | 13 | $0.32 |
| 51010795654 | DeepSeek V4.1 Flash | none, asked again | 42 | 6 | $0.35 |
| 51010803802 | DeepSeek V4.1 Flash | candidates | 41 | 5 | $0.43 |
| 51010799367 | DeepSeek V4.1 Flash | majority of 3 | 42 | 5 | $1.09 |

- Every paid model is far above the local 9B (9 to 11 right). Flash is the best and the cheapest
  (about $0.04 a paper), so trials run on Flash.
- Flash's own noise is about 10 questions (45, 34, 42 for one setup). No Flash run wins a single
  question that the first run lost: the misses are the same questions every time, so the next
  changes must target them, not sampling.
- Majority of 3 is steadier (42, near the mean of single runs) but not higher; candidates change
  nothing measurable. Both stay switches, not defaults.
- The misses that repeat: statistic or subset labels whose metric is printed elsewhere ("mean" in
  RhoMax, "Missense"/"UTR" in a figure of AUROC, "%_{ess}" proportions), which the prompt tells the
  agent to leave out. Trial `context-labels` asks for the metric the caption, axis or column group
  gives such a label when all its values are in one metric.

## Gold set and the first trials that win (22 Dec)

Gold set: 407 questions on 9 dev gold papers, Flash, one run each. Raw counts.

| run | toolset | change | right | wrong | cost |
| --- | --- | --- | --- | --- | --- |
| 51016333240 | text | none | 327 | 12 | $0.13 |
| 51019682837 | text | generic-concepts | 363 | 21 | $0.13 |
| 51016329078 | workspace | none | 338 | 7 | $0.42 |
| 51019679134 | workspace | generic-concepts | 377 | 7 | $0.29 |

- generic-concepts on the workspace agent: 39 wins, 0 losses against the same setup without it
  (sign test p < 0.001); 377 of 407 is 92.6%. On text tools: 50 wins, 14 losses, and all 14
  losses are one paper (RhoMax "mean"/"median" answered as accuracy), so they look like one
  session's draw, not the tweak.
- The gold misses it fixes are share labels ("Ess. (%)", "Shortfall (%)", "%_{ess}") that the
  agent left unanswered because no specific concept fits; the vocabulary's own answer is
  "proportion".
- What remains on gold (workspace): "INT"/"TOL"/"Rank-Optimised-BA" in a score table stored as
  false-negative-count (these look like gold join errors: the labels are classes and a rank), the
  RhoMax split and statistic labels, and pathway names in a figure.

Hard set, context-labels, 3 runs pooled against Flash's 3 plain runs (each 69 questions):

| setup | right of 207 | wrong of 207 |
| --- | --- | --- |
| plain (51005508000, 51010791294, 51010795654) | 121 | 24 |
| context-labels (51018381568, 51018385911, 51018390300) | 134 | 14 |

Per run 41, 45, 48 right (plain 45, 34, 42). Against the first plain run alone no context run
wins beyond noise (3 wins each); against the two later plain runs it wins 4 of 6 pairings. Kept
as a candidate: fewer wrong answers is the clearest effect.

Both tweaks together (runs 51023500578, 51023504923, 51023509827 on hard; 51023513996 on gold):
hard 47, 47, 48 right and 6, 4, 5 wrong (142 / 15 of 207, the best and steadiest hard result);
gold 361 / 21, against generic-concepts alone 0 wins and 16 losses. All 16 are one label, "mean",
that heads columns of nine metrics in one paper: context-labels made the agent give it the
caption's first metric (auroc) instead of leaving it out. One answer per label cannot be right for
all nine, so the tweak trades hard-set wins for gold-set wrong answers. context-labels stays a
switch, off. The lasting fix is structural: ask per heading (label plus its column group or
caption), not per label, which also lifts the 63 of 69 ceiling.

Decision: generic-concepts is always on from here (Fixes). Flash with workspace tools is the
setup to beat: gold 377 / 7 of 407.

The DeepSeek V4 Pro dev-30 rerun with text tools (51016337699, 6,795 questions, $2.84 of which
$1.57 new): 3,134 right, 77 wrong; per-paper found 0.386 against writer rules 0.208 and the
one-call model 0.401. The dev set's biggest miss is 336 ", column " labels (no heading text at
all), which no metric step can name; dev is a poor target until the extractor gives those cells
a label.

Fallthrough (PR 773, general, code only): a heading whose nearest label the agent left out takes
the next label's answer ("mean" under "test_auroc" takes auroc). The agent's questions do not
change, so the branch replays main's stored answers for $0 and the comparison is exact.

| run | set | mapping | right | wrong |
| --- | --- | --- | --- | --- |
| 51031877908 | gold | nearest label only (main, generic-concepts always on) | 362 | 7 |
| 51035787837 | gold | fallthrough (replay) | 377 | 7 |
| 51031882791 | hard | nearest label only | 43 | 6 |
| 51035792204 | hard | fallthrough (replay) | 43 | 6 |

Gold: 15 wins, 0 losses. Hard: no change. Kept. Flash on gold with workspace tools: 377 / 7 of 407.

What the last 30 gold misses are (run 51035787837):

- 13 look like answer-key faults: "INT", "TOL", "Rank-Optimised-BA" and "rank_TP53_BA" in a table
  of median tool scores and ranks are stored as false-negative-count, and "FNR (false negative
  rate)" is stored as f1-score.
- 17 cannot be told apart from their labels and caption: RhoMax has two headings with the same
  labels ("split 2", caption "Table 1") whose metrics differ (mean and median absolute error), and
  a figure's pathway rows ("Immune System", "Learned rankers") take a different metric in each
  panel. Only the cell's place in the table tells them apart.

So answering per label has reached what the gold set can measure. The next gain needs the
heading's cell locator (the pipeline's headings carry one; the gold questions do not), so it is
measured end to end in the pipeline, not here.

## Fixes (always on)

- 22 Dec (PR 773): fallthrough to the next named label (above), general.

- 22 Dec: the generic-concepts note (a share or percentage with no more specific concept is
  "proportion", a number of items "count") is part of every metric agent's instructions (general).

- PR 753: refuse a local model served under 16k context; local answers keyed on the context
  (general). Per-result cut at 6,000 characters and the reading budget (small-model; no budget
  unless the server reports a context, so paid providers are unaffected).
- PR 755: reading budget counted in tokens (`tools.tokens`: one per mark, one per four letters),
  not characters (small-model). The nudge pass offers only `record` (general: an agent asked to
  answer should not read on). After the first r4 try: the budget covers the whole session after
  the prompt (70% of what is left), each call costs its result x 1.3 (`tokens` runs 10-40% under
  Ollama's tokenizer on page text) plus 450 tokens for the model's own turn, and a result that
  would pass the budget is not given (small-model).

## Trials

| tweak | kind | what it changes | first round | result | strong model |
| --- | --- | --- | --- | --- | --- |
| page-tables | general | `find kind=table` and `open table:...` in a paper with no table grids say the tables are in page text and name the best pages | r5 | dropped by the rule, but within noise (r4b) | |
| none-check | small-model | `record` refuses "none" until `find_concepts` has been called; the instructions say to search a label by what it means | r6 | dropped: costs turns in refusal loops, answers unchanged | not to retry as is |
| quote-moves | general | a quote not at its locator is recorded at the opened locator that prints it, or the reply names where it is | r7 | dropped: no gain in right answers, more wrong ones | |
| context-labels | general | a statistic or subset label ("mean", "split 2", "Missense") takes the metric its caption, axis or column group gives, when all its values are in one metric | Flash hard x3 | hard 134 / 14 of 207 (plain 121 / 24), but gold +16 wrong on a label heading nine metrics; off | Flash |
| generic-concepts | general | a share or percentage of items with no more specific concept is "proportion", a number of items "count" | Flash gold | workspace 377 / 7 of 407 (plain 338 / 7), 39 wins 0 losses; always on | Flash |
| near-labels | cost | only each heading's two labels nearest its value are asked (row labels of whole tables are left out), to cut the pipeline's ~$1 a paper | Flash gold x2 (51122855924, 51127492042) | 362 and 366 of 407 against 377: 0 wins, 15 and 11 losses, each from one label named differently ("mean" as AUROC in ctdnafrag; "EF" as enrichment-factor). The gold set asks only gold headings, so it cannot show the saving (15 sessions either way). A fresh baseline run (51137910353) scored 328, so these are inside run-to-run noise; replaced by nearest-first | Flash |
| nearest-first | cost | labels are asked from the value outwards: a label further out is asked only for headings no nearer label named, a table's labels beyond its 25 most used only if one of those names a metric, and a summary label ("mean", "split 2") last, where nothing else named the heading. A heading takes its nearest named label, so the answers are the same and a table's row labels are rarely asked | Flash gold | first form (51141919642, 51141925601): 362 of 407 twice; all 15 losses were "mean" asked alone and named AUROC. With summary labels last (51148273914): 377 / 30 of 407, the same questions right as the best baseline, 17 sessions, $0.33. On in the pipeline step | Flash |

Local rounds' ledger entries, with per-question outcomes, are on Tim's Mac in
`~/Documents/projects/personal/blog/agent-runs/ledger-r4-r7.jsonl` (not committed); paired
comparisons of local rounds are run there. Paid runs record to `ledger.jsonl` here.

Raw counts over each round's answered questions (the per-paper means above move with which papers
a round happened to answer, so these and the paired comparison are the numbers to trust):

| round | questions | right | wrong | none |
| --- | --- | --- | --- | --- |
| r4 | 56 | 11 | 6 | 39 |
| r4b | 68 | 10 | 3 | 55 |
| r5 | 69 | 11 | 5 | 53 |
| r6 | 64 | 9 | 4 | 51 |
| r7 | 68 | 10 | 7 | 51 |

Lessons from r4-r7 (22 Dec):

- No round beats r4 beyond noise: every round gets 9 to 11 questions right. On this set the 9B
  local model seems to be the limit, not these tools. Tim (22 Dec): aim for a Sonnet-level model
  in the long term; next rounds run on Claude models in Actions.
- `compare` now also gives paired wrong counts, and the keep rule uses them, not per-paper means.

- Run-to-run noise on 10 papers is as large as any tweak's effect: r4 and r4b (same setup) differ
  by 4 questions of 55. One run per arm cannot tell a tweak from noise. Next: each arm 3 times,
  pooled per question (right in how many of 3 runs), and a larger hard set.
- Papers that hit max turns in nearly every round: ctdnafrag (garbled two-column page text),
  yu2026 (tables only in page text, interleaved headers), ucpheno (many sessions).
- A quote from PDF page text often fails the exact match because column headers are interleaved
  in the extracted text. Candidate change: match the quote's words in order with gaps.
- The model sometimes records label numbers it was never asked (87, 95 in a 25-label session).

## Research and candidate changes (22 Dec)

What published work on linking table labels to a fixed vocabulary suggests, in the order to try:

| idea | source | change here | kind |
| --- | --- | --- | --- |
| Majority voting over several runs (self-consistency) | LELA (arXiv 2601.05192): dropping self-consistency lowers entity-linking accuracy | `--votes N` (PR 768); a label's answer is kept only if more than half the runs give it. Tried: steadier, not higher (above) | general |
| Retrieve, then rerank a short candidate list per label | LELA (reranker ablation); RACOON (arXiv 2409.14556): knowledge-graph context gave up to +0.21 micro-F1 for column type annotation | tweak `candidates`: under each label, its 5 closest vocabulary concepts by character trigrams (the full list stays in the system prompt) | general |
| Generate knowledge before choosing (definitions, what the column measures) | Korini and Bizer (arXiv 2503.02718): helps, but the best strategy depends on model and data | a `define` step: the agent writes what the label measures, then picks the concept | general |
| Let the model choose among sampled answers (universal self-consistency) | Chen et al. 2023 (arXiv 2311.17311) | when the votes disagree, a final call sees all runs' answers and evidence and picks one | general |
| Reflective prompt evolution from transcripts (GEPA) | Agrawal et al. 2025 (arXiv 2507.19457); dspy.GEPA | after each round, a model reads failing transcripts with the gold answer and proposes an instruction change; keep it only if the paired comparison improves | general |

Each goes in as a switch and is judged by the paired comparison, with repeats, on the hard set
and then the gold set.

## The store toolset (22 Dec)

Toolset `store` gives the agent the same tools over the paper's normalised store instead of files it
parses itself (`store_space.py`): locators are the store's references (`t3`, `p12`), PDF tables are
there when a table reader read them, and code repositories and page text are not. In the pipeline it
is `PIPELINE_METRIC_TOOLSET=store` (workflow input `metric_toolset`), off by default. It becomes the
default only if it holds the workspace's gold score (377 of 407 with Flash) in at least two runs,
because that eval moves between runs: `agent-eval.yml`, task metric, set gold, toolset store.

| Run | Toolset | Right / wrong of 407 | Cost | Kept? |
| --- | --- | --- | --- | --- |
| 51171701514 | store, one passage a doc | 357 / 22 | $0.61 + $0.06 tables | no |
| 51171706399 | store, one passage a doc, repeat | 355 / 29 | $0.74 + $0.06 tables | no |

Against the workspace (377 / 7 at best, $0.52): fewer right, more wrong, and 58 to 70 turns a paper
against 33 to 44, because every paragraph had to be opened on its own. The misses are not about PDF
tables: a `mean` column named AUROC, `Frac. hits (%)` named proportion, `EF` named enrichment-factor.
Next trial: the passages of one section as one doc.

| Run | Toolset | Right / wrong of 407 | Cost | Kept? |
| --- | --- | --- | --- | --- |
| 51176611690 | store, a section's passages as one doc | 357 / 27 | $0.63 | sections kept, store still off |
| 51176617744 | store, a section's passages as one doc, repeat | 365 / 19 | $0.62 | sections kept, store still off |

Sections as docs cost no more and one run needed 46 turns a paper instead of 58 to 70. The store is
still under the workspace's best run. Two labels make up most of the gap in every store run:
`Frac. hits (%)` / `FH (%)` named proportion (stored recall, 10 to 12 questions) and `EF` named
enrichment-factor (stored hit-enrichment-factor, 10). The workspace eval reads the paper's code
repositories, where those are defined, and the store has none; the pipeline's workspace has none
either, so the fair comparison for the pipeline is the workspace run with `--offline`. Next: that
run, then the repositories as a source in the store.
