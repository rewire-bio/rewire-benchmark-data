# Intake for issue #621

Add discovered method SeqSimFit: Mutation-selection protein evolution simulation with model-derived fitness objectives

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-12. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-621-20261212-method-seqsimfit` (method, depth tier 2)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.10.26.761958v1.full: not opened (HTTP 403)
- https://www.biorxiv.org/content/10.64898/2026.10.26.761958v1.full.pdf: `intake-621-20261212-source-www-biorxiv-org-content-10-64898-2026-10-26-761958v1-full-pd`, SHA-256 8f12f8ef87617996feaf24d9b4982138f6f6c22e9aa9c4bbb5f29d1740d0f606, application/pdf
- https://zenodo.org/records/24902578: `intake-621-20261212-source-simulating-protein-evolution-with-programmable-fitness-objec`, SHA-256 393ca40ca7e78613b0e59720d8c854deb1173f4a806fd9c3d3e01bd75afbdf36, text/html
- https://github.com/KYQiu21/SeqSimFit: `intake-621-20261212-source-github-kyqiu21-seqsimfit-the-sequence-evolutionary-simulatio`, SHA-256 63f07863bccced9f152f95b69c06d127237363a910572b0d82257fa5bc6e2c13, text/html
- https://colab.research.google.com/drive/1DCDmWv99yDNn1it0vc_cwNzru5DqK_Pp: `intake-621-20261212-source-google-colab`, SHA-256 cb7db3263551fad709a8b4f1f7a384ad0421781b491017d2c4c5d5213fbe4ca2, text/html

## Not added

- None.

## Links

- None.

Proposed but not written:

- SeqSimFit family vep-lit-20261014-method-sequence-unet: not supported at a location in a source
- SeqSimFit variant_of vep-lit-20261014-method-sequence-unet: not supported at a location in a source
- SeqSimFit alias_of vep-lit-20261014-method-sequence-unet: not supported at a location in a source

## Possible duplicates in the store

- SeqSimFit against `vep-lit-20261014-method-sequence-unet` ("Sequence UNET"): distinct, Names do not match and no source links the two. Store record not opened; ruling rests on names and absence of links.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| SeqSimFit | version |   | No |
| SeqSimFit | access | Zenodo record 24902578, GitHub KYQiu21/SeqSimFit, and a Colab notebook (not yet verified against each page) | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 11469 | 4193 | 40558 | 8212 | 0 | 3 | $0.0062 |
| claude-sonnet-5-5 | 18 | 11547 | 127125 | 3799 | 0 | 1 | $0.0796 |
| Total | | | | | | | $0.0858 |
