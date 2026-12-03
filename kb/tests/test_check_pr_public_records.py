"""Unit tests for kb/tools/check_pr_public_records.py."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

KB_DIR = Path(__file__).resolve().parents[1]
ROOT = KB_DIR.parent
TOOLS_DIR = KB_DIR / "tools"
sys.path.insert(0, str(KB_DIR))
sys.path.insert(0, str(TOOLS_DIR))

import check_pr_public_records  # noqa: E402
import measure_verify_catch_rate as catch_rate  # noqa: E402
import verify  # noqa: E402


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

    def _setup_cleared_git_repo(self, root: Path, *, commit_cleared: bool = False) -> dict:
        prep = catch_rate.prepare_grounded_fixture(root / "prep")
        store_src = prep["store_root"]
        batch = prep["batch"]

        repo = root / "repo"
        repo.mkdir(parents=True, exist_ok=True)
        shutil.copytree(store_src / "data/archive", repo / "data/archive")
        shutil.copytree(ROOT / "data/vocab", repo / "data/vocab")
        shutil.copytree(ROOT / "prompts", repo / "prompts")

        _write_store(
            repo,
            {
                "data/entities/sources.jsonl": [
                    json.loads(line)
                    for line in (store_src / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ],
                "data/entities/models.jsonl": [
                    json.loads(line)
                    for line in (store_src / "data/entities/models.jsonl").read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ],
                "data/entities/configurations.jsonl": [r for r in batch if r["kind"] == "configuration"],
                "data/entities/dataset-subsets.jsonl": [r for r in batch if r["kind"] == "dataset_subset"],
                "data/entities/protocols.jsonl": [r for r in batch if r["kind"] == "protocol"],
                "data/entities/evaluations.jsonl": [r for r in batch if r["kind"] == "evaluation"],
                "data/evidence/results/fixture.jsonl": [r for r in batch if r["kind"] == "result"],
            },
        )
        _git(repo, "init", "-q")
        _git(repo, "config", "user.name", "Test")
        _git(repo, "config", "user.email", "test@example.com")
        _git(repo, "add", "data/entities", "data/evidence", "data/vocab", "prompts")
        _git(repo, "commit", "-q", "-m", "base promoted batch")

        summary = verify.verify_batch(
            prep["ingest_dir"],
            prep["promoted_dir"],
            root=repo,
            verdict_dir=repo / verify.VERDICT_STORE_REL,
            out_dir=root / "verify_out",
            replies_map=catch_rate.confirmed_replies_for_batch(batch),
            model_id="claude-haiku-4-5-20251001",
            allow_live_model=False,
            date_str="2026-12-03",
        )
        self.assertEqual(summary["counts"]["cleared"], 2)
        first_res_id = next(r["id"] for r in batch if r["kind"] == "result")
        target_tbl = next(t for t in summary["tables"] if any(o["result_id"] == first_res_id for o in t["outcomes"]))
        verdict_rel = target_tbl["verdict_file"]
        res_to_verdict = {
            o["result_id"]: t["verdict_file"]
            for t in summary["tables"]
            if t["verdict"] == "cleared"
            for o in t["outcomes"]
        }

        updated_results = []
        for rec in [r for r in batch if r["kind"] == "result"]:
            nxt = json.loads(json.dumps(rec))
            nxt["status"] = "source_checked"
            nxt["attributes"]["review"] = {
                "method": [verify.VERIFY_REVIEW_METHOD, "deterministic-table-parse", "ai-assisted-source-review"],
                "reviewer": [verify.VERIFY_REVIEW_AGENT, "claude"],
                "date": "2026-12-03",
                "reviewed_at": "2026-12-03T00:00:00Z",
                "receipt": res_to_verdict[rec["id"]],
                "method_note": f"{verify.VERIFIER_VERSION}; model=claude-haiku-4-5-20251001",
            }
            updated_results.append(nxt)
        _write_store(repo, {"data/evidence/results/fixture.jsonl": updated_results})
        if commit_cleared:
            _git(repo, "add", "data/evidence", "data/omics")
            _git(repo, "commit", "-q", "-m", "apply cleared verdict")
        return {"repo": repo, "verdict_rel": verdict_rel, "batch": batch, "updated_results": updated_results}

    def test_cleared_verdict_allows_public_chain_and_catches_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = self._setup_cleared_git_repo(Path(tmp))
            repo = state["repo"]

            # Outside context, standalone hook still defaults to False.
            self.assertFalse(check_pr_public_records.cleared_by_verdict(state["updated_results"][0]["id"]))

            # Inside check_pr_public_changes, valid verdict + recomputed deterministic reader passes.
            report = check_pr_public_records.check_pr_public_changes(repo, "HEAD^0", "HEAD")
            self.assertEqual(report.failed_promoted, [])
            self.assertEqual(report.marker_removed, [])
            self.assertEqual(report.unmarked, [])
            self.assertEqual(len(report.other_became_public), len(state["batch"]))
            rc, out, err = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc, 0, msg=err)
            self.assertIn(f"Other became public: {len(state['batch'])}", out)

            # Mutating value, row/system name, column/locator, metric, unit, or losing parent grounding must fail.
            res_file = repo / "data/evidence/results/fixture.jsonl"
            cfg_file = repo / "data/entities/configurations.jsonl"
            orig_res = res_file.read_text(encoding="utf-8")
            orig_cfg = cfg_file.read_text(encoding="utf-8")

            mutations = [
                ("value", lambda rs, cs: rs[0]["attributes"].update({"printed_value": "0.999", "numeric_value": "0.999"})),
                ("metric", lambda rs, cs: rs[0]["attributes"].update({"metric": "auroc"})),
                ("unit", lambda rs, cs: rs[0]["attributes"].update({"unit": "percent"})),
                ("column", lambda rs, cs: rs[0]["attributes"].update({"source_locator": "Table 2, row 'Pearson', column 'SynthDNA-Base'"})),
                ("row", lambda rs, cs: cs[0].update({"name": "TamperedRow"})),
                ("ungrounded", lambda rs, cs: cs[0].update({"links": []})),
            ]
            for label, mutate in mutations:
                rs = [json.loads(l) for l in orig_res.splitlines() if l.strip()]
                cs = [json.loads(l) for l in orig_cfg.splitlines() if l.strip()]
                mutate(rs, cs)
                _write_store(
                    repo,
                    {
                        "data/evidence/results/fixture.jsonl": rs,
                        "data/entities/configurations.jsonl": cs,
                    },
                )
                rc_bad, _, err_bad = self._run_cli(repo, "HEAD^0")
                self.assertEqual(rc_bad, 1, msg=f"Mutation {label} should have failed verdict hash check")
                self.assertIn("became public without a verdict", err_bad)
            res_file.write_text(orig_res, encoding="utf-8")
            cfg_file.write_text(orig_cfg, encoding="utf-8")

            # Forging a verdict file with contradicted cells or bogus hash fails archive recomputation.
            verdict_path = repo / state["verdict_rel"]
            orig_verdict = verdict_path.read_text(encoding="utf-8")
            forged = json.loads(orig_verdict)
            forged["readers"]["deterministic"]["digest"] = "0" * 64
            verdict_path.write_text(json.dumps(forged), encoding="utf-8")
            rc_forge, _, _ = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_forge, 1)
            verdict_path.write_text(orig_verdict, encoding="utf-8")

            # A non-promoted result claiming two-reader-table-verification must also fail.
            spoof_res = json.loads(json.dumps(state["updated_results"][0]))
            spoof_res["id"] = "res-spoof"
            spoof_res["attributes"].pop("promoted_by", None)
            spoof_res["attributes"].pop("candidate_id", None)
            spoof_res["attributes"].pop("span", None)
            rs_spoof = [json.loads(l) for l in orig_res.splitlines() if l.strip()] + [spoof_res]
            _write_store(repo, {"data/evidence/results/fixture.jsonl": rs_spoof})
            rc_spoof, _, _ = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_spoof, 1)

    def test_already_public_cleared_record_edited_later_fails_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = self._setup_cleared_git_repo(Path(tmp), commit_cleared=True)
            repo = state["repo"]
            rs = json.loads(json.dumps(state["updated_results"]))
            rs[0]["attributes"]["printed_value"] = "0.735"
            rs[0]["attributes"]["numeric_value"] = "0.735"
            _write_store(repo, {"data/evidence/results/fixture.jsonl": rs})
            rc, _, err = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc, 1)
            self.assertIn(rs[0]["id"], err)


if __name__ == "__main__":
    unittest.main()
