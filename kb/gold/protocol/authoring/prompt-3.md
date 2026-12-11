Please make version 1.2 of the protocol with these changes, keep everything else as it is, and output the complete revised document only.

1. The gold must be exhaustive. Remove the `no-numeric-content` reason for every table item that holds data cells: `sheet` and `markup_table` items with parser data cells, and `pdf_table` items. A table whose data cells hold only check marks, crosses, Yes/No, detected/not detected, plus/minus signs or similar is transcribed like any other table. Keep the reason only for items that are not tables (for example a supplementary entry or a file with no data at all), and say so.

2. Non-numeric data cells (check marks, crosses, Yes/No, detected/not detected, present/absent, grades written as words, and similar) are transcribed exactly as printed, glyph for glyph (for example `✓`, `✗`, `Yes`, `not detected`), and get a category. Add a category `qualitative-result` for a non-numeric value that states an outcome of a system, method, condition or group (for example whether a tool detected a variant, whether a method supports a feature it was tested for, a pass/fail outcome). Place it in the decision order so that missing markers still go to `empty-or-na`, settings stated in words still go to `parameter-or-setting`, and descriptive text still goes to `count-or-descriptive` or `other`. State whether `is_result` is true for it. Add two short invented examples.

3. Section 8: non-numeric values compare as exact strings after rules 1 to 3 (markers, whitespace, minus); case is kept.

4. Update the checklist, the category lists in the output format, and the version number to 1.2.

Keep the plain style: no em or en dashes, no metaphors.
