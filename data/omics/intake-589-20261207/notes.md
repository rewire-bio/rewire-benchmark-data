# Intake for issue #589

Add discovered method Spec2Function: Predict metabolite function from MS2 spectra via spectrum-text contrastive model and RAG

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-07. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-589-20261207-method-spec2function` (method, depth tier 3)

## Sources

- https://www.shen-lab.org/publication/deciphering-the-biological-function-of-tandem-mass-spectra-using-a-dual-modal-metabolite-language-model/: `intake-589-20261207-source-deciphering-the-biological-function-of-tandem-mass-spectra-u`, SHA-256 b2e3bd23aca92ffa78e1c94d0f5f756bc48c828de9bd9f023f79335803376135, text/html
- https://www.shen-lab.org/software/spec2function/: `intake-589-20261207-source-spec2function-shen-lab-ntu`, SHA-256 f0b497429f639b06f21996932e6f6956d86a2e854400afb2ca8aab54837e1125, text/html
- https://github.com/orgs/jaspershen-lab/repositories: `intake-589-20261207-source-jaspershen-lab-repositories-github`, SHA-256 65d1490b3e4d2a386ef0232eee183d775349b5073357476bae05766dcf0d67c6, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.16.766993v1: not opened (HTTP 403)

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| Spec2Function | source | https://github.com/orgs/jaspershen-lab/repositories | No |
| Spec2Function | version |   | No |
| Spec2Function | access | Web app at https://spec2function.jaspershenlab.com/ (Single Spectrum and Metabolite Set workflows). Source code at the p | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2419 | 23565 | 147181 | 5955 | 0 | 3 | $0.0382 |
| claude-haiku-5-5 | 7285 | 0 | 0 | 2985 | 0 | 0 | $0.0022 |
| claude-sonnet-5-5 | 4 | 19056 | 0 | 1261 | 0 | 0 | $0.0603 |
| Total | | | | | | | $0.1007 |

## Revision after review

The reviewer agent requested changes (https://github.com/rewire-bio/rewire-benchmark-data/pull/592#pullrequestreview-6230097075). The intake agent revised the batch once; it changes only the fields the review did not pass, and it does not revise again.

- `intake-589-20261207-method-spec2function` access: dropped the value.
