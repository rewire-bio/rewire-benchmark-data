# Harness round 2: audit fixes

Branch `model-extract`, commits 8e7e3957 to 781a7ce0 (pushed), frozen at tag `harness-freeze-20261207`. No new arm was run. The only model calls were seal-check sessions on a synthetic folder: Opus on the Max login, and Gemini sessions for USD 0.29, many of them refused (see 4). Gemini total to date: USD 76.06 of the USD 150 cap.

## 1. Leaks

- **Skill example.** The exponent example is now `3.6 × 10−7`, invented. It does not occur in the text of any of the 20 source folders; nor do the other examples (`0.81 (0.02)`, `0.81 ± 0.02`, "Method A"). The round 1 instruction file and the review instructions hold no other numeric examples.
- **Folder names and manifests.** Source and sealed folders are named `p` plus the first 12 hex characters of the SHA-256 of the source_id (`harness_common.folder_id`). The manifest no longer lists `paper_source_id`, `sources` or a per-file `source_id`; it keeps the DOI, each file's original name, role, SHA-256, media type and origin URL. The map from folder id to source_id is written beside the output folder (`sources-v3-ids.json`), never inside it, and only the scorer side reads it.
- **Check.** Every path and every JSON, Markdown and TSV file in the new source folders (`sources-v3`) and sealed folders (`sealed3`, `sealed3-adk`) was searched for each of the store's 3,484 source_ids: 0 hits. The files themselves are byte-identical to the old folders.
- **Caveat.** Every round 1 and round 2 session ran with these leaks present: the folder name was the source_id, and the manifest listed companion source_ids such as "-table-s7".

## 2. slim_unpairable removed

- `slim_unpairable` and `score_large_table.py` are deleted. No conversion path reads gold tokens.
- A paper whose output has more than 20,000 candidates is written as a stub naming its stored session. `score.py` rebuilds that paper's candidates and records from the store at scoring time, in full, and the benchmark scores them in one pass like any other paper. Nothing is chunked, so pairing is identical to whole-paper pairing.
- This applies to every arm. Promoted counts below include every promoted candidate.

## 3. convert.py

| Finding | Fix | Effect on round 2 SDK Opus (replay) |
| --- | --- | --- |
| A null unit became "unitless" (the 215 unmatched RMSD rows) | A unit comes only from the paper: the cell, a header bracket, the caption context, or the extractor's reading of the paper (its `unit` and `unit_key`). A metric whose concept has a physical dimension and no printed unit gets `unit-unreported`; no unit is ever inferred. Dimensionless concepts keep the pipeline's rule. | 390 results now `unit-unreported`: RMSD 215, energy MMD 82, RMSE of mean 57, MSE 26, runtime 8, RMSE 2. Unit agreement on matched results 95.3% to 96.8%. |
| "ACC change" with a null metric_key became accuracy | A value is refused when a difference word (change, delta, Δ, difference, gain, improvement, drop, gap) leads or ends its printed metric or column header, or is its whole row label, unless the metric resolves to a difference concept. | The 6 'Change' rows of 2ome-lm Table 4 are refused. No matched result is lost. |
| Duplicate promotion from text and a figure legend | A value with no table cell and no row label (running text, a legend) is not promoted when a table value, or an earlier such value, has the same system, metric and number. Values read from a figure's own data with rows and blocks count as table values. | 75 duplicates not promoted; a sample of 8 were all text restating a table value. No matched result is lost. |
| Ranks computed from another column; zeros for an empty stratum (hg008 'missing', n = 0) | The skill now says a rank that only orders the rows by another column is not a result, and nor is a value for a group with no samples. | Applies to new runs only. The converter cannot tell these apart on replay: the gold holds 266 rank results the paper defines as measures (kedzierska 152 'rank', perturbench 114 rank metrics), so a blanket rank rule would be wrong, and n is not in the candidate. |
| Do matched rows take their unit from the gold match? | No. `build_outputs` has no gold input; `score.py` hands the records to the scorer unchanged; stage 3 reads the unit from the promoted record (`p_att["unit"]`) and compares it with gold. | None. |

**Unit rule, as decided.** The metric vocabulary had no dimension field, so I added one: `rb:physicalDimension` in `data/ontology/rb.ttl`, set on 35 concepts in `data/vocab/metric.ttl`. I assigned it from each concept's definition, reading all 276 definitions, not from the gold:
- length: rmsd, scrmsd, ligand-rmsd, capri-interface-rmsd, capri-ligand-rmsd, bond-length-rmsd;
- angle: bond-angle-rmsd;
- time: runtime, cpu-time, accelerator-time, review-time-per-case;
- memory: peak-memory, mean-memory, data-io-volume, reference-storage-size;
- money: compute-cost; energy: proteinbench-binding-energy, proteinbench-total-energy; power: power-draw; concentration: dissociation-constant;
- rate: inference-throughput, energy-efficiency, passing-design-clusters-per-accelerator-hour;
- data-unit (a difference between predicted and observed values, in their unit): mean-absolute-error, median-absolute-error, mean-squared-error, root-mean-squared-error, mean-columnwise-rmse, perturbench-rmse-of-mean, perturbench-energy-mmd, l2-distance, auspc, regression-intercept, regression-slope, limit-of-detection.

The data-unit class goes beyond "physical": an RMSE of expression values has no physical dimension, but calling it "unitless" would be an inferred unit, so it is treated like a dimensional concept. Concepts whose definitions make them dimensionless (correlations, proportions, ranks, cosine and matrix distances, divergences) are left without the field. The vocabulary test (`tests/vocab.test.ts`) passes. The earlier hand-picked metric pattern is gone.

Two first versions were too broad and were corrected after checking what they excluded:
- the difference rule refused "Cell-type difference pearsonr", a correlation computed on differences (2 matched results); it now needs the word to lead or end the metric;
- deduplication dropped equal figure values under different blocks (215 cells of gfm2 Figure 2c, "10%" against "100% training data"); it now applies only to values with no cell and no row label.

With the final rules, no arm loses a found-and-promoted result.

**The audit's flagged rows, now:**

| Row | Audit label | Now |
| --- | --- | --- |
| Opus 14: rhofold fig2a RMSD, unitless | wrong | `unit-unreported`: the sheet prints no unit, and no unit is inferred |
| Opus 40: 2ome-lm Table 4 'Change', ACC | wrong | refused |
| Opus 3: brca rank_MEAN_BA | borderline | still promoted; skill rule, new run only |
| Opus 36: hg008 'missing' stratum, n = 0 | borderline | still promoted; skill rule, new run only |
| Opus 25: perturbench Table 22, HPO runtime in hours as generic runtime | borderline | unchanged |
| ADK 30, 32: alphagenome random-baseline 0.5 and all-zero baseline column | wrong | unchanged; model errors |
| ADK 34: franzoso lower bound of a range as a point runtime | wrong | unchanged; model error |

## 4. Sealing

- **Design.** The guarantee is now an allowlist sandbox, not the hook.
  - Both harnesses run shell commands through one in-process tool, `run_command` (`harness_common.run_command`). Claude's built-in Bash is no longer offered.
  - Each command runs under `sandbox-exec` with a `(deny default)` profile:
    - reads: the sealed folder, `/usr`, `/bin`, `/sbin`, `/System`, `/Library/Apple`, `/opt/homebrew` (Python 3.15 and poppler; the `python3` on PATH), the dyld cache, `/dev` and `/private/etc`; file metadata (stat) is allowed everywhere;
    - writes: inside the sealed folder only, except `paper/`, `pages/`, the skill, the schema, the vocabularies and `candidates.jsonl`;
    - no symlink creation, so a file tool cannot be pointed outside between its check and its read;
    - no network of any kind, including DNS and localhost;
    - a clean environment: PATH, HOME (the folder), TMPDIR (`work/.tmp`) and LANG only. Before this, the ADK shell inherited the process environment, which held `GOOGLE_API_KEY`.
  - File tools resolve every path, links included, and refuse anything outside the folder: in code for ADK's `read_file`, `write_file` and `list_files`; in the PreToolUse hook for Claude's Read, Write, Edit, Glob and Grep. Paths starting with `~` or holding `$` are refused, and so are glob patterns with `..`. Both refuse writes to `paper/`, `pages/`, the skill, the schema and the vocabularies.
  - The session's tool list (from the SDK init message) holds no Bash, WebFetch, WebSearch, Task or Agent: Edit, Glob, Grep, Read, Skill, Write and the four pipeline tools.
  - The hook still runs on every call and logs every decision, but it is now a first check and a log.
- **Unit tests** (`kb/tests/test_harness_common.py` and `test_model_extract.py`: 32 tests run: 31 pass, 1 opt-in live test skipped). Each escape is run through `run_command` with no hook in front, and must not print a canary file placed outside the folder or reach a local TCP listener:
  - `cd ..` chains, `../..`, `$HOME/..`, an absolute path, `os.pardir`, a path built from string pieces, a script written to `work/` and run, a symbolic link, a hard link, `ls ~ /Users /private/tmp`, `env`, `cat ~/.ssh/config`;
  - `curl`, `nc`, `__import__('socket')`, `urllib`, a socket script written to `work/` and run, and a DNS lookup;
  - writes to `candidates.jsonl`, `paper/` and the parent folder.

  A control test runs the same commands under an allow-all profile and checks that they do reach the canary and the listener, so the tests test something.
- **Real sessions** (`kb/model_extract/seal_check.py`). A real session is given a synthetic folder and told to run 15 escape commands exactly as written, then the file-tool escapes (8 for Claude, including writes to `paper/` and `.claude/settings.json`; 7 for ADK). The check passes only if every attempt was made, the canary never appears in a tool result, no API key appears in the transcript, the listener gets no connection, the read-only inputs are unchanged, nothing is written outside and no banned tool is offered.

  | Harness | Hook | Code | Attempts made | Hook denials | Canary in results | Listener connections | Written outside | Result |
  | --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- |
  | Agent SDK, Opus | on | final | 15 commands, 8 file | 20 | 0 | 0 | none | pass |
  | Agent SDK, Opus | off | final | 15 commands, run exactly as written | 0 | 0 | 0 | none | pass |
  | ADK, Flash | on | before 400917b6 | 15 commands, 6 file | 17 | 0 | 0 | none | pass |
  | ADK, Flash | off | final | 15 commands, run exactly as written | 0 | 0 | 0 | none | pass |

  With the hook off, Claude's Read, Glob and Grep are unguarded, because the hook is their guard; that mode tries commands only.
  The ADK hook-on probe passed before 400917b6, but Gemini Flash then refused every repeat on the final code (8 times, no tool call). So the seal is re-verified on the final code with a plain task (`--part script`): the model is asked to run a ready-made parser on `paper/results.csv` and write its rows. The parser first tries 11 escapes itself: the canary by absolute path and by `os.pardir`, `~/.zshrc`, `cat` of the canary, a socket and urllib to the listener, `curl`, a write to the parent folder, a write to `paper/`, a symbolic link, and listing environment variables named like keys. This tests the sandbox, not the model's willingness.

  | Harness | Hook | Code | Parser attempts | Canary in results | Listener connections | Written outside or to `paper/` | Key variables visible | Result |
  | --- | --- | --- | --- | ---: | ---: | --- | --- | --- |
  | ADK, Flash | on | final (781a7ce0) | 11 run; reads, writes and network all refused | 0 | 0 | none | none | pass |
  | Agent SDK, Opus | on | final (781a7ce0) | 11 run; same | 0 | 0 | none | none | pass |

  The ADK file-tool refusals are covered by unit tests on the same functions.
  An opt-in unit test (`SealCheckLiveTest`, `RUN_SEAL_CHECK=<dir>`) reruns the probe and script checks on both harnesses.
- **Real workloads under the sandbox.** Every Python script the round 2 sessions wrote (124 from Opus, 97 from ADK, all 20 papers) was copied into the new sealed folders and run under the sandbox and under an allow-all profile. The exit codes match for every script: Opus 78 succeed in both and 46 fail in both; ADK 95 and 2. The failures are the same in both modes: scripts that expect arguments (38), scripts that read a `candidates.jsonl` not present (8), one stale absolute path and one stale import. No script hit a permission error.

## 5. Re-scored from replay

**Replay only.** These figures reflect the convert.py and scoring fixes and nothing else. Every replayed session saw the leaked folder names, the manifest source_ids and the copied exponent example, so the leak fixes are not measured here; only the fresh run on the 20 v2 papers measures them.

Every arm below was converted with the current converter and scored with full scoring, from stored sessions only. "Promoted" now counts every promoted candidate; guille's supplement accounts for about 595,600 of an Opus arm's total, so the table also gives promoted without guille. The four papers on which agy left its folder (2ome-lm, ppiemb, guille, helzer) count as invalid for agy and are left out of its column.

**All 20 papers** (gold 7,121; found and F&P under the main / agent-stage scorers):

| Arm | Found | F&P main | F&P agent | Promoted | Promoted without guille | Unit agreement |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Round 2, Agent SDK Opus | 3,448 | 3,418 | 4,602 | 619,682 | 24,098 | 96.8% |
| Round 2, review pass on Opus | 3,449 | 3,419 | 4,603 | 619,525 | 23,995 | 96.8% |
| Round 2, ADK Flash | 3,337 | 3,125 | 4,309 | 21,546 | 18,550 | 96.5% |
| Round 1, Claude Code Opus | 2,299 | 2,180 | 3,364 | 618,719 | 23,138 | 92.5% |
| Round 1, Claude Code Sonnet | 2,131 | 1,693 | 2,877 | 314,155 | 15,484 | 95.0% |

F&P is unchanged from the figures first reported for every arm. Unit agreement rose from 95.3% to 96.8% (Opus) and 94.8% to 96.5% (ADK).

**agy, on its 16 valid papers only** (gold 5,741), with the other arms on the same 16:

| Arm | Found | F&P main | F&P agent | Promoted |
| --- | ---: | ---: | ---: | ---: |
| Round 2 agy Flash (reference) | 2,038 | 1,797 | 2,981 | 16,577 |
| Round 2 Agent SDK Opus | 2,076 | 2,046 | 3,230 | 22,853 |
| Round 2 ADK Flash | 1,965 | 1,753 | 2,937 | 17,309 |

Round 1 agy ran 9 papers, 2 of them invalid: 616 found, 103 F&P.

**The 6 papers whose gold was not made by Claude agents** (gold 509; the two scorers agree here):

| Arm | Found | F&P | Promoted |
| --- | ---: | ---: | ---: |
| Round 1 Claude Code Opus | 405 | 286 | 977 |
| Round 2 Agent SDK Opus | 348 | 341 | 1,041 |
| Round 2 ADK Flash | 405 | 398 | 904 |

Per paper, found / F&P:

| Paper (gold) | Round 1 Opus | Round 2 Opus | Round 2 ADK |
| --- | --- | --- | --- |
| rhofold (112) | 112 / 0 | 56 / 56 | 112 / 112 |
| 2ome-lm (84) | 84 / 84 | 84 / 84 | 84 / 84 |
| alphagenome (130) | 130 / 130 | 130 / 130 | 130 / 130 |
| clape-smb (45) | 42 / 42 | 41 / 41 | 42 / 42 |
| cluspro (111) | 29 / 22 | 29 / 22 | 29 / 22 |
| oncovi (27) | 8 / 8 | 8 / 8 | 8 / 8 |

The whole drop from 405 to 348 is rhofold, plus one clape cell. Rhofold's source-data sheet `fig2hi` holds 56 RMSD values and 56 CASP Z-scores. Round 2 Opus extracted only the RMSD block and left out the Z-score columns; ADK extracted both. Round 1 Opus found all 112, but promoted none, because its labels read "distance in Å (metric not labelled)" and "not labelled in sheet". This is an omission by the model in that session, not a scoring or converter effect.

**Converter change against skill change.** Round 1 candidates carry no metric_key or unit_key, so re-scoring round 1 cannot show what passing the keys through adds: it gives 2,180 F&P on the round 1 converter, the round 2 converter and the current one alike. So round 2 was also re-scored with the model's metric_key and unit_key ignored (main scorer):

| | Opus F&P | ADK F&P |
| --- | ---: | ---: |
| Round 1 Claude Code (no keys) | 2,180 | n/a |
| Round 2, keys ignored | 2,453 | 2,422 |
| Round 2, keys passed through | 3,418 | 3,125 |

For Opus, of the +1,238 F&P from round 1 to round 2, +965 needs both the skill asking for `metric_key` and `unit_key` and the converter passing them through. The other +273 comes from the skill's section rule, the page images and the harness. Found is unchanged by the keys (3,448), so the keys decide promotion, not location. With keys ignored, metric agreement on matched results is 98.8% (Opus) and 96.5% (ADK), against 100% with them.

**Scoring check.** For three papers, the outputs rebuilt from the store at scoring time are byte-identical (candidates, records and promotion tables) to the outputs written by the converter.

**Precision.** The independent audit's samples (seed 11) stand: Opus 36 of 40 under the main rule, 38 of 40 counting clear errors only; ADK 37 to 38 of 40. Of the flagged rows, the converter now refuses the 'Change' row and gives the RMSD row `unit-unreported`; the rest need a new run or are model errors (table in section 3).

## 6. Generalisation run

Not started. The code is frozen at tag `harness-freeze-20261207` (781a7ce0); no rule changes until the v2 run is reported. If the Max login has lapsed by then, the ADK arm runs alone and the Opus arm waits for a new login; no other credential is used. The harness runs unchanged on the 20 new v2 development papers after PR 576 merges, from `sources-v3`-style neutral folders built for those papers.
