# Plain names for stored datasets, 24 December 2026

Stored dataset records carry the benchmark, paper or split in their name ("NT benchmark H3K4me1",
"ATOM3D MSP (ATOM3D split)"). A paper prints the plain name ("H3K4me1", "MSP"), so the pipeline's
writer did not find the stored record and made a second one. This change gives 39 stored records the
names papers print, in `attributes.printed_names`. No name, id, link or value of a record changes.

- `printed-names.tsv`: the reviewed list. 38 data records and one benchmark record (40 names), each
  with the paper that printed the name and the benchmark the record sits within.
- `corrections.csv`: the same list as the table `npm run records:correct` applies.
- `not-joined.tsv`: 9 pairs that look alike and are not the same data. The stored record is another
  benchmark's cut (PLABench's test sets of Kiba and Davis, GFMBench-API's BEND variant sets,
  ProteinBench's CAMEO 2022), so the paper's own data gets its own record.

## Where the pairs came from

The pipeline ran 30 random archived papers with dataset records switched on (pull request 905) and
reported each record it made whose name a stored record also holds. Each pair was read against the
stored record's evaluations: a pair is on the list only when the stored record's evaluations are
assessed on the benchmark the paper lists the name under, or the paper is the record's own source
(one record, HumanGut-all).

## How a printed name may be used

Rule R12 of the specification: a printed name matches only for a paper that is a source of the
record, or when the paper lists the name under the benchmark or dataset the record belongs to.
"MSP" under ATOM3D is the stored ATOM3D record; "MSP" anywhere else is not.

## Checks

- Each record's benchmark was found through its stored evaluations, not from its name.
- None of the names is among the 171 records proposed by the corpus entity pass of the same day.
