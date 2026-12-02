# Use-case board groups and short labels as record attributes, 2026-12-02

Moved the use-case group assignments, group labels, display ordering and short labels from the literal list `GROUPS` in `kb/board.py` onto the 39 `use_case` records in `data/entities/use-cases.jsonl`.

## What changed

- Declared five attributes on `use_case` in `shared/omics/attribute-registry.ts`: `board_group`, `board_group_label`, `board_group_order`, `board_order` and `short_label`.
- Regenerated `data/ontology/rb-attributes.ttl`, `data/ontology/attribute-shapes.ttl` and `data/ontology/context.jsonld` with `npm run kg -- terms` and `npm run kg -- context`.
- Set those five attributes on all 39 `use_case` records in `data/entities/use-cases.jsonl` using the values and ordering previously held in `kb/board.py`, and recorded the change with `npm run records -- change` in one call.
- Removed `GROUPS` from `kb/board.py` and read `groups` in the boards output from the `use_case` records.

No record ID, slug, name, description, status, facet, source, link, pinned decision field or use-case artifact digest changed.
