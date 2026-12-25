# Worked examples of `pipeline curate`

Two runs of the one command, with what came out and what was checked by hand. Both use open-access
papers, cost nothing (the reader is the Claude plan sign-in) and take a few minutes. Counts move by a
few rows between runs.

## 1. A topic outside genomics, with a schema you write: perovskite solar cells

```sh
uv run pipeline curate --papers kb/pipeline/examples/solar-cells.txt \
    --schema kb/pipeline/schemas/solar-cells.json --out out/solar-cells
```

`solar-cells.txt` lists eleven papers: ten chosen because they print device tables, and one that
prints none. The schema has one table, `device`: the device, its absorber material (required),
efficiency, voltage, current density, fill factor and scan direction.

| | |
|---|---|
| Papers collected | 11 of 11 |
| Papers that gave rows | 11 |
| Rows | 93: 90 from tables, 3 read from the text of the paper with no table |
| Rows lacking the absorber | 37, in four papers that do not name it where the reader looked |
| Names joined | `CH3NH3PbI3` and `MAPI`, printed by two different papers, became one entity |

A query the database answers, the best efficiency per absorber:

```sql
select e.name, count(*), max(d.pce_number), count(distinct d.work_id)
from device d join entity e on e.entity_id = d.absorber_entity group by 1 order by 3 desc;
```

| absorber | devices | best efficiency (%) | papers |
|---|---|---|---|
| KSnI3 | 12 | 30.44 | 1 |
| FA0.95Cs0.05PbI3 | 3 | 25.51 | 1 |
| Cs0.05(FA0.95MA0.05)0.95PbI3 | 6 | 22.43 | 1 |
| triple-cation perovskite | 25 | 19.0 | 2 |
| CH3NH3PbI3 | 10 | 18.16 | 2 |

The top line shows a limit of this schema: the KSnI3 paper reports simulated devices, and the schema
has no field that tells a simulation from a measurement. Adding a `category` field for it to the
schema file and running again is the fix; nothing is fetched again.

Checked by hand: 15 table rows (60 numbers) in three papers against their tables, and 17 rows read
from text in three other papers against the passages they cite. All match. The three table papers
were the ones with the simplest tables, not a random sample. Faults seen elsewhere: a column heading
inside device names in one paper, and best and average devices not told apart in another.

## 2. A topic from the archive, with no schema: protein-ligand binding affinity prediction

```sh
uv run pipeline curate --papers kb/pipeline/examples/binding-affinity.txt --out out/binding-affinity \
    --want "how well each method predicts protein-ligand binding affinity: the method, the test set, the metric and the score"
```

Six papers the archive holds, none of them used to tune or test the pipeline. With no `--schema`, the
command read the papers' tables, proposed a schema and wrote it to `out/binding-affinity/schema.json`:
one table, `affinity_prediction_scores`, with the fields method, test_set, metric, score, score_unit,
score_error, training_set and condition.

| | |
|---|---|
| Papers collected | 6 of 6 |
| Papers that gave rows | 6 |
| Rows | 684, from 17 of the 24 tables the papers print |
| Entities | 144 after joining: 97 methods, 19 metrics, 28 test sets |
| Names joined | 28 names into 11 entities, such as `AutoDock Vina` and `AD Vina`, seven spellings of the Pearson correlation, and `CASF-2016`, `CASF-2016 Benchmark` and `CASF-2016 CoreSet` |

Because the test set and the metric are entities, scores from different papers line up. Pearson
correlation on CASF-2016, 57 rows from two papers, the first five:

| method | score | paper |
|---|---|---|
| AK-score-ensemble | 0.812 | doi:10.3390/ijms21228424 |
| Meta-models | 0.777 | doi:10.1021/acs.jcim.4c01116 |
| D (deep learning) | 0.763 | doi:10.1021/acs.jcim.4c01116 |
| CNN-AAC | 0.76 | doi:10.1021/acs.jcim.4c01116 |
| AK-score-single | 0.760 | doi:10.3390/ijms21228424 |

Checked by hand: 20 rows drawn at random from the 684, each against the table line it cites. In all
20 the score, method, metric, test set and condition are what the table prints, including a table
with three stacked header rows. Two of the 20 are right but beside the point: a pose accuracy score
from the one paper that is about docking, and a predicted binding constant filed as a score. A
sentence in `--want`, or an edit to the proposed schema's descriptions, is how to narrow that. One
test set is named only "test set", as the paper's text has it.

## What to look at after a run

- `report.md`: what each paper gave, why a paper gave nothing, the names joined, and any
  supplementary table left out for size.
- `schema.json` (when proposed) and `same-names.json`: both are yours to edit; run again and the
  database is rebuilt from the stored rows without reading the papers again.
- The `source` table: for any value, the file and place that print it.
