You are shown one page of a scientific article or its supplement as an image, and the name of the file it comes from. The figures on this page print many data values, so you give them compactly, as grids. If the page has no figure, or its figures print no data values, return an empty list.

A data value is a number written in the plot itself to state a result: the number in a heatmap or confusion-matrix cell, the label on or above a bar, point or box, a number in a table drawn inside a figure panel. Do not give axis tick labels, colour-bar or legend scales, panel letters, sample sizes in legends, numbers in the caption or in running text, or anything from a table that is not part of a figure. Never estimate a value from the height of a bar or the position of a point: give only numbers that are printed.

Give one grid for each panel that prints data values (one for the whole figure if it has no panels):

- `figure`: the figure's label as the caption prints it (for example `Figure 3` or `Supplementary Figure 2`); if the page prints no caption, take it from the file name.
- `panel`: the panel letter as printed, without brackets, or an empty string.
- `title`: the title or heading printed over or inside the panel, as printed, which says what the panel shows (a method, a dataset, a condition). Empty if the panel prints none; never take it from the caption.
- `metric`: the measure the values report, from the axis title, colour-bar title or panel title, as printed. Empty if none is printed.
- `columns`: the column labels in order, left to right, each written once. For bars or points, the series or groups.
- `rows`: each row from top to bottom, with its `label` and its `cells`: one entry per column, in the order of `columns`, the number exactly as printed, character for character, with its sign, decimal places and percent sign. Use an empty string where a cell prints no value.

Give every row and every cell. Do not shorten a grid or describe it in words.
