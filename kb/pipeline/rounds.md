# End-to-end rounds on the dev gold papers

Each row is one `pipeline run --gold` in the `pipeline.yml` workflow (set gold, limit 0). The
end-to-end score (e2e) is the share of scored cells that are extracted, recorded, linked to the
right system, given the right metric and comparison-ready (`kb/pipeline/e2e.py`). The steps are
cumulative: each column is the share still right after that step.

Rules for a round: change one thing, replay, and keep the change only if its step and e2e rise.
Write the row whether the change is kept or not, so an idea that failed is not tried again. The
run report (artifact of the run) holds the per-paper counts and, since round 9, examples of the
cells each step lost.

## Closed ideas

Not to be tried again unless the person who closed it reopens it.

- **Majority voting** (several runs of the same question, the answer most runs give). Closed by Tim,
  23 Dec 2026. Tested on the metric agent (`--votes 3`, PR 768; `kb/pipeline/agent/rounds.md`, "Paid
  models through OpenRouter" and "Research and candidate changes"): three votes scored 42 of 69 on
  the hard set against 45, 34 and 42 for single runs, so it is steadier and not higher, at three
  times the calls. The misses are systematic, the same in every run, which votes cannot fix. A vote
  of three Claude models in the linker (round 19) was cancelled before it ran, on cost.

| # | Date (UTC) | Run | Change tried | Cells | Extr. | Rec. | Linked | Metric | Ready (e2e) | Kept? |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 19 Dec 00:13 | 50412422737 | first full replay | 11,393 | | | | | 0.0007 | scoring artefact, fixed by PR 707 |
| 2 | 19 Dec 01:36 | 50425647342 | extractor bda1bcefd344 | | 0.88 | 0.84 | 0.61 | | 0.02 | yes |
| 3 | 19 Dec 03:26 | 50437327468 | compare by content, origin and direction (PRs 706, 709, 710) | 1,457 | 0.92 | 0.89 | 0.54 | | 0.06 | yes |
| 4 | 19 Dec 04:43 | 50444522701 | records makes a paper's new systems (PR 716); new-system rule (PR 717) | 1,548 | 0.91 | 0.87 | 0.52 | | 0.13 | yes |
| 5 | 19 Dec 05:19 | 50447967413 | extractor 382a205934ff | | | | 0.64 | | 0.20 | yes |
| 6 | 19 Dec 07:44 | 50461094020 | metric step in e2e, directed cells only (PR 721); extractor e2a2f0778024 | 922 | 0.91 | 0.88 | 0.59 | 0.25 | 0.25 | yes (stricter scoring) |
| 7 | 19 Dec 12:01 | 50484533508 | metric step reads concept names, close metrics count (PRs 728, 730); extractor 3724c8b86e9f | 625 | 0.93 | 0.89 | 0.76 | 0.50 | 0.46 | yes |
| 8 | 19 Dec 13:52 | 50495204154 | link stage with the model matcher (PR 740) | | | | | | | no result: API credit spent |
| 9 | 21 Dec 21:15 | 50900325441 | baseline on main 441432b (data deposits read, PRs 738-744); 15 papers, 3 stop at records (need a paid call) | 609 | 0.931 | 0.890 | 0.749 | 0.491 | 0.473 | baseline |
| 10 | 21 Dec 21:58 | 50908694974 | scoring: a system the writer made for a "new" cell must carry all words of one of the store's names for it (round 9 counted "- hit labels" as GLM-5.1) | 609 | 0.931 | 0.890 | 0.608 | 0.447 | 0.447 | stricter scoring; too strict for short forms ("BLASSO") |
| 11 | 21 Dec 22:36 | 50916041980 | scoring: a short written name inside the store's name also counts; the store truth is not joined to a gold cell whose metric concept is another (s41598: one value printed as VarDict's F1 and its precision) | 550 | 0.944 | 0.902 | 0.607 | 0.440 | 0.438 | yes (eval fix: 59 cells the store truth joined to the wrong metric drop out). Writer rules, free: system named 0.824, system agrees 0.770, metric agrees 0.810 |
| 12 | 21 Dec 22:37 | 50916190741 | writer: a split of the data ("split 4", "fold 2") or a summary statistic ("mean", "median", "mean and standard deviation") is never the system (acs.jcim.4c00467) | 218 | | | | | (not comparable: 13 papers, 5 stop at records for paid judge calls) | yes: writer system named 0.824 to 0.848, system agrees 0.770 to 0.795, metric agrees 0.810 unchanged |
| 13 | 21 Dec 23:25 | 50924678471 | writer: an ablation row ("- hit labels", "w/o MSA") is written as the system named above it in the same table, "GLM-5.1 without hit labels" (arxiv:2609.11877) | 218 | | | | | (not comparable: arxiv:2609.11877 stops at records) | no, for now: system named 0.848 to 0.851 but system agrees 0.795 to 0.791 (gold names ablation rows differently from the store). Code kept in commit da3a54f; recheck end to end when credit returns |
| 14 | 21 Dec 23:50 | 50927053710 | eval: the link stage notes list the writer's commonest wrong systems and metrics per gold paper (no score change expected) | | | | | | | yes: scores as round 12 (system named 0.848, agrees 0.795, metric 0.810); notes show the misses |
| 15 | 22 Dec 00:00 | 50928661140 | eval: the gold's older concept names count as the vocabulary's ("f1" is f1-score, "auc-roc" is auroc: 840 dev gold cells); notes show the value's labels | | | | | | | yes (eval fix): writer metric agrees 0.810 to 0.847; system scores unchanged |
| 16 | 22 Dec 00:10 | 50929980061 | writer: a citation mark is cut from the system ("BPMF [41]"); a statistic with a unit ("median (eV)"), "all"/"overall"/"total" and a printed value ("0.045 ± 0.06") are never the system | | | | | | | yes: system named 0.848 to 0.864, agrees 0.795 to 0.822, metric 0.847; written 0.987 to 0.973 (acs.jcim and sciadv values whose only labels are a statistic or a printed value, written before under that label, so wrong either way) |
| 17 | 22 Dec 08:05 | 51005931183 | paid calls of the records stage (systems judge Haiku, metric step Sonnet) go to the same Claude models through OpenRouter (Anthropic API refuses until 1 Jan): first end-to-end score of rounds 12 to 16 | 871 | 0.964 | 0.935 | 0.634 | 0.504 | 0.472 | new baseline: all 18 papers through records for the first time since round 7 ($0.37 on OpenRouter); not comparable with rounds 9 to 11 (550 to 609 cells) |
| 18 | 22 Dec 08:16 | 51007913837 | link stage with the model matcher (Opus picks among candidates, PR 740; round 8 never finished), through OpenRouter | 871 | | | | | | partly: $7.86 cap reached after 4 papers (Opus costs $0.04 to $1.82 a paper; the answers of the 14 cut off are cached). On the 4 it finished: linked +92 cells (2609.11877 166 to 186, acs.jcim 20 to 60, bioadv 0 to 12), ready +22. Opus matcher kept as the target to beat on cost |
| 19 | 22 Dec | 51012008900 | link: majority vote of Opus, Sonnet and Haiku | | | | | | | cancelled before it started: Opus alone costs too much for a full pass |
| 20 | 22 Dec 08:44 | 51013145635 | link: the model matcher with Haiku alone (1/40 of Opus price) | 871 | 0.964 | 0.935 | 0.669 | 0.483 | 0.456 | no: linked rises 0.634 to 0.669 but e2e falls 0.472 to 0.456 ($1.17, 65 min) |
| 21 | 22 Dec 09:53 | 51026553904 | link and writer, free (found by the design thread): the writer's matcher hides the paper's own records by the store's paper key, not the source id (acs.jcim RhoMax and 7 more papers); a name that cuts a version number is no match ("Claude Sonnet 4" in "Claude Sonnet-4.6") | 871 | 0.964 | 0.935 | 0.630 | 0.454 | 0.421 | no: the paper key gains acs.jcim (linked 20 to 60, but its metric is still 0) and loses zenodo.22998005 (linked 198 to 151: its methods are the deposit's own records, which the key then hides while the e2e truth counts them existing). Version cut alone kept: 2609.11877 linked +4, ready +2 |
| 21b | 22 Dec 10:07 | 51029350241 | round 21 without the paper key: only "a name that cuts a version is no match" | 871 | 0.964 | 0.935 | 0.638 | 0.506 | 0.474 | yes: e2e 0.472 to 0.474 |
| 22 | 22 Dec 11:29 | 51045272794 | records: the metric agent (DeepSeek V4.1 Flash with the paper's files, PR 772) names the headings the writer's rules cannot, in place of the one-call step | 332 | | | | | | no result: the $3 cap was spent after 3 papers (the agent runs about 20 sessions a paper, one after another; PR 781 runs 6 at once). Answers paid for are cached |
| 23 | 22 Dec | 51062599563 | writer: an ablation row ("- hit labels") is written as the system above it without that part, so five models' rows no longer merge into one system (round 13 rule, now scored end to end) | | | | | | | cancelled at Tim's request while the harness is improved |
| 24 | 22 Dec 17:28 | 51122455623 | no change to linking: first replay with the structure stage and addresses on extracted values (PR 782, 786, 789), ranked matcher | 871 | 0.964 | 0.935 | 0.638 | 0.506 | 0.474 | baseline: same as 21b. extract with_address 0.62 (papers held only as PDF about 0.05); free; about 27 min |
| 25 | 22 Dec 18:38 | 51137823716 | link: the two-step linker alone (link_matcher=resolve, DeepSeek V4.1 Flash, one question per label per table), with the union and strict intersection description fix (PR 793) | 871 | 0.964 | 0.935 | 0.673 | 0.503 | 0.475 | no: the $0.50 cap was spent on 4 of 18 papers (link took 1,297 s and 853 s on two). acs.jcim linked 20 to 60 of 60 (metric still 0); s41436 26 down to 16 of 29; arxiv:2605.25388 linked none of 6,190 values. Next: keep the ranked links, ask only about the rest, six calls at once |
| 26 | 22 Dec 19:31 | 51149208341 | link: the ranked links are kept and the two-step linker (DeepSeek V4.1 Flash, link_matcher=resolve) is asked only about values left unlinked; reading calls six at once (PR 795) | 871 | 0.964 | 0.935 | 0.703 | 0.525 | 0.493 | yes: linked 556 to 612 of 814, no paper lost a link; acs.jcim 20 to 60 (metric still 0), bioadv.vbaf071 0 to 12 and ready, 2026.08.09.743676 0 to 4. $0.79, link 34 to 236 s a paper, 30 min. Left: zenodo.22998005 107 (Union, StrictIntersection: the name search never offers the majority-vote record), 2609.11877 47, 08.09 25, sciadv 16 |
| 26b | 22 Dec 20:10 | 51149447667 | structure and extract only: the PDF table reader on (table_reader=openai/gpt-5.6-luna) | | | | | | | yes: extract with_address 0.62 to 0.71; the structure eval passes on all 18 papers (14 before); 2609.11877 0.05 to 0.54, 2026.03.02.709004 0.04 to 0.35, 2026.08.09.743676 0.21 to 0.58, zenodo.22998005 0.63 to 0.99. $0.23. Structure took 846 s on sciadv.ady9432 and 302 s on 2026.03.02.709004 |
| 27 | 22 Dec 23:30 | local (Mac), 1c442c57 | everything on for the first time, run on the Mac: two-step linker, PDF table reader, metric agent (DeepSeek V4.1 Flash, nearest-first) on the run's one budget; a split table's later blocks get their headings from the structured table; an agent call waits for budget, and a stopped agent is started again (PR 806); the named-systems pass and the judge's quote (PR 805, 810, 811) | 680 (10 papers) | | | | | 0.678 | yes: 461 of 680. zenodo.22998005 0.80, 2609.11877 0.47, acs.jcim 0.95 (metric 0 to 60 of 60 with the headings), 08.09.743676 0.79 |
| 27b | 23 Dec 00:50 | local, e27c40d0 | the 8 papers round 27 left out, on the same code plus: a printed arrow gives the direction when the metric has none; the linker's labels in one order every run (prompts differed by hash seed, so stored answers were missed and scores moved between runs) | 191 (8 papers) | | | | | 0.869 | held-out check: bioadv 1.00, s41598 0.94, s41436 0.41 all as before; sciadv.ady9432 16 of 16 (first completion). With round 27: 627 of 871 = 0.720. 03.02.709004 failed: IncompleteRead on one reply (retry added) |
| 28 | 23 Dec 01:00 | local, PR 812 + f09085e3 | link: a free link found only as words inside a label, or from a label outside the table's system column, is also put to the model; a file inside a deposited archive is the authors' own data (origin) (PR 812) | 671 (7 papers) | | | 0.866 | 0.815 | 0.775 | yes: 455 to 520 of 671, no paper lower. zenodo 0.80 to 0.96 (linked 270 to 295, 24 origin cells ready), 2609.11877 0.47 to 0.53 |
| 29 | 23 Dec 01:18 | local, PR 812 + 5556c196, run 20261223T010531Z | all 18 on one code state, with: a heading with no arrow gets the direction the paper prints for its short form in another table (kb/pipeline/arrows.py: "SF (%)(↓)" and "shortfall (SF)" give "Shortfall (%)" lower) | 871 | 0.964 | 0.935 | 0.891 | 0.825 | 0.826 | yes: 719 of 871, first run over the 0.80 target. 2609.11877 0.53 to 0.63 (25 cells, no wrong direction); every other paper as before. Nothing lost at ready. $0.99, 13 min. 03.02.709004 (no checkable cells) stopped at records: the OpenRouter key's monthly limit (403). Left: 2609.11877 99 (30 not extracted, 26 metric, 22 not recorded, 21 link), s41436 14 metric, zenodo 10 link where the store truth looks wrong |
| 30 | 23 Dec 07:30 | local, a2843169 then 8e2bd561, local model qwen3.5:9b | link: step two as an agent that looks in the knowledge graph (rdf-kg-mcp find, search, describe; PIPELINE_LINK_AGENT, PR 813), on the local model with every other answer stored; 2609.11877 alone | 269 (1 paper) | | | | | 0.584, then 0.632 | no gain: the first version lost 15 cells (Screen-kNN to a kNN record 9, Kimi-K2.6 to Kimi K3 5); with a match held when the record lacks a number of the name, and only names with a record to weigh put to the agent, it scores as without the agent (170 of 269). Link 971 s, then 489 s. It showed that the 8 "Random" cells were linked right all along and lost in the writer |
| 30b | 23 Dec 07:42 | local, 7eb3a6e6, no agent | writer: a label the link stage puts under two systems is two configurations ("Random" is a baseline in two tables and a random initialisation in a third; the two unlinked values made a new system that took the shared configuration from the linked record) | 574 (2 papers) | | | | | 0.817 | yes: 2609.11877 170 to 176 of 269 (8 Random cells linked, 7 ready, 1 cell that was right only through the bug lost); zenodo.22998005 293 of 305, unchanged. Free |
| 31 | 23 Dec 09:24 | local, 7eb3a6e6, local model qwen3.5:9b | all 18 one at a time with the matching agent and the writer fix; metric sessions and step one from stored answers | 871 | | | 0.899 | 0.832 | 0.832 | yes for the writer fix: 725 of 871, every paper but 2609.11877 as in round 29. The agent moved no cell on any paper: about 30 names matched to records, mostly right, all on cells the one-call step already got. Link 23 s to 29 min a paper on this model. The agent stays behind its switch, off by default, until scored on a stronger model |
| 32 | 23 Dec 10:49 | local, ddfb222d, Claude Sonnet 5.5 on the machine's Claude Code sign-in (provider `subscription`, PR 814) | metric agent and matching agent on Sonnet, one-call questions on Sonnet; the paper's GitHub code in the agent's workspace; a heading the writer's rules name only proportion or count is also put to the metric step; labels a session left out are asked again; the reminder pass keeps the tools of an agent that read nothing. 12 scored papers one at a time | 871 | | | 0.899 | 0.855 | 0.855 | yes: 745 of 871. 2609.11877 176 to 203: the 27 "Frac. hits (%)" cells, which the caption rule had named proportion so the agent was never asked. sciadv.ady9432 16 to 9: Sonnet answered none for accuracy and F1 at a fixed specificity. No other paper moved. On Sonnet the matching agent gives the same link decisions as the one-call step. One code file opened in 12 papers (743439) |
| 33 | 23 Dec 11:26 | local, ee3e8e32, same models | metric agent: the data files packed in a zip supplement are in the workspace; a metric at an operating point is its base metric when the vocabulary has no concept for the variant. Every metric session asked again (new prompt) | 871 | | | 0.899 | 0.863 | 0.863 | yes: 752 of 871, sciadv.ady9432 back to 16 of 16 and no cell lost on any paper. Left of 871: 31 not extracted, 26 not recorded, 31 at link, 31 at metric |
| 33b | 23 Dec 11:00 | local, 0b7114f1 then ae1dec66, no model | scoring: do not join a store result to a gold cell in another sheet or data file (cell_truth) | 871 | | | | | | no, taken out: it dropped the 29 cells whose truth metric comes from another table that prints the same number (s41598 7, s41436 15, zenodo 7: written right, scored wrong) and with them 167 cells scored right, because a deposit prints one measurement in several files. The fault stays open: 21 of the 31 metric losses of round 33 are of this kind. A fix has to compare the row and column of the result's locator with the cell's headings |

Free fixes found in round 10's examples, for the writer (records stage):
- table headings taken for the system: "split 4", "mean", "median", "- hit labels", "- screen desc."
  (ablation rows of the paper's own model);
- bare sizes as systems ("100M", "4B" for GenomeOcean) and run modes ("HS", "HS-F" for DRAGEN):
  need the caption or paper to name the system.
Writer changes alter the questions the systems judge (a paid Haiku call) is asked, so they can only
be scored end to end once API credit is back (23 Dec).

Stage evals in round 9: extract F1 0.814 (PDF tables 0.60, text 0.67); link found 0.67, wrong 0.05;
records kept 0.90; compare comparison_ready 0.62, pinned kept 0.27.

Writer misses in round 14's notes (commonest per paper), the next fixes to try:
- arxiv:2605.25388: the metric of its heatmaps ("Macro-F1", "Recall", "Precision": 4,000 cells) is in no
  label the extractor keeps (labels "CNN | ALL | Taxon-G"): an extractor fix (panel titles), not the writer's;
  NTv3 checkpoints written as the figure group "DNA Foundation Models (Phage-specific Coverage)";
- citation marks kept in the system: "BPMF [41]", "MAML (w/ BPMF embs.) [12, 41]";
- statistics with a unit and printed values taken for the system: "median (eV)", "0.045 ± 0.06";
- strata joined to the system: "CADD_phred - BRCA1"; "all", "Healthy", "snv" taken for the system.

Losses in round 9 (run 50902870314, same outputs, with examples):
- metric 78 on arxiv:2609.11877 (recall written as proportion, proportion as source-defined-measure),
  43 on acs.jcim.4c00467 (MAE and median AE written as source-defined-measure), 14 on s41436 (counts
  as source-defined-measure), 16 on s41598 (precision, recall and F1 swapped).
- linked 29 on 2026.08.09.743676 (configs "100M" etc. for GenomeOcean), 20 on acs.jcim, 21 on
  2609.11877, 12 on bioadv.vbaf071 ("HS", "HS-F" for DRAGEN).
- ready 11 on 2609.11877: system lacking for configs named after table headings ("- hit labels").

Stage evals in round 7: extract F1 0.81 (PDF tables 0.50, text 0.67); link found 0.67, wrong 0.05;
records kept 0.89; compare comparison_ready 0.60, pinned kept 0.15.
