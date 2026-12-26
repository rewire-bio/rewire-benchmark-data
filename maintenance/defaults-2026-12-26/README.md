# Defaults named by hand, 26 December 2026

`versions.tsv` (rule A40): three works that hold two versions of the paper in one format, where the
order of rule A37 keeps the earlier version as the default because the work held it first. The later
version becomes the default; the earlier keeps its role and is marked `second_copy`.

- arxiv:2408.10609, article HTML: v4 (697,706 bytes) in place of v1 (476,278 bytes).
- arxiv:2406.10391, article PDF: the current version in place of v1.
- doi:10.64898/2026.10.02.756289, article PDF: v2 in place of v1.

Not on the list: 14 works with two article XML files of different size. Those are one text from two
services (Europe PMC and NCBI), and the build reports no pair whose words differ by more than a fifth
(`texts_apart` is empty).
