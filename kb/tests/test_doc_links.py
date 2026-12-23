"""Every relative link and repository path in the documents points at a file that exists.

Covers the top-level documents, docs/*.md and each README under kb/. Dated reviews under
docs/reviews are a record and are left alone. A path under a build folder (kb/build, public) is an
output, not a committed file, and a path a sentence places in another repository is not checked.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
PATH = re.compile(r"`((?:kb|scripts|shared|lib|docs|tests|\.github)/[\w./-]+\.(?:py|ts|mjs|yml|md|json|jsonl|txt))`")
BUILT = ("kb/build/", "public/")
OTHER_REPOSITORY = re.compile(r"rewire-(database|benchmarks|evidence)|rdf-kg-mcp")


def documents() -> list[Path]:
    found = [ROOT / "README.md", ROOT / "AGENTS.md", *sorted((ROOT / "docs").glob("*.md"))]
    return found + sorted((ROOT / "kb").glob("*/README.md")) + sorted((ROOT / "kb").glob("*/*/README.md"))


def missing(doc: Path, text: str) -> list[str]:
    """Links and backticked repository paths in `text` that name no file, for a document at `doc`."""
    out: list[str] = []
    for line in text.splitlines():
        for target in LINK.findall(line):
            if re.match(r"[a-z]+:", target):
                continue
            if not (doc.parent / target).exists():
                out.append(target)
        if OTHER_REPOSITORY.search(line):
            continue
        for path in PATH.findall(line):
            if not path.startswith(BUILT) and not (ROOT / path).exists():
                out.append(path)
    return out


class DocLinks(unittest.TestCase):
    def test_every_link_and_path_exists(self) -> None:
        broken = {str(d.relative_to(ROOT)): m for d in documents() if (m := missing(d, d.read_text("utf-8")))}
        self.assertEqual(broken, {})

    def test_a_dead_link_and_a_dead_path_are_reported(self) -> None:
        text = "See [x](nowhere.md), [web](https://example.com), `kb/gone.py` and `kb/build/out.json`.\n"
        self.assertEqual(missing(ROOT / "docs/collection.md", text), ["nowhere.md", "kb/gone.py"])

    def test_a_path_in_another_repository_is_not_checked(self) -> None:
        self.assertEqual(missing(ROOT / "README.md", "rewire-database reads `lib/other.ts`.\n"), [])


if __name__ == "__main__":
    unittest.main()
