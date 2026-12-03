"""Unit tests for kb/tools/check_pr_public_records.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
TOOLS_DIR = KB_DIR / "tools"
sys.path.insert(0, str(KB_DIR))
sys.path.insert(0, str(TOOLS_DIR))

import check_pr_public_records  # noqa: E402


def _rec(rid: str, kind: str, status: str, links: list[dict] | None = None, source_ids: list[str] | None = None) -> dict:
    return {
        "id": rid,
        "kind": kind,
        "name": rid,
        "description": "Test record.",
        "status": status,
        "facets": {},
        "source_ids": [] if kind == "source" else (source_ids if source_ids is not None else ["src-1"]),
        "links": links or [],
        "attributes": {},
    }


def _write_store(root: Path, by_file: dict[str, list[dict]]) -> None:
    for rel, recs in by_file.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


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

    def test_passes_when_promoted_needs_review_chain_stays_non_public(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_files = {
                "data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")],
                "data/entities/models.jsonl": [_rec("mod-1", "model", "source_checked")],
            }
            self._init_repo(root, base_files)

            _write_store(
                root,
                {
                    "data/entities/configurations.jsonl": [_rec("cfg-1", "configuration", "needs_review")],
                    "data/entities/protocols.jsonl": [_rec("prot-1", "protocol", "needs_review")],
                    "data/entities/dataset-subsets.jsonl": [
                        _rec("sub-1", "dataset_subset", "needs_review", [{"relation": "used_in", "target_id": "prot-1"}])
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
                        )
                    ],
                    "data/evidence/results/0.jsonl": [
                        _rec("res-1", "result", "needs_review", [{"relation": "evaluation", "target_id": "eval-1"}])
                    ],
                },
            )
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "add needs_review batch")

            checked, leaked = check_pr_public_records.find_leaked_pr_records(root, "main")
            self.assertEqual(checked, 5)
            self.assertEqual(leaked, [])
            self.assertEqual(check_pr_public_records.main(["main", "--root", str(root)]), 0)

    def test_fails_when_needs_review_gated_record_enters_public_set(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_files = {
                "data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")],
                "data/entities/protocols.jsonl": [_rec("prot-pub", "protocol", "source_checked")],
                "data/entities/datasets.jsonl": [_rec("ds-pub", "dataset", "source_checked")],
            }
            self._init_repo(root, base_files)

            _write_store(
                root,
                {
                    "data/entities/configurations.jsonl": [_rec("cfg-nr", "configuration", "needs_review")],
                    "data/evidence/evaluations/0.jsonl": [
                        _rec(
                            "eval-nr",
                            "evaluation",
                            "needs_review",
                            [
                                {"relation": "system", "target_id": "cfg-nr"},
                                {"relation": "assessment", "target_id": "prot-pub"},
                                {"relation": "data", "target_id": "ds-pub"},
                            ],
                        )
                    ],
                    "data/evidence/results/0.jsonl": [
                        _rec("res-sc", "result", "source_checked", [{"relation": "evaluation", "target_id": "eval-nr"}])
                    ],
                },
            )
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "expose needs_review configuration and evaluation")

            checked, leaked = check_pr_public_records.find_leaked_pr_records(root, "main")
            self.assertEqual(checked, 2)
            self.assertEqual(leaked, [("cfg-nr", "configuration"), ("eval-nr", "evaluation")])
            self.assertEqual(check_pr_public_records.main(["main", "--root", str(root)]), 1)

    def test_ignores_unchanged_records_moved_between_shards_and_non_gated_kinds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moved_eval = _rec("eval-nr", "evaluation", "needs_review", [{"relation": "system", "target_id": "mod-1"}])
            base_files = {
                "data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")],
                "data/entities/models.jsonl": [_rec("mod-1", "model", "source_checked")],
                "data/evidence/evaluations/0.jsonl": [moved_eval],
                "data/evidence/results/0.jsonl": [
                    _rec("res-1", "result", "source_checked", [{"relation": "evaluation", "target_id": "eval-nr"}])
                ],
            }
            self._init_repo(root, base_files)

            (root / "data/evidence/evaluations/0.jsonl").unlink()
            _write_store(
                root,
                {
                    "data/evidence/evaluations/1.jsonl": [moved_eval],
                    "data/entities/models.jsonl": [
                        _rec("mod-1", "model", "source_checked"),
                        _rec("mod-nr", "model", "needs_review"),
                    ],
                },
            )
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "move shard and add needs_review model")

            checked, leaked = check_pr_public_records.find_leaked_pr_records(root, "main")
            self.assertEqual(checked, 0)
            self.assertEqual(leaked, [])


if __name__ == "__main__":
    unittest.main()
