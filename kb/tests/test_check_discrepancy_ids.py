"""Unit tests for kb/check_discrepancy_ids.py and kb/curation/discrepancy_ids_not_reported.jsonl."""

from __future__ import annotations

import gzip
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "kb"))

import check_discrepancy_ids as check_ids  # noqa: E402

REL_A = "2026-11-27-3799097db830"
REL_B = "2026-11-29-5266022de366"
REL_C = "2026-11-29-6b6ce29c073f"
REL_D = "2026-12-01-c49b46a36945"

ID_1 = "discrepancy-1111111111111111"
ID_2 = "discrepancy-2222222222222222"
ID_3 = "discrepancy-3333333333333333"
TEST_ISSUE = "https://example.org/issues/finder-defect"


def write_discrepancies_json(path: Path, release_id: str, findings: list[dict], gzipped: bool = False) -> Path:
    text = json.dumps({"schema_version": 5, "release_id": release_id, "discrepancies": findings})
    if gzipped:
        path.write_bytes(gzip.compress(text.encode("utf-8")))
    else:
        path.write_text(text, "utf-8")
    return path


def write_ledger(path: Path, rows: list[object]) -> Path:
    text = "".join(json.dumps(row) + "\n" for row in rows)
    path.write_text(text, "utf-8")
    return path


def write_serving_sqlite(
    path: Path,
    release_id: str,
    findings: list[dict] | None,
    extra_aliases: list[tuple[str, str]] = (),
) -> Path:
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT INTO meta VALUES ('release_id', ?)", (release_id,))
        if findings is not None:
            db.execute("CREATE TABLE discrepancies (id TEXT PRIMARY KEY, pos INTEGER NOT NULL, gz BLOB NOT NULL)")
            db.execute("CREATE TABLE discrepancy_aliases (previous_id TEXT PRIMARY KEY, discrepancy_id TEXT NOT NULL)")
            for pos, finding in enumerate(findings):
                db.execute(
                    "INSERT INTO discrepancies VALUES (?, ?, ?)",
                    (finding["id"], pos, gzip.compress(json.dumps(finding).encode("utf-8"))),
                )
                for prev in finding.get("previous_ids") or []:
                    db.execute("INSERT INTO discrepancy_aliases VALUES (?, ?)", (prev, finding["id"]))
            for prev, target in extra_aliases:
                db.execute("INSERT OR REPLACE INTO discrepancy_aliases VALUES (?, ?)", (prev, target))
        db.commit()
    finally:
        db.close()
    return path


class CheckDiscrepancyIdsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.empty_ledger = write_ledger(self.tmp / "empty.jsonl", [])

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = check_ids.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_committed_ledger_is_valid(self) -> None:
        entries, problems = check_ids.load_ledger(check_ids.DEFAULT_LEDGER)
        self.assertEqual(problems, [])
        by_id = {entry["id"]: entry for entry in entries}
        for lost_id in ("discrepancy-525701324fd7ce39", "discrepancy-25ab02fe01e2a455"):
            self.assertIn(lost_id, by_id)
            entry = by_id[lost_id]
            self.assertEqual(set(entry.keys()), {"id", "after", "reason", "issue"})
            self.assertEqual(entry["after"], REL_A)
            self.assertTrue((ROOT / "data" / "omics" / "releases" / f"{entry['after']}.json").is_file())
            self.assertTrue(check_ids.is_valid_url(entry["issue"]))
            self.assertTrue(check_ids.covers(entry, REL_A, REL_B, ROOT))
            self.assertTrue(check_ids.covers(entry, REL_A, REL_C, ROOT))
            self.assertTrue(check_ids.covers(entry, REL_A, "unreleased", ROOT))
            self.assertFalse(check_ids.covers(entry, REL_C, REL_D, ROOT))
            self.assertFalse(check_ids.covers(entry, REL_D, "unreleased", ROOT))

    def test_fails_when_id_disappears_without_ledger_line(self) -> None:
        prev = write_discrepancies_json(
            self.tmp / "prev.json",
            REL_A,
            [{"id": ID_1, "resolved": False, "label": "Model A and Model B"}, {"id": ID_2, "resolved": False}],
        )
        cur = write_discrepancies_json(self.tmp / "cur.json", REL_B, [{"id": ID_1, "resolved": False}])
        code, _, err = self.run_cli("--previous-file", str(prev), "--current", str(cur), "--ledger", str(self.empty_ledger))
        self.assertEqual(code, 1)
        self.assertIn(ID_2, err)
        self.assertIn(REL_A, err)
        self.assertIn(REL_B, err)

    def test_open_moving_to_resolved_is_not_a_disappearance(self) -> None:
        prev = write_discrepancies_json(
            self.tmp / "prev.json",
            REL_A,
            [{"id": ID_1, "resolved": False, "review_state": "open"}],
        )
        cur = write_discrepancies_json(
            self.tmp / "cur.json",
            REL_B,
            [{"id": ID_1, "resolved": True, "review_state": "confirmed-error", "settled": True}],
        )
        code, out, err = self.run_cli("--previous-file", str(prev), "--current", str(cur), "--ledger", str(self.empty_ledger))
        self.assertEqual(code, 0, err)
        self.assertIn("0 unexplained disappearances", out)

    def test_previous_ids_alias_keeps_id_present_until_alias_is_dropped(self) -> None:
        prev = write_discrepancies_json(self.tmp / "prev.json", REL_A, [{"id": ID_1, "resolved": False}])
        cur = write_discrepancies_json(
            self.tmp / "cur.json",
            REL_B,
            [{"id": ID_2, "resolved": False, "previous_ids": [ID_1]}],
        )
        code, _, err = self.run_cli("--previous-file", str(prev), "--current", str(cur), "--ledger", str(self.empty_ledger))
        self.assertEqual(code, 0, err)

        later = write_discrepancies_json(self.tmp / "later.json", REL_C, [{"id": ID_2, "resolved": False, "previous_ids": []}])
        code2, _, err2 = self.run_cli("--previous-file", str(cur), "--current", str(later), "--ledger", str(self.empty_ledger))
        self.assertEqual(code2, 1)
        self.assertIn(ID_1, err2)

    def test_after_field_excuses_disappearance_after_named_release_only(self) -> None:
        ledger = write_ledger(
            self.tmp / "ledger.jsonl",
            [{"id": ID_1, "after": REL_A, "reason": "Finder defect.", "issue": TEST_ISSUE}],
        )
        prev_a = write_discrepancies_json(self.tmp / "a.json", REL_A, [{"id": ID_1, "resolved": False}])
        cur_b = write_discrepancies_json(self.tmp / "b.json", REL_B, [])
        code, out, err = self.run_cli("--previous-file", str(prev_a), "--current", str(cur_b), "--ledger", str(ledger))
        self.assertEqual(code, 0, err)
        self.assertIn("1 recorded as not reported", out)

        cur_unreleased = write_discrepancies_json(self.tmp / "unreleased.json", "unreleased", [])
        code_pr, _, err_pr = self.run_cli("--previous-file", str(prev_a), "--current", str(cur_unreleased), "--ledger", str(ledger))
        self.assertEqual(code_pr, 0, err_pr)

        prev_c = write_discrepancies_json(self.tmp / "c.json", REL_C, [{"id": ID_1, "resolved": False}])
        cur_d = write_discrepancies_json(self.tmp / "d.json", REL_D, [])
        code2, _, err2 = self.run_cli("--previous-file", str(prev_c), "--current", str(cur_d), "--ledger", str(ledger))
        self.assertEqual(code2, 1)
        self.assertIn(ID_1, err2)

    def test_fails_on_stale_ledger_line_when_id_is_reported_again(self) -> None:
        ledger = write_ledger(
            self.tmp / "stale.jsonl",
            [{"id": ID_1, "after": REL_A, "reason": "Finder defect.", "issue": TEST_ISSUE}],
        )
        prev = write_discrepancies_json(self.tmp / "prev.json", REL_B, [{"id": ID_2, "resolved": False}])
        for current_finding in (
            {"id": ID_1, "resolved": False},
            {"id": ID_1, "resolved": True, "settled": True},
            {"id": ID_3, "resolved": False, "previous_ids": [ID_1]},
        ):
            cur = write_discrepancies_json(
                self.tmp / "cur.json",
                REL_C,
                [{"id": ID_2, "resolved": False}, current_finding],
            )
            code, _, err = self.run_cli("--previous-file", str(prev), "--current", str(cur), "--ledger", str(ledger))
            self.assertEqual(code, 1)
            self.assertIn(ID_1, err)
            self.assertIn("stale", err)

    def test_fails_on_missing_or_malformed_ledger_and_unknown_or_missing_keys(self) -> None:
        prev = write_discrepancies_json(self.tmp / "prev.json", REL_A, [{"id": ID_1, "resolved": False}])
        cur = write_discrepancies_json(self.tmp / "cur.json", REL_B, [{"id": ID_1, "resolved": False}])

        missing_path = self.tmp / "does-not-exist.jsonl"
        code, _, err = self.run_cli("--previous-file", str(prev), "--current", str(cur), "--ledger", str(missing_path))
        self.assertEqual(code, 1)
        self.assertIn("ledger file not found", err)

        malformed_path = self.tmp / "malformed.jsonl"
        malformed_path.write_text("{not valid json\n", "utf-8")
        code, _, err = self.run_cli("--previous-file", str(prev), "--current", str(cur), "--ledger", str(malformed_path))
        self.assertEqual(code, 1)
        self.assertIn("invalid JSON", err)

        valid_row = {"id": ID_2, "after": REL_A, "reason": "Finder defect.", "issue": TEST_ISSUE}
        invalid_cases: list[tuple[str, list[object], str]] = [
            ("non-object line", [["not", "an", "object"]], "expected a JSON object"),
            ("unknown key", [{**valid_row, "systems": ["m1", "m2"]}], "unexpected key(s): systems"),
            ("legacy release key", [{"id": ID_2, "release": REL_B, "reason": "Finder defect.", "issue": TEST_ISSUE}], "unexpected key(s): release"),
            ("missing issue key", [{"id": ID_2, "after": REL_A, "reason": "Finder defect."}], "missing key(s): issue"),
            ("after prefix rejected", [{**valid_row, "after": f"after:{REL_A}"}], "invalid after release"),
            ("bad discrepancy id", [{**valid_row, "id": "not-an-id"}], "invalid discrepancy id"),
            ("blank reason", [{**valid_row, "reason": "   "}], "reason must be a non-empty string"),
            ("non-url issue", [{**valid_row, "issue": "not-a-url"}], "issue must be an http or https URL"),
            ("duplicate id", [valid_row, {**valid_row, "after": REL_B}], "duplicate ledger entry"),
        ]
        for label, rows, expected_err in invalid_cases:
            bad_ledger = write_ledger(self.tmp / "bad.jsonl", rows)
            code, _, err = self.run_cli("--previous-file", str(prev), "--current", str(cur), "--ledger", str(bad_ledger))
            self.assertEqual(code, 1, label)
            self.assertIn(expected_err, err, label)

    def test_fails_when_serving_sqlite_has_no_table_or_empty_table(self) -> None:
        cur = write_discrepancies_json(self.tmp / "cur.json", REL_B, [{"id": ID_1, "resolved": False}])

        no_table = write_serving_sqlite(self.tmp / "no_table.sqlite", REL_A, None)
        code, _, err = self.run_cli("--previous-file", str(no_table), "--current", str(cur), "--ledger", str(self.empty_ledger))
        self.assertEqual(code, 1)
        self.assertIn("no discrepancies table", err)

        empty_table = write_serving_sqlite(self.tmp / "empty_table.sqlite", REL_A, [])
        code2, _, err2 = self.run_cli("--previous-file", str(empty_table), "--current", str(cur), "--ledger", str(self.empty_ledger))
        self.assertEqual(code2, 1)
        self.assertIn("empty discrepancies table", err2)

    def test_prefers_gzipped_discrepancies_asset_and_falls_back_to_serving_sqlite(self) -> None:
        asset_prev = write_discrepancies_json(
            self.tmp / f"public.omics.discrepancies.{REL_B}.json.gz",
            REL_B,
            [{"id": ID_1, "resolved": False}, {"id": ID_2, "resolved": True, "previous_ids": [ID_3]}],
            gzipped=True,
        )
        sqlite_prev = write_serving_sqlite(
            self.tmp / f"catalogue-{REL_A}.sqlite",
            REL_A,
            [{"id": ID_1, "resolved": False}, {"id": ID_2, "resolved": True}],
            extra_aliases=[(ID_3, ID_2)],
        )
        cur = write_discrepancies_json(
            self.tmp / "cur.json",
            REL_C,
            [{"id": ID_1, "resolved": False}, {"id": ID_2, "resolved": True, "previous_ids": [ID_3]}],
        )

        downloaded_patterns: list[str] = []

        def fake_run(cmd: list[str], check: bool = False, capture_output: bool = False, text: bool = False) -> subprocess.CompletedProcess[str]:
            self.assertTrue(check and capture_output and text)
            if cmd[:3] == ["gh", "release", "list"]:
                payload = [
                    {"tagName": f"serving/{REL_A}", "createdAt": "2026-11-27T19:17:23Z", "isDraft": False},
                    {"tagName": f"serving/{REL_B}", "createdAt": "2026-11-29T13:39:08Z", "isDraft": False},
                    {"tagName": f"serving/{REL_C}", "createdAt": "2026-12-01T00:00:00Z", "isDraft": True},
                ]
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
            if cmd[:3] == ["gh", "release", "view"]:
                tag = cmd[3]
                if tag == f"serving/{REL_B}":
                    assets = [
                        {"name": f"public.omics.discrepancies.{REL_B}.json.gz"},
                        {"name": f"catalogue-{REL_B}.sqlite"},
                    ]
                else:
                    assets = [{"name": f"catalogue-{REL_A}.sqlite"}]
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"assets": assets}), stderr="")
            if cmd[:3] == ["gh", "release", "download"]:
                pattern = cmd[cmd.index("--pattern") + 1]
                dest_dir = Path(cmd[cmd.index("--dir") + 1])
                downloaded_patterns.append(pattern)
                src = asset_prev if pattern.endswith(".json.gz") else sqlite_prev
                (dest_dir / pattern).write_bytes(src.read_bytes())
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected command: {cmd}")

        with mock.patch.object(check_ids.subprocess, "run", side_effect=fake_run):
            code, out, err = self.run_cli("--previous", "latest", "--current", str(cur), "--ledger", str(self.empty_ledger))
            self.assertEqual(code, 0, err)
            self.assertEqual(downloaded_patterns, [f"public.omics.discrepancies.{REL_B}.json.gz"])
            self.assertIn("Checked 3 discrepancy IDs", out)

            downloaded_patterns.clear()
            code2, out2, err2 = self.run_cli("--previous", REL_A, "--current", str(cur), "--ledger", str(self.empty_ledger))
            self.assertEqual(code2, 0, err2)
            self.assertEqual(downloaded_patterns, [f"catalogue-{REL_A}.sqlite"])
            self.assertIn("SQLite fallback", out2)

    def test_fails_on_download_failure(self) -> None:
        cur = write_discrepancies_json(self.tmp / "cur.json", REL_B, [{"id": ID_1, "resolved": False}])

        def fail_view(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            raise subprocess.CalledProcessError(1, cmd, stderr="release not found")

        with mock.patch.object(check_ids.subprocess, "run", side_effect=fail_view):
            code, _, err = self.run_cli("--previous", REL_A, "--current", str(cur), "--ledger", str(self.empty_ledger))
        self.assertEqual(code, 1)
        self.assertIn("release not found", err)

        def fail_download(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "release", "view"]:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps({"assets": [{"name": f"public.omics.discrepancies.{REL_A}.json.gz"}, {"name": f"catalogue-{REL_A}.sqlite"}]}),
                    stderr="",
                )
            raise subprocess.CalledProcessError(1, cmd, stderr="network timeout")

        with mock.patch.object(check_ids.subprocess, "run", side_effect=fail_download):
            code2, _, err2 = self.run_cli("--previous", REL_A, "--current", str(cur), "--ledger", str(self.empty_ledger))
        self.assertEqual(code2, 1)
        self.assertIn("network timeout", err2)

    def test_workflows_stage_asset_and_run_check_before_commit_and_publish(self) -> None:
        release_text = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
        steps = release_text.split("\n      - ")[1:]

        def step_index(predicate: object) -> int:
            matches = [i for i, block in enumerate(steps) if predicate(block)]
            self.assertEqual(len(matches), 1)
            return matches[0]

        candidate_idx = step_index(lambda b: b.startswith("name: Build a candidate release dated now\n"))
        check_idx = step_index(lambda b: "python3 kb/check_discrepancy_ids.py" in b)
        commit_idx = step_index(lambda b: b.startswith("name: Commit the release to main\n"))
        publish_idx = step_index(lambda b: b.startswith("name: Publish the prepared release file and the release files\n"))

        self.assertLess(candidate_idx, check_idx)
        self.assertLess(check_idx, commit_idx)
        self.assertLess(commit_idx, publish_idx)
        self.assertIn("if: steps.pending.outputs.release == 'true'", steps[check_idx])

        candidate_block = steps[candidate_idx]
        self.assertLess(
            candidate_block.index("npm run discrepancies:stage"),
            candidate_block.index("node scripts/package-website.mjs"),
        )

        data_text = (ROOT / ".github" / "workflows" / "data.yml").read_text("utf-8")
        kb_section = data_text[data_text.index("\n  kb:\n") : data_text.index("\n  use-case-pages:\n")]
        build_pos = kb_section.index("python3 kb/discrepancies.py --release unreleased --out kb/build/discrepancies.json")
        pr_check_pos = kb_section.index("python3 kb/check_discrepancy_ids.py --previous latest --current kb/build/discrepancies.json")
        self.assertLess(build_pos, pr_check_pos)


class ReleaseLookupAndLedgerEdges(unittest.TestCase):
    """What gh answers when a release is missing, misnamed or empty, and ledger lines that excuse nothing."""

    setUp = CheckDiscrepancyIdsTests.setUp
    run_cli = CheckDiscrepancyIdsTests.run_cli

    def gh(self, releases: list | None = None, assets: list[str] | None = None, files: dict[str, bytes] | None = None):
        def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            if cmd[:3] == ["gh", "release", "list"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(releases), stderr="")
            if cmd[:3] == ["gh", "release", "view"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"assets": [{"name": a} for a in assets or []]}), stderr="")
            for name, data in (files or {}).items():
                (Path(cmd[cmd.index("--dir") + 1]) / name).write_bytes(data)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        return mock.patch.object(check_ids.subprocess, "run", side_effect=fake_run)

    def test_latest_is_the_newest_published_serving_release(self) -> None:
        releases = [
            {"tagName": f"serving/{REL_A}", "createdAt": "2026-11-27T10:00:00Z", "isDraft": False},
            {"tagName": f"serving/{REL_B}", "createdAt": "2026-11-29T10:00:00Z", "isDraft": False},
            {"tagName": f"serving/{REL_D}", "createdAt": "2026-12-01T10:00:00Z", "isDraft": True},
            {"tagName": f"kg/{REL_D}", "createdAt": "2026-12-01T10:00:00Z", "isDraft": False},
            {"tagName": "serving/not-a-release", "createdAt": "2026-12-02T10:00:00Z", "isDraft": False},
            "not an object",
        ]
        with self.gh(releases):
            self.assertEqual(check_ids.latest_published_release("o/r"), REL_B)
        for nothing in ([], {"message": "not a list"}, releases[2:]):
            with self.gh(nothing), self.assertRaisesRegex(ValueError, "no published serving/<id> release found in o/r"):
                check_ids.latest_published_release("o/r")

    def test_a_release_that_cannot_be_used_is_refused_with_its_reason(self) -> None:
        cur = write_discrepancies_json(self.tmp / "cur.json", REL_B, [{"id": ID_1, "resolved": False}])
        gz = f"public.omics.discrepancies.{REL_A}.json.gz"
        empty = gzip.compress(json.dumps({"release_id": REL_A, "discrepancies": []}).encode())
        cases = [
            ("not-an-id", self.gh(), "invalid release ID: 'not-an-id'"),
            (REL_A, self.gh(assets=["notes.txt"]), f"serving/{REL_A} has neither {gz} nor catalogue-{REL_A}.sqlite"),
            (REL_A, self.gh(assets=[gz]), "downloaded asset not found at"),
            (REL_A, self.gh(assets=[gz], files={gz: empty}), f"published release {REL_A} has 0 discrepancy IDs"),
            ("latest", self.gh(releases=[{"tagName": f"serving/{REL_A}", "createdAt": "1"}], assets=[]), "has neither"),
        ]
        for previous, gh, message in cases:
            with gh:
                code, _, err = self.run_cli("--previous", previous, "--current", str(cur), "--ledger", str(self.empty_ledger))
            self.assertEqual(code, 1, message)
            self.assertIn(message, err)

    def test_a_file_that_is_not_a_findings_report_is_refused(self) -> None:
        wrong = self.tmp / "wrong.json"
        wrong.write_text("[]")
        with self.assertRaisesRegex(ValueError, "expected a JSON object with a 'discrepancies' list"):
            check_ids.load_snapshot(wrong)

    def test_ledger_reading_skips_blank_lines_and_reports_a_file_it_cannot_read(self) -> None:
        row = {"id": ID_1, "after": REL_A, "reason": "finder defect", "issue": TEST_ISSUE}
        ledger = self.tmp / "ledger.jsonl"
        ledger.write_text("\n" + json.dumps(row) + "\n\n" + json.dumps({**row, "id": ID_2, "issue": "https://example.org/a b"}) + "\n")
        entries, problems = check_ids.load_ledger(ledger)
        self.assertEqual([e["id"] for e in entries], [ID_1])
        self.assertEqual(len(problems), 1)
        self.assertIn("issue must be an http or https URL", problems[0])
        self.assertFalse(check_ids.is_valid_url(None))
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            self.assertEqual(check_ids.load_ledger(ledger), ([], [f"{ledger}: denied"]))

    def test_a_ledger_line_covers_only_releases_after_the_one_it_names(self) -> None:
        entry = {"after": REL_B}
        self.assertEqual(check_ids.release_sort_key(REL_B, self.tmp), ("2026-11-29", REL_B))
        self.assertFalse(check_ids.covers(entry, REL_A, REL_B, self.tmp), "the named release itself still reports the ID")
        self.assertTrue(check_ids.covers(entry, REL_B, REL_D, self.tmp))
        self.assertFalse(check_ids.covers(entry, REL_B, REL_A, self.tmp), "a candidate older than the named release")
        self.assertTrue(check_ids.covers(entry, REL_B, None, self.tmp))
        self.assertTrue(check_ids.covers(entry, REL_A, REL_D, self.tmp), "an older published release, a newer candidate")
        self.assertFalse(check_ids.covers({"after": REL_A}, REL_B, REL_D, self.tmp), "the published release is already later")
        self.assertFalse(check_ids.covers(entry, REL_A, None, self.tmp), "the named release has no receipt yet")
        receipts = self.tmp / "data" / "omics" / "releases"
        receipts.mkdir(parents=True)
        (receipts / f"{REL_B}.json").write_text("{}")
        self.assertTrue(check_ids.covers(entry, REL_A, None, self.tmp))
        self.assertFalse(check_ids.covers(entry, None, None, self.tmp))


if __name__ == "__main__":
    unittest.main()
