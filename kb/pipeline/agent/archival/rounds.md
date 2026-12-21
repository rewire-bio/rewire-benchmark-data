# Archival agent rounds

One line per idea tried: what changed, the score before and after on the same cases, and whether it
was kept. The scores themselves are in `ledger.jsonl` (one row per scored run, written by
`run --round`). Rules: a change is kept only if `right` rises on dev and `wrong_files` stays 0; the
test split is run once, at the end. Compare two runs case by case with `diff OLD_OUT NEW_OUT`.

## Case sets

| set | dev | test | what it tests |
| --- | --- | --- | --- |
| hard | 50 | 24 | papers the old agent called closed, data deposits, junk ids |
| vague | 48 | 14 | short names, citations, typos, cut-off titles (choosing the work) |
| regression | 79 | 39 | the old eval titles (must not get worse) |

## Ideas

| round | idea | dev before -> after | wrong files | kept |
| --- | --- | --- | --- | --- |
| r0 | qwen3.5:9b on top of the code path (`--fast`) | hard 0.82 (code) -> 0.78 | 0 -> 1 | no: needed the r1 guards |
| r1 | refuse repeated URLs and URLs never shown; 3 searches; id requests locked to their work | hard 0.78 -> 0.82 | 1 -> 0 | yes (PR 750) |
| r2 | repair junk ids in code; Hugging Face and lost Zenodo records are deposits; nothing after the verdict; log every step | hard 0.82 -> 0.94 | 0 -> 0 | yes (PR 752) |
| r2 | Ollama context 4k -> 32k (server setting, not code) | rounds 0 and 1 ran with cut prompts | | yes |
| base | the fixed policy fetches a page copy that turns out to be a PDF; it always ends with a verdict | vague: DRAGEN was unfinished | | yes |

## Baselines (code only, no model)

| set | dev right | wrong files | where |
| --- | --- | --- | --- |
| hard | 0.82 (Mac), 0.94 after PR 752 | 0 | Mac |
| vague | 0.542 | 14 | container: takes the first search hit, so "the Evo 2 paper" archives "Evolutionary Connectionism" |
| regression | 0.987 (78 of 79) | 0 | container; the miss is BioToken (doi:10.1101/2025.03.27.645711), no copy opens there |

## Known limits

- The Mac's network gets a bot check from PMC, errors from Europe PMC and 429 from bioRxiv: three
  hard dev cases (bts617, nar/28.1.235, cell.2026.07.052) cannot pass there.
- The container's network blocks most publishers; code baselines from it are lower bounds.

## Next

- r3: with `--fast`, code no longer takes the first hit for a title request unless that hit carries
  the requested title; the model gets the search results and chooses (vague and hard dev).
- Then, from the r3 transcripts: query forms that find the work (Crossref bibliographic search for
  citations, OpenAlex search), and what the model gets wrong when choosing.
