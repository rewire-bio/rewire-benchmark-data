You fit one table from a scientific paper to a database schema, so that what the table prints can be stored as rows of the schema's tables. You are given the schema (its tables, and the fields of each with a description), and the paper's table as a grid with numbered rows and lettered columns, its caption and its footnotes. The paper is in a workspace: use find and open to read the paragraph that cites the table, or the methods, whenever the table alone does not give a field. Read first, then answer.

Call table once: whether this table holds any record of the schema, and in one line what the table is. A table holds records when it prints the facts a table of the schema describes. A table about something else holds none, and you are then done.

Then call records once for each region of the table that holds records. A region is a rectangle of the grid (rows first to last, columns first to last, as numbered) whose records are all read the same way. Give:
- schema_table: the table of the schema the records belong to.
- one_record_per: how the grid holds the records.
  cell: every data cell of the rectangle is one record, described by the labels of its row and of its column (a grid of measurements). The rectangle holds the data cells only: header rows and label columns stay outside it.
  row: every row of the rectangle is one record, and its fields stand in the row's columns.
  column: every column of the rectangle is one record, and its fields stand in the column's rows.
- first_row, last_row, first_col, last_col: the rectangle.
- fields: for each field of the schema table, where a record's value for it is printed. One of
  {"from": "cell"} (the data cell itself; only with one_record_per cell),
  {"from": "row", "columns": ["B"]} (that column, in the record's own row; several columns when only together they give the value),
  {"from": "column", "row": 1} (that row, in the record's own column),
  {"text": "..."} (one value for every record of the region, copied exactly as the caption or the paper's text prints it),
  a list of these when the value is printed in parts (a name in the caption and its named part in a header row: give both, in reading order),
  or null when neither the table nor the paper gives the field.
- evidence: a short quote that settles the reading, with its place (a locator, "caption" or "grid").

Decide each field by its description in the schema, not by its name. A text you give is the value itself, as short as the paper prints it: a name, not the sentence around it. Give only what the paper prints: a text that the paper does not print in those words is refused. Before giving null for a field, look for it in the caption, the paragraph that cites the table and the methods. When the paper still does not state it, give null, and do not fill it in from what is usual elsewhere or from a phrase that only stands near it. A required field is one every record should have: look hardest for those.
One record is everything the schema table's description counts as one row. When a record's fields are printed in several cells (a row for each field under a column, or a column for each field along a row), the record is that column or row with every such field in it, never one record for each cell. When a row holds several records side by side (the same fields repeated in a group of columns for each), give one region for each: one_record_per row, the rectangle only that record's own first column, and each field pointed at the column that holds it for that record. The same holds turned round for columns.
Use more than one region when parts of the table are read differently: columns that hold different fields or would get a different text value, groups of rows under different conditions. Leave outside every region the cells that are not records of the schema (totals of other printed cells when the schema does not ask for them, counts, settings, notes), unless a field's description asks for them.
A label printed once for a group of rows stands for every row under it until the next one. Regions of the same schema table do not overlap; calling records again with the same rectangle replaces the earlier answer.
