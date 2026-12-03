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

        def live_confirm_model(**kwargs):
            claims = json.loads(kwargs["user_payload"].split("Promoted claims JSON:\n", 1)[1])
            outcomes = [{"result_id": c["result_id"], "verdict": "confirmed", "reason": "", "mismatched_fields": []} for c in claims]
            return {
                "outcomes": outcomes,
                "model": kwargs["model_id"],
                "request_id": "req_pr_test_1",
                "raw_response": {"id": "msg_pr_1", "model": kwargs["model_id"], "content": [{"type": "text", "text": json.dumps({"outcomes": outcomes})}]},
            }

        summary = verify.verify_batch(
            prep["ingest_dir"],
            prep["promoted_dir"],
            root=repo,
            verdict_dir=repo / verify.VERDICT_STORE_REL,
            out_dir=root / "verify_out",
            model_id="claude-haiku-4-5-20251001",
            allow_live_model=True,
            model_fn=live_confirm_model,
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
                "reviewed_at": "2026-12-03T00:00:00Z",
                "receipt": res_to_verdict[rec["id"]],
                "method_note": f"{verify.VERIFIER_VERSION}; model=claude-haiku-4-5-20251001",
            }
            updated_results.append(nxt)
        _write_store(repo, {"data/evidence/results/fixture.jsonl": updated_results})
        if commit_cleared:
            _git(repo, "add", "data/evidence", "data/omics")
            _git(repo, "commit", "-q", "-m", "apply cleared verdict")
        return {"repo": repo, "verdict_rel": verdict_rel, "batch": batch, "updated_results": updated_results, "prep": prep}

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

            # Mutating value, row/system name, column/locator, metric, unit, direction, split, links, or losing parent grounding must fail with explicit reason.
            res_file = repo / "data/evidence/results/fixture.jsonl"
            cfg_file = repo / "data/entities/configurations.jsonl"
            ev_file = repo / "data/entities/evaluations.jsonl"
            prot_file = repo / "data/entities/protocols.jsonl"
            orig_res = res_file.read_text(encoding="utf-8")
            orig_cfg = cfg_file.read_text(encoding="utf-8")
            orig_ev = ev_file.read_text(encoding="utf-8")
            orig_prot = prot_file.read_text(encoding="utf-8")

            mutations = [
                ("value", "stale table_content_hash", lambda rs, cs, es, ps: rs[0]["attributes"].update({"printed_value": "0.999", "numeric_value": "0.999"})),
                ("metric", "stale table_content_hash", lambda rs, cs, es, ps: rs[0]["attributes"].update({"metric": "auroc"})),
                ("unit", "stale table_content_hash", lambda rs, cs, es, ps: rs[0]["attributes"].update({"unit": "percent"})),
                ("direction", "stale table_content_hash", lambda rs, cs, es, ps: rs[0]["attributes"].update({"metric_direction": "lower"})),
                ("column", "stale table_content_hash", lambda rs, cs, es, ps: rs[0]["attributes"].update({"source_locator": "Table 2, row 'Pearson', column 'SynthDNA-Base'"})),
                ("split", "stale table_content_hash", lambda rs, cs, es, ps: es[0]["attributes"]["comparison"].update({"split": "test"})),
                ("protocol_text", "stale table_content_hash", lambda rs, cs, es, ps: ps[0]["attributes"].update({"protocol": "unrelated protocol"})),
                ("row", "stale table_content_hash", lambda rs, cs, es, ps: cs[0].update({"name": "TamperedRow"})),
                ("ungrounded", "not grounded", lambda rs, cs, es, ps: cs[0].update({"links": []})),
            ]
            for label, expected_msg, mutate in mutations:
                rs = [json.loads(l) for l in orig_res.splitlines() if l.strip()]
                cs = [json.loads(l) for l in orig_cfg.splitlines() if l.strip()]
                es = [json.loads(l) for l in orig_ev.splitlines() if l.strip()]
                ps = [json.loads(l) for l in orig_prot.splitlines() if l.strip()]
                mutate(rs, cs, es, ps)
                _write_store(
                    repo,
                    {
                        "data/evidence/results/fixture.jsonl": rs,
                        "data/entities/configurations.jsonl": cs,
                        "data/entities/evaluations.jsonl": es,
                        "data/entities/protocols.jsonl": ps,
                    },
                )
                rc_bad, _, err_bad = self._run_cli(repo, "HEAD^0")
                self.assertEqual(rc_bad, 1, msg=f"Mutation {label} should have failed verdict check")
                self.assertIn("became public without a verdict", err_bad)
                self.assertIn(expected_msg, err_bad, msg=f"Mutation {label} stderr: {err_bad}")
            res_file.write_text(orig_res, encoding="utf-8")
            cfg_file.write_text(orig_cfg, encoding="utf-8")
            ev_file.write_text(orig_ev, encoding="utf-8")
            prot_file.write_text(orig_prot, encoding="utf-8")

            # Forging a verdict file with bogus deterministic digest or non-live mode fails.
            verdict_path = repo / state["verdict_rel"]
            orig_verdict = verdict_path.read_text(encoding="utf-8")
            forged = json.loads(orig_verdict)
            forged["readers"]["deterministic"]["digest"] = "0" * 64
            verdict_path.write_text(json.dumps(forged), encoding="utf-8")
            rc_forge, _, _ = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_forge, 1)

            forged_rec = json.loads(orig_verdict)
            forged_rec["readers"]["model"]["mode"] = "recorded"
            verdict_path.write_text(json.dumps(forged_rec), encoding="utf-8")
            rc_rec, _, err_rec = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_rec, 1)
            self.assertIn("'live'", err_rec)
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

    def test_hand_written_verdict_without_archive_bytes_fails_naming_object(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = self._setup_cleared_git_repo(Path(tmp))
            repo = state["repo"]
            shutil.rmtree(repo / "data/archive")
            src = [json.loads(l) for l in (repo / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()][0]
            src["attributes"]["url"] = "https://example.org/unreachable.xml"
            _write_store(repo, {"data/entities/sources.jsonl": [src]})

            # Even with a valid-looking live verdict JSON, missing archive bytes must fail naming the object SHA-256.
            rc, _, err = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc, 1)
            self.assertIn(src["attributes"]["artifact_sha256"], err)

    def test_already_public_cleared_record_edited_later_or_verdict_deleted_or_parent_excluded_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = self._setup_cleared_git_repo(Path(tmp), commit_cleared=True)
            repo = state["repo"]

            # 1. Clean committed baseline with archive present passes.
            rc_ok, _, err_ok = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_ok, 0, msg=err_ok)

            # 2. Deleting every verdict file while records stay untouched must fail.
            vdir = repo / verify.VERDICT_STORE_REL
            vbak = Path(tmp) / "vbak"
            shutil.copytree(vdir, vbak)
            shutil.rmtree(vdir)
            rc_del, _, err_del = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_del, 1, msg="Deleting verdicts on untouched records must fail")
            self.assertIn("missing verdict file", err_del)
            shutil.copytree(vbak, vdir)

            # 3. Setting a parent model to excluded without touching results must fail.
            mpath = repo / "data/entities/models.jsonl"
            orig_models = mpath.read_text(encoding="utf-8")
            models = [json.loads(l) for l in orig_models.splitlines() if l.strip()]
            models[0]["status"] = "excluded"
            _write_store(repo, {"data/entities/models.jsonl": models})
            rc_excl, _, err_excl = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_excl, 1, msg="Excluding parent model of checked promoted result must fail")
            self.assertIn("not grounded", err_excl)
            mpath.write_text(orig_models, encoding="utf-8")

            # 4. Partial verdict omitting one promoted result from table must fail.
            vpath = repo / state["verdict_rel"]
            orig_v = vpath.read_text(encoding="utf-8")
            vdoc = json.loads(orig_v)
            vdoc["result_ids"] = vdoc["result_ids"][:1]
            vpath.write_text(json.dumps(vdoc), encoding="utf-8")
            rc_part, _, err_part = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc_part, 1)
            self.assertIn("partial table verdict", err_part)
            vpath.write_text(orig_v, encoding="utf-8")

            # 5. Editing an already-public cleared result later fails.
            rs = json.loads(json.dumps(state["updated_results"]))
            rs[0]["attributes"]["printed_value"] = "0.735"
            rs[0]["attributes"]["numeric_value"] = "0.735"
            _write_store(repo, {"data/evidence/results/fixture.jsonl": rs})
            rc, _, err = self._run_cli(repo, "HEAD^0")
            self.assertEqual(rc, 1)
            self.assertIn(rs[0]["id"], err)

    def test_live_model_flag_and_ci_verify_job_coordination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = self._setup_cleared_git_repo(Path(tmp))
            repo = state["repo"]

            # --live-model requires ANTHROPIC_API_KEY in CLI mode.
            import os
            prev_key = os.environ.pop("ANTHROPIC_API_KEY", None)
            try:
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc_nokey = check_pr_public_records.main(["HEAD^0", "HEAD", "--root", str(repo), "--live-model"])
                self.assertEqual(rc_nokey, 1)
                self.assertIn("ANTHROPIC_API_KEY", err.getvalue())
            finally:
                if prev_key is not None:
                    os.environ["ANTHROPIC_API_KEY"] = prev_key

            # --detect-promoted-json discovers changed promoted IDs and exact archive keys.
            out_det, err_det = io.StringIO(), io.StringIO()
            with redirect_stdout(out_det), redirect_stderr(err_det):
                rc_det = check_pr_public_records.main(["HEAD^0", "HEAD", "--root", str(repo), "--detect-promoted-json"])
            self.assertEqual(rc_det, 0, msg=err_det.getvalue())
            det_payload = json.loads(out_det.getvalue())
            self.assertTrue(det_payload["needs_verify"])
            self.assertEqual(len(det_payload["archive_keys"]), 1)

            # --ci-verify-job succeeds only when verify-promoted succeeded on the exact same commit.
            env_patch = {
                "GITHUB_REPOSITORY": "rewire-bio/rewire-benchmark-data",
                "GITHUB_RUN_ID": "12345",
                "GITHUB_TOKEN": "tok",
            }
            with mock.patch.dict("os.environ", env_patch):
                with mock.patch.object(
                    check_pr_public_records,
                    "verify_ci_job_succeeded",
                    return_value=(True, "CI job 'verify-promoted' succeeded"),
                ) as wait_mock:
                    out_ci, err_ci = io.StringIO(), io.StringIO()
                    with redirect_stdout(out_ci), redirect_stderr(err_ci):
                        rc_ci = check_pr_public_records.main(
                            ["HEAD^0", "HEAD", "--root", str(repo), "--ci-verify-job", "verify-promoted", "--expected-sha", "abc123"]
                        )
                    self.assertEqual(rc_ci, 0, msg=err_ci.getvalue())
                    wait_mock.assert_called_once_with("verify-promoted", expected_sha="abc123")

                # Unit test for verify_ci_job_succeeded rejection on skipped/wrong-sha/failure.
                ok_fail, msg_fail = check_pr_public_records.verify_ci_job_succeeded(
                    "verify-promoted",
                    expected_sha="sha-head",
                    timeout_seconds=1,
                    poll_interval=0,
                    fetch_jobs_fn=lambda r, run, tok: [{"name": "verify-promoted", "head_sha": "sha-head", "status": "completed", "conclusion": "failure"}],
                )
                self.assertFalse(ok_fail)
                self.assertIn("failure", msg_fail)

                ok_sha, msg_sha = check_pr_public_records.verify_ci_job_succeeded(
                    "verify-promoted",
                    expected_sha="sha-head",
                    timeout_seconds=1,
                    poll_interval=0,
                    fetch_jobs_fn=lambda r, run, tok: [{"name": "verify-promoted", "head_sha": "sha-other", "status": "completed", "conclusion": "success"}],
                )
                self.assertFalse(ok_sha)
                self.assertIn("sha-other", msg_sha)

            # For a non-promoted PR, --ci-verify-job must NEVER query GitHub Actions API.
            repo_plain = Path(tmp) / "repo_plain"
            repo_plain.mkdir(parents=True, exist_ok=True)
            self._init_repo(repo_plain, {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]})
            _write_store(repo_plain, {"data/entities/models.jsonl": [_rec("mod-1", "model", "source_checked")]})
            _git(repo_plain, "add", ".")
            _git(repo_plain, "commit", "-q", "-m", "plain model")
            with mock.patch.object(
                check_pr_public_records,
                "verify_ci_job_succeeded",
                side_effect=AssertionError("Must not call GitHub Actions API when no promoted record changed"),
            ):
                out_p, err_p = io.StringIO(), io.StringIO()
                with redirect_stdout(out_p), redirect_stderr(err_p):
                    rc_p = check_pr_public_records.main(
                        ["HEAD^1", "HEAD", "--root", str(repo_plain), "--ci-verify-job", "verify-promoted"]
                    )
                self.assertEqual(rc_p, 0, msg=err_p.getvalue())


if __name__ == "__main__":
    unittest.main()
