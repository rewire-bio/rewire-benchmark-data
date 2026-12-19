# Intake for issue #611

Add discovered method GASTON-VI: Learns spatial axes and molecular gradients from multi-sample spatial-omics data

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-09. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-611-20261209-method-gaston-vi` (method, depth tier 3)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.11.24.769044v1: not opened (HTTP 403)
- https://github.com/chitra-lab/GASTON-VI: `intake-611-20261209-source-github-chitra-lab-gaston-vi-gaston-vi-is-a-variational-infer`, SHA-256 e622aff94fb89e594dbdad79b276a97ebad1d0b64c1bcafb238253ac124218b5, text/html
- https://research.draconitic.com/paper/2z1gt17x4yb6h: not opened (HTTP 530)
- https://globalresearchspace.com/space?star=W7239760450: `intake-611-20261209-source-gaston-vi-efficiently-quantifies-spatial-axes-and-molecular`, SHA-256 90b9bab8ca154b2152718c09522c3b0808bd6305dc12a53a1eb17c19f0eabe08, text/html
- https://www.researchgate.net/figure/Differences-in-gene-panel-size-in-Xenium-a-Boxplot-of-the-number-of-unique-genes_fig4_399684330: not opened (HTTP 403)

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
| GASTON-VI | source |   | Yes |
| GASTON-VI | version |   | No |
| GASTON-VI | access | Public GitHub repository chitra-lab/GASTON-VI (per issue). Inputs are NumPy files with x,y coordinates, a dense count ma | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10537 | 11640 | 19628 | 8115 | 0 | 3 | $0.0068 |
| claude-sonnet-5-5 | 4 | 15594 | 0 | 1895 | 0 | 0 | $0.0579 |
| Total | | | | | | | $0.0647 |
