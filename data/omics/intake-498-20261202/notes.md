# Intake for issue #498

Add discovered model Loki2: Single-cell molecular recovery from H&E histology images

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-02. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-498-20261202-model-loki2` (model, depth tier 3)

## Sources

- https://github.com/GuangyuWangLab2021/pathweb: `intake-498-20261202-source-github-guangyuwanglab2021-pathweb-github`, SHA-256 5e8fe87bec560d84d248f22ee2c8b3b089510dae1a3f9d759ccedc6348255360, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.14.766416v1: not opened (HTTP 429)
- https://www.nature.com/articles/s41592-025-02707-1: `intake-498-20261202-source-client-challenge`, SHA-256 32ed63159c77e21ee19ca1b9aa3213ccf0218eb59539560b132a8e68ef0e18ea, text/html
- https://github.com/OmicsML/awesome-foundation-model-single-cell-papers: `intake-498-20261202-source-github-omicsml-awesome-foundation-model-single-cell-papers-g`, SHA-256 f5f06881630292d07da95c19d4cc09cb9da1f34b4f7299327ba5a7b4fd3ccd0c, text/html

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
| Loki2 | version |   | No |
| Loki2 | access | "The pre-train weights and source code will be released on GitHub and Hugging Face after the manuscript is accepted." No | Yes |
| Loki2 | licence |   | No |
| Loki2 | training_data | Loki2 is trained on UniSeg, a pan-tissue resource of 15 million cells with paired segmentation and transcriptomic measur | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2334 | 9058 | 132008 | 6556 | 0 | 3 | $0.0298 |
| claude-haiku-5-5 | 7135 | 0 | 0 | 3016 | 0 | 0 | $0.0022 |
| claude-sonnet-5-5 | 4 | 23014 | 10695 | 1452 | 0 | 0 | $0.0731 |
| Total | | | | | | | $0.1052 |
