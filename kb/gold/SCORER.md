# Gold scorer specification

Version 4. This file fixes how `kb/gold/score.py` scores an extraction arm against the gold. It is
committed and tagged before any annotation and before any arm is scored. Changing a rule here after
arm scores have been seen counts as loosening a measure; a change needs a new version and a new tag,
and scores made under different versions are not compared.

## 1. Inputs

**Gold, per paper.** The expanded per-cell records of protocol 10.4, after adjudication, plus the
parser pre-pass (`prepass.json`, `grid.jsonl`). Each gold cell has: item, kind (table, text or
figure), native address, printed value and marker, the stored value for spreadsheet cells, row
labels, column headers, context sentence for text, figure id and panel for figures, semantic
fields, category, group id, and a status (`resolved` or `unresolved`).

**Gold variants.** The scorer takes one gold variant per run: `final` (adjudicated), `final+pooled`
(final plus the pooled additions layer, section 9), `opus-only` and `gemini-only` (one annotator's
records, unadjudicated, for the bias check).

**Predictions.** One adapter per arm turns that arm's own output into prediction records:

| field | meaning |
|---|---|
| `pred_id` | stable id within the arm's paper output |
| `kind` | `table`, `text`, `figure` or `unknown`, from the arm's own locator |
| `file` | manifest path the arm names, or null |
| `table_ref` | the gold item key the arm's table resolves to (file plus sheet, table-wrap id, HTML table id or printed table label), or null |
| `address` | native address (`A1` for sheets, `r{row}c{col}` for markup) if the arm gives one, or null |
| `value` | the printed value string as the arm wrote it |
| `labels` | the arm's printed label strings, row parts first, then column parts |
| `context` | a quoted sentence or snippet, or null |
| `figure_id`, `panel` | for figure predictions, or null |
| `metric`, `system`, `unit`, `metric_concept` | the arm's field values, or null |

Adapters are written and frozen (committed, and listed with their sha256 in the score report)
before the first scoring run of that arm. An adapter only renames and unpacks: it never drops a
record, never edits a value, and never consults the gold. Store-style labels such as
`row 1 (AWS, ...)` or `block 'X'` are unpacked into their printed parts (`AWS`, `X`). A prediction
whose table cannot be resolved keeps `table_ref` null and is still scored (stage B).

## 2. Values

Values are compared with `kb/gold/equivalence.py`, which implements protocol section 8 and nothing
looser. A prediction's value is canonicalised with no marker; if the gold cell has a marker and the
prediction's raw value ends with that marker, the marker is removed first.

A prediction value can match a **slot** of a gold cell. A cell has one slot per component present:
`point`, `error`, `low`, `high`, `secondary`. For spreadsheet cells the `point` slot also accepts
the stored value exactly as stored (the shortest decimal repr of the stored number), because a reader
of the file sees both; such matches are counted as `stored` matches and reported per arm.

A prediction matches a slot only if its canonical point equals the slot's string exactly. The one
addition, from version 2: a prediction also matches a spreadsheet cell's `stored` slot when both are
plain decimals that parse to the same binary float, because a reader that writes out the stored
double in full (`0.91574818871483499`) and one that writes its shortest repr (`0.915748188714835`)
have read the same stored value. This applies to the stored value only; printed decimals are never
rounded or compared as floats.

Non-numeric values (for example `Yes`, `No`, `detected`, `not detected`) are compared by the same
rule: the canonical string must be equal, case included.

## 3. Labels

`norm(s)`: Unicode NFKC, lowercase, U+2212 to `-`, `^{...}` and `_{...}` unwrapped, every character
that is not a letter, digit, `.`, `%` or `-` replaced by a space, then split on spaces. Footnote
marker symbols (`* † ‡ § ¶ #`) are removed.

`label_sim(pred, gold)`: the share of gold label tokens that occur in the prediction's labels:
`|G ∩ P| / |G|` over token sets, where G is the union of `norm` over the gold cell's row labels and
column headers, and P the union over the prediction's `labels`, `metric`, `system` and `context`. If
G is empty, `label_sim` is 1.0. Ties in assignment are broken by the Dice coefficient
`2|G ∩ P| / (|G| + |P|)`, then by gold address order, then by `pred_id`.

A label match is **exact** when the token sets of gold labels and prediction labels are equal, and
**fuzzy** otherwise. Each arm's exact and fuzzy match counts are reported.

**Threshold.** A pair is allowed only if `label_sim >= TAU`. TAU is set by `kb/gold/calibrate.py` on
a synthetic set only (section 11) before any real arm output is scored, and written to
`kb/gold/scorer-threshold.json`. Every report includes a sensitivity table at TAU - 0.1 and TAU + 0.1.

**Locator match.** If the prediction's `address` and `table_ref` resolve exactly to the gold cell's
address and item, and the value matches a slot, the pair is allowed with similarity 1.0 regardless
of labels. Locator matches are counted separately.

## 4. Assignment

One-to-one, by maximum total similarity (Hungarian, `scipy.optimize.linear_sum_assignment`), in three
stages. Each gold slot takes at most one prediction, and each prediction matches at most one slot.

- **Stage A, per table.** Predictions whose `table_ref` resolves to a gold item are matched against
  that item's slots.
- **Figure values first.** A prediction of kind `figure` still unmatched is matched against the gold
  figure cells by the figure rule of stage C. A paper often prints one number in a figure and in a
  table or a sentence; without this step the figure's value could be given to the table's cell in
  stage B, and the figure's own cell, which no table value can take, was left unmatched.
- **Stage B, per paper.** Predictions still unmatched (including those with no resolvable table)
  are matched against every gold table slot in the paper not taken in stage A.
- **Stage C, text and figures.** Predictions still unmatched are matched against gold text and
  figure cells. Text: the value matches a slot and the `norm` tokens of the prediction's context
  (or its labels, if it has no context) cover at least TAU of the tokens of the gold context
  sentence, or the gold sentence's tokens cover at least TAU of the prediction context's tokens.
  Figure: the value matches a slot and the normalised figure id (`fig` and `figure` forms reduced to `figure N`;
  a supplementary figure, written `Supplementary Figure 10`, `Supplementary Figure S10` or `Fig. S10`,
  to `figure s10`; an extended data figure to `figure eN`) is equal; if both sides give a panel, the panels
  must be equal.

**Split components.** Two predictions that match different slots of one cell (for example `0.85` to
the point and `0.02` to the error of `0.85 ± 0.02`) are both matches. Only a `point` match makes the
cell a hit for recall.

**Same-result groups.** Assignment runs on cells, ignoring groups. Afterwards, for recall, a group
counts once and is hit if any member's point slot is matched. For precision, a prediction matched to
any member is a match. Per arm, the report counts groups whose only matched member is not the
group's primary member (the member in the earliest item in this order: spreadsheet, CSV or TSV, JATS
or HTML, PDF table, figure, text).

## 5. Exclusions

A prediction is excluded from precision, and counted by reason, when:

- **unresolved**: its best allowed pair is a gold cell whose status is `unresolved`;
- **out of sample**: it resolves (stage A or B) to a sampled table, matches no sampled cell, and
  its value and labels match (same rules) a data cell of that table's full parser grid that is not
  in the sample.

Unresolved gold cells are also excluded from recall and field accuracy.

## 6. Categories and the primary set

The primary set is `result`, `rank`, `change-or-difference`, `derived-aggregate` and
`qualitative-result`.

- **Primary recall**: hits on primary-set units / primary-set units.
- **Result recall**: the same for `result` alone. **Qualitative recall**: the same for
  `qualitative-result` alone. **All-category recall**: every category.
- **Primary precision**: predictions matched to primary-set cells / scored predictions, where scored
  predictions are all predictions minus exclusions (section 5). Predictions matched to non-primary
  cells stay in the denominator; their category breakdown is reported.
- **All-category precision**: matched predictions / scored predictions.

A unit is a same-result group or an ungrouped cell. A group's category is its members' category; a
group whose members disagree on category takes the primary member's category.

## 7. Recall weighting

Reported three ways for every recall measure:

1. **Micro, unsampled**: units in items that were not sampled.
2. **Weighted**: all units, each sampled-table unit weighted by 1 / that table's sampling fraction.
   A group's weight is 1 if any member is in an unsampled item, else the primary member's weight.
3. **Per-paper macro**: the weighted recall of each paper, averaged over papers with at least one
   unit in the measure's category set.

Precision is micro over scored predictions, and also per-paper macro.

## 8. Other measures

- **Inventory recall**: transcribed gold items (tables, sheets, figures, text blocks) with at least
  one matched cell / all transcribed gold items.
- **Field accuracy** on matched point slots, against resolved cells only:
  - metric: every `norm` token of the prediction's metric occurs in the gold cell's row labels,
    column headers, metric_printed, item caption tokens; empty prediction metric is wrong;
  - system: every token of the prediction's system occurs in the gold row labels, column headers or
    system_printed;
  - unit: `norm` equality with the gold unit; a gold `unreported` is matched by a null, empty or
    `unreported` prediction unit;
  - vocabulary concept: reported separately, only on cells with a gold `metric_concept` and only for
    arms that were given the vocabulary.
- **Store calibration**: for the store's gold results on the same papers, the share the new gold
  contains (value and label rules above), and for the rest the reason: collection gap, outside the
  manifest, category, sampled out, or annotator disagreement.

## 9. Pooled additions

After every candidate arm is frozen and before precision is used to choose, every arm's unmatched
predictions go through the deterministic locator check: the prediction must resolve to a parser
cell, or for PDFs to a text-layer token inside an inventoried table region, whose value matches and
whose labels pass TAU. Confirmed cells form a versioned pooled-additions layer recording which arms
surfaced each. Cells only a model could confirm go to the blind two-family ruling of the gold brief.
Precision is reported against `final` and against `final+pooled`; the method is chosen on the
second. The report states how much the gold grew per arm.

## 10. Bias check and decision rule

Each arm is scored against `opus-only` and `gemini-only`. If an arm gains more, in primary F1, from
its own family's gold than the other arms gain, the comparison is marked provisional.

The decision rule is the gold brief's: per-paper macro F1 on the primary set, precision with pooled
additions; paired paper-level bootstrap, 10,000 resamples, seed 20261207, 95% interval for each
candidate's difference from the leader; candidates whose interval includes zero are tied; among tied
candidates the lowest cost per paper wins, then the shortest wall time. About 11 papers can only
separate differences of roughly 10 points or more.

## 11. Threshold calibration

`kb/gold/calibrate.py` builds a synthetic set with a fixed seed: tables with repeated values in
several rows and columns, spanning block labels, and predictions whose labels are perturbed in the
ways extractors differ (abbreviation, reordering, dropped block label, extra context words, merged
row and column labels, typo in one token), plus decoys that carry a correct value with the labels of
another cell. For each TAU in 0.30, 0.35, ..., 0.90 it scores the synthetic predictions and records
pairing precision and recall. TAU is the value with the highest pairing F1; ties go to the higher
TAU. The calibration output, the chosen TAU and the synthetic set's sha256 are committed with the
scorer tag.

## 12. Version history

- Version 1 (tag `gold-scorer-v1`): never used to score an arm.
- Version 2 (tag `gold-scorer-v2`): adds the stored-float rule in section 2. The extraction diagnosis
  of 7 December found correct spreadsheet values written as the full stored double that version 1
  scored as misses. Synthetic tests for four diagnosis cases were added; the other three (header
  separators and case, key-value row locators, non-numeric values) already passed under version 1.

- Version 3 (tag `gold-scorer-v3`): values follow protocol 1.2 section 8, which compares a value
  with no digit after markers, whitespace and minus only (case kept). An empty value no longer
  matches an empty prediction. The primary set is unchanged; `qualitative-result` cells count in
  all-category recall and precision and are also reported on their own.

- Version 4 (tag `gold-scorer-v4`): `qualitative-result` joins the primary set, because these are
  results and the store records them; it is also reported on its own. No arm had been scored.

## 13. Held-back

Held-back gold lives only in the private store. `score.py --heldback` writes one total per measure
over the whole held-back selection and refuses (exits non-zero, writes nothing) if any aggregate
covers fewer than 5 papers, or differs by fewer than 5 papers from another held-back aggregate in the
same report. It never writes per-paper or per-stratum held-back figures. Held-back scoring runs once,
on the chosen method only.
