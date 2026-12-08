# Licence records for intake benchmark sources, 7 December 2026

The extraction gold standard selects papers by an exact licence test on the source record. Fourteen benchmark source records stated no licence, while the licence resolver of 17 November had already found a CC BY 4.0 licence for each from Crossref and, for all but one, Europe PMC. This batch writes those resolved candidates into the records.

Rule: the record has no `attributes.licence`; `data/archive/licence-candidates.jsonl` has a candidate for that record with status `resolved`, family `cc-by` or `cc0` and agreement `none-recorded`. The value written is the candidate's `observed_licence`, which already has a row in `data/archive/licence-map.tsv` (tier `t0-public`). `missing_metadata.licence` is removed.

Not changed: the supplement record `uc-clinical-20260930-source-civic-supp`, whose candidate is the article's licence, and 28 records whose only candidates are strings the licence map has no row for.
