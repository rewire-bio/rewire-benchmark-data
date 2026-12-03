"""Unit tests for kb/tools/check_pr_public_records.py."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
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
TESTS_DIR = KB_DIR / "tests"
for p in (KB_DIR, TOOLS_DIR, TESTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import check_pr_public_records  # noqa: E402
import measure_verify_catch_rate as catch_rate  # noqa: E402
import verdict_helpers  # noqa: E402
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
    def test_origin_allowlist_matching(self) -> None:
        allow = {"europepmc.org", "pmc-oa-opendata.s3.amazonaws.com", "www.ebi.ac.uk/europepmc/", "pmc.ncbi.nlm.nih.gov"}
        on = check_pr_public_records._origin_on_allowlist
        self.assertTrue(on("https://europepmc.org/a", allow))
        self.assertTrue(on("https://www.europepmc.org/a", allow))
        self.assertTrue(on("https://pmc-oa-opendata.s3.amazonaws.com/oa_comm/xml/x.xml", allow))
        self.assertTrue(on("https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1/fullTextXML", allow))
        self.assertTrue(on("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", allow))
        self.assertFalse(on("https://paper.pmc-oa-opendata.s3.amazonaws.com/x.xml", allow))
        self.assertFalse(on("https://www.ebi.ac.uk/biostudies/files/x.xml", allow))
        self.assertFalse(on("https://ftp.ncbi.nlm.nih.gov/geo/x.xml", allow))
        self.assertFalse(on("https://europepmc.org.example.com/a", allow))
        self.assertFalse(on("http://europepmc.org/a", allow))
        self.assertFalse(on("https://zenodo.org/records/1/files/paper.xml", allow))
        self.assertFalse(on("", allow))
        for origin in (
            "https://www.ebi.ac.uk/europepmc/../biostudies/files/x",
            "https://www.ebi.ac.uk/europepmc/%2e%2e/biostudies/files/x",
            "https://www.ebi.ac.uk/europepmc/%252e%252e/biostudies/files/x",
            "https://www.ebi.ac.uk//europepmc/x",
            "https://europepmc.org:443.evil.example/",
            "https://europepmc.org:8443/x",
            "https://europepmc.org@evil.example/x",
            "https://user:pw@europepmc.org/x",
        ):
            self.assertFalse(on(origin, allow), origin)
        self.assertTrue(on("https://europepmc.org:443/x", allow))
        self.assertTrue(on("https://EUROPEPMC.ORG./x", allow))

    def test_committed_allowlist_has_no_open_upload_hosts(self) -> None:
        entries = {
            line.strip()
            for line in (KB_DIR / "curation" / "trusted_source_hosts.txt").read_text("utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        }
        for host in ("zenodo.org", "figshare.com", "openreview.net", "ncbi.nlm.nih.gov", "www.ebi.ac.uk", "github.com", "raw.githubusercontent.com"):
            self.assertNotIn(host, entries)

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
        allow_src = ROOT / check_pr_public_records.TRUSTED_SOURCE_HOSTS_REL
        if allow_src.is_file():
            (repo / check_pr_public_records.TRUSTED_SOURCE_HOSTS_REL).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(allow_src, repo / check_pr_public_records.TRUSTED_SOURCE_HOSTS_REL)

        sources_list = [
            json.loads(line)
            for line in (store_src / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        for s in sources_list:
            s["status"] = "source_checked"
        for obj_file in (repo / "data/archive/objects").glob("*.jsonl"):
            obj_rows = [json.loads(line) for line in obj_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            for row in obj_rows:
                row["origin"] = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC9999999/fullTextXML"
            obj_file.write_text("".join(json.dumps(row) + "\n" for row in obj_rows), encoding="utf-8")

        _write_store(
            repo,
            {
                "data/entities/sources.jsonl": sources_list,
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
        _git(repo, "add", "data/archive/objects", "data/entities", "data/evidence", "data/vocab", "prompts", "kb/curation")
        _git(repo, "commit", "-q", "-m", "base promoted batch")

        def live_confirm_model(**kwargs):
            claims = verdict_helpers.extract_claims_from_prompt(kwargs["user_payload"])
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

    def test_pr_gate_refuses_local_url_tracked_cache_and_enforces_two_step_ingest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. local/ URL attack with fabricated paper bytes fails gate and refuses local fallback.
            state = self._setup_cleared_git_repo(root / "local_attack", commit_cleared=False)
            repo = state["repo"]
            shutil.rmtree(repo / "data/archive/cache")
            orig_xml = (ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_text(encoding="utf-8")
            fake_xml = orig_xml.replace("<td>0.912</td>", "<td>0.999</td>", 1).encode("utf-8")
            fake_sha = hashlib.sha256(fake_xml).hexdigest()
            (repo / "inbox").mkdir(parents=True, exist_ok=True)
            (repo / "inbox/fake.xml").write_bytes(fake_xml)
            local_url = "https://inbox.rewire.it/local/inbox/fake.xml"

            srcs = [json.loads(l) for l in (repo / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            srcs[0]["attributes"]["url"] = local_url
            srcs[0]["attributes"]["artifact_url"] = local_url
            srcs[0]["attributes"]["artifact_sha256"] = fake_sha
            _write_store(repo, {"data/entities/sources.jsonl": srcs})
            rep_local = check_pr_public_records.check_pr_public_changes(
                repo,
                "HEAD^0",
                "HEAD",
                run_live_model=True,
                model_fn=lambda **kw: {
                    "outcomes": [{"result_id": c["result_id"], "verdict": "confirmed", "reason": "", "mismatched_fields": []} for c in verdict_helpers.extract_claims_from_prompt(kw["user_payload"])],
                    "model": kw["model_id"],
                    "request_id": "req_local_atk",
                    "raw_response": {"outcomes": []},
                },
            )
            self.assertGreater(len(rep_local.failed_promoted), 0)
            self.assertEqual(rep_local.other_became_public, [])

            # 2. Force-adding a file under data/archive/cache fails both in index and committed HEAD.
            repo_cache = Path(tmp) / "tracked_cache"
            repo_cache.mkdir()
            self._init_repo(repo_cache, {"data/entities/sources.jsonl": [_rec("src-1", "source", "source_checked")]})
            cfile = repo_cache / "data/archive/cache/aa" / f"{'a' * 64}.gz"
            cfile.parent.mkdir(parents=True, exist_ok=True)
            cfile.write_bytes(gzip.compress(b"cached bytes"))
            _git(repo_cache, "add", "-f", f"data/archive/cache/aa/{'a' * 64}.gz")
            rc_c, _, err_c = self._run_cli(repo_cache, "HEAD^0")
            self.assertEqual(rc_c, 1)
            self.assertIn("data/archive/cache/", err_c)
            _git(repo_cache, "commit", "-q", "-m", "commit forbidden cache file")
            rc_c2, _, err_c2 = self._run_cli(repo_cache, "HEAD^1")
            self.assertEqual(rc_c2, 1)
            self.assertIn("data/archive/cache/", err_c2)

            # 3. Same-PR archive key addition (source + manifest added together with promoted records) is refused;
            #    landing source + archive manifest in base first and promoting in a follow-up PR succeeds.
            st_two = self._setup_cleared_git_repo(Path(tmp) / "two_step", commit_cleared=False)
            repo2 = st_two["repo"]
            src2 = [json.loads(l) for l in (repo2 / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()][0]
            obj_shard = next((repo2 / "data/archive/objects").glob("*.jsonl"))
            obj_rel = obj_shard.relative_to(repo2).as_posix()
            obj_text = obj_shard.read_text(encoding="utf-8")
            # Remove archive manifest row at base commit and re-add in HEAD: same-PR manifest/key must fail.
            _git(repo2, "rm", "-q", obj_rel)
            _git(repo2, "commit", "-q", "-m", "drop manifest from base")
            obj_shard.parent.mkdir(parents=True, exist_ok=True)
            obj_shard.write_text(obj_text, encoding="utf-8")
            rep_same_pr = check_pr_public_records.check_pr_public_changes(repo2, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_same_pr.failed_promoted), 0)
            self.assertTrue(any("not registered in data/archive/objects at" in msg for msg in rep_same_pr.failure_reasons.values()))

            # 4. Editing a cited source url/sha256 in the same PR fails even if the new object key existed at base.
            _git(repo2, "add", obj_rel)
            _git(repo2, "commit", "-q", "-m", "restore manifest at base")
            src_edit = [json.loads(json.dumps(src2))]
            src_edit[0]["attributes"]["url"] = "https://example.org/other-paper.xml"
            _write_store(repo2, {"data/entities/sources.jsonl": src_edit})
            rep_src_edit = check_pr_public_records.check_pr_public_changes(repo2, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_src_edit.failed_promoted), 0)
            self.assertTrue(any("ingest and archive must land first" in msg for msg in rep_src_edit.failure_reasons.values()))

    def test_pr_gate_rejects_same_pr_or_unchecked_alias_of_and_non_public_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Pre-existing discovered (not source_checked) alias_of record must NOT ground.
            st = self._setup_cleared_git_repo(Path(tmp) / "alias_disc", commit_cleared=False)
            repo = st["repo"]
            models_path = repo / "data/entities/models.jsonl"
            orig_models = [json.loads(l) for l in models_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            cfgs_path = repo / "data/entities/configurations.jsonl"
            orig_cfgs = [json.loads(l) for l in cfgs_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            synth_model = next(m for m in orig_models if "synthdna" in m["name"].lower())
            src_rec = json.loads((repo / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines()[0])

            alias_rec = {
                "id": "model-synthdna-alias-fixture",
                "kind": "model",
                "name": "AliasSynth",
                "description": "Alias record.",
                "status": "discovered",
                "facets": {},
                "source_ids": [src_rec["id"]],
                "links": [{"relation": "alias_of", "target_id": synth_model["id"]}],
                "attributes": {},
            }
            for cfg in orig_cfgs:
                if "synthdna" in cfg["attributes"].get("reported_name", "").lower():
                    cfg["attributes"]["reported_name"] = cfg["attributes"]["reported_name"].replace("SynthDNA", "AliasSynth")
                    cfg["name"] = cfg["attributes"]["reported_name"]

            _write_store(repo, {
                "data/entities/models.jsonl": orig_models + [alias_rec],
                "data/entities/configurations.jsonl": orig_cfgs,
            })
            _git(repo, "add", "data/entities")
            _git(repo, "commit", "-q", "-m", "add discovered alias_of at base")

            res_checked = [json.loads(l) for l in (repo / "data/evidence/results/fixture.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            t1_res = [r for r in res_checked if "Table 1" in (r.get("attributes") or {}).get("source_locator", "")]
            rec_map = {
                r["id"]: r
                for p in ("data/entities/sources.jsonl", "data/entities/models.jsonl", "data/entities/configurations.jsonl",
                          "data/entities/protocols.jsonl", "data/entities/dataset-subsets.jsonl", "data/entities/evaluations.jsonl",
                          "data/evidence/results/fixture.jsonl")
                for l in (repo / p).read_text(encoding="utf-8").splitlines() if l.strip()
                for r in [json.loads(l)]
            }
            helper_v = verdict_helpers.make_test_cleared_verdict_doc(
                root=repo,
                source_id=src_rec["id"],
                artifact_sha256=src_rec["attributes"]["artifact_sha256"],
                table_index=0,
                table_label="Table 1",
                results=t1_res,
                records_by_id=rec_map,
                verdict_dir=repo / verify.VERDICT_STORE_REL,
            )
            rep_disc = check_pr_public_records.check_pr_public_changes(repo, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_disc.failed_promoted), 0)
            self.assertTrue(any("not grounded" in m for m in rep_disc.failure_reasons.values()))

            # 2. A source_checked alias_of added in the SAME PR (not public at base) must ALSO fail grounding.
            alias_checked = json.loads(json.dumps(alias_rec))
            alias_checked["status"] = "source_checked"
            _write_store(repo, {"data/entities/models.jsonl": orig_models})
            _git(repo, "add", "data/entities/models.jsonl")
            _git(repo, "commit", "-q", "-m", "drop alias from base")
            _write_store(repo, {"data/entities/models.jsonl": orig_models + [alias_checked]})
            rec_map[alias_checked["id"]] = alias_checked
            verdict_helpers.make_test_cleared_verdict_doc(
                root=repo,
                source_id=src_rec["id"],
                artifact_sha256=src_rec["attributes"]["artifact_sha256"],
                table_index=0,
                table_label="Table 1",
                results=t1_res,
                records_by_id=rec_map,
                verdict_dir=repo / verify.VERDICT_STORE_REL,
            )
            rep_same_pr_alias = check_pr_public_records.check_pr_public_changes(repo, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_same_pr_alias.failed_promoted), 0)
            self.assertTrue(any("not grounded" in m for m in rep_same_pr_alias.failure_reasons.values()))

            # 3. Non-public parent (disputed) fails even if previously verified.
            st_priv = self._setup_cleared_git_repo(Path(tmp) / "nonpublic_parent", commit_cleared=True)
            repo_p = st_priv["repo"]
            mp_p = repo_p / "data/entities/models.jsonl"
            ms_p = [json.loads(l) for l in mp_p.read_text(encoding="utf-8").splitlines() if l.strip()]
            ms_p[0]["status"] = "disputed"
            _write_store(repo_p, {"data/entities/models.jsonl": ms_p})
            rep_disp = check_pr_public_records.check_pr_public_changes(repo_p, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_disp.failed_promoted), 0)

    def test_source_trust_root_allowlist_and_base_source_checked(self) -> None:
        allowlist_rel = "kb/curation/trusted_source_hosts.txt"
        with tempfile.TemporaryDirectory() as tmp:
            # A. Source with status != source_checked at base fails even with allowlisted origin.
            st_a = self._setup_cleared_git_repo(Path(tmp) / "not_checked", commit_cleared=False)
            repo_a = st_a["repo"]
            srcs_a = [json.loads(l) for l in (repo_a / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            srcs_a[0]["status"] = "discovered"
            _write_store(repo_a, {"data/entities/sources.jsonl": srcs_a})
            obj_a = next((repo_a / "data/archive/objects").glob("*.jsonl"))
            rows_a = [json.loads(l) for l in obj_a.read_text(encoding="utf-8").splitlines() if l.strip()]
            rows_a[0]["origin"] = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC9999999/fullTextXML"
            obj_a.write_text("".join(json.dumps(r) + "\n" for r in rows_a), encoding="utf-8")
            _git(repo_a, "add", "data/entities/sources.jsonl", obj_a.relative_to(repo_a).as_posix())
            _git(repo_a, "commit", "-q", "-m", "discovered source at base")
            rep_a = check_pr_public_records.check_pr_public_changes(repo_a, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_a.failed_promoted), 0)
            self.assertTrue(any("source_checked" in m for m in rep_a.failure_reasons.values()), rep_a.failure_reasons)

            # B. Source is source_checked at base, but manifest origin host is raw.githubusercontent.com, which fails naming host.
            srcs_a[0]["status"] = "source_checked"
            _write_store(repo_a, {"data/entities/sources.jsonl": srcs_a})
            rows_a[0]["origin"] = "https://raw.githubusercontent.com/someone/paper/main/paper.xml"
            obj_a.write_text("".join(json.dumps(r) + "\n" for r in rows_a), encoding="utf-8")
            _git(repo_a, "add", "data/entities/sources.jsonl", obj_a.relative_to(repo_a).as_posix())
            _git(repo_a, "commit", "-q", "-m", "github origin at base")
            rep_b = check_pr_public_records.check_pr_public_changes(repo_a, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_b.failed_promoted), 0)
            self.assertTrue(any("raw.githubusercontent.com" in m for m in rep_b.failure_reasons.values()), rep_b.failure_reasons)

            # C. Source is source_checked at base and manifest origin is allowlisted, so it passes unless PR edits allowlist.
            rows_a[0]["origin"] = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC9999999/fullTextXML"
            obj_a.write_text("".join(json.dumps(r) + "\n" for r in rows_a), encoding="utf-8")
            _git(repo_a, "add", obj_a.relative_to(repo_a).as_posix())
            _git(repo_a, "commit", "-q", "-m", "trusted origin at base")
            # Re-verify head results against base after committing base changes.
            rep_c = check_pr_public_records.check_pr_public_changes(repo_a, "HEAD^0", "HEAD")
            self.assertEqual(rep_c.failed_promoted, [], rep_c.failure_reasons)

            # D. Changing allowlist in same PR that publishes promoted records fails.
            allow_file = repo_a / allowlist_rel
            allow_file.parent.mkdir(parents=True, exist_ok=True)
            prev_allow = allow_file.read_text(encoding="utf-8") if allow_file.is_file() else "doi.org\n"
            allow_file.write_text(prev_allow + "raw.githubusercontent.com\n", encoding="utf-8")
            rep_d = check_pr_public_records.check_pr_public_changes(repo_a, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_d.failed_promoted), 0)
            self.assertTrue(any(allowlist_rel in m or "allowlist" in m.lower() for m in rep_d.failure_reasons.values()), rep_d.failure_reasons)

            # E. Changing allowlist alone (no promoted records published) passes.
            _git(repo_a, "checkout", "--", "data/evidence/results/fixture.jsonl")
            rep_e = check_pr_public_records.check_pr_public_changes(repo_a, "HEAD^0", "HEAD")
            self.assertEqual(rep_e.failed_promoted, [], rep_e.failure_reasons)

    def test_parent_aliases_read_from_base_and_new_parent_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # A. Adding an alias on parent model in HEAD cannot ground a configuration.
            st = self._setup_cleared_git_repo(Path(tmp) / "head_alias", commit_cleared=False)
            repo = st["repo"]
            mpath = repo / "data/entities/models.jsonl"
            models = [json.loads(l) for l in mpath.read_text(encoding="utf-8").splitlines() if l.strip()]
            for m in models:
                if "synthdna" in m["name"].lower():
                    m["name"] = "OtherBaseModel"
                    m["attributes"].pop("aliases", None)
            _write_store(repo, {"data/entities/models.jsonl": models})
            _git(repo, "add", "data/entities/models.jsonl")
            _git(repo, "commit", "-q", "-m", "parent without SynthDNA alias at base")

            # In HEAD, PR adds SynthDNA as an alias on OtherBaseModel and updates verdicts.
            for m in models:
                if m["name"] == "OtherBaseModel":
                    m["attributes"]["aliases"] = ["SynthDNA"]
            _write_store(repo, {"data/entities/models.jsonl": models})
            res_list = [json.loads(l) for l in (repo / "data/evidence/results/fixture.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            rec_map = {
                r["id"]: r
                for p in ("data/entities/sources.jsonl", "data/entities/models.jsonl", "data/entities/configurations.jsonl",
                          "data/entities/protocols.jsonl", "data/entities/dataset-subsets.jsonl", "data/entities/evaluations.jsonl",
                          "data/evidence/results/fixture.jsonl")
                for l in (repo / p).read_text(encoding="utf-8").splitlines() if l.strip()
                for r in [json.loads(l)]
            }
            src_rec = json.loads((repo / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines()[0])
            for tbl_idx, tbl_lbl in ((0, "Table 1"), (1, "Table 2")):
                tbl_res = [r for r in res_list if tbl_lbl in (r.get("attributes") or {}).get("source_locator", "")]
                th = verify.compute_table_content_hash(
                    verifier_version=verify.VERIFIER_VERSION,
                    source_id=src_rec["id"],
                    artifact_sha256=src_rec["attributes"]["artifact_sha256"],
                    table_index=tbl_idx,
                    results=tbl_res,
                    records_by_id=rec_map,
                )
                det = verify.recheck_deterministic(
                    root=repo,
                    source_id=src_rec["id"],
                    artifact_sha256=src_rec["attributes"]["artifact_sha256"],
                    origin_url="",
                    media_type="application/xml",
                    table_index=tbl_idx,
                    table_label=tbl_lbl,
                    table_content_hash=th,
                    results=tbl_res,
                    records_by_id=rec_map,
                )
                v_doc = verdict_helpers.make_test_cleared_verdict_doc(
                    root=repo,
                    source_id=src_rec["id"],
                    artifact_sha256=src_rec["attributes"]["artifact_sha256"],
                    table_index=tbl_idx,
                    table_label=tbl_lbl,
                    results=tbl_res,
                    records_by_id=rec_map,
                    verdict_dir=repo / verify.VERDICT_STORE_REL,
                    deterministic_digest=det["digest"],
                )
                for r in res_list:
                    if tbl_lbl in (r.get("attributes") or {}).get("source_locator", ""):
                        r["attributes"]["review"]["receipt"] = v_doc["summary"]["tables"][0]["verdict_file"]
            _write_store(repo, {"data/evidence/results/fixture.jsonl": res_list})
            rep_alias = check_pr_public_records.check_pr_public_changes(repo, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_alias.failed_promoted), 0)
            self.assertTrue(any("not grounded" in m for m in rep_alias.failure_reasons.values()), rep_alias.failure_reasons)

            # B. Brand-new parent model added in HEAD (not public at base) must fail grounding.
            st2 = self._setup_cleared_git_repo(Path(tmp) / "new_parent", commit_cleared=False)
            repo2 = st2["repo"]
            mpath2 = repo2 / "data/entities/models.jsonl"
            models2 = [json.loads(l) for l in mpath2.read_text(encoding="utf-8").splitlines() if l.strip()]
            new_parent = {
                "id": "model-new-in-pr",
                "kind": "model",
                "name": "SynthDNA",
                "description": "New parent added in PR.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [models2[0]["source_ids"][0]],
                "links": [],
                "attributes": {},
            }
            remaining_models = [m for m in models2 if "synthdna" not in m["name"].lower()]
            _write_store(repo2, {"data/entities/models.jsonl": remaining_models})
            _git(repo2, "add", "data/entities/models.jsonl")
            _git(repo2, "commit", "-q", "-m", "drop synthdna from base")
            cpath2 = repo2 / "data/entities/configurations.jsonl"
            cfgs2 = [json.loads(l) for l in cpath2.read_text(encoding="utf-8").splitlines() if l.strip()]
            for c in cfgs2:
                if "synthdna" in c["attributes"].get("reported_name", "").lower():
                    c["links"] = [{"relation": "configuration_of", "target_id": "model-new-in-pr"}]
            _write_store(repo2, {
                "data/entities/models.jsonl": remaining_models + [new_parent],
                "data/entities/configurations.jsonl": cfgs2,
            })
            res_list2 = [json.loads(l) for l in (repo2 / "data/evidence/results/fixture.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            rec_map2 = {
                r["id"]: r
                for p in ("data/entities/sources.jsonl", "data/entities/models.jsonl", "data/entities/configurations.jsonl",
                          "data/entities/protocols.jsonl", "data/entities/dataset-subsets.jsonl", "data/entities/evaluations.jsonl",
                          "data/evidence/results/fixture.jsonl")
                for l in (repo2 / p).read_text(encoding="utf-8").splitlines() if l.strip()
                for r in [json.loads(l)]
            }
            src_rec2 = json.loads((repo2 / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines()[0])
            for tbl_idx, tbl_lbl in ((0, "Table 1"), (1, "Table 2")):
                tbl_res2 = [r for r in res_list2 if tbl_lbl in (r.get("attributes") or {}).get("source_locator", "")]
                th_b = verify.compute_table_content_hash(
                    verifier_version=verify.VERIFIER_VERSION,
                    source_id=src_rec2["id"],
                    artifact_sha256=src_rec2["attributes"]["artifact_sha256"],
                    table_index=tbl_idx,
                    results=tbl_res2,
                    records_by_id=rec_map2,
                )
                det_b = verify.recheck_deterministic(
                    root=repo2,
                    source_id=src_rec2["id"],
                    artifact_sha256=src_rec2["attributes"]["artifact_sha256"],
                    origin_url="",
                    media_type="application/xml",
                    table_index=tbl_idx,
                    table_label=tbl_lbl,
                    table_content_hash=th_b,
                    results=tbl_res2,
                    records_by_id=rec_map2,
                )
                v_new = verdict_helpers.make_test_cleared_verdict_doc(
                    root=repo2,
                    source_id=src_rec2["id"],
                    artifact_sha256=src_rec2["attributes"]["artifact_sha256"],
                    table_index=tbl_idx,
                    table_label=tbl_lbl,
                    results=tbl_res2,
                    records_by_id=rec_map2,
                    verdict_dir=repo2 / verify.VERDICT_STORE_REL,
                    deterministic_digest=det_b["digest"],
                )
                for r in res_list2:
                    if tbl_lbl in (r.get("attributes") or {}).get("source_locator", ""):
                        r["attributes"]["review"]["receipt"] = v_new["summary"]["tables"][0]["verdict_file"]
            _write_store(repo2, {"data/evidence/results/fixture.jsonl": res_list2})
            rep_new_p = check_pr_public_records.check_pr_public_changes(repo2, "HEAD^0", "HEAD")
            self.assertGreater(len(rep_new_p.failed_promoted), 0)
            self.assertTrue(any("not grounded" in m for m in rep_new_p.failure_reasons.values()), rep_new_p.failure_reasons)

    def test_ci_workflow_replies_refusal_checks_stderr(self) -> None:
        wf = (ROOT / ".github/workflows/data.yml").read_text(encoding="utf-8")
        self.assertIn("unrecognized arguments: --replies", wf, msg="Expected stderr assertion for --replies refusal in data.yml")


if __name__ == "__main__":
    unittest.main()
