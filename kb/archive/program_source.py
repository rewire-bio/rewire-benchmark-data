"""Which files are program source (docs/spec/archive-and-data.md, rule A20).

The archive records where a work's code is, as links in its metadata, and never holds the code. A
file is program source by its name: the last part of its path or of the URL it came from. A README,
a configuration file or a table of results in a repository is a document, not program source.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

EXTENSIONS = ("c", "cc", "cpp", "cs", "f90", "go", "h", "hpp", "ipynb", "java", "jl", "js", "lua", "m", "nf", "php",
              "pl", "py", "r", "rb", "rmd", "rs", "scala", "sh", "smk", "swift", "ts", "wdl")  # fmt: skip
NAME = re.compile(r"\.(" + "|".join(EXTENSIONS) + r")$", re.I)


def is_program_source(*names: str | None) -> bool:
    """Whether any of a file's names (its name in an upload, the URL it was fetched from) is program source."""
    return any(NAME.search(urlparse(n).path if "://" in n else n) for n in names if n)
