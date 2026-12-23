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
| r3 | the model chooses the work for vague title requests (code takes the first hit only when it carries the requested title) | vague short names, first 21 dev: code 7/21 -> 19/21 | 9 -> 0 | yes (PR 756); round stopped at case 22 |
| r4 | read_page gives 3 text parts per page; every reply after a kept full text says to fetch supplements and submit | shard 1/2, 21 cases: 20/21; vs r3: GenePT won, BEELINE lost (search, not reading) | 0 -> 0 | yes (PR 758); median time unchanged (2.4 min) |
| r5 | search by first author and year (OpenAlex filter), code runs it for citations before the agent; tables, figures, reviews dropped from records | search-eval vague dev: work listed in 8 records 0.917 -> 0.979; vague dev: 48/48 (r5a + r5b; code alone 26/48) | 14 (code) -> 0 | yes (PR 762) |
| r5c | hard dev re-check with the round 5 code | stopped at case 2: PR 756's fast path sent every id request to the model | | bug found |
| r6 | id requests are settled by code again on `--fast`; an opened page of 2,500+ words is offered as article-html | hard dev 0.94 -> 0.94: cell.2026.07.052 won, ci100050t lost on its verdict | 0 -> 0 | yes (PR 776) |
| r7 | not_found is refused once a record is chosen (the paper was found: closed); the search-limit reply says so | r6: ci100050t chose the right record, then gave not_found | not run | kept untested (Tim 22 Dec: archival is good enough for now; test split unspent) |
| base | the fixed policy fetches a page copy that turns out to be a PDF; it always ends with a verdict | vague: DRAGEN was unfinished | | yes |

## Search eval (no model)

`search-eval` checks whether code's searches list the requested work among the 8 records the agent
sees. Vague dev, 48 cases: plain search lists it for 0.917 (first for 0.604); with the author and year
search for citations, 0.979.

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

- Hard dev with the round 5 code (check nothing was lost), then the test split once: vague test 14,
  hard test 24.
- Time: after a full text is kept, the model hunts supplements on hosts that already failed (Europe
  PMC supplementaryFiles, bioRxiv 429, PMC /pdf/ links). A cap on actions after the full text, or
  code fetching the listed supplements, could halve the slow cases.

- r4 on vague dev in two shards (`--shard 1/2`, `2/2`), each about an hour, so the Mac's GPU can
  alternate with the extraction thread's rounds; then hard dev.
- Choosing between sibling papers (CAMI II has two papers in the same issue): the author search
  now lists Meyer's paper first; check in r5.
- Slow turns (45 to 60 s) when replies are long: shorter replies (fewer links per page, records
  without aliases) if r5 is still slow.
