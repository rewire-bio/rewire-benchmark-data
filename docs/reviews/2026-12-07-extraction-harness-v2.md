# Frozen harness on the 20 v2 development papers

The arms ran unchanged from tag `harness-freeze-20261207` (781a7ce0). No rule was changed between the audit fixes and this run. These are the first papers the harness has seen that were not used to tune it.

## Inputs

- Paper list: the 20 dev rows with cohort v2 in `kb/benchmark/papers.jsonl` at f3ba67d2.
  - Whole file sha256: `fbce71a085f8a3f79519fc82159479dcc75dcfd96cc2552514cbc066b43302c5`.
  - Sorted source_id list sha256: `aa71e2506a0d1d9963fb9c5207cdc4d7a51836b6ba9e3dae42f9915b8f609bd5`. To be rechecked when PR 576 merges.
- Run setup: a detached worktree at the tag, with `kb/benchmark/papers.jsonl` replaced by the 20-row list. No code was changed for the run. After the run, `score.py` was given one change: it records a paper whose archived file is missing as cache-missing instead of failing. This is commit 66a21ae7, also applied in the worktree.
- Folders: new source and sealed folders (`sources-v2`, `sealed-v2`, `sealed-v2-adk`), with neutral names. No store source_id appears in any name or manifest.
- Collection gap: mrnabench's only archived file (its Europe PMC full text) is in neither the local cache nor the release mirror. Its folder is empty, and the scorer skips the paper as cache-missing. All figures below cover the other 19 papers (gold 3,577). Main's PR 576 run had the file and found 107 of mrnabench's 610 gold results.

## Results: 19 papers, gold 3,577

The two scorers (main 65fef009 and agent-stage 1cc68883) give identical numbers on these papers.

| Arm | Found | Found and promoted | Promoted | Promoted without ctdnafrag | Unit agreement | Cost | Wall time per paper |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |
| Main, PR 576 dev run (f3ba67d2) | 507 (14.2%) | 315 | 348 | 348 | n/a | none | n/a |
| Agent SDK, Opus | 1,096 (30.6%) | 1,004 | 76,641 | 7,223 | 89.2% | Max login (API equivalent USD 32.61) | median 117 s |
| ADK, Gemini Flash | 1,292 (36.1%) | 1,184 | 8,638 | 7,253 | 89.9% | USD 13.07 | median 470 s |

Main's figures on the same 19 papers come from `baseline.json` at f3ba67d2 (the PR 576 dev scorecard), scored by main's scorer at that commit. With mrnabench added, main has 614 found and 422 found and promoted out of 4,187 gold.

**Subsets**

- 16 papers whose gold Claude agents made (all reviewers include a claude-* agent), gold 3,425:
  - Opus 966 found / 874 F&P;
  - ADK 1,162 / 1,054;
  - main 397 / 225.
- 3 papers whose gold was not made by Claude (prokbert, viral-immune-mimicry, rhomax), gold 152:
  - Opus 130 / 130;
  - ADK 130 / 130;
  - main 110 / 90.
- Gold whose file is in the folder: the same as all 19. mrnabench is the only collection gap, and the scorer already leaves it out.

## Against round 2 on the v1 papers (current converter, replay)

| Arm | v1 found / gold | v1 F&P (main) | v2 found / gold | v2 F&P |
| --- | --- | ---: | --- | ---: |
| Agent SDK, Opus | 3,448 / 7,121 (48.4%) | 3,418 | 1,096 / 3,577 (30.6%) | 1,004 |
| ADK, Flash | 3,337 / 7,121 (46.9%) | 3,125 | 1,292 / 3,577 (36.1%) | 1,184 |

Recall falls on the new papers for both arms, and the order of the two arms flips: Flash leads on v2.

**Per paper (found / F&P)**

| Paper (gold) | Main | Opus | ADK |
| --- | --- | --- | --- |
| ucpheno edwards2026 (530) | 0 / 0 | 450 / 360 | 530 / 424 |
| protein-stability pancotti2022 (231) | 189 / 126 | 189 / 189 | 210 / 210 |
| guanine robson2026 (225) | 95 / 0 | 0 / 0 | 95 / 95 |
| regulatory-variant manzo2025 (96) | 96 / 96 | 96 / 96 | 96 / 96 |
| huang2026 (80) | 0 / 0 | 71 / 71 | 71 / 71 |
| zhong2026 (66) | 0 / 0 | 66 / 66 | 66 / 66 |
| ag-atlas (109) | 0 / 0 | 65 / 65 | 65 / 65 |
| prokbert (60) | 58 / 58 | 58 / 58 | 58 / 58 |
| rhomax (60) | 20 / 0 | 40 / 40 | 40 / 40 |
| viral-immune-mimicry (32) | 32 / 32 | 32 / 32 | 32 / 32 |
| hu2026 (36) | 0 / 0 | 16 / 16 | 16 / 16 |
| amp-oncology-rna (20) | 7 / 3 | 7 / 5 | 7 / 5 |
| cnv delavega2025 (188) | 10 / 0 | 6 / 6 | 6 / 6 |
| virobench ye2026 (912) | 0 / 0 | 0 / 0 | 0 / 0 |
| rna-fusion dorney2026 (597) | 0 / 0 | 0 / 0 | 0 / 0 |
| ctdnafrag wang2026 (193) | 0 / 0 | 0 / 0 | 0 / 0 |
| rna-splicing segarracasas2025 (96) | 0 / 0 | 0 / 0 | 0 / 0 |
| genomeocean yu2026 (33) | 0 / 0 | 0 / 0 | 0 / 0 |
| evee (13) | 0 / 0 | 0 / 0 | 0 / 0 |

## What drives the v2 figures

- **Six papers with 1,844 gold results score 0 for every method, main included:** virobench, dorney2026, ctdnafrag, segarracasas2025, yu2026 and evee. Both arms extracted from them; on virobench alone, Opus wrote 5,266 rows and ADK 5,183. Nothing pairs. The likely cause is that the gold comes from files or locators the folders do not hold, but this is not checked yet. It is the first thing to check, because it caps every method at 48% of v2 gold.
- **robson2026:** Opus found nothing and ADK found 95 of 225. Opus's 231 rows were also all left unpromoted, because none of their metrics resolved to a vocabulary concept.
- **ctdnafrag:** Opus wrote 107,550 rows from a large supplement (69,418 promoted), and none matched gold. This dominates Opus's promoted total.
- **ucpheno:** ADK found all 530 gold results and Opus found 450.

## Audit and spend

- Every session completed. The transcript audit found no invalid paper in either arm. Hook denials were 0 to 3 per paper, and each denied call was stopped before it ran.
- Opus ran on the Max login (`apiKeySource` none).
- Gemini spend for this run was USD 13.07, against a cap of USD 150; the Gemini ledger total is now USD 92.25.
- No open-model arm was run.

## Cheap-model pilot on 4 v2 papers

Papers: huang2026, delavega2025, prokbert and rhomax, with 388 gold results. Run from model-extract 551b5634, not the frozen tag, since these arms are new. Scored with the main scorer from the frozen worktree; the two scorers agree on v2.

| Arm | Found | F&P | Promoted | Cost (4 papers) | Cost per paper | F&P per dollar | Harness failures |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| ADK, gemini-3.8-flash (frozen v2 run) | 175 | 175 | 302 | USD 1.55 | USD 0.39 | 113 | none |
| ADK, gemini-4-hydrogen | 175 | 175 | 396 | USD 1.56 | USD 0.39 | 112 | none |
| ADK, gemini-3.1-flash-lite | 22 | 22 | 118 | USD 0.17 | USD 0.04 | 132 | none |
| OpenHands, gemini-3.1-flash-lite | 85 | 65 | 101 | USD 0.86 | USD 0.22 | 75 | none |
| pi, gemini-3.1-flash-lite | 46 | 6 | 97 | USD 0.16 | USD 0.04 | 37 | none |
| Agent SDK, Opus (frozen v2 run) | 175 | 175 | n/a | USD 3.33 at API prices | USD 0.83 | 53 | none |
| Main (PR 576 dev run) | 88 | 58 | n/a | none | none | n/a | n/a |

- **Hydrogen** finds exactly what Flash finds on these 4 papers, at the same cost. On these prices (Hydrogen 1.50 / 7.50; Flash 0.75 / 3.75 until 31 December), Hydrogen used about half as many tokens. From 1 January, when Flash's price rises to Hydrogen's, Flash would cost about twice as much as Hydrogen for the same result on these papers.
- **Flash-Lite** is about ten times cheaper per paper than Flash, but finds an eighth as much on ADK:
  - ADK: 0 of 80 on huang2026, 0 of 58 on prokbert.
  - On every harness it had many rows rejected by write_candidates' schema check: ADK 212, OpenHands 132, pi 282.
  - It is not a substitute for Flash on this task.
- **Harness, on the same model (Flash-Lite):**
  - OpenHands found the most: 85 found and 65 F&P, against ADK 22 and pi 46. It also cost five times as much as ADK.
  - OpenHands' cost is computed by LiteLLM from list prices and may include no cache discount. ADK and pi price cached tokens at the cached rate.
  - On rhomax, OpenHands and pi found 20 and 40 results but promoted none. The model wrote no metric that resolves to the vocabulary.
- No session failed, and none had a hook denial. The Gemini ledger is at USD 95.01 against the USD 99 stop.

## Hydrogen against Flash on 10 v2 papers (ADK)

The 4 pilot papers plus segarracasas, viral-immune-mimicry, pancotti, robson, manzo and ucpheno, taken in ascending order of Flash cost. The papers whose zero score was diagnosed as a scorer limit or collection gap were skipped. Gold: 1,598.

| Model | Found | F&P | Promoted | Unit agreement | Cost per paper | Input tokens (of which cached) | Output | Thinking |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| gemini-3.8-flash | 1,138 | 1,032 | 1,552 | 88.5% | USD 0.48 | 24.7 M (23.0 M) | 124 k | 375 k |
| gemini-4-hydrogen | 1,033 | 1,033 | 2,056 | 88.7% | USD 0.54 | 19.0 M (17.6 M) | 129 k | 135 k |

- F&P is level: 1,033 against 1,032. Flash found 105 more results but left more unpromoted.
- The differences are concentrated in two papers:
  - robson2026: Flash 95, Hydrogen 0.
  - ucpheno: Flash found 530 and promoted 424; Hydrogen found 520 and promoted all 520.
- Hydrogen used 23% fewer input tokens and 64% fewer thinking tokens.
- At today's prices Hydrogen costs 12% more per paper. At the prices from 1 January 2027 (Flash 1.50 / 7.50 / 0.15), the same Flash usage would cost about USD 0.97 a paper, against Hydrogen's USD 0.54.
- Spend overran the stop:
  - The ledger closed at USD 99.71, USD 0.71 over the USD 99 stop.
  - Two sessions started in parallel just under the stop, and ucpheno cost USD 1.46 on Hydrogen.
  - The Google project's own monthly spending cap then returned 429 and ended the ag-atlas session mid-run, after USD 0.85 of spend that produced no output.
  - hu2026 was skipped at the cap.
- All Gemini work has stopped.
