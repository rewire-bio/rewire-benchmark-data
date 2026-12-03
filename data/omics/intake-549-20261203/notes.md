# Intake for issue #549

Add discovered model DynamicsPLM: Zero-shot protein variant effect prediction with MD-enriched ESM2-35M

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-03. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-549-20261203-model-dynamicsplm` (model, depth tier 2)

## Sources

- https://github.com/kabir-ai2bio-lab/DynamicsPLM: `intake-549-20261203-source-github-kabir-ai2bio-lab-dynamicsplm-github`, SHA-256 0ae1615a2a134d0b91df3e95b124a466736074da767b51cc78472b3ce8ff5f1b, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.11.765945v1: `intake-549-20261203-source-dynamicsplm-a-dynamics-enriched-small-protein-language-model`, SHA-256 483b238f472c45e97234d875e6184e7ca269e3630ac5b414458564fdebbe2cda, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.11.765945v1.full: `intake-549-20261203-source-dynamicsplm-a-dynamics-enriched-small-protein-language-model-2`, SHA-256 e1e29334393bf4a5811c451da55fc83e0268a9b70c47a54dde7b00d94e097e15, text/html
- https://doi.org/10.5281/zenodo.23602205: `intake-549-20261203-source-dynamicsplm-model-weights-and-zero-shot-results-zenodo`, SHA-256 e5e220d768c00f35452f003a933fdcf6c76e71a0d87542bfab8b6a15748dfd5d, text/html
- https://zenodo.org/records/23602205: `intake-549-20261203-source-dynamicsplm-model-weights-and-zero-shot-results-zenodo-2`, SHA-256 e5e220d768c00f35452f003a933fdcf6c76e71a0d87542bfab8b6a15748dfd5d, text/html
- https://www.biorxiv.org/content/10.1101/2025.10.06.680789v1.full.pdf: `intake-549-20261203-source-www-biorxiv-org-content-10-1101-2025-10-06-680789v1-full-pdf`, SHA-256 7af09340a234e26305e5e88b793dc5dbe04056a48176a901842e7ee34012fa3c, application/pdf
- https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11507661/: not opened (bot check page instead of the source ("Checking your browser - reCAPTCHA"))

## Not added

- None.

## Links

- None.

Proposed but not written:

- DynamicsPLM family : not supported at a location in a source
- DynamicsPLM variant_of : not supported at a location in a source
- DynamicsPLM alias_of : not supported at a location in a source

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| DynamicsPLM | source |   | Yes |
| DynamicsPLM | source |   | Yes |
| DynamicsPLM | version |   | No |
| DynamicsPLM | access | Code is public at https://github.com/kabir-ai2bio-lab/DynamicsPLM. Weights are on Zenodo, DOI 10.5281/zenodo.23602205, f | Yes |
| DynamicsPLM | licence |   | No |
| DynamicsPLM | training_data | Molecular dynamics data from about 62k proteins, drawn from the Hugging Face dataset ChaoHou/protein_dynamic_properties  | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10844 | 16199 | 51848 | 8773 | 0 | 3 | $0.0080 |
| claude-sonnet-5-5 | 4 | 23564 | 10695 | 1765 | 0 | 0 | $0.0776 |
| Total | | | | | | | $0.0857 |
