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
- Keep a change when it wins more questions than it loses and `wrong` does not rise. With about 60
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

Writer rules on the same 8 papers: found 0.000, wrong 0.125, none 0.875.

r3 failures (from transcripts): (1) tables that exist only as PDF page text: `find kind=table` and
`open table:Table N` fail and the model keeps retrying (4 papers); (2) after "context is nearly
full" the model kept calling reading tools and never recorded (2 papers); (3) "none" given without
a vocabulary search, and quotes cited at the wrong locator (3 refusals on one paper). Prompt peak
31,660 of 32,768 tokens: the reading budget counted characters, and spreadsheet grids cost far
more tokens per character than prose.

## Fixes (always on)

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
| page-tables | general | `find kind=table` and `open table:...` in a paper with no table grids say the tables are in page text and name the best pages | r5 | | |
| none-check | small-model | `record` refuses "none" until `find_concepts` has been called; the instructions say to search a label by what it means | r6 | | |
| quote-moves | general | a quote not at its locator is recorded at the opened locator that prints it, or the reply names where it is | r7 | | |

Planned order: r4 (fixes only, new baseline with outcomes), r4b (repeat of r4, noise), r5
(+page-tables), r6 (+none-check), r7 (+quote-moves). Each later round keeps only the earlier tweaks
that were kept.
