Thank you. Please revise the protocol with these five changes, keep everything else as it is, and output the complete revised document only (version 1.1).

1. Scope of text. The specification asks for "in-text result statements", not every number in the text. Change 4.6 and 2.1 so that a text block is an item only if it contains at least one sentence that states a result of the study or of cited work (a value that would be categorised result, derived-aggregate, change-or-difference or rank). Within such a sentence, every number is a mention and is labelled under Section 6 as now. Numbers in other sentences are not mentions. Say how the annotator decides sentence boundaries.

2. Parser grid roles. The parser grid gives every valued cell of a machine-readable table, including header and stub cells. The parser assigns each cell a role: `header`, `stub` or `data`, by a fixed rule. Annotators produce cell records only for `data` cells. If the parser's role, row labels or column headers for a cell look wrong, the annotator still labels the cell and adds `parser-grid-error` with a note. Say this in 4 and 11.

3. Compact form for parser grids. A machine-readable table can hold thousands of data cells that share their semantic fields. Add a `block` record type: it names an item, a rectangular range of parser data cells (first and last row and column, in the item's native addressing), and one set of semantic fields, category and flags that apply to every cell in the range. Inside a block, `system_printed` and `dataset_printed` may be given as a reference to a label position instead of a literal string, for example `{"from": "row_label", "index": 0}` or `{"from": "column_header", "index": 1}`, resolved per cell to the printed label at that position. A later cell record for a cell inside a block overrides the block for that cell. State the deterministic expansion rule, and that compared outputs are always the expanded per-cell records. Blocks are not allowed for annotator-produced grids or sampled tables.

4. Sampled tables. In a sampled table, records (cell or block) are allowed only for the sampled addresses. A block cannot be used there.

5. Units. In Section 5 rule 4, add that a unit word inside a label (such as "Time (s)") counts as found in that label, and that "%" in a header applies to the cells under it.

Keep the plain style: no em or en dashes, no metaphors.
