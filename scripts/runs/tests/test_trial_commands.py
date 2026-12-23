"""The trial tool's commands and the runner facts it falls back on."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import trial  # noqa: E402
from test_trial import CD_GUIDE, FAIL_GUIDE, guide_record  # noqa: E402

SMALL = guide_record("small", [("Install", "pip install small-model"), ("Run", "python3 -c 'import small_model'")])
EXITING = guide_record("exits", [("Leave", "exit 0"), ("After", "echo after")])
NO_GUIDE = {"id": "bare", "kind": "model", "name": "Bare", "attributes": {}}


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.entities = self.root / "entities"
        self.entities.mkdir()
        rows = [
            CD_GUIDE,
            FAIL_GUIDE,
            SMALL,
            EXITING,
            NO_GUIDE,
            {"id": "note", "attributes": {"text": 'mentions "run_guide"'}},
        ]
        (self.entities / "models.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def main(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = trial.main(
                ["--entities", str(self.entities), "--specs-glob", str(self.root / "specs" / "*.json"), *argv]
            )
        return code, out.getvalue()

    def run_trial(self, record) -> Path:
        _, script = self.main("script", record["id"])
        (self.root / "run.sh").write_text(script)
        trial_dir = self.root / f"trial-{record['id']}"
        done = subprocess.run(
            ["bash", str(self.root / "run.sh"), str(trial_dir)], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return trial_dir


class Commands(Folder):
    def test_a_record_must_exist_have_a_guide_and_a_plain_id(self):
        for record_id, message in (("absent", "No record absent"), ("bare", "bare has no run guide")):
            with self.assertRaisesRegex(SystemExit, message):
                trial.find_record(record_id, self.entities)
        with self.assertRaisesRegex(SystemExit, "Unexpected characters"):
            trial.render_script({**SMALL, "id": "bad id;"})

    def test_candidates_are_listed_as_a_table_or_as_json(self):
        specs = self.root / "specs"
        specs.mkdir()
        (specs / "a.json").write_text(
            json.dumps(
                {
                    "record_id": "small",
                    "structured": [
                        {"checkpoint": "small-base", "parameters": 30_000_000},
                        {"note": "no checkpoint"},
                        "text",
                    ],
                }
            )
        )
        (specs / "b.json").write_text("[1, 2]")
        (specs / "c.json").write_text("{broken")
        code, table = self.main("candidates")
        self.assertEqual(code, 0)
        self.assertEqual([line.split("\t")[0] for line in table.splitlines()], ["small"])
        self.assertIn("30M parameters, largest in the family", table)
        _, as_json = self.main("candidates", "--json", "--limit", "5")
        self.assertEqual(
            [(c["id"], c["steps"], c["parameters"]) for c in json.loads(as_json)], [("small", 2, 30_000_000)]
        )

    def test_the_matrix_is_printed_as_workflow_outputs(self):
        _, printed = self.main("matrix", "--ids", "small synthetic-fail", "--timeout-minutes", "20")
        lines = dict(line.split("=", 1) for line in printed.splitlines())
        self.assertEqual([row["id"] for row in json.loads(lines["matrix"])["include"]], ["small", "synthetic-fail"])
        self.assertEqual(lines["session_seconds"], "1200")
        with self.assertRaisesRegex(SystemExit, "not a number"):
            trial.matrix("small", "soon", self.entities)

    def test_a_receipt_is_written_summarised_and_tied_to_its_record(self):
        trial_dir = self.run_trial(CD_GUIDE)
        code, printed = self.main("receipt", str(trial_dir), "synthetic-cd", "--python-setup", "ok")
        self.assertEqual((code, printed.strip()), (0, "synthetic-cd: completed"))
        _, one = self.main("summary", str(trial_dir / "receipt" / "receipt.json"))
        self.assertIn(f"Python {trial.DEFAULT_PYTHON}, chosen by harness_default, setup ok", one)
        (self.root / "all" / "run-guide-receipt-synthetic-cd").mkdir(parents=True)
        (self.root / "all" / "run-guide-receipt-synthetic-cd" / "receipt.json").write_text(
            (trial_dir / "receipt" / "receipt.json").read_text()
        )
        _, table = self.main("summary", str(self.root / "all"))
        self.assertIn("| synthetic-cd | completed |", table)
        with self.assertRaisesRegex(SystemExit, "holds a run of another record"):
            self.main("receipt", str(trial_dir), "synthetic-fail")
        code, printed = self.main("receipt", str(self.root / "never-made"), "small")
        self.assertEqual((code, printed.strip()), (1, "small: not_started"))

    def test_a_step_that_ends_the_session_and_a_failure_with_manual_steps_are_reported(self):
        receipt = trial.build_receipt(self.run_trial(EXITING), EXITING)
        self.assertEqual(receipt["steps"][0]["status"], "ended_session")
        failed = trial.build_receipt(self.run_trial(FAIL_GUIDE), FAIL_GUIDE)
        text = trial.summary({**failed, "manual_steps": [3]})
        self.assertIn("Likely cause: other", text)
        self.assertIn("Steps with only comments, not exercised: 3", text)
        with self.assertRaisesRegex(SystemExit, "Unknown Python setup outcome"):
            trial.python_facts(FAIL_GUIDE["attributes"]["run_guide"], "maybe")


class Assessment(unittest.TestCase):
    def test_checkpoint_rules(self):
        named = guide_record("named", [("Install", "pip install x"), ("Load", "python3 load.py org/big-model")])
        big = [{"checkpoint": "big-model", "parameters": 5_000_000_000}]
        self.assertEqual(trial.assess(named, big)[:2], (False, ["5000M parameters"]))
        linked = [{"checkpoint": "other", "weights_url": "https://hub.example/org/big-model/", "parameters": 2_000_000}]
        ok, why, parameters = trial.assess(named, linked)
        self.assertEqual((ok, parameters, why[-1]), (True, 2_000_000, "2M parameters in the named checkpoint"))
        gated = [{"checkpoint": "gated-one", "gated": True}, {"checkpoint": "gated-two", "gated": True}]
        self.assertEqual(trial.assess(named, gated)[:2], (False, ["every checkpoint in the family is gated"]))
        ok, why, parameters = trial.assess(named, [])
        self.assertEqual((ok, parameters, why[-1]), (True, None, "parameter count unknown"))
        optional = guide_record("opt", [("Install", "pip install x")], prerequisites=["A GPU is optional."])
        self.assertIn("GPU mentioned but not as required", trial.assess(optional, [])[1])


class RunnerFacts(Folder):
    def test_outputs_outside_the_trial_or_behind_a_link_are_not_described(self):
        trial_dir = self.root / "trial"
        (trial_dir / "work" / "kept").mkdir(parents=True)
        (trial_dir / "work" / "result.txt").write_text("made\n")
        (self.root / "secret.txt").write_text("outside")
        (trial_dir / "work" / "link.txt").symlink_to(self.root / "secret.txt")
        guide = {"outputs": ["The files result.txt, link.txt and ../secret.txt, the folder kept/ and gone.csv."]}
        with mock.patch.object(trial, "sha256_file", side_effect=OSError("unreadable")):
            described = trial.describe_outputs(guide, trial_dir, None)
        self.assertEqual([(f["path"], f["sha256"]) for f in described["files"]], [("result.txt", None)])
        self.assertEqual([d["path"] for d in described["directories"]], ["kept/"])
        self.assertIn("link.txt", described["named_but_not_found"])
        self.assertIn("gone.csv", described["named_but_not_found"])
        self.assertFalse(trial.inside(self.root / "secret.txt", trial_dir))
        self.assertIsNone(trial.read_small(trial_dir / "work" / "link.txt"))

    def test_memory_os_and_commit_fall_back_when_the_usual_source_is_missing(self):
        sysctl = subprocess.CompletedProcess([], 0, stdout="17179869184\n")
        with mock.patch.object(Path, "read_text", side_effect=OSError("no /proc")):
            with mock.patch.object(trial.subprocess, "run", return_value=sysctl):
                self.assertEqual(trial.memory_bytes(), 17179869184)
            with mock.patch.object(trial.subprocess, "run", side_effect=OSError("no sysctl")):
                self.assertIsNone(trial.memory_bytes())
            self.assertEqual(trial.os_name(), trial.platform.platform())
        with mock.patch.object(Path, "read_text", return_value="NAME=x\n"):
            self.assertEqual(trial.os_name(), trial.platform.platform())
        with (
            mock.patch.object(trial.subprocess, "run", side_effect=OSError("no git")),
            mock.patch.dict(trial.os.environ, {"GITHUB_SHA": "abc123"}),
        ):
            self.assertEqual(trial.repository_commit(), "abc123")


if __name__ == "__main__":
    unittest.main()
