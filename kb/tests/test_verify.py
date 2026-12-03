"""Unit tests for kb/verify.py and kb/tools/measure_verify_catch_rate.py."""

from __future__ import annotations

import copy
import io
import json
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


class VerifyTests(unittest.TestCase):
    def test_fixture_cleared_when_grounded_and_cache_reused_without_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            verdict_dir = work / "verdicts"
            out_dir = work / "verify_out"

            calls = {"count": 0}

            def counting_model_fn(**kwargs):
                calls["count"] += 1
                claims = json.loads(kwargs["user_payload"].split("Promoted claims JSON:\n", 1)[1])
                return {
                    "outcomes": [
                        {"result_id": c["result_id"], "verdict": "confirmed", "reason": "", "mismatched_fields": []}
                        for c in claims
                    ]
                }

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

            def fail_if_called(**kwargs):  # pragma: no cover - must never run on cache hit
                raise AssertionError("Model reader should not be called when cached verdict exists")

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
            self.assertEqual(second["cache_hits"], 3)
            self.assertEqual(second["counts"], first["counts"])

    def test_grounding_gate_blocks_unparented_configurations(self) -> None:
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
                replies_map=catch_rate.confirmed_replies_for_batch(ungrounded_batch),
                allow_live_model=False,
                date_str="2026-12-03",
            )
            self.assertEqual(summary["counts"]["cleared"], 0)
            table2 = next(t for t in summary["tables"] if t["promoted_cells"] > 0)
            self.assertEqual(table2["verdict"], "unsure")
            for outcome in table2["outcomes"]:
                self.assertEqual(outcome["verdict"], "unsure")
                self.assertIn("configuration is not grounded", outcome["reasons"])

    def test_transitive_configuration_grounding_allows_clearing(self) -> None:
        records = {
            "model-root": {"id": "model-root", "kind": "model", "status": "source_checked", "links": []},
            "cfg-parent": {
                "id": "cfg-parent",
                "kind": "configuration",
                "status": "needs_review",
                "links": [{"relation": "configuration_of", "target_id": "model-root"}],
            },
            "cfg-child": {
                "id": "cfg-child",
                "kind": "configuration",
                "status": "needs_review",
                "links": [{"relation": "variant_of", "target_id": "cfg-parent"}],
            },
            "cfg-dangling": {
                "id": "cfg-dangling",
                "kind": "configuration",
                "status": "needs_review",
                "links": [{"relation": "uses_model", "target_id": "model-root"}],
            },
        }
        self.assertEqual(verify.check_configuration_grounding("cfg-child", records), (True, ""))
        self.assertEqual(verify.check_configuration_grounding("cfg-dangling", records), (False, "configuration is not grounded"))

    def test_seeded_errors_catch_rate_with_recorded_reply(self) -> None:
        report = catch_rate.measure_catch_rate(mode="recorded")
        self.assertFalse(report["model_catch_rate_measured"])
        self.assertEqual(report["total_seeded"], 6)
        self.assertEqual(report["verifier_caught"], 6)
        self.assertEqual(report["verifier_missed"], 0)
        for case in report["cases"]:
            self.assertEqual(case["verdict"], "rejected", msg=case)
            self.assertTrue(case["deterministic_caught"], msg=case)

    def test_seeded_swap_columns_with_moved_locator_and_numeric_only_digit_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            batch = prep["batch"]

            # Case A: swap source_locator + values across two columns without changing evaluation/system.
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
                replies_map=catch_rate.confirmed_replies_for_batch(swapped),
                allow_live_model=False,
            )
            t2_a = next(
                t for t in sum_a["tables"]
                if any(o["result_id"] == a["id"] for o in (t.get("outcomes") or []))
            )
            self.assertEqual(t2_a["verdict"], "rejected")

            # Case B: edit only numeric_value while leaving printed_value unchanged.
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
                replies_map=catch_rate.confirmed_replies_for_batch(num_edit),
                allow_live_model=False,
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

            # Model contradicts one cell while deterministic confirms -> rejected.
            contradict_replies = catch_rate.confirmed_replies_for_batch(batch)
            contradict_replies["*"]["outcomes"][0] = {
                "result_id": first_rid,
                "verdict": "contradicted",
                "reason": "model spotted split contradiction",
                "mismatched_fields": ["split"],
            }
            s_contra = verify.verify_batch(
                prep["ingest_dir"],
                prep["promoted_dir"],
                root=prep["store_root"],
                verdict_dir=work / "v1",
                out_dir=work / "o1",
                replies_map=contradict_replies,
                allow_live_model=False,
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
                replies_map=catch_rate.confirmed_replies_for_batch(batch),
                allow_live_model=False,
            )
            self.assertEqual(s_missing["counts"]["cleared"], 0)
            self.assertEqual(next(t for t in s_missing["tables"] if t["promoted_cells"] > 0)["verdict"], "unsure")

    def test_apply_cleared_verdicts_builds_records_change_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prep = catch_rate.prepare_grounded_fixture(work)
            store_root = prep["store_root"]
            batch = prep["batch"]

            # Put promoted batch records into the temporary store as added records.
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
                replies_map=catch_rate.confirmed_replies_for_batch(batch),
                model_id="claude-haiku-4-5-20251001",
                allow_live_model=False,
                date_str="2026-12-03",
            )
            self.assertEqual(summary["counts"]["cleared"], 2)

            # Use a tiny Python helper in place of `npm run records --` for fast offline verification of the exact CLI contract.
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

    def test_independent_html_and_xlsx_parsing(self) -> None:
        html_bytes = (ROOT / "kb/tests/fixtures/ingest_paper/paper.html").read_bytes()
        html_tables, _ = verify.parse_source_document(html_bytes, "text/html")
        self.assertGreaterEqual(len(html_tables), 1)
        self.assertTrue(any("SynthDNA" in t.text_block for t in html_tables))

        # Minimal valid OOXML workbook with shared strings.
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
        xlsx_tables, _ = verify.parse_source_document(
            buf.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertEqual(len(xlsx_tables), 1)
        self.assertEqual(xlsx_tables[0].label, "Results")
        self.assertEqual(xlsx_tables[0].column_headers, [["Model"], ["AUROC"]])
        self.assertEqual(xlsx_tables[0].rows, [["DemoModel", "0.88"]])

    def test_live_catch_rate_requires_key(self) -> None:
        import os
        prev = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            with self.assertRaises(RuntimeError):
                catch_rate.measure_catch_rate(mode="live")
        finally:
            if prev is not None:
                os.environ["ANTHROPIC_API_KEY"] = prev


if __name__ == "__main__":
    unittest.main()
