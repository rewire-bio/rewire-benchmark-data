"""Which files are program source copied from a code host (docs/spec/archive-and-data.md, rule A20).

The archive records where a work's code is, as links in its metadata, and does not copy the code
from the host: a stage reads it there, at a commit. A file is refused when the address it was fetched
from is on a code host and its name is program source. Code that came with a paper, in a supplement
or a data deposit, is archived like any other file, and so is a README, a configuration file or a
table of results from a repository.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

EXTENSIONS = ("c", "cc", "cpp", "cs", "f90", "go", "h", "hpp", "ipynb", "java", "jl", "js", "lua", "m", "nf", "php",
              "pl", "py", "r", "rb", "rmd", "rs", "scala", "sh", "smk", "swift", "ts", "wdl")  # fmt: skip
NAME = re.compile(r"\.(" + "|".join(EXTENSIONS) + r")$", re.I)
HOSTS = ("github.com", "githubusercontent.com", "gitlab.com", "bitbucket.org", "codeberg.org")


def on_a_code_host(url: str | None) -> bool:
    """Whether this address is on a code host."""
    if not url or "://" not in url:
        return False
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in HOSTS)


SNAPSHOT = re.compile(r"/(archive|tarball|zipball|-/archive|get)/|^/[^/]+/[^/]+/(zip|tar\.gz|legacy\.(zip|tar\.gz))/")


def snapshot_of_a_repository(url: str | None) -> bool:
    """Whether this address gives a code host's own packed copy of a repository at a commit, branch
    or tag. A file its authors attached to a release is not one: it is theirs, like any download."""
    return on_a_code_host(url) and bool(SNAPSHOT.search(urlparse(url or "").path)) and "/releases/" not in (url or "")


def copied_from_a_code_host(url: str | None) -> bool:
    """Whether a file fetched from this address is program source on a code host."""
    return on_a_code_host(url) and bool(NAME.search(urlparse(url or "").path))
