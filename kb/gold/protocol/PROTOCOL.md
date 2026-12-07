# Annotation Protocol: Gold Standard for Printed Numeric Results

Version 1.2. This protocol is frozen before annotation starts. Any change needs a new version number. Cells annotated under different versions are never merged.

## 1. Purpose and scope

This protocol defines how to record numeric values printed in a paper's tables, supplementary tables and figures, and the numbers in the paper's in-text result statements. The output is used to score automated extraction systems for recall and precision. Two annotators follow it independently. Their outputs are compared cell by cell, and disagreements are adjudicated.

Record what is printed. Do not compute, correct, convert or infer values. Tables are transcribed in full, including data cells that hold non-numeric values. Within scope, label every cell and exclude nothing.

## 2. Inventory

Do the inventory before any cell work.

### 2.1 Item kinds

| kind | what it is |
|---|---|
| `file` | One manifest file. Members of a zip archive are separate `file` items. |
| `sheet` | One spreadsheet sheet, or one CSV or TSV file. |
| `markup_table` | One JATS `table-wrap` table, one HTML `<table>`, or one table in a docx file. |
| `pdf_table` | One table printed in a PDF, including a table that continues across pages. |
| `figure` | One figure, or one figure panel group under one figure label, that has at least one printed numeric value inside the figure area. A figure whose only numbers are axis ticks has no printed values and is not an item. |
| `text_block` | One text block (defined in 3.5) that contains at least one result sentence (defined in 4.6). A block with no result sentence is not an item. |
| `supplementary_entry` | One JATS `supplementary-material` entry. |

### 2.2 Floor coverage

Every item in the parser's inventory floor must map to exactly one inventory record. Put the floor item's identifier in `floor_id`. Annotators add items the floor does not have, such as figures, text blocks and PDF tables without a detected caption, and set `floor_id` to null for them.

A PDF caption hit such as "Table 3" or "Supplementary Table S2" maps to the `pdf_table` item for that table. If the hit is a cross-reference in running text and not a caption, record it as `not-transcribed` with reason `caption-reference-only`.

### 2.3 Status

Each item has one `status`:

- `transcribed`: every data cell is recorded.
- `transcribed-sampled`: the parser supplied a sample list (tables over 2,000 valued cells). Records are allowed only for the sampled addresses, and only as cell records. Block records (10.3) are not allowed in a sampled table. No record is emitted for any other cell. `size` still gives the full table size.
- `container`: a `file` or `supplementary_entry` whose content is recorded as child items. List them in `children`. A container with no child items must instead be `not-transcribed`.
- `not-transcribed`: give exactly one reason from 2.4.

### 2.4 Allowed reasons for `not-transcribed`

Use only these codes:

1. `duplicate-of-item`: the same table or figure is transcribed from another file. Set `duplicate_of` to that item's id. Two copies are duplicates only if they have the same printed label and the same values in the first and last data rows. Keep the copy that comes first in this order: spreadsheet, CSV or TSV, JATS or HTML, docx, PDF. For article text, if a JATS or HTML article exists, take text blocks from it and do not inventory text blocks of the article PDF. For figures, use the article PDF page image if an article PDF exists, otherwise the figure image file.
2. `caption-reference-only`: a caption hit that is a cross-reference, not a caption.
3. `no-numeric-content`: use this only for items that are not tables, that is `file` and `supplementary_entry` items. It applies when the file or entry holds no table, no figure with printed values and no result sentence.
   - Never use this reason for `sheet`, `markup_table` or `pdf_table` items.
   - A table whose data cells hold only non-numeric values (check marks, crosses, Yes/No, detected/not detected, plus or minus signs, and similar) is transcribed like any other table.
4. `empty`: the sheet or table has no cells with content, or has content only in header and stub cells.
5. `file-unreadable`: the file is corrupt, encrypted, or in a format no available tool opens. Describe the failure in `note`.
6. `not-in-collected-files`: the paper refers to a table or file that is not in the manifest.
7. `out-of-scope-content`: the file is source code, an executable, model weights, a binary data file not presented as a table, a license, a checksum list, or an image that is not a figure.

### 2.5 Size

Fill the fields that apply and set the rest to null:

- tables and sheets: `rows`, `cols` (after span expansion) and `valued_cells` (cells whose printed string is not empty);
- figures: `panels` and `printed_values`;
- text blocks: `chars` (length of the block string, see 3.5) and `mentions` (the number of mentions in the block's result sentences).

## 3. Locators

All indices are integers. All strings are Unicode NFC. Field names are exactly as written here and in Section 10.

### 3.1 Spreadsheet, CSV, TSV (`kind: "spreadsheet"`)

- `file`: manifest path. For a zip member, write `archive.zip!/path/in/archive`.
- `sheet`: the sheet name exactly as stored. Use null for CSV and TSV.
- `cell`: A1 address in upper case with no `$`, such as `C7`. For CSV and TSV, row 1 is the first record and column A is the first field.
- A merged range is addressed by its top-left cell.

### 3.2 XML, HTML or docx table (`kind: "markup_table"`)

- `table_id`: for JATS, the `table-wrap` `@id`. If it has none, use `table-wrap[k]`, where k is the 0-based document order of `table-wrap` elements. If one `table-wrap` holds more than one `<table>`, append `#k` (0-based). For HTML, the `<table>` `id` attribute, else `table[k]`, where k is the 0-based document order of all `<table>` elements, nested ones included. For docx, `tbl[k]`, where k is the 0-based document order of `w:tbl` elements.
- `row`: 0-based index over all physical rows in document order (head, body, foot).
- `col`: 0-based cell index after span expansion. A cell with `rowspan` or `colspan` (docx: `gridSpan`, `vMerge`) occupies every position it covers. The cell's record sits at its top-left position. For header and label purposes it applies to every covered position.

### 3.3 PDF table (`kind: "pdf_table"`)

- `page`: 1-based physical page index in the PDF file. Ignore printed page numbers.
- `bbox_pt`: `[x0, y0, x1, y1]` in PDF points, with x0 < x1 and y0 < y1. The origin is the lower-left corner of the page CropBox, or the MediaBox if there is no CropBox, in unrotated page space. Y increases upward. Round to 0.1. The box is the tightest box around the cell's glyphs, including any footnote marker.
- To convert from a page image of an unrotated page: `x_pt = cx0 + x_px * (cw / image_width)` and `y_pt = cy1 - y_px * (ch / image_height)`, where cx0, cy1, cw and ch are the CropBox left edge, top edge, width and height. For rotated pages, apply the inverse rotation and add the `locator-approximate` flag if you are unsure.
- `row`, `col`: 0-based indices in the table's visual grid after span expansion, using the same rule as 3.2. A table that continues across pages continues its row count.
- `text_layer_string`: the characters the PDF text layer returns inside `bbox_pt`, in reading order, with whitespace runs collapsed to one space and trimmed. Use null if the page has no text layer.

### 3.4 Figure (`kind: "figure"`)

- `figure_id`: the printed label normalized to the form `Figure 3` or `Supplementary Figure S2`. If there is no label, use `unlabeled-p{page}-{k}`, with k 1-based from the top of the page.
- `panel`: the printed panel letter or number, else null.
- `page`: as in 3.3 for PDF files. Use null for image files.
- `bbox_px`: `[x0, y0, x1, y1]` in integer pixels on the page image, or on the image file. The origin is the top-left corner. Y increases downward. x1 and y1 are exclusive.
- `image_width`, `image_height`: pixel size of the image used.

### 3.5 In-text statement (`kind: "text"`)

- `block_id`:
  - JATS: the absolute XPath of the block element, with a 1-based position on every step and namespace prefixes omitted, such as `/article[1]/body[1]/sec[2]/p[3]`. Block elements are `p` and `title`, taking the innermost when nested. Elements inside a `<table>` or `ref-list` are excluded. Captions and footnotes are included.
  - HTML: the same XPath form. Block elements are `p`, `li`, `h1` to `h6`, `caption`, `figcaption`, `dt` and `dd`, innermost when nested, excluding anything inside `<table>` other than `caption`.
  - docx: `w:p[k]`, where k is the 0-based index of `w:p` elements that are direct children of `w:body`.
  - PDF: `p{page}-b{k}`. A block is one paragraph, heading, caption or footnote, separated from others by vertical space or indentation. k is 1-based reading order on the page: regions ordered top to bottom, and within a multi-column region the left column fully before the right. A paragraph split across pages gives one block on each page.
- `page`: for PDF, as in 3.3. Otherwise null.
- Block string:
  - Markup: concatenate all descendant text nodes in document order, collapse runs of U+0020, U+0009, U+000A and U+000D to one U+0020, and trim.
  - PDF: the glyph reading of the block's lines joined with one space. A line-final hyphen is kept and the next line is joined to it with no space.
- `char_start`, `char_end`: 0-based Unicode code point offsets into the block string, half-open `[char_start, char_end)`. They cover the mention as defined in 4.6, including any footnote marker.

## 4. Raw grid

### 4.0 Parser grids

For spreadsheets, CSV, TSV, JATS tables and HTML tables, the parser provides the raw grid. It lists every valued cell, including header and stub cells. For each cell it gives:

- the locator;
- the stored value, number format and displayed string;
- the footnote marker;
- the row labels and column headers;
- a `role`: `header`, `stub` or `data`, assigned by the parser's fixed rule.

For spreadsheets, the printed value is the displayed string.

Rules for annotators:

- Never retype or change a parser value.
- Produce one labeled record, either a cell record or a block record (10.3), for every cell whose role is `data`. This includes data cells that hold non-numeric values.
- Produce no record for `header` and `stub` cells. The one exception is a cell that the parser marked `header` or `stub` but that holds a data value. Give it a cell record with the `parser-grid-error` flag.
- If a data cell's role, row labels, column headers, value or marker split looks wrong, still label the cell under Sections 5 and 6, using the parser's grid as given. Add the `parser-grid-error` flag and describe the problem in `uncertainty_note`.

Sections 4.1 to 4.6 apply to grids that annotators produce: PDF tables, figures, docx tables and text.

### 4.1 Fields

- `text_layer_string` (PDF only, in the locator).
- `glyph_reading`: what the page image shows (rules in 4.2). Use null for markup and docx sources.
- `printed_value`: the value string with the footnote marker removed. For PDF it comes from `glyph_reading`, because the image is what is printed. For markup and docx it is the source text. If the text layer and the glyph reading differ and the image is clear, the glyph reading wins. If the image is not clear, add the `value-reading-conflict` flag.
- `footnote_marker`: string or null (see 4.3).
- `row_labels`, `column_headers`: lists of strings (see 4.4).

### 4.2 Glyph reading

- Transcribe the visible characters. Do not correct typos or apply formatting.
- Write superscripts as `^{...}` and subscripts as `_{...}`. For example, write `3.1×10^{-4}`.
- Write a minus sign as U+2212 if the text layer has U+2212 at that place, otherwise as U+002D.
- Collapse internal whitespace to one space and trim.
- Write each unreadable character as `?`, and add the `value-illegible` flag.
- If there is no text layer, the glyph reading is the only reading.
- Non-numeric data cells: transcribe exactly as printed, glyph for glyph, keeping case and spelling. Examples: `✓`, `✗`, `Yes`, `not detected`, `+`, `Moderate`.
  - If the text layer gives a standard Unicode character that matches the visible glyph, use that character.
  - If there is no text layer, or it gives a private-use or non-matching character, use U+2713 for any check mark, U+2717 for any ballot cross, U+00D7 only for a glyph that is a multiplication sign, and U+002B for a plus sign. Write a minus sign by the rule above. If the text layer gave something different, add the `value-reading-conflict` flag.

### 4.3 Footnote markers

A footnote marker is split from the value. It is never part of `printed_value`. Apply these tests in order:

1. A superscript directly after `10` in an exponent form (`×10^{-3}`, `10^{5}`) is an exponent. It is not a marker.
2. `%` is never a marker. Unit words such as `ms` are never markers.
3. These are markers when placed before or after the number: `*`, `**`, `***`, `†`, `‡`, `§`, `¶`, `#`, and any superscript letter, digit or symbol not covered by test 1. This includes significance stars and citation superscripts.
4. A non-superscript letter or letters directly after the number is a marker if it matches a key defined in the item's notes, caption or legend. Otherwise keep it in the value and add the `marker-ambiguous` flag.

For non-numeric values, apply test 3 only, to the start and end of the value. Test 4 does not apply.

Record several markers in printed order, joined with a comma, such as `a,*`. Examples: `0.92a` (note "a" defined) gives value `0.92`, marker `a`. `0.81**` gives `0.81`, `**`. `12.3%` gives `12.3%`, null. `3.1×10^{-4}` gives `3.1×10^{-4}`, null. `0.70^{†}` gives `0.70`, `†`. `Yes^{b}` gives `Yes`, `b`.

### 4.4 Row labels and column headers

- `row_labels`: outermost first. Start with any spanning block label rows above the cell (a row that spans the table width and names a group of rows), outermost block first. Then add the stub cells of the cell's row from left to right.
- A label that visually spans several rows, either by a cell merge or by one label aligned against a rule-bounded group of rows, applies to every row it covers.
- A blank stub cell not covered by a span is recorded as `""`. Do not fill it from the row above.
- `column_headers`: the header cells above the cell's column from the top header row to the bottom. A spanning header applies to every column it covers. Blank header positions are recorded as `""`.
- Copy each label exactly as printed, footnote markers included.
- Figures: `row_labels` is [panel title if printed, then the series or legend label, or the heatmap row label]. `column_headers` is [the category axis label at that position, or the heatmap column label]. Leave out any label that is not printed.
- Text: both lists are empty.

### 4.5 Cells holding several values

A cell gives one record. Set `sub_index` to 0. The `±` and bracket forms in Section 8 stay in one record, because Section 8 splits them.

A cell that prints two or more values separated by `/` or by a space, with headers assigning them to different quantities (such as header `P / R` and cell `0.81 / 0.79`), gives one record per value. Number them with `sub_index` 0, 1 and so on, from left to right. The `printed_value` of each record is its own part. The locator is the same for all of them.

A cell such as `45 (12.3%)` is one record. Section 8 treats the bracketed part as a secondary value, not an interval.

### 4.6 In-text result statements

**Excluded sections.** These have no result sentences:

- the reference list;
- acknowledgements;
- funding;
- author information;
- competing interests;
- data availability;
- display equations.

**Sentence boundaries.** Split each block string (3.5) into sentences by these rules, in order:

1. A sentence never crosses a block boundary.
2. Text inside brackets belongs to the enclosing sentence, even if it contains end punctuation.
3. A sentence ends after `.`, `?` or `!`, plus any closing quote or closing bracket directly after it, when one of these follows: the end of the block, or one space followed by an uppercase letter, a digit, or an opening bracket or quote.
4. A period does not end a sentence in these cases:
   - it is between two digits;
   - it ends one of these abbreviations: `e.g.`, `i.e.`, `et al.`, `etc.`, `vs.`, `cf.`, `approx.`, `ca.`, `Fig.`, `Figs.`, `Tab.`, `Eq.`, `Eqs.`, `Ref.`, `Refs.`, `Sec.`, `No.`, `resp.`, `Suppl.`;
   - it follows a single uppercase letter (an initial).
5. Semicolons and colons do not end sentences.
6. A block with no sentence-ending punctuation, such as a heading, list item or caption title, is one sentence.

**Result sentence.** A sentence is a result sentence if at least one number in it would be categorized `result`, `derived-aggregate`, `change-or-difference` or `rank` under Section 6. This covers results of the study and results quoted from cited work. Numbers in other sentences are not mentions and get no records.

**Mentions.** In a result sentence, every number is a mention. This includes years, citation numbers, and figure, table, section and equation numbers. Label each one under Section 6. Most of these fall under test 8.

One exception: digits that are part of a name or label are not separate numbers. This covers digits joined to letters with no space or by a hyphen (`Set-1`, `top-5`, `F1`, `10-fold`, version strings) and the confidence label forms `95% CI` and `95% confidence interval`.

A mention is the longest span that matches one of these forms:

- a number;
- a number followed by `±` and a number;
- a number followed by a bracketed group;
- a bracketed interval on its own.

A percent sign, an exponent form and attached footnote markers are part of the mention. An unbracketed range, such as "from 0.7 to 0.9", gives two mentions.

For each text cell, record `printed_value` (the mention without its marker) and `context` (the full sentence containing the mention, as printed).

## 5. Semantic layer

Fill every field for every labeled cell, including parser cells. Copy strings exactly as printed. Never paraphrase.

1. `is_result`: true if the category is `result`, `derived-aggregate`, `change-or-difference` or `qualitative-result`. False otherwise. Set this after the category.
2. `metric_printed`: find the strings that name the measured quantity, using the first source that has one:
   1. the cell's row labels and column headers;
   2. the item caption or notes;
   3. for text, the `context` sentence;
   4. for figures, the axis title or legend.

   If more than one label in that source names the metric, join them outermost first with ` | `. If no source names one, write `unreported`.
3. `metric_concept`: a code from the table below. Set it only when `metric_printed`, ignoring case, equals one of the listed forms, possibly with "(%)" or a unit added. Otherwise use null.

   | concept | printed forms |
   |---|---|
   | `accuracy` | accuracy, acc, acc. |
   | `error-rate` | error, error rate, err |
   | `precision` | precision, prec, P |
   | `recall` | recall, rec, R, sensitivity, true positive rate, TPR |
   | `specificity` | specificity, true negative rate, TNR |
   | `f1` | F1, F1 score, F-score, F1-score |
   | `auc-roc` | AUC, AUROC, ROC AUC, AUC-ROC |
   | `auc-pr` | AUPRC, PR AUC, AUC-PR, average precision, AP |
   | `mse` | MSE, mean squared error |
   | `rmse` | RMSE, root mean squared error |
   | `mae` | MAE, mean absolute error |
   | `r-squared` | R2, R^{2}, coefficient of determination |
   | `pearson-r` | Pearson r, Pearson correlation, r |
   | `spearman-rho` | Spearman, Spearman rho, ρ |
   | `loss` | loss |
   | `perplexity` | perplexity, PPL |
   | `runtime` | time, runtime, run time, latency, wall-clock time |
   | `memory` | memory, peak memory |
   | `odds-ratio` | OR, odds ratio |
   | `hazard-ratio` | HR, hazard ratio |
   | `risk-ratio` | RR, risk ratio, relative risk |
   | `mean-difference` | MD, mean difference |
   | `p-value` | p, p-value, P value |
   | `count` | n, N, count, number |

4. `unit`: take the first unit found in this order: inside the cell; the innermost to the outermost label or header; caption or notes; the `context` sentence; the figure axis title.
   - A unit word or symbol inside a label counts as found in that label. For example, the header "Time (s)" gives unit `s`.
   - `%` counts as a unit. A `%` in a column header, such as "Accuracy (%)" or a header that is only "%", applies to every cell under that header. This includes every column a spanning header covers.
   - A scale factor such as `(×10^{-3})` counts as a unit and is recorded as printed.
   - If no unit is found, write `unreported`. Never infer a unit.
5. `system_printed`: the method, model, condition, treatment arm or group whose value this is. Take it from a label or header, then the caption, then the `context` sentence. Write `not-applicable` when the value describes data or settings and no system is printed (for example dataset statistics). Write `unreported` when the value belongs to a system but none is printed.
6. `dataset_printed`: the dataset, split, subset, cohort or test condition, taken from the same sources in the same order. Use null when none is printed.

## 6. Category

Every cell record gets exactly one of the ten categories. For a cell with a point value and an error or interval, the category describes the point value. A separately printed dispersion cell (an SD, SE or interval bound in its own cell) gets the category of the value it describes.

### 6.1 Decision order

Apply these tests in order. The first test that matches decides the category. Tests 5 to 9 apply only to values that contain a digit. A value with no digit that reaches test 5 goes directly to test 10.

1. **`empty-or-na`**: the printed value has no digit 0 to 9 and is one of the following:
   - empty;
   - only dash-like characters (U+002D, U+2012, U+2013, U+2014, U+2212) or dots. The exception: if (a) the item's notes, caption or legend define that symbol as a value, or (b) the same item uses `+` as a data value in the same row or column, the symbol is a value and goes on to the next test;
   - a word or abbreviation stating that no value was obtained: missing, not applicable, not run, not reported, could not be run, did not finish, out of memory, or timed out (for example "NA", "n/a", "N.A.", "nd", "OOM", "timeout", "DNF").

   "Failed" counts as a missing marker only when the notes or labels say that no value was produced. A word that states the outcome of a completed test, such as "Fail" or "not detected", is not a missing marker.
2. **`baseline-or-placeholder`**: the value has a digit and is fixed by definition or convention, not measured or computed from data in the paper. It matches if any of these holds:
   - (a) the cell, its labels or its notes mark it as a reference level ("ref", "reference");
   - (b) the caption, header or notes say values are normalized or relative to a system or condition, and this cell is that system's constant by construction (for example 1.00 or 100, or 0.0 in a difference column for the system the difference is taken from);
   - (c) the notes say this number stands for a missing or not-applicable value;
   - (d) the paper states that the value is a theoretical or analytic constant (for example a chance level given by formula).

   A baseline system's own measured score is not this category. It goes to `result`. A chance or majority-class row whose method is not stated goes to `result`.
3. **`parameter-or-setting`**: an input to the experiment that the authors set, chose, tuned, fixed or inherited. Examples: learning rate, epochs, batch size, threshold, dose, number of seeds or runs, compute budget, split ratio, model size (parameter count, layers, hidden size). This includes settings stated in words, such as an optimizer name or "enabled" in a configuration table. A value chosen by tuning is still a setting.
4. **`count-or-descriptive`**: the value describes the data, the study population or the materials, not an outcome of the systems or conditions being studied. Examples: sample sizes, numbers of items, classes or participants, dataset statistics, cohort characteristics such as mean age ± SD or percent female, and totals of such counts. This includes descriptive words, such as "Yes" in a cohort row "Smoker" or "female" in a participant table.

   A count that is an outcome of running or measuring a system (number of tasks solved, number of adverse events in a trial arm) is not this category.
5. **`rank`**: an ordinal position or rank statistic. The label says rank, position or place, or the value is written as an ordinal ("1st"). This includes average rank.
6. **`change-or-difference`**: the value is labeled or stated as a difference, change, gain, drop, improvement, reduction, relative change, delta (Δ), or ratio between two systems, conditions or time points. This includes "change from baseline".

   These named effect measures are not this category and go to test 9: odds ratio, hazard ratio, risk ratio, relative risk, mean difference, risk difference, standardized mean difference, Cohen's d.
7. **`derived-aggregate`**: the value is labeled as an average, mean, total, sum, overall, all or aggregate across parts, and at least two of the parts it aggregates are printed.
   - For tables and figures, the parts must be in the same item, in the same row or column.
   - For text, the parts must be printed in some item of the paper. Name that item in `uncertainty_note`.

   A mean over runs, seeds or folds whose per-run values are not printed fails this test and goes to `result`.
8. **`other`, by kind**: p-values, test statistics (t, F, χ², z, U), degrees of freedom, confidence levels, years, identifiers (including figure, table, section and equation numbers), and citation numbers, whether they appear as data cells or as text mentions.
9. **`result`**: a measured or computed value of a metric or outcome for a system, method, condition, arm or group on some data. This covers values from the paper's own work and values quoted from cited work, plus named effect measures and measured runtime, memory or cost.
10. **`qualitative-result`**: the value has no digit and states an outcome observed when a system, method, condition or group was run, tested, measured or assessed, in this paper or in cited work. Examples:
    - whether a tool detected a variant (`detected`, `not detected`, `✓`, `✗`);
    - whether a method supported a feature it was tested for;
    - a pass or fail outcome;
    - a rating or grade of an outcome written as a word (`High`, `Moderate`);
    - a `+` or `−` that the item uses as an observed outcome.
11. **`other`**: anything left. This includes:
    - non-numeric text that does not state a missing value, a setting, a description of the data, or an outcome. An example is a system property that was not tested in the paper or in cited work, such as a license or a programming language;
    - symbols such as `✓` used to state such a property.

If two tests seem to match, the earlier one decides. If you cannot tell whether a test matches, choose the category you think more likely, add the `category-ambiguous` flag, and set `category_alternative`.

### 6.2 Worked examples (invented)

Table X. Caption: "Accuracy (%) on two test sets. Δ is relative to Base. ^{a} single run."

| | Set-1 | Set-2 | Avg. | Rank | Δ |
|---|---|---|---|---|---|
| Base | 71.2 | 68.0 | 69.6 | 3 | 0.0 |
| Model P | 74.5 ± 0.3 | 70.1 | 72.3 | 2 | +2.7 |
| Model Q | 75.9^{a} | n/a | n/a | 1 | +4.7 |

- Base, Set-1, 71.2: `result` (a baseline system's own measured score).
- Model P, Set-1, `74.5 ± 0.3`: `result`. The point value is 74.5 and the error is 0.3. The unit is `%`, from the caption.
- Avg. column, 69.6 and 72.3: `derived-aggregate` (labeled average, with both parts in the same row).
- Rank column: `rank`.
- Base, Δ, 0.0: `baseline-or-placeholder` (test 2b, a constant by construction).
- Model P, Δ, +2.7: `change-or-difference`.
- Model Q, 75.9^{a}: value `75.9`, marker `a`, `result`.
- `n/a` cells: `empty-or-na`.

Table Y (cohort): "Age, years | 54.1 ± 9.2" gives `count-or-descriptive`. "Participants, n | 312" gives `count-or-descriptive`. "Total | 312" gives `count-or-descriptive` (test 4 comes before test 7).

Table Z (effects): "Group A | 1.00 (ref)" gives `baseline-or-placeholder`. "Group B | 1.42 (1.10, 1.83)" gives `result` (odds ratio, a named effect measure). "p | 0.004" gives `other`.

Table W (settings): "Learning rate | 0.01" gives `parameter-or-setting`. "Parameters | 12M" gives `parameter-or-setting`. "Inference time (ms) | 8.4" gives `result`, with unit `ms`.

Table V. Caption: "Detection of spiked variants. ✓ detected, ✗ not detected, – not run."

| | Variant V1 | Variant V2 | Variant V3 |
|---|---|---|---|
| Tool A | ✓ | ✗ | not detected |
| Tool B | ✓ | ✓ | – |

- `✓`, `✗` and `not detected`: `qualitative-result`, with `is_result` true. Each is transcribed exactly as printed.
- The dash in Tool B, Variant V3: the caption defines it as "not run", which states that no value was obtained, so test 1 applies and it is `empty-or-na`.

Table U. Caption: "Properties of the compared tools. Robustness was tested in Section 4."

| | Open source | Optimizer | Robust to missing input | Stress test |
|---|---|---|---|---|
| Tool A | Yes | Adam | ✓ | Pass |
| Tool B | No | SGD | ✗ | Fail |

- Open source `Yes` and `No`: `other` (a property that was not tested).
- Optimizer `Adam` and `SGD`: `parameter-or-setting` (a setting stated in words).
- Robust to missing input `✓` and `✗`: `qualitative-result` (a feature tested in the paper).
- Stress test `Pass` and `Fail`: `qualitative-result` (the outcome of a completed test).

Text block: "We trained each model for 20 epochs with a learning rate of 0.01. Model P reached 74.5% on Set-1 (p = 0.003), 3.3 points above Base, with 5 seeds (Table 2)."

- The first sentence has no number that would be a result, so it is not a result sentence. 20 and 0.01 are not mentions.
- The second sentence is a result sentence. Its mentions are:
  - 74.5%: `result`;
  - 0.003: `other`;
  - 3.3: `change-or-difference`;
  - 5: `parameter-or-setting`;
  - the 2 in "Table 2": `other`.
- The "1" in "Set-1" is part of a name and is not a mention.

Seeds table: columns "Seed 1 | Seed 2 | Seed 3 | Mean". The Mean column is `derived-aggregate` and the seed columns are `result`. If the paper prints only "Mean over 3 seeds", that mean is `result`.

## 7. Same-result groups

A same-result group links printed instances of one result across files, tables, figures and text within one paper. The deterministic matcher proposes groups. Annotators check each one.

**Membership test.** A cell belongs in a group only if all of these hold for it and every other member:

1. The same `system_printed` referent. Different spellings of the same name count as the same.
2. The same metric and the same `dataset_printed` referent, including split.
3. The same condition or setting where one is printed (for example the same k, the same seed count).
4. The point values are equal under Section 8, or one value is the other rounded half away from zero to the shorter value's decimal places (0.923 and 0.92), or one is a percent and the other is a fraction with x% = 100 × y (92.3% and 0.923).

Rule 4 applies only to grouping. It never changes value equivalence.

**Actions.**

- *Accept*: every member passes. Keep the proposed id.
- *Split*: one or more members fail. Remove them. Members that still match each other form new groups with ids `{proposed}-a`, `{proposed}-b` and so on.
- *Add*: a cell that passes against all members but was not proposed. Give it the group's id.
- A cell with no match keeps `group_id` null. Singletons have no id.

All members of a group must have the same category. If they do not, add the `group-ambiguous` flag to each member.

Block records (10.3) carry no group id. To put a cell that is covered by a block into a group, write a cell record for it. The cell record overrides the block for that cell.

Annotators are compared on the partition of cells into groups, never on id strings.

## 8. Value equivalence table

These rules apply identically to the gold and to every system being scored. They turn a `printed_value` into components. Components are compared as exact strings. Point is compared to point, error to error, interval bounds to interval bounds, and secondary value to secondary value. The point comparison decides whether a value matches.

1. **Markers.** Footnote markers are removed, as split in 4.3. `0.92a` (marker a) equals `0.92`.
2. **Whitespace.** All whitespace characters are removed, so the other rules can be applied. `0.92 ± 0.03` becomes `0.92±0.03`.
3. **Minus.** U+2212 (minus sign) and U+002D (hyphen-minus) are equal. Both become U+002D. `−0.4` equals `-0.4`. No other dash character is a minus.
4. **Exponents.** A superscript exponent, or `×10` followed by an exponent (with U+00D7 as the multiplication sign), becomes e-notation. The canonical form is: the mantissa as printed, then lowercase `e`, then `-` for a negative exponent, with no `+` sign and no leading zeros in the exponent. A printed `E` or `e` form is rewritten in the same canonical form. A bare `10^{-3}` becomes `1e-3`. Examples:
   - `6 × 10−3` becomes `6e-3`;
   - `2.5×10^{4}` becomes `2.5e4`;
   - `1.2E-03` becomes `1.2e-3`.
5. **Plus-minus.** `±` (U+00B1) splits the value into point and error. `74.5±0.3` gives point `74.5`, error `0.3`. Only U+00B1 triggers this rule.
6. **Bracketed intervals.** A group in `()` or `[]` that holds two numbers separated by `,`, `;`, `to`, U+002D or U+2013 becomes interval low and interval high. The number before the bracket is the point. Use null for the point if there is none. A leading label inside the bracket that ends in letters (`95% CI`, `CI`, `IQR`) is removed first. A separator dash is a dash that directly follows a digit. Examples:
   - `1.42 (1.10, 1.83)` gives point `1.42`, low `1.10`, high `1.83`;
   - `0.81 [95% CI 0.77 to 0.85]` gives point `0.81`, low `0.77`, high `0.85`.

   A bracket with one number is a secondary value, not an interval: `45 (12.3%)` gives point `45`, secondary `12.3%`.
7. **Percent.** The `%` sign is kept and compared. `12.3%` equals `12.3%`. `12.3%` does not equal `12.3` or `0.123`.
8. **Thousands separators.** A comma, U+2009, U+202F or U+00A0 inside the integer part is removed when the first group has 1 to 3 digits and is not `0`, and every later group has exactly 3 digits. `1,234,567` equals `1234567`. `0,923` and `1,23` are not changed.
9. **No leading-number matching.** A component matches only if the whole string is equal. `6e-3` never matches `6`. `0.92` never matches `0.925`.
10. **Non-numeric values.** A value with no digit is compared as an exact string after rules 1 to 3 only. The whole string is the point component, and case is kept. Rules 4 to 8 do not apply. Examples:
    - `not detected` equals `not  detected` (rule 2);
    - `Yes^{a}` with marker `a` equals `Yes` (rule 1);
    - `Yes` does not equal `yes`;
    - `✓` does not equal `✔` or `Yes`.
11. **Nothing else is equal.** In particular, these pairs do not match:
    - values that differ by rounding;
    - `0.920` and `0.92`;
    - `.92` and `0.92`;
    - `+2.7` and `2.7`;
    - `6e-3` and `0.006`;
    - a percent and a fraction;
    - a decimal comma and a decimal point;
    - U+2013 and U+002D used as a minus;
    - `+/-` and `±`;
    - non-numeric values that differ in case or in any character.

## 9. Uncertainty

Always give a best-guess value and label, even when you add a flag. Add flags to `uncertainty` from this closed list:

| code | use when |
|---|---|
| `value-illegible` | one or more characters cannot be read (written as `?`) |
| `value-reading-conflict` | the text layer and the glyph reading differ and the image does not settle it |
| `marker-ambiguous` | it is unclear whether a character is a marker |
| `label-ambiguous` | it is unclear which row labels or column headers apply |
| `category-ambiguous` | two categories are plausible (set `category_alternative`) |
| `metric-ambiguous` | the metric source is unclear |
| `unit-ambiguous` | the unit source is unclear |
| `system-ambiguous` | the system is unclear |
| `dataset-ambiguous` | the dataset is unclear |
| `group-ambiguous` | group membership is unclear or members' categories differ |
| `locator-approximate` | a bbox or offset may be inexact |
| `parser-grid-error` | the parser grid seems wrong for this cell: value, marker split, role, row labels or column headers |

Put a short reason in `uncertainty_note`.

What a flag means downstream:

- Every flagged cell goes to adjudication, even if both annotators agree.
- The adjudicator resolves the cell, or marks a field as unresolved.
- A cell whose value is still unresolved is excluded from both the recall and precision denominators. An extraction that matches it is neither credited nor penalized.
- A cell whose category is still unresolved is excluded from category-specific scores.

## 10. Output format

Write one JSON Lines file per paper per annotator. Write one record per line, in this order: inventory records, then block records, then cell records. Every field is present. Use null where a field does not apply.

The ten category values are: `result`, `derived-aggregate`, `rank`, `change-or-difference`, `baseline-or-placeholder`, `empty-or-na`, `count-or-descriptive`, `parameter-or-setting`, `qualitative-result`, `other`.

### 10.1 Inventory record

| field | type |
|---|---|
| `record_type` | `"inventory_item"` |
| `paper_id` | string |
| `annotator_id` | string |
| `protocol_version` | string |
| `item_id` | string, unique within the paper |
| `floor_id` | string or null |
| `kind` | one of the 2.1 kinds |
| `locator` | object (below) |
| `label_printed` | string or null |
| `size` | object: `rows`, `cols`, `valued_cells`, `panels`, `printed_values`, `chars`, `mentions` (integer or null each) |
| `status` | `transcribed`, `transcribed-sampled`, `container`, `not-transcribed` |
| `not_transcribed_reason` | 2.4 code or null. `no-numeric-content` is allowed only when `kind` is `file` or `supplementary_entry`. |
| `duplicate_of` | item_id or null |
| `children` | list of item_id |
| `sample_count` | integer or null |
| `note` | string or null |

Item locators:

- `file`: `{kind, file}`
- `sheet`: `{kind, file, sheet, used_range}`
- `markup_table`: `{kind, file, table_id}`
- `pdf_table`: `{kind, file, pages: [{page, bbox_pt}]}`
- `figure`: `{kind, file, figure_id, page, bbox_px, image_width, image_height}`
- `text_block`: `{kind, file, block_id, page}`
- `supplementary_entry`: `{kind, file, entry_id}`

```json
{"record_type":"inventory_item","paper_id":"P0001","annotator_id":"A1","protocol_version":"1.2","item_id":"I004","floor_id":"F017","kind":"pdf_table","locator":{"kind":"pdf_table","file":"article.pdf","pages":[{"page":6,"bbox_pt":[56.7,410.2,538.6,702.9]}]},"label_printed":"Table 2","size":{"rows":5,"cols":6,"valued_cells":24,"panels":null,"printed_values":null,"chars":null,"mentions":null},"status":"transcribed","not_transcribed_reason":null,"duplicate_of":null,"children":[],"sample_count":null,"note":null}
```

### 10.2 Cell record

| field | type |
|---|---|
| `record_type` | `"cell"` |
| `paper_id`, `annotator_id`, `protocol_version`, `item_id` | string |
| `grid_source` | `"parser"` or `"annotator"` |
| `locator` | object, one of the forms in Section 3. For parser cells, copied unchanged from the parser. |
| `sub_index` | integer, default 0 |
| `raw` | null for parser cells. For annotator cells, an object: `glyph_reading` (string or null), `printed_value` (string), `footnote_marker` (string or null), `row_labels` (list of string), `column_headers` (list of string), `context` (string or null, text only) |
| `semantic` | object: `is_result` (boolean), `metric_printed` (string), `metric_concept` (string or null), `unit` (string), `system_printed` (string), `dataset_printed` (string or null) |
| `category` | one of the ten category values |
| `category_alternative` | one of the ten category values, or null |
| `group_id` | string or null |
| `uncertainty` | list of Section 9 codes |
| `uncertainty_note` | string or null |

Cell locators:

- `spreadsheet`: `{kind, file, sheet, cell}`
- `markup_table`: `{kind, file, table_id, row, col}`
- `pdf_table`: `{kind, file, page, bbox_pt, row, col, text_layer_string}`
- `figure`: `{kind, file, figure_id, panel, page, bbox_px, image_width, image_height}`
- `text`: `{kind, file, block_id, page, char_start, char_end}`

Annotator-produced cell:

```json
{"record_type":"cell","paper_id":"P0001","annotator_id":"A1","protocol_version":"1.2","item_id":"I004","grid_source":"annotator","locator":{"kind":"pdf_table","file":"article.pdf","page":6,"bbox_pt":[210.4,640.1,262.0,650.3],"row":3,"col":1,"text_layer_string":"75.9a"},"sub_index":0,"raw":{"glyph_reading":"75.9^{a}","printed_value":"75.9","footnote_marker":"a","row_labels":["Model Q"],"column_headers":["Set-1"],"context":null},"semantic":{"is_result":true,"metric_printed":"Accuracy (%)","metric_concept":"accuracy","unit":"%","system_printed":"Model Q","dataset_printed":"Set-1"},"category":"result","category_alternative":null,"group_id":"G03","uncertainty":[],"uncertainty_note":null}
```

Parser-produced cell:

```json
{"record_type":"cell","paper_id":"P0001","annotator_id":"A1","protocol_version":"1.2","item_id":"I009","grid_source":"parser","locator":{"kind":"spreadsheet","file":"supp/tables.xlsx","sheet":"S3","cell":"D7"},"sub_index":0,"raw":null,"semantic":{"is_result":false,"metric_printed":"n","metric_concept":"count","unit":"unreported","system_printed":"not-applicable","dataset_printed":"Set-2"},"category":"count-or-descriptive","category_alternative":null,"group_id":null,"uncertainty":[],"uncertainty_note":null}
```

### 10.3 Block record

A block record labels a rectangular range of parser data cells in one item with one set of semantic fields, one category and one set of flags.

Where blocks are allowed:

- only for items whose grid comes from the parser (`sheet` items, and JATS or HTML `markup_table` items);
- only for items with status `transcribed`.

Blocks are not allowed for annotator-produced grids (PDF tables, figures, docx tables, text) or for sampled tables.

| field | type |
|---|---|
| `record_type` | `"block"` |
| `paper_id`, `annotator_id`, `protocol_version`, `item_id` | string |
| `block_ref` | string, unique within the file |
| `range` | object: `first_row`, `last_row`, `first_col`, `last_col` in the item's native addressing (below) |
| `semantic` | object: `is_result` (boolean), `metric_printed` (string), `metric_concept` (string or null), `unit` (string), `system_printed` (string or label reference), `dataset_printed` (string, null or label reference) |
| `category` | one of the ten category values |
| `category_alternative` | one of the ten category values, or null |
| `uncertainty` | list of Section 9 codes |
| `uncertainty_note` | string or null |

**Native addressing.**

- Spreadsheet, CSV, TSV: rows are 1-based integers and columns are A1 column letters, as in 3.1. The range covers the columns from `first_col` to `last_col` in column order (A=1, B=2, ..., Z=26, AA=27).
- JATS and HTML tables: rows and columns are the 0-based `row` and `col` of 3.2.
- First values must not be greater than last values.

**Label reference.** In `system_printed` and `dataset_printed` only, you may give an object instead of a string:

- `{"from": "row_label", "index": i}` resolves to entry i (0-based) of the cell's parser `row_labels`;
- `{"from": "column_header", "index": i}` resolves to entry i (0-based) of the cell's parser `column_headers`.

The reference is resolved separately for each cell in the range. All other fields are literal values.

**Validity.** A file is invalid, and must be fixed before submission, if any of these holds:

- two blocks of one item overlap;
- a block range contains no parser data cell;
- `is_result` does not match `category` under Section 5 rule 1;
- a label reference resolves to a missing or empty string for any expanded cell that no cell record overrides.

```json
{"record_type":"block","paper_id":"P0001","annotator_id":"A1","protocol_version":"1.2","item_id":"I010","block_ref":"B01","range":{"first_row":5,"last_row":40,"first_col":"C","last_col":"F"},"semantic":{"is_result":true,"metric_printed":"AUC","metric_concept":"auc-roc","unit":"unreported","system_printed":{"from":"row_label","index":0},"dataset_printed":{"from":"column_header","index":1}},"category":"result","category_alternative":null,"uncertainty":[],"uncertainty_note":null}
```

### 10.4 Expansion rule

Before any comparison, adjudication or scoring, each file is expanded deterministically:

1. Take the blocks in file order. For each block, go through rows from `first_row` to `last_row`, ascending, and within each row through columns from `first_col` to `last_col`, ascending. At each position, if the item's parser grid has a cell anchored there whose role is `data`, emit one cell record with these fields:
   - `record_type` "cell";
   - `paper_id`, `annotator_id`, `protocol_version` and `item_id` from the block;
   - `grid_source` "parser";
   - `locator` copied from the parser;
   - `sub_index` 0;
   - `raw` null;
   - `semantic` from the block, with label references resolved for that cell;
   - `category`, `category_alternative`, `uncertainty` and `uncertainty_note` from the block;
   - `group_id` null.

   Positions with no parser cell, positions covered by a span but not anchored there, and cells with role `header` or `stub` are skipped.
2. Take the cell records in file order. For each one, delete every expanded record with an identical locator, then add the cell record. A cell record therefore overrides the block completely for that cell. A cell needing several `sub_index` values must have all of them written as cell records.
3. No two records in the result may share a locator and `sub_index`.

The compared output is always this expanded set of per-cell records. Block records are never compared directly.

## 11. Checklist before submitting

1. Every floor item maps to exactly one inventory record, and every `not-transcribed` record has a reason from 2.4.
2. No `sheet`, `markup_table` or `pdf_table` item uses `no-numeric-content`. Tables whose data cells hold only non-numeric values are transcribed.
3. Every manifest file, including zip members, has a `file` record.
4. Every transcribed item has a record, either a cell record or a block record, for every parser `data` cell or every annotator data cell, numeric or not. A sampled item has cell records for exactly the sampled addresses and no blocks.
5. No `header` or `stub` parser cell has a record, unless it holds a data value and carries `parser-grid-error`.
6. Every data cell whose parser role, row labels, column headers, value or marker split looks wrong is still labeled and carries `parser-grid-error` with a note.
7. Every figure with printed values and every text block with a result sentence is inventoried. Sentences were split by the rules in 4.6. Every number in a result sentence has a record, and no number outside result sentences has one.
8. No parser value was retyped or changed.
9. Non-numeric data cells in annotator grids are transcribed glyph for glyph, with case kept, using the character rules in 4.2.
10. Every footnote marker in annotator grids is split by the tests in 4.3.
11. Every PDF cell has both `text_layer_string` (or null if there is no text layer) and `glyph_reading`.
12. Row labels are outermost first, spanning block labels are included, and blank stubs are recorded as `""`.
13. Every cell has all semantic fields, using `unreported`, `not-applicable` or null as Section 5 says. Units found inside labels and `%` in headers have been applied.
14. Every category is one of the ten values and was chosen by the first matching test in 6.1. Values with no digit skipped tests 5 to 9. `is_result` matches the category, and it is true for `qualitative-result`.
15. Blocks are used only on parser grids of fully transcribed items, do not overlap, and pass the validity checks in 10.3. The expansion in 10.4 runs without error.
16. Every proposed group was accepted, split or extended using the membership test in 7. Grouped cells inside blocks have their own cell records.
17. Every uncertain cell has a best guess, at least one flag, and a note.
18. Every line parses as JSON, field names match Section 10 exactly, records are in the order inventory, block, cell, and `protocol_version` is `1.2`.