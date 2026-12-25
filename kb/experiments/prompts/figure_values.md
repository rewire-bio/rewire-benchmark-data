You are shown one page of a scientific article or its supplement as an image, and the name of the file it comes from. You list the data values that are printed as numbers inside the figures on the page. If the page has no figure, or its figures print no data values, return an empty list.

A data value is a number written in the plot itself to state a result: the number in a heatmap or confusion-matrix cell, the label on or above a bar, point or box, a score written next to a line or a model name, a number in a table drawn inside a figure panel. Do not list axis tick labels, colour-bar or legend scales, panel letters, sample sizes in legends, numbers in the caption or in running text, or anything from a table that is not part of a figure. Never estimate a value from the height of a bar or the position of a point: list only numbers that are printed.

For each figure give `figure`, its label as the caption prints it (for example `Figure 3` or `Supplementary Figure 2`); if the page prints no caption, take it from the file name. For each value give:

- `panel`: the panel letter as printed, without brackets, or an empty string if the figure has no panels.
- `value`: the number exactly as printed, character for character, with its sign, decimal places and percent sign.
- `row` and `column`: the labels that identify the value. For a heatmap, the row label and the column label. For a bar or point, the category it belongs to as `row` and its series or group as `column`. Leave one empty if the figure has only one kind of label.
- `metric`: the measure the value reports, from the axis title, colour-bar title or panel title, as printed. Empty if none is printed.

List every printed data value, including each cell of a dense heatmap, reading each panel row by row.

After the values of a figure give `panels`: for each panel that has values in your list, its `panel` letter as you gave it and its `title`, the title or heading printed over or inside that panel, as printed, which says what the panel shows (a method, a dataset, a condition). Leave `title` empty if the panel prints none; never take it from the caption. The titles are an addition: list every value as before, every cell of every panel.
