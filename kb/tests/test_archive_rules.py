"""Rules of docs/spec/archive-and-data.md that hold for the whole repository, checked on every pull request.

Two of them are broken today, so each has a list of the files that break it (docs/spec/ratchet/).
A file not on its list fails the test, and so does a listed file that no longer breaks the rule:
the lists can only get shorter. After removing or fixing a file, rewrite them with

    python3 kb/tests/test_archive_rules.py --rewrite

which refuses to add a file. The nightly archive-upload job adds `--adopt`: a file it has just archived
that was already here joins the list, because archiving it published nothing.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RATCHET = ROOT / "docs/spec/ratchet"
CODE = re.compile(r"\.(py|ts|mjs|yml|sh)$")
TESTS = re.compile(r"(^|/)tests/|\.test\.ts$")
# The git index of files, the command that reads the flat store by it, and a key of the flat store.
LEGACY = re.compile(r"data/archive/objects|\barchive (-- )?pull\b|\$R2_BUCKET/\$\{?\w+\}?\.gz|--include \"\*\.gz\"|\$R2_BUCKET/?\" ")
# Reading what a file is from its name in the object: the role is in `role` (rule I4).
ROLE_FROM_NAME = re.compile(r"""(startswith|endswith|==|!=|\bin)\s*\(?\s*f?(["'])(article\.|landing-page\.|abstract\.|preprint\.|supplements/|other/)""")
READERS = re.compile(r"^kb/(pipeline|extractor|intake|works|archive_agent)/.*\.py$")
# Turning a folder name back into an id: the slug's _ replaced by the id's / or :.
FROM_PATH = re.compile(r"""\.replace(All)?\(\s*(["'])_\2\s*,\s*(["'])[/:]\3""")


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode()
    return [p for p in out.split("\0") if p and (ROOT / p).is_file() and not (ROOT / p).is_symlink()]


def archived() -> set[str]:
    rows = [json.loads(x) for p in (ROOT / "data/archive/objects").glob("*.jsonl") for x in p.read_text().splitlines()]
    return {r["sha256"] for r in rows}


def digests(path: Path) -> set[str]:
    data = path.read_bytes()
    found = {hashlib.sha256(data).hexdigest()}
    if path.suffix == ".gz":
        try:
            found.add(hashlib.sha256(gzip.decompress(data)).hexdigest())
        except (OSError, EOFError):
            pass
    return found


def copies(paths: list[str], held: set[str]) -> list[str]:
    """Tracked files that are byte for byte an archived file, gzipped or not. This repository is public."""
    return [p for p in paths if digests(ROOT / p) & held]


def matching(paths: list[str], pattern: re.Pattern) -> list[str]:
    return [p for p in paths if CODE.search(p) and not TESTS.search(p)
            and pattern.search((ROOT / p).read_text(encoding="utf-8", errors="replace"))]


def found() -> dict[str, list[str]]:
    paths = tracked()
    return {"published-copies": copies(paths, archived()), "legacy-readers": matching(paths, LEGACY)}


def listed(name: str) -> list[str]:
    return (RATCHET / f"{name}.txt").read_text().split("\n")[:-1]


class ArchiveRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.found = found()

    def hold(self, name: str, why: str):
        now, allowed = set(self.found[name]), set(listed(name))
        self.assertEqual(sorted(now - allowed), [], why)
        self.assertEqual(sorted(allowed - now), [], "fixed: run python3 kb/tests/test_archive_rules.py --rewrite")

    def test_no_new_copy_of_an_archived_file_is_published(self):
        self.hold("published-copies", "archived files are private and this repository is public: cite the sha256 instead")

    def test_no_new_code_reads_the_legacy_stores(self):
        self.hold("legacy-readers", "find files through the bucket's index/files.jsonl (docs/spec, section 5)")

    def test_no_code_reads_an_id_back_out_of_a_path(self):
        self.assertEqual(matching(tracked(), FROM_PATH), [], "take the id from the metadata or the index")

    def test_no_reader_takes_a_role_from_a_file_name(self):
        readers = [p for p in tracked() if READERS.search(p)]
        self.assertEqual(matching(readers, ROLE_FROM_NAME), [], "take what a file is from its role, not its name (docs/spec, rule I4)")
        self.assertTrue(ROLE_FROM_NAME.search('if f["name"].startswith("article."):'))
        self.assertTrue(ROLE_FROM_NAME.search("name == 'landing-page.html'"))
        self.assertFalse(ROLE_FROM_NAME.search('f["role"].startswith("article")'))

    def test_the_website_package_holds_no_archived_file(self):
        manifest = (ROOT / "website/manifest.json").read_text()
        self.assertEqual(set(re.findall(r"\b[0-9a-f]{64}\b", manifest)) & archived(), set())

    def test_the_patterns_find_what_they_name(self):
        for text in ('open("data/archive/objects/0.jsonl")', "npm run archive -- pull", 'aws s3 ls "s3://$R2_BUCKET/" --endpoint-url x', 'cp "s3://$R2_BUCKET/${key}.gz" .'):
            self.assertTrue(LEGACY.search(text), text)
        self.assertFalse(LEGACY.search('cp "s3://$R2_BUCKET/index/files.jsonl" .'))
        self.assertTrue(FROM_PATH.search('slug.replace("_", "/", 1)'))


def rewrite(adopt: bool) -> None:
    for name, paths in found().items():
        path = RATCHET / f"{name}.txt"
        new = set(paths) - set(listed(name)) if path.exists() else set()
        if new and not (adopt and name == "published-copies"):
            sys.exit(f"{name}: these are new and may not be added:\n" + "\n".join(sorted(new)))
        path.write_text("".join(f"{p}\n" for p in sorted(paths)))
        print(f"{name}: {len(paths)}")


if __name__ == "__main__":
    rewrite("--adopt" in sys.argv) if "--rewrite" in sys.argv else unittest.main()
