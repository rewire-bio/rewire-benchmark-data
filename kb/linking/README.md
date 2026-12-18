# Linking benchmark

Measures the step that ties an extracted result to the records the database already holds: which
model or method was evaluated (the system), on which benchmark, with which dataset. A matcher is
given the words that locate a result in its paper and must name the existing record for each of
the three, or say there is none.

## What the benchmark is

`link_benchmark.py` builds it from the record store. No model is used.

- One item is one distinct mention in one paper: a result's source locator, the quoted row and
  column labels in it, and the paper's title.
- The truth is what the store links that result to, followed to the record papers share: a
  configuration to the model, method or pipeline it configures, a protocol or task to its
  benchmark, a subset to its dataset. Records of one kind with the same name count as one entity.
- Each slot is `existing` (another paper's results belong to the entity, or it has a source outside
  this paper), `new` (known only through this paper) or `unknown` (the store names none).
- A matcher is always asked with the paper's own records hidden (`link_catalogue.py`), so `existing`
  means "find it" and `new` means "say there is none".

| Set | Papers | Mentions | Input |
| --- | --- | --- | --- |
| `dev` | 258 | 27,343 | store locators; tune on this |
| `test` | 113 | 9,899 | store locators; papers fixed by a hash of the paper id, never tuned on |
| `gold` | 12 | 979 | the row labels, column headers and caption of dev gold cells, which is what the extractor sees |

The files in `benchmark/` are a snapshot of the store on 18 December 2026; `manifest.json` holds
their hashes and counts. `python3 kb/linking/link_benchmark.py` rebuilds them, which changes the
snapshot and so starts a new series in the ledger.

## Scores

`python3 kb/linking/link_score.py --matcher <name> --set dev|test|gold [--record "note"]`

Per slot, the mean over papers with a 95% interval from resampling papers:

- `found`: of mentions whose record exists outside the paper, the share linked to it
- `wrong`: the share linked to a different record
- `related`: the part of `wrong` where the record chosen is another version of the right one
  (family and checkpoint, or one name beginning with the other)
- `duplicate`: the share left unlinked, so a second record would be made
- `merged`: of mentions known only through this paper, the share linked to some other record

`--record` appends the score to `ledger.jsonl` with the matcher's code hash and the set's hash.
Entries are never rewritten.

First round, no model (system slot):

| Matcher | Set | Found | Wrong | Duplicate | Merged |
| --- | --- | --- | --- | --- | --- |
| `exact-label` | dev | 0.339 [0.284, 0.395] | 0.035 | 0.625 | 0.089 |
| `whole-label` | dev | 0.349 [0.291, 0.407] | 0.024 | 0.628 | 0.072 |
| `ranked` | dev | 0.663 [0.606, 0.719] | 0.118 | 0.219 | 0.268 |
| `ranked` | test | 0.686 [0.583, 0.779] | 0.101 | 0.212 | 0.185 |
| `ranked` | gold | 0.381 [0.144, 0.657] | 0.186 | 0.433 | 0.075 |

`ranked` finds 36% of benchmarks on test and 4% of datasets. Of its wrong system links, 3 of 12
points on dev and 5 of 10 on test are `related`: the store holding a family and a checkpoint as
separate records. The rest are real matcher errors.

## What limits it

- **The truth is the hand-curated store, and it is not consistent.** 47 system names are held by
  more than one record (108 records). The same model appears at family level in one paper and
  checkpoint level in another ("Nucleotide Transformer v2", "NT-v2", "nt-v2-250m-multi-species")
  with no link between them, so some `wrong` and `merged` outcomes are the store disagreeing with
  itself. A sample of errors should be read by hand before the last few points are trusted.
- **Datasets and benchmarks are seldom shared across papers in the store.** 752 of 796 datasets
  with results belong to one paper. `merged` is therefore trusted for systems only.
- **The `dev` and `test` input is a curator's locator**, not extractor output. The `gold` set is
  the realistic input, on 12 papers, and scores lower.
- Names alone cannot tell "GPT-4o" the model from an agent that uses GPT-4o, or "Ensemble" in one
  paper from "Ensemble" in another. That needs the paper's text, which is a model step.

## Files

`link_store.py` reads the store and follows links. `link_catalogue.py` is the name index with one paper
hidden. `link_match.py` holds the matchers. `link_score.py` scores and records. `tests/` covers each.
