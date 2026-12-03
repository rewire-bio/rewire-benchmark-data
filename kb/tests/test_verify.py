"""Unit tests for kb/verify.py and kb/tools/measure_verify_catch_rate.py."""

from __future__ import annotations

import copy
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
KB_DIR = ROOT / "kb"
TOOLS_DIR = KB_DIR / "tools"
for p in (KB_DIR, TOOLS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import measure_verify_catch_rate as catch_rate  # noqa: E402
import verify  # noqa: E402


def _live_confirm_model_fn(*, request_id: str = "req_test_confirm", captured_payloads: list | None = None):
    def _caller(**kwargs):
        claims = json.loads(kwargs["user_payload"].split("Promoted claims JSON:\n", 1)[1])
        if captured_payloads is not None:
            captured_payloads.append(claims)
        outcomes = [
            {"result_id": c["result_id"], "verdict": "confirmed", "reason": "", "mismatched_fields": []}
            for c in claims
        ]
        return {
            "outcomes": outcomes,
            "model": kwargs["model_id"],
            "request_id": request_id,
            "raw_response": {
                "id": "msg_test_1",
                "model": kwargs["model_id"],
                "content": [{"type": "text", "text": json.dumps({"outcomes": outcomes})}],
            },
        }
    return _caller


class VerifyTests(unittest.TestCase):
    def test_fixture_cleared_when_grounded_and_cache_reused_without_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            verdict_dir = work / "verdicts"
            out_dir = work / "verify_out"

            calls = {"count": 0}
            payloads: list = []

            def counting_model_fn(**kwargs):
                calls["count"] += 1
                return _live_confirm_model_fn(
                    request_id=f"req_live_{calls['count']}",
                    captured_payloads=payloads,
                )(**kwargs)

            first = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=verdict_dir,
                out_dir=out_dir,
                model_id="test-model-v1",
                allow_live_model=True,
                date_str="2026-12-03",
                model_fn=counting_model_fn,
            )
            self.assertEqual(calls["count"], 2)
            self.assertEqual(first["model_calls"], 2)
            self.assertEqual(first["counts"]["cleared"], 2)
            self.assertEqual(first["counts"]["rejected"], 0)
            self.assertEqual(first["counts"]["unsure"], 1)
            # Parent model, protocol, and dataset_subset context must be passed to the model reader.
            self.assertTrue(all("parent_model" in c and c["parent_model"] is not None for grp in payloads for c in grp))
            # Check LinearKmer-Ref was grounded to LinearKmer, not SynthDNA.
            t1_payload = next(grp for grp in payloads if any("LinearKmer" in str(c.get("reported_system")) for c in grp))
            lk_claim = next(c for c in t1_payload if c["reported_system"] == "LinearKmer-Ref")
            self.assertEqual(lk_claim["parent_model"]["name"], "LinearKmer")

            def fail_if_called(**kwargs):  # pragma: no cover - must never run on cache hit
                raise AssertionError("Model reader should not be called when live cached verdict exists")

            second = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=verdict_dir,
                out_dir=out_dir,
                model_id="test-model-v1",
                allow_live_model=True,
                date_str="2026-12-03",
                model_fn=fail_if_called,
            )
            self.assertEqual(calls["count"], 2)
            self.assertEqual(second["model_calls"], 0)
            self.assertEqual(second["cache_hits"], 2)
            self.assertEqual(second["counts"], first["counts"])

            # Different model id or different prompt never shadows a live run.
            calls["count"] = 0
            third = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=verdict_dir,
                out_dir=out_dir,
                model_id="test-model-v2",
                allow_live_model=True,
                date_str="2026-12-03",
                model_fn=counting_model_fn,
            )
            self.assertEqual(third["cache_hits"], 0)
            self.assertEqual(third["model_calls"], 2)

    def test_recorded_mode_and_poisoned_cache_never_shadow_live_or_skip_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            vd = work / "verdicts"
            batch = prep["batch"]

            # Run recorded mode first.
            s1 = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=vd,
                out_dir=work / "o1",
                replies_map=catch_rate.confirmed_replies_for_batch(batch),
                allow_live_model=False,
                date_str="2026-12-03",
            )
            self.assertEqual(s1["counts"]["cleared"], 2)

            # apply_cleared_verdicts must refuse recorded-mode verdicts.
            with self.assertRaises(ValueError):
                verify.apply_cleared_verdicts(s1, "test-batch", root=prep["store_root"])

            # A live run with a different model that contradicts MUST NOT reuse the recorded cache.
            def contra(**kwargs):
                cl = json.loads(kwargs["user_payload"].split("Promoted claims JSON:\n", 1)[1])
                outcomes = [{"result_id": c["result_id"], "verdict": "contradicted", "reason": "live disagrees", "mismatched_fields": ["value"]} for c in cl]
                return {
                    "outcomes": outcomes,
                    "model": kwargs["model_id"],
                    "request_id": "req_contra_1",
                    "raw_response": {"id": "msg_c", "content": [{"type": "text", "text": json.dumps({"outcomes": outcomes})}]},
                }

            s2 = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=vd,
                out_dir=work / "o2",
                model_id="claude-other-model",
                allow_live_model=True,
                model_fn=contra,
                date_str="2026-12-04",
            )
            self.assertEqual(s2["cache_hits"], 0)
            self.assertEqual(s2["model_calls"], 2)
            self.assertEqual(s2["counts"]["cleared"], 0)
            self.assertEqual(s2["counts"]["rejected"], 2)

            # Poison a live verdict file by rewriting an unsure/rejected verdict to 'cleared' without changing model raw_response -> must fail cache check!
            vd2 = work / "verdicts_poison"
            s_live_contra = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=vd2,
                out_dir=work / "o3",
                model_id="test-model-v1",
                allow_live_model=True,
                model_fn=contra,
            )
            self.assertEqual(s_live_contra["counts"]["rejected"], 2)
            for vf in vd2.rglob("*.json"):
                doc = json.loads(vf.read_text(encoding="utf-8"))
                if doc.get("result_ids"):
                    doc["verdict"] = "cleared"
                    for o in doc["outcomes"]:
                        o["verdict"] = "cleared"
                        o["model"]["verdict"] = "confirmed"
                    vf.write_text(json.dumps(doc), encoding="utf-8")

            s_reverify = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=vd2,
                out_dir=work / "o4",
                model_id="test-model-v1",
                allow_live_model=False,
            )
            self.assertEqual(s_reverify["cache_hits"], 0)
            self.assertEqual(s_reverify["counts"]["cleared"], 0)

    def test_replies_cli_flag_removed_in_production(self) -> None:
        from contextlib import redirect_stderr
        parser = verify._build_arg_parser()
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["ing", "prom", "--replies", "fake.json"])

    def test_grounding_gate_blocks_unparented_and_wrong_model_and_follows_first_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            ungrounded_batch = [
                json.loads(line)
                for line in (prep["ungrounded_dir"] / "batch.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            summary = verify.verify_batch(
                prep["ingest_dir"],
                prep["ungrounded_dir"],
                root=prep["store_root"],
                verdict_dir=work / "verdicts",
                out_dir=work / "out",
                allow_live_model=True,
                model_fn=_live_confirm_model_fn(),
                date_str="2026-12-03",
            )
            self.assertEqual(summary["counts"]["cleared"], 0)
            table2 = next(t for t in summary["tables"] if t["promoted_cells"] > 0)
            self.assertEqual(table2["verdict"], "unsure")
            for outcome in table2["outcomes"]:
                self.assertEqual(outcome["verdict"], "unsure")
                self.assertTrue(any("not grounded" in r for r in outcome["reasons"]))

            # First-parent rule (matching kb/migrate.py): dead-ending first parent fails even when 2nd link exists;
            # wrong-model name rejects; matching alias passes.
            records = {
                "model-root": {
                    "id": "model-root",
                    "kind": "model",
                    "name": "ModelRoot",
                    "status": "source_checked",
                    "links": [],
                    "attributes": {"reported_name": "RootAlias"},
                },
                "model-other": {
                    "id": "model-other",
                    "kind": "model",
                    "name": "OtherFamily",
                    "status": "source_checked",
                    "links": [],
                    "attributes": {},
                },
                "cfg-parent": {
                    "id": "cfg-parent",
                    "kind": "configuration",
                    "name": "ModelRoot-Base",
                    "status": "needs_review",
                    "links": [{"relation": "configuration_of", "target_id": "model-root"}],
                    "attributes": {"reported_name": "ModelRoot-Base"},
                },
                "cfg-child": {
                    "id": "cfg-child",
                    "kind": "configuration",
                    "name": "RootAlias-Child",
                    "status": "needs_review",
                    "links": [{"relation": "variant_of", "target_id": "cfg-parent"}],
                    "attributes": {"reported_name": "RootAlias-Child"},
                },
                "cfg-deadfirst": {
                    "id": "cfg-deadfirst",
                    "kind": "configuration",
                    "name": "ModelRoot-Dead",
                    "status": "needs_review",
                    "links": [
                        {"relation": "configuration_of", "target_id": "cfg-missing"},
                        {"relation": "configuration_of", "target_id": "model-root"},
                    ],
                    "attributes": {"reported_name": "ModelRoot-Dead"},
                },
                "cfg-wrongmodel": {
                    "id": "cfg-wrongmodel",
                    "kind": "configuration",
                    "name": "ModelRoot-Base",
                    "status": "needs_review",
                    "links": [{"relation": "configuration_of", "target_id": "model-other"}],
                    "attributes": {"reported_name": "ModelRoot-Base"},
                },
                "cfg-dangling": {
                    "id": "cfg-dangling",
                    "kind": "configuration",
                    "name": "ModelRoot-Dangling",
                    "status": "needs_review",
                    "links": [{"relation": "uses_model", "target_id": "model-root"}],
                    "attributes": {"reported_name": "ModelRoot-Dangling"},
                },
            }
            self.assertEqual(verify.check_configuration_grounding("cfg-child", records), (True, ""))
            self.assertFalse(verify.check_configuration_grounding("cfg-deadfirst", records)[0])
            ok_wrong, msg_wrong = verify.check_configuration_grounding("cfg-wrongmodel", records)
            self.assertFalse(ok_wrong)
            self.assertIn("not grounded", msg_wrong)
            self.assertEqual(verify.check_configuration_grounding("cfg-dangling", records)[0], False)

            # Batch test for wrong-model grounding (LinearKmer-Ref -> SynthDNA).
            mutated_wrong = catch_rate.seed_error_into_batch(prep["batch"], "wrong_model_grounding")
            wrong_prom = work / "wrong_prom"
            wrong_prom.mkdir()
            (wrong_prom / "batch.jsonl").write_text("".join(json.dumps(r) + "\n" for r in mutated_wrong), encoding="utf-8")
            (wrong_prom / "promote.json").write_text((prep["promoted_dir"] / "promote.json").read_text(encoding="utf-8"), encoding="utf-8")
            s_wrong = verify.verify_batch(
                prep["ingest_dir"],
                wrong_prom,
                root=prep["store_root"],
                verdict_dir=work / "v_wrong",
                out_dir=work / "o_wrong",
                allow_live_model=True,
                model_fn=_live_confirm_model_fn(),
            )
            t1_wrong = next(t for t in s_wrong["tables"] if t["table_index"] == 0)
            self.assertEqual(t1_wrong["verdict"], "rejected")
            lk_out = next(o for o in t1_wrong["outcomes"] if o["verdict"] == "rejected")
            self.assertTrue(any("not grounded" in r for r in lk_out["reasons"]))

    def test_expanded_catch_rate_det_only_and_simulated_live(self) -> None:
        report = catch_rate.measure_catch_rate(mode="det-only")
        self.assertFalse(report["model_catch_rate_measured"])
        self.assertGreaterEqual(report["total_seeded"], 20)
        self.assertEqual(report["deterministic_caught"], report["total_seeded"], msg=report["cases"])
        self.assertEqual(report["deterministic_missed"], 0, msg=report["cases"])
        self.assertEqual(report["verifier_missed"], 0, msg=report["cases"])
        names = {c["error_type"] for c in report["cases"]}
        for required in (
            "wrong_dataset_subset_link",
            "wrong_protocol_text",
            "split_echoed_in_condition",
            "metric_unrecognised_score",
            "section_rows_wrong_split",
            "section_rows_ignored",
            "caption_only_percent_as_fraction",
            "glued_footnote_digit",
            "val_claimed_as_test",
            "merged_header_wrong_parent_metric",
            "wrong_model_grounding",
            "partial_table_omission",
            "wrong_span_offsets",
            "upstream_rows_shifted",
            "upstream_columns_swapped",
        ):
            self.assertIn(required, names)

        # Verify delta-AUROC vocab fix prevents 'AUROC' header confirming 'auroc-difference'.
        vocab = verify.load_vocab_rules(ROOT)
        self.assertEqual(verify._resolve_metrics_in_text("AUROC", vocab), {"auroc"})

    def test_seeded_swap_columns_with_moved_locator_and_numeric_only_digit_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            batch = prep["batch"]

            swapped = copy.deepcopy(batch)
            res_list = [r for r in swapped if r["kind"] == "result"]
            pearson_pair = [r for r in res_list if r["attributes"]["metric"] == "pearson-correlation"]
            self.assertEqual(len(pearson_pair), 2)
            a, b = pearson_pair
            for key in ("printed_value", "numeric_value", "uncertainty", "span", "candidate_id", "source_locator"):
                va = copy.deepcopy(a["attributes"].get(key))
                vb = copy.deepcopy(b["attributes"].get(key))
                if vb is None:
                    a["attributes"].pop(key, None)
                else:
                    a["attributes"][key] = vb
                if va is None:
                    b["attributes"].pop(key, None)
                else:
                    b["attributes"][key] = va

            prom_a = work / "prom_swap_loc"
            prom_a.mkdir()
            (prom_a / "batch.jsonl").write_text("".join(json.dumps(r) + "\n" for r in swapped), encoding="utf-8")
            sum_a = verify.verify_batch(
                prep["ingest_dir"],
                prom_a,
                root=prep["store_root"],
                verdict_dir=work / "v_a",
                out_dir=work / "o_a",
                allow_live_model=True,
                model_fn=_live_confirm_model_fn(),
            )
            t2_a = next(
                t for t in sum_a["tables"]
                if any(o["result_id"] == a["id"] for o in (t.get("outcomes") or []))
            )
            self.assertEqual(t2_a["verdict"], "rejected")

            num_edit = copy.deepcopy(batch)
            r0 = next(r for r in num_edit if r["kind"] == "result")
            r0["attributes"]["numeric_value"] = "0.999"
            prom_b = work / "prom_num_only"
            prom_b.mkdir()
            (prom_b / "batch.jsonl").write_text("".join(json.dumps(r) + "\n" for r in num_edit), encoding="utf-8")
            sum_b = verify.verify_batch(
                prep["ingest_dir"],
                prom_b,
                root=prep["store_root"],
                verdict_dir=work / "v_b",
                out_dir=work / "o_b",
                allow_live_model=True,
                model_fn=_live_confirm_model_fn(),
            )
            t2_b = next(
                t for t in sum_b["tables"]
                if any(o["result_id"] == r0["id"] for o in (t.get("outcomes") or []))
            )
            self.assertEqual(t2_b["verdict"], "rejected")

    def test_disagreement_no_model_and_missing_layer_never_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            batch = prep["batch"]
            first_rid = next(r["id"] for r in batch if r["kind"] == "result")

            def contradict_first(**kwargs):
                claims = json.loads(kwargs["user_payload"].split("Promoted claims JSON:\n", 1)[1])
                outcomes = []
                for c in claims:
                    if c["result_id"] == first_rid:
                        outcomes.append({"result_id": first_rid, "verdict": "contradicted", "reason": "model spotted split contradiction", "mismatched_fields": ["split"]})
                    else:
                        outcomes.append({"result_id": c["result_id"], "verdict": "confirmed", "reason": "", "mismatched_fields": []})
                return {
                    "outcomes": outcomes,
                    "model": kwargs["model_id"],
                    "request_id": "req_contra_first",
                    "raw_response": {"id": "msg_cf", "content": [{"type": "text", "text": json.dumps({"outcomes": outcomes})}]},
                }

            s_contra = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=work / "v1",
                out_dir=work / "o1",
                allow_live_model=True,
                model_fn=contradict_first,
            )
            self.assertEqual(
                next(t for t in s_contra["tables"] if any(o["result_id"] == first_rid for o in t["outcomes"]))["verdict"],
                "rejected",
            )

            # No model key and no recorded replies -> unsure, never cleared.
            s_nomodel = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=work / "v2",
                out_dir=work / "o2",
                allow_live_model=False,
            )
            self.assertEqual(s_nomodel["counts"]["cleared"], 0)
            self.assertEqual(next(t for t in s_nomodel["tables"] if t["promoted_cells"] > 0)["verdict"], "unsure")

            # Missing source archive layer -> unsure, never cleared.
            no_cache_root = work / "empty_store"
            (no_cache_root / "data/entities").mkdir(parents=True)
            (no_cache_root / "data/entities/models.jsonl").write_text(
                (prep["store_root"] / "data/entities/models.jsonl").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            ing_copy = work / "ing_remote"
            ing_copy.mkdir()
            ing_json = json.loads((prep["ingest_dir"] / "ingest.json").read_text(encoding="utf-8"))
            ing_json["sources"][0]["origin_url"] = "https://example.org/unavailable.xml"
            (ing_copy / "ingest.json").write_text(json.dumps(ing_json), encoding="utf-8")
            (ing_copy / "candidates.jsonl").write_text((prep["ingest_dir"] / "candidates.jsonl").read_text(encoding="utf-8"), encoding="utf-8")

            s_missing = verify.verify_batch(
                ing_copy,
                prep["promoted_dir"],
                root=no_cache_root,
                verdict_dir=work / "v3",
                out_dir=work / "o3",
                allow_live_model=True,
                model_fn=_live_confirm_model_fn(),
            )
            self.assertEqual(s_missing["counts"]["cleared"], 0)
            self.assertEqual(next(t for t in s_missing["tables"] if t["promoted_cells"] > 0)["verdict"], "unsure")

    def test_apply_cleared_verdicts_requires_live_mode_and_omits_duplicate_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            store_root = prep["store_root"]
            batch = prep["batch"]

            by_kind: dict[str, list[str]] = {}
            for rec in batch:
                by_kind.setdefault(rec["kind"], []).append(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            for kind, lines in by_kind.items():
                if kind == "result":
                    target = store_root / "data/evidence/results/fixture.jsonl"
                    target.parent.mkdir(parents=True, exist_ok=True)
                else:
                    folder = {"configuration": "configurations", "dataset_subset": "dataset-subsets", "evaluation": "evaluations", "protocol": "protocols"}[kind]
                    target = store_root / f"data/entities/{folder}.jsonl"
                    target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("".join(lines), encoding="utf-8")

            summary = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=store_root,
                verdict_dir=store_root / verify.VERDICT_STORE_REL,
                out_dir=work / "verify_out",
                model_id="claude-haiku-4-5-20251001",
                allow_live_model=True,
                model_fn=_live_confirm_model_fn(request_id="req_apply_live"),
                date_str="2026-12-03",
            )
            self.assertEqual(summary["counts"]["cleared"], 2)

            # Verify live verdict metadata records request_id, prompt_sha256, and raw_response.
            v_file = store_root / next(t["verdict_file"] for t in summary["tables"] if t["verdict"] == "cleared")
            v_doc = json.loads(v_file.read_text(encoding="utf-8"))
            self.assertEqual(v_doc["readers"]["model"]["mode"], "live")
            self.assertEqual(v_doc["readers"]["model"]["request_id"], "req_apply_live")
            self.assertIsInstance(v_doc["readers"]["model"]["raw_response"], dict)
            self.assertTrue(v_doc["readers"]["model"]["prompt_sha256"])

            captured_path = work / "captured_changes.json"
            shim = work / "records_shim.py"
            shim.write_text(
                "\n".join([
                    "import json, sys, pathlib",
                    "args = sys.argv[1:]",
                    "assert args[0] == 'change'",
                    "changes_idx = args.index('--changes')",
                    "changes_file = pathlib.Path(args[changes_idx + 1])",
                    "rows = [json.loads(l) for l in changes_file.read_text().splitlines() if l.strip()]",
                    "existing = json.loads(pathlib.Path(captured).read_text()) if pathlib.Path(captured).exists() else []",
                    "existing.append({'args': args, 'rows': rows})",
                    "pathlib.Path(captured).write_text(json.dumps(existing))",
                ]).replace("captured", repr(str(captured_path))),
                encoding="utf-8",
            )

            applied = verify.apply_cleared_verdicts(
                summary,
                "ci-fixture-batch",
                root=store_root,
                records_cmd=[sys.executable, str(shim)],
            )
            self.assertEqual(len(applied), 14)
            invocations = json.loads(captured_path.read_text(encoding="utf-8"))
            self.assertEqual(len(invocations), 2)
            for captured in invocations:
                self.assertEqual(captured["args"][0], "change")
                self.assertIn("data/omics/reviews/table-verdicts/", captured["args"][1])
                self.assertEqual(captured["args"][2], "ci-fixture-batch")
                self.assertIn("--root", captured["args"])
                for row in captured["rows"]:
                    rec = row["record"]
                    self.assertEqual(rec["status"], "source_checked")
                    self.assertEqual(rec["attributes"]["promoted_by"], "kb/promote.py")
                    rev = rec["attributes"]["review"]
                    self.assertIn(verify.VERIFY_REVIEW_METHOD, rev["method"])
                    self.assertIn(verify.VERIFY_REVIEW_AGENT, rev["reviewer"])
                    self.assertEqual(rev["receipt"], captured["args"][1])
                    self.assertIn("reviewed_at", rev)
                    self.assertNotIn("date", rev)

    def test_independent_html_sections_superscripts_and_xlsx_layer_parity(self) -> None:
        html_bytes = (ROOT / "kb/tests/fixtures/ingest_paper/paper.html").read_bytes()
        html_tables, _ = verify.parse_source_document(html_bytes, "text/html")
        self.assertGreaterEqual(len(html_tables), 1)
        self.assertTrue(any("SynthDNA" in t.text_block for t in html_tables))
        html_layer = verify.compute_independent_text_layer(html_bytes, "text/html")
        self.assertEqual(html_layer.normaliser, "html-text@1")

        # HTML table with body section rows and <sup> footnote tag.
        html_sec = (
            "<html><body><table>"
            "<caption>Table 1: Scores on enhancers</caption>"
            "<thead><tr><th>Model</th><th>AUROC</th></tr></thead>"
            "<tbody>"
            "<tr><td colspan='2'>Validation set</td></tr>"
            "<tr><td>SynthDNA-Base</td><td>0.912<sup>1</sup></td></tr>"
            "</tbody></table></body></html>"
        ).encode("utf-8")
        sec_tables, _ = verify.parse_source_document(html_sec, "text/html")
        self.assertEqual(sec_tables[0].rows, [["SynthDNA-Base", "0.912"]])
        self.assertEqual(sec_tables[0].row_sections, [["Validation set"]])

        # Minimal valid OOXML workbook with shared strings + independent ooxml-sheet-tsv@1 layer check.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
                ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Results" sheetId="1" r:id="rId1"/></sheets></workbook>',
            )
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<si><t>Model</t></si><si><t>AUROC</t></si><si><t>DemoModel</t></si></sst>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData>'
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>0.88</v></c></row>'
                '</sheetData></worksheet>',
            )
        xlsx_bytes = buf.getvalue()
        xlsx_tables, _ = verify.parse_source_document(
            xlsx_bytes,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertEqual(len(xlsx_tables), 1)
        self.assertEqual(xlsx_tables[0].label, "Results")
        self.assertEqual(xlsx_tables[0].column_headers, [["Model"], ["AUROC"]])
        self.assertEqual(xlsx_tables[0].rows, [["DemoModel", "0.88"]])
        xlsx_layer = verify.compute_independent_text_layer(
            xlsx_bytes,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertEqual(xlsx_layer.normaliser, "ooxml-sheet-tsv@1")
        self.assertIn("\f# sheet\t1\tResults\tA1:B2\nModel\tAUROC\nDemoModel\t0.88\n", xlsx_layer.text)

    def test_live_catch_rate_requires_key(self) -> None:
        prev = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            with self.assertRaises(RuntimeError):
                catch_rate.measure_catch_rate(mode="live")
        finally:
            if prev is not None:
                os.environ["ANTHROPIC_API_KEY"] = prev


if __name__ == "__main__":
    unittest.main()
