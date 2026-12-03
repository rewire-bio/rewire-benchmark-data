"""Unit tests for kb/tools/check_pr_public_records.py."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

KB_DIR = Path(__file__).resolve().parents[1]
TOOLS_DIR = KB_DIR / "tools"
sys.path.insert(0, str(KB_DIR))
sys.path.insert(0, str(TOOLS_DIR))

import check_pr_public_records  # noqa: E402


def _rec(
    rid: str,
    kind: str,
    status: str,
    links: list[dict] | None = None,
    source_ids: list[str] | None = None,
    *,
    promoted: bool = False,
    description: str = "Test record.",
) -> dict:
    attrs = {"promoted_by": "kb/promote.py"} if promoted else {}
    return {
        "id": rid,
        "kind": kind,
        "name": rid,
        "description": description,
        "status": status,
        "facets": {},
        "source_ids": [] if kind == "source" else (source_ids if source_ids is not None else ["src-1"]),
        "links": links or [],
        "attributes": attrs,
    }


def _write_store(root: Path, by_file: dict[str, list[dict]]) -> None:
    for rel, recs in by_file.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _promoted_batch_files(result_status: str = "needs_review") -> dict[str, list[dict]]:
    return {
        "data/entities/configurations.jsonl": [_rec("cfg-1", "configuration", "needs_review", promoted=True)],
        "data/entities/protocols.jsonl": [_rec("prot-1", "protocol", "needs_review", promoted=True)],
        "data/entities/dataset-subsets.jsonl": [
            _rec("sub-1", "dataset_subset", "needs_review", [{"relation": "used_in", "target_id": "prot-1"}], promoted=True)
        ],
        "data/evidence/evaluations/0.jsonl": [
            _rec(
                "eval-1",
                "evaluation",
                "needs_review",
                [
                    {"relation": "system", "target_id": "cfg-1"},
                    {"relation": "assessment", "target_id": "prot-1"},
                    {"relation": "data", "target_id": "sub-1"},
                ],
                promoted=True,
            )
        ],
        "data/evidence/results/0.jsonl": [
            _rec("res-1", "result", result_status, [{"relation": "evaluation", "target_id": "eval-1"}], promoted=True)
        ],
    }


class CheckPrPublicRecordsTests(unittest.TestCase):
    def _init_repo(self, root: Path, files: dict[str, list[dict]]) -> None:
        _git(root, "init", "-q")
        _git(root, "config", "user.email", "test@rewire.it")
        _git(root, "config", "user.name", "Test")
        _write_store(root, files)
        _git(root, "add", ".")
        _git(root, "commit", "-q", "-m", "base")
        _git(root, "branch", "-M", "main")
        _git(root, "checkout", "-q", "-b", "feature")

    def _run_cli(self, root: Path, base_ref: str = "HEAD^1") -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = check_pr_public_records.main([base_ref, "HEAD", "--root", str(root)])
        return rc, out.getvalue(), err.getvalue()

    def test_edit_to_already_public_needs_review_evaluation_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_files = {
                "data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")],
                "data/entities/configurations.jsonl": [_rec("cfg-pub", "configuration", "needs_review")],
                "data/entities/protocols.jsonl": [_rec("prot-pub", "protocol", "needs_review")],
                "data/entities/dataset-subsets.jsonl": [_rec("sub-pub", "dataset_subset", "needs_review")],
                "data/evidence/evaluations/0.jsonl": [
                    _rec(
                        "eval-pub-nr",
                        "evaluation",
                        "needs_review",
                        [
                            {"relation": "system", "target_id": "cfg-pub"},
                            {"relation": "assessment", "target_id": "prot-pub"},
                            {"relation": "data", "target_id": "sub-pub"},
                        ],
                        description="Original description.",
                    )
                ],
                "data/evidence/results/0.jsonl": [
                    _rec("res-sc", "result", "source_checked", [{"relation": "evaluation", "target_id": "eval-pub-nr"}])
                ],
            }
            self._init_repo(root, base_files)

            _write_store(
                root,
                {
                    "data/evidence/evaluations/0.jsonl": [
                        _rec(
                            "eval-pub-nr",
                            "evaluation",
                            "needs_review",
                            [
                                {"relation": "system", "target_id": "cfg-pub"},
                                {"relation": "assessment", "target_id": "prot-pub"},
                                {"relation": "data", "target_id": "sub-pub"},
                            ],
                            description="Original description. Typo fixed.",
                        )
                    ]
                },
            )
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "edit public needs_review evaluation")

            rc, out, err = self._run_cli(root)
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")
            self.assertIn("Other became public: 0", out)
            self.assertIn("Stopped being public: 0", out)

    def test_promoted_batch_added_as_written_passes_and_reports_zero_newly_public(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_repo(root, {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]})
            _write_store(root, _promoted_batch_files("needs_review"))
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "add promoted batch")

            rc, out, err = self._run_cli(root)
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")
            self.assertIn("Other became public: 0", out)
            self.assertIn("Stopped being public: 0", out)

    def test_promoted_batch_with_source_checked_result_fails_and_names_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_repo(root, {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]})
            _write_store(root, _promoted_batch_files("source_checked"))
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "flip promoted result to source_checked")

            rc, _, err = self._run_cli(root)
            self.assertEqual(rc, 1)
            for rid in ("cfg-1", "eval-1", "prot-1", "res-1", "sub-1"):
                self.assertIn(rid, err)

    def test_removing_the_marker_fails_even_when_nothing_becomes_public(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]}
            files.update(_promoted_batch_files("needs_review"))
            self._init_repo(root, files)
            stripped = _promoted_batch_files("needs_review")
            for recs in stripped.values():
                for rec in recs:
                    rec["attributes"].pop("promoted_by")
            _write_store(root, stripped)
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "strip markers")

            rc, out, err = self._run_cli(root)
            self.assertEqual(rc, 1)
            self.assertIn("Other became public: 0", out)
            self.assertIn("lost their promoted_by attribute", err)
            for rid in ("cfg-1", "eval-1", "prot-1", "res-1", "sub-1"):
                self.assertIn(rid, err)

    def test_deleting_a_promoted_record_is_not_a_removed_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]}
            files.update(_promoted_batch_files("needs_review"))
            self._init_repo(root, files)
            _write_store(root, {rel: [] for rel in _promoted_batch_files()})
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "withdraw the batch")

            rc, _, err = self._run_cli(root)
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")

    def test_a_new_result_with_promotion_fields_and_no_marker_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_repo(root, {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]})
            batch = _promoted_batch_files("source_checked")
            for recs in batch.values():
                for rec in recs:
                    rec["attributes"].pop("promoted_by")
            batch["data/evidence/results/0.jsonl"][0]["attributes"].update(
                {"candidate_id": "candidate-1", "span": {"exact": "0.91"}}
            )
            _write_store(root, batch)
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "add an unmarked promoted chain, already checked")

            rc, _, err = self._run_cli(root)
            self.assertEqual(rc, 1)
            self.assertIn("no promoted_by attribute", err)
            self.assertIn("res-1", err)

    def test_cleared_by_verdict_hook_default_and_override(self) -> None:
        self.assertFalse(check_pr_public_records.cleared_by_verdict("res-1"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_repo(root, {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]})
            _write_store(root, _promoted_batch_files("source_checked"))
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "promoted batch cleared by verdict")

            cleared = {"cfg-1", "eval-1", "prot-1", "res-1", "sub-1"}
            with mock.patch.object(
                check_pr_public_records,
                "cleared_by_verdict",
                side_effect=lambda rid: rid in cleared,
            ):
                rc, out, err = self._run_cli(root)
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")
            self.assertIn("Other became public: 5", out)

    def test_status_change_from_source_checked_to_needs_review_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_files = {
                "data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")],
                "data/entities/models.jsonl": [_rec("mod-1", "model", "source_checked")],
                "data/evidence/evaluations/0.jsonl": [
                    _rec("eval-1", "evaluation", "needs_review", [{"relation": "system", "target_id": "mod-1"}])
                ],
                "data/evidence/results/0.jsonl": [
                    _rec("res-1", "result", "source_checked", [{"relation": "evaluation", "target_id": "eval-1"}])
                ],
            }
            self._init_repo(root, base_files)

            _write_store(
                root,
                {
                    "data/evidence/results/0.jsonl": [
                        _rec("res-1", "result", "needs_review", [{"relation": "evaluation", "target_id": "eval-1"}])
                    ]
                },
            )
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "demote result to needs_review")

            rc, out, err = self._run_cli(root)
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")
            self.assertIn("Stopped being public: 2 (evaluation=1, result=1)", out)
            self.assertIn("eval-1", out)
            self.assertIn("res-1", out)

    def test_other_public_changes_report_counts_by_kind_and_first_20_ids_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_repo(root, {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]})
            _write_store(
                root,
                {
                    "data/entities/models.jsonl": [_rec(f"mod-{i:02d}", "model", "source_checked") for i in range(25)],
                },
            )
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "add 25 non-promoted models")

            rc, out, err = self._run_cli(root)
            self.assertEqual(rc, 0)
            self.assertEqual(err, "")
            self.assertIn("Other became public: 25 (model=25); ids (first 20 of 25):", out)
            self.assertIn("mod-19", out)
            self.assertNotIn("mod-20", out)


if __name__ == "__main__":
    unittest.main()
