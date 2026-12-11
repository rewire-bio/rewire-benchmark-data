# Intake for issue #615

Add discovered model Laminar: Laminar: self-supervised encoder for imaging spatial transcriptomics

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-11. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-615-20261211-model-laminar` (model, depth tier 3)

## Sources

- https://github.com/gerstung-lab/laminar: `intake-615-20261211-source-github-gerstung-lab-laminar-laminar-tissue-embedding-fields`, SHA-256 9d537e4778382753730028224c93f5bb29505794cab666cc9312bdda983dd925, text/html
- https://huggingface.co/Elihei/laminar-b: `intake-615-20261211-source-elihei-laminar-b-hugging-face`, SHA-256 a540200266d73e9f1687cc95559948aa0524ab5a203f5bec11bf9f2f494e19bc, text/html
- https://pypi.org/project/laminar-bio/1.0.0/: `intake-615-20261211-source-laminar-bio-pypi`, SHA-256 9066028c0272a998862e3d647a2c80d586799fdf01bb3bc9fbd49d4f1a9bc53d, text/html
- https://arxiv.org/pdf/2612.12003: `intake-615-20261211-source-arxiv-org-pdf-2612-12003`, SHA-256 083446bd7affb3939d17282b2f9f5ab6baf372e7981e8ceb83bdc42c6a77a5ee, application/pdf
- https://elihei2.github.io/laminar/docs/benchmarks.html: `intake-615-20261211-source-benchmarks-8212-laminar-documentation`, SHA-256 e09590b75d989f1408ae213a738f801ceb4203d55a92c4e89cfebb583225983c, text/html
- https://elihei2.github.io/laminar: `intake-615-20261211-source-laminar`, SHA-256 e39f32ab2a401d4ef9f8cfa9d3c0be2d0dd41b21b252045db513422965bc25c0, text/html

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
| Laminar | source |   | Yes |
| Laminar | source |   | Yes |
| Laminar | version | v1 | Yes |
| Laminar | access | Code on GitHub (gerstung-lab/laminar), installed with pip install laminar-bio. Weights are downloaded from the Hugging F | Yes |
| Laminar | licence | Code: Apache-2.0. Weights: CC BY-NC 4.0 (non-commercial use only). | Yes |
| Laminar | training_data | Pretrained on public data only: 22.2 billion transcripts from 632 imaging-based spatial transcriptomics (iST) sections ( | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2941 | 21774 | 112008 | 8311 | 0 | 3 | $0.0415 |
| claude-haiku-5-5 | 8242 | 0 | 0 | 3385 | 0 | 0 | $0.0025 |
| claude-sonnet-5-5 | 1049 | 34697 | 68086 | 2007 | 0 | 1 | $0.1157 |
| Total | | | | | | | $0.1597 |
