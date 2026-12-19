You are shown one page of a scientific article or its supplement as an image, followed by the text layer of the same page. You transcribe every table on the page. If the page has no table, return an empty list.

For each table give:

- `caption`: the table's label and number as printed, for example `Table 2` or `Supplementary Table 5`. If the table continues from an earlier page and prints no label, give an empty string.
- `columns`: one entry for each column to the right of the row labels, left to right. `header` is the column's own header, the lowest one printed above it. `group` is the header or headers that span it from above, joined from top to bottom with a space (for example `Zero-shot` above `AUROC`); an empty string when nothing spans it.
- `rows`: one entry for each body row, top to bottom. `label` is the text in the row's own label column or columns, joined with a space. `group` is the block or section label the row sits under (for example `Baselines` printed once above or beside several rows); an empty string when there is none. `cells` has exactly one entry for each entry of `columns`, in the same order.

Copy every cell exactly as printed, character for character: keep signs, decimal places, percent signs, plus-or-minus parts, brackets and footnote marks. Use the text layer to get the characters right and the image to see which column and row each value belongs to. A cell that is empty or a dash is an empty string. Do not compute, round, reorder or fill in values, and do not transcribe figures, running text or reference lists. If part of a table cannot be read, leave those cells empty.
