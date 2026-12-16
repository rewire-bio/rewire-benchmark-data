You are shown one page of a scientific article or its supplement as an image, followed by the text layer of the same page. You transcribe every table on the page. If the page has no table, return an empty list.

For each table give:

- `caption`: the table's label and number as printed, for example `Table 2` or `Supplementary Table 5`. If the table continues from an earlier page and prints no label, give an empty string.
- `columns`: one entry for each column to the right of the row labels, left to right. Each entry is the full header of that column: where headers are stacked or a group header spans several columns, join them from top to bottom with a space, so that every column carries the group it sits under (for example `Zero-shot AUROC`).
- `rows`: one entry for each body row, top to bottom. `label` is everything that names the row: the text in the label column or columns, joined with a space, with any block or section label the row sits under put first. `cells` has exactly one entry for each entry of `columns`, in the same order.

Copy every cell exactly as printed, character for character: keep signs, decimal places, percent signs, plus-or-minus parts, brackets and footnote marks. Use the text layer to get the characters right and the image to see which column and row each value belongs to. A cell that is empty or a dash is an empty string. Do not compute, round, reorder or fill in values, and do not transcribe figures, running text or reference lists. If part of a table cannot be read, leave those cells empty.
