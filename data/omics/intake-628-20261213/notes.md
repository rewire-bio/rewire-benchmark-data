# Intake for issue #628

Add discovered method Autonomous de novo protein binder design with Claude: Autonomous de novo protein binder design by an AI agent (Claude)

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-13. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-628-20261213-method-autonomous-de-novo-protein-binder-design-with-claude` (method, depth tier 2)
- `intake-628-20261213-dataset-claude-protein-binder-design` (dataset)

## Sources

- https://assets.claude.com/30bf50e22a01388bb29bf077ee3f244531594b7a.pdf: `intake-628-20261213-source-assets-claude-com-30bf50e22a01388bb29bf077ee3f244531594b7a-p`, SHA-256 2361bb06922f18db55f76ad5da0ed6e6150df24b2aadbc30fd4ff3c54d32d4b0, application/pdf
- https://huggingface.co/datasets/Anthropic/claude-protein-binder-design: `intake-628-20261213-source-huggingface-co-datasets-anthropic-claude-protein-binder-desi`, SHA-256 5ee070cc4c5de194b7ab712f6ba4e2e49f2af4d00fcb5150e13c599e67754a9d, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.29.770055v1: not opened (HTTP 403)

## Not added

- None.

## Links

- None.

Proposed but not written:

- Autonomous de novo protein binder design with Claude uses_data e2: not supported at a location in a source

## Possible duplicates in the store

- Autonomous de novo protein binder design with Claude against `benchbench-cloning-20261106-method-claude-code` ("Claude Code"): distinct, Different resource. The paper describes a binder-design campaign protocol and names no Claude Code product. Ruling rests on the name and the paper; the stored record was not opened.
- claude-protein-binder-design against `uc-binder-20261022-data-bindcraft-cldn1` ("BindCraft binder design target Claudin1"): distinct, Stored name says BindCraft on one target (Claudin1); this dataset has 1,440 Claude-designed miniproteins on 16 targets.
- claude-protein-binder-design against `uc-binder-20261022-data-alphaproteo-bhrf1` ("AlphaProteo binder design target BHRF1"): distinct, AlphaProteo dataset for a single target (BHRF1). Target overlaps, but designs and source differ.
- claude-protein-binder-design against `uc-binder-20261022-data-alphaproteo-trka` ("AlphaProteo binder design target TrkA"): distinct, AlphaProteo dataset for a single target (TrkA). Different resource.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| Autonomous de novo protein binder design with Claude | version |   | No |
| Autonomous de novo protein binder design with Claude | access | Prompts, kickoff messages and the document corpus are released as one of three archives at the Hugging Face repository.  | Yes |
| claude-protein-binder-design | version |   | No |
| claude-protein-binder-design | access | Hugging Face dataset repository, released as three archives. The viewer lists 20 subsets and one full split. | Yes |
| claude-protein-binder-design | species |   | No |
| claude-protein-binder-design | scope_note |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 3175 | 38869 | 236543 | 10615 | 0 | 3 | $0.0642 |
| claude-haiku-5-5 | 8946 | 0 | 0 | 5403 | 0 | 0 | $0.0036 |
| claude-sonnet-5-5 | 10 | 130949 | 266170 | 3495 | 0 | 2 | $0.3890 |
| Total | | | | | | | $0.4568 |
