# MassSpecGym in the Wild v2 and MS/MS Primary Literature Batch (2026-12-02)

## Scope
1. Adds `arXiv:2606.19624v2` (*MassSpecGym in the Wild* v2, 29 October 2026) and MassSpecGym v1.5 updates across Tables 1, 2, 3, 4, 5 and 11.
2. Extracts primary MassSpecGym benchmark tables from JESTR (`PMC12233093`), MVP (`PMC12980492`), FLARE (`PMC12873900`), MADGEN (`arXiv:2501.01950v4`), DiffMS (`arXiv:2502.09571v2`), MS-BART (`arXiv:2510.20615v1`), FOAM (`arXiv:2602.07709v1`) and FRIGID v3 (`arXiv:2604.16648v3`).
3. Promotes `discovery-benchmark-massspecgym`, its three task records, `discovery-model-dreams`, `discovery-model-msalign`, and the 24 MassSpecGym 2024 (`arXiv:2410.23326v1`) baseline configurations and evaluations to `source_checked` with backed `configuration_of` links, plus links MSAlign v1 comparator configurations.
4. Connects formula-free mass-based retrieval protocols from MassSpecGym 2024, JESTR 2025 and MassSpecGym in the Wild v2 to `use-case-mass-spectrum-molecule-shortlisting` (excluding formula-conditioned MIST and grey leaked rows) and fixes the 27 November mapping claims on v1 Hit rate@5 and MCES@1 to exclude grey leaked rows.
