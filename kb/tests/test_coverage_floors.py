"""kb/tools/coverage_floors.py: folders are added up, held at their floor, and floors only rise."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import coverage_floors as cf

REPORT = {
    "files": {
        "kb/board.py": {"summary": {"num_statements": 10, "covered_lines": 5}, "missing_lines": [3, 4, 7, 8, 9]},
        "kb/serving.py": {"summary": {"num_statements": 10, "covered_lines": 10}},
        "kb/linking/a.py": {"summary": {"num_statements": 3, "covered_lines": 2}, "missing_lines": [12]},
        "kb/linking/sub/b.py": {"summary": {"num_statements": 1, "covered_lines": 1}},
        "kb/empty/__init__.py": {"summary": {"num_statements": 0, "covered_lines": 0}},
        "setup.py": {"summary": {"num_statements": 2, "covered_lines": 2}},
    }
}


class Folders(unittest.TestCase):
    def test_files_are_added_up_by_folder(self) -> None:
        got = cf.measured(REPORT)
        self.assertEqual(got["kb/*"], {"statements": 20, "covered": 15})
        self.assertEqual(got["kb/linking"], {"statements": 4, "covered": 3})
        self.assertEqual(sorted(got), ["kb/*", "kb/empty", "kb/linking", "setup.py"])

    def test_percent_rounds_down_and_an_empty_folder_is_full(self) -> None:
        self.assertEqual(cf.percent({"statements": 3, "covered": 2}), 66)
        self.assertEqual(cf.percent({"statements": 0, "covered": 0}), 100)


class Check(unittest.TestCase):
    def test_a_folder_at_or_above_its_floor_passes(self) -> None:
        folders = cf.measured(REPORT)
        self.assertEqual(cf.check(folders, {"kb/*": 75, "kb/empty": 100, "kb/linking": 70, "setup.py": 100}), [])

    def test_a_folder_below_its_floor_and_a_folder_without_one_fail(self) -> None:
        problems = cf.check(cf.measured(REPORT), {"kb/*": 76, "kb/empty": 100, "kb/linking": 75})
        self.assertEqual(len(problems), 2)
        self.assertIn("kb/*: 75% is below its floor of 76%", problems[0])
        self.assertIn("setup.py: no floor", problems[1])

    def test_a_rewrite_raises_floors_and_never_lowers_one(self) -> None:
        got = cf.raised(cf.measured(REPORT), {"kb/*": 90, "kb/linking": 10, "kb/removed": 50})
        self.assertEqual(got, {"kb/*": 90, "kb/empty": 100, "kb/linking": 75, "setup.py": 100})


    def test_the_missed_lines_are_listed_for_the_named_folders_only(self) -> None:
        self.assertEqual(cf.missed(REPORT, {"kb/*"}), ["  kb/board.py: lines 3, 4, 7, 8, 9"])
        self.assertEqual(cf.missed(REPORT, set()), [])


class Command(unittest.TestCase):
    def test_a_failed_check_says_which_lines_no_test_ran(self) -> None:
        code, _, err, _ = self.run_main({"kb/*": 76, "kb/empty": 100, "kb/linking": 75, "setup.py": 100})
        self.assertEqual(code, 1)
        self.assertIn("kb/*: 75% is below its floor of 76%", err)
        self.assertIn("  kb/board.py: lines 3, 4, 7, 8, 9", err)
        self.assertNotIn("kb/linking/a.py", err)

    def run_main(self, floors: dict | None, *flags: str) -> tuple[int, str, str, Path]:
        folder = Path(tempfile.mkdtemp())
        (folder / "coverage.json").write_text(json.dumps(REPORT))
        if floors is not None:
            (folder / "floors.json").write_text(json.dumps(floors))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cf.main([str(folder / "coverage.json"), "--floors", str(folder / "floors.json"), *flags])
        return code, out.getvalue(), err.getvalue(), folder / "floors.json"

    def test_a_check_prints_the_table_and_passes(self) -> None:
        code, out, err, _ = self.run_main({"kb/*": 75, "kb/empty": 100, "kb/linking": 75, "setup.py": 100})
        self.assertEqual((code, err), (0, ""))
        self.assertIn("| `kb/linking` | 4 | 75% | 75% |", out)
        self.assertIn("| All | 26 | 76% | |", out)

    def test_a_missing_floors_file_fails_every_folder(self) -> None:
        code, out, err, path = self.run_main(None)
        self.assertEqual(code, 1)
        self.assertIn("| `kb/*` | 20 | 75% | none |", out)
        self.assertEqual(err.count("no floor"), 4)
        self.assertFalse(path.exists())

    def test_rewrite_writes_the_floors_and_then_passes(self) -> None:
        code, _, _, path = self.run_main({"kb/*": 80}, "--rewrite")
        self.assertEqual(code, 1)  # kb/* is still below the floor that was kept
        self.assertEqual(json.loads(path.read_text()), {"kb/*": 80, "kb/empty": 100, "kb/linking": 75, "setup.py": 100})


if __name__ == "__main__":
    unittest.main()
