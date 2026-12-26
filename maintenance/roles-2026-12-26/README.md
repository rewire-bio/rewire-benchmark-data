# Role corrections, 26 December 2026

`article-xml.tsv`: 109 files that are an article's JATS XML but were filed with the role `other` and
recorded as plain text. PubMed Central's open-data bucket and bioRxiv serve JATS with no XML
declaration, and the type check took it for plain text, so ingest could not give it the article role.
A reader that takes `other` files as data read each paper's tables a second time from them.

Each row gives the file the role `article-xml` with the reason `passes-the-byte-check`: the build
reads the bytes and refuses a row that does not pass as an article. The recorded type becomes
`application/xml`. Stored paths do not change (rule I4). Where the work already holds an article XML,
rule A37 marks one of the two `second_copy`.

Left out: 73 text files under `other` with no recorded origin, and two bioRxiv XML files held by
Zenodo works. The rows were listed from `index/files.jsonl` by dry run 51871347808.
