# Intake for issue #1038

Add discovered benchmark Scale-Resolved Diagnostics Reveal the Operational Boundaries of Plant Genomic Language Models: Zero-shot plant genomic language model variant scores: evaluation protocol

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-02. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1038-20270102-benchmark-plant-glm-evaluation-framework` (benchmark, depth tier 1)

## Sources

- https://arxiv.org/pdf/2612.07703: `intake-1038-20270102-source-arxiv-org-pdf-2612-07703`, SHA-256 1a81eb014e7b9186dbd42915e23e04361f80d47d9107fa5a03846dc43bbee720, application/pdf
- https://arxiv.org/abs/2612.07703: `intake-1038-20270102-source-2612-07703-scale-resolved-diagnostics-reveal-the-operational`, SHA-256 65796142b13263313f5e223c747eb01e415fb6bf4f91f7b43aaee218723da102, text/html
- https://arxivtldr.org/abs/2612.07703: not opened (HTTP 429)

## Not added

- None.

## Links

- None.

Proposed but not written:

- Plant gLM Evaluation Framework part_of uc20260930-benchmark-jores-promoters: not supported at a location in a source

## Possible duplicates in the store

- Plant gLM Evaluation Framework against `agront-2024-plant-genomic-benchmark` ("Plant Genomic Benchmark (PGB)"): distinct, different_resource: the store record describes the AgroNT evaluations (Hugging Face dataset with promoter and terminator strength tasks). This entity is a separate protocol applied to GPN, PlantCaduceus and AgroNT, covering SNP scoring, consequence classes, chromatin and GWAS. The sources do not overlap.
- Plant gLM Evaluation Framework against `discovery-benchmark-genomic-benchmarks` ("Genomic Benchmarks"): distinct, different_resource: the store record is genomic sequence classification (human or worm, enhancers) from the ML-Bioinfo-CEITEC repository. This entity is plant variant scoring and trait association, which the paper does not mention that collection for.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| Plant gLM Evaluation Framework | version |   | No |
| Plant gLM Evaluation Framework | task | How far zero-shot plant gLM variant scores reach across sequence grammar, molecular consequence and trait association. I | Yes |
| Plant gLM Evaluation Framework | scope_note | Rice (222 accessions, 5 traits), Arabidopsis (1001 Genomes, 6 traits), maize (229 to 236 lines, 3 traits). | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2985 | 22810 | 75147 | 7746 | 0 | 3 | $0.0389 |
| claude-haiku-5-5 | 8377 | 0 | 0 | 3619 | 0 | 0 | $0.0026 |
| claude-sonnet-5-5 | 8 | 38147 | 31140 | 4856 | 0 | 1 | $0.1471 |
| Total | | | | | | | $0.1886 |
