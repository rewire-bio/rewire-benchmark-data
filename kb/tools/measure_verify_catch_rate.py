"""Seed synthetic attachment, missing-evidence, and upstream-parse errors into promoted batches and measure catch rate.

Run with `--mode det-only` for a pure deterministic reader + grounding evaluation
(no API calls and no fake `*` model replies):

    python3 kb/tools/measure_verify_catch_rate.py --mode det-only --json

Run with `--mode live` (requires `ANTHROPIC_API_KEY`) to measure both the
deterministic reader and the live model reader per case:

    python3 kb/tools/measure_verify_catch_rate.py --mode live --json
"""

from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent.parent
KB_DIR = ROOT / "kb"
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))

import ingest  # noqa: E402
import promote  # noqa: E402
import verify  # noqa: E402


EXTRA_TABLES_XML = """
      <table-wrap id="tab4">
        <label>Table 4</label>
        <caption><p>Scores of each model on the enhancer task.</p></caption>
        <table>
          <thead><tr><th>Model</th><th>Score</th></tr></thead>
          <tbody>
            <tr><td>SynthDNA-Base</td><td>0.812</td></tr>
            <tr><td>SynthDNA-Large</td><td>0.833</td></tr>
          </tbody>
        </table>
      </table-wrap>
      <table-wrap id="tab5">
        <label>Table 5</label>
        <caption><p>AUROC on the test and validation sets.</p></caption>
        <table>
          <thead><tr><th>Model</th><th>AUROC</th></tr></thead>
          <tbody>
            <tr><td colspan="2">Test set</td></tr>
            <tr><td>SynthDNA-Base</td><td>0.905</td></tr>
            <tr><td colspan="2">Validation set</td></tr>
            <tr><td>SynthDNA-Base</td><td>0.951</td></tr>
          </tbody>
        </table>
      </table-wrap>
      <table-wrap id="tab6">
        <label>Table 6</label>
        <caption><p>Accuracy on held-out enhancers. Accuracy is reported as a percentage.</p></caption>
        <table>
          <thead><tr><th>Model</th><th>Accuracy</th></tr></thead>
          <tbody>
            <tr><td>SynthDNA-Base</td><td>86.4</td></tr>
          </tbody>
        </table>
      </table-wrap>
      <table-wrap id="tab7">
        <label>Table 7</label>
        <caption><p>AUROC on held-out enhancers.</p></caption>
        <table>
          <thead><tr><th>Model</th><th>AUROC</th></tr></thead>
          <tbody>
            <tr><td>SynthDNA-Base</td><td>0.912<sup>1</sup></td></tr>
          </tbody>
        </table>
        <table-wrap-foot><p><sup>1</sup>Measured on held-out sequences.</p></table-wrap-foot>
      </table-wrap>
      <table-wrap id="tab8">
        <label>Table 8</label>
        <caption><p>Held-out performance.</p></caption>
        <table>
          <thead>
            <tr><th rowspan="2">Model</th><th colspan="2">AUROC</th><th colspan="2">AUPRC</th></tr>
            <tr><th>Test</th><th>Val</th><th>Test</th><th>Val</th></tr>
          </thead>
          <tbody>
            <tr><td>SynthDNA-Base</td><td>0.701</td><td>0.702</td><td>0.703</td><td>0.704</td></tr>
          </tbody>
        </table>
      </table-wrap>
"""


# (case_name, target_table_index, acceptable_verifier_verdicts, kind_tag)
CATCH_RATE_SPECS: tuple[tuple[str, int, tuple[str, ...], str], ...] = (
    ("swap_columns", 1, ("rejected",), "seeded_batch"),
    ("shift_rows_down", 1, ("rejected",), "seeded_batch"),
    ("relabel_metric", 0, ("rejected",), "seeded_batch"),
    ("change_unit", 0, ("rejected",), "seeded_batch"),
    ("wrong_split", 0, ("rejected",), "seeded_batch"),
    ("alter_digit", 0, ("rejected",), "seeded_batch"),
    ("wrong_dataset_subset_link", 0, ("rejected",), "missed_review"),
    ("wrong_protocol_text", 0, ("rejected",), "missed_review"),
    ("split_echoed_in_condition", 0, ("rejected",), "missed_review"),
    ("metric_unrecognised_score", 3, ("unsure", "rejected"), "missed_review"),
    ("section_rows_wrong_split", 4, ("rejected",), "missed_review"),
    ("section_rows_ignored", 4, ("unsure", "rejected"), "missed_review"),
    ("caption_only_percent_as_fraction", 5, ("rejected",), "missed_review"),
    ("glued_footnote_digit", 6, ("rejected",), "missed_review"),
    ("val_claimed_as_test", 7, ("rejected",), "missed_review"),
    ("merged_header_wrong_parent_metric", 7, ("rejected",), "missed_review"),
    ("wrong_model_grounding", 0, ("rejected",), "missed_review"),
    ("partial_table_omission", 0, ("unsure", "rejected"), "missed_review"),
    ("wrong_span_offsets", 0, ("rejected",), "span_check"),
    ("upstream_rows_shifted", 1, ("rejected",), "upstream_parse"),
    ("upstream_columns_swapped", 0, ("rejected",), "upstream_parse"),
)


def _parent_model_id_for_config(cfg: dict[str, Any]) -> str:
    reported = str((cfg.get("attributes") or {}).get("reported_name") or cfg.get("name") or "").lower()
    if "linearkmer" in reported:
        return "model-linearkmer-fixture"
    return "model-synthdna-fixture"


def prepare_grounded_fixture(work_dir: Path, *, extended: bool = False) -> dict[str, Any]:
    """Ingest the XML fixture paper, promote its tables, and ground each configuration to its own model."""
    cache_dir = work_dir / "cache"
    ing_dir = work_dir / "ingest"
    prom_dir = work_dir / "promoted"
    store_root = work_dir / "store"
    (store_root / "data/entities").mkdir(parents=True, exist_ok=True)
    (store_root / "data/evidence/results").mkdir(parents=True, exist_ok=True)
    (store_root / "data/provenance/records").mkdir(parents=True, exist_ok=True)
    (store_root / "data/archive/objects").mkdir(parents=True, exist_ok=True)
    (store_root / "data/omics/layers").mkdir(parents=True, exist_ok=True)
    for folder_name in ("vocab", "ontology"):
        src_dir = ROOT / "data" / folder_name
        dst_dir = store_root / "data" / folder_name
        if src_dir.exists() and not dst_dir.exists():
            os.symlink(src_dir, dst_dir)

    raw_xml = (ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_text(encoding="utf-8")
    if extended:
        marker = "</table-wrap>"
        last = raw_xml.rfind(marker) + len(marker)
        raw_xml = raw_xml[:last] + EXTRA_TABLES_XML + raw_xml[last:]

    fixture_dest = store_root / "kb/tests/fixtures/ingest_paper/paper.xml"
    fixture_dest.parent.mkdir(parents=True, exist_ok=True)
    fixture_dest.write_text(raw_xml, encoding="utf-8")

    old_cache = os.environ.get("ARCHIVE_CACHE")
    os.environ["ARCHIVE_CACHE"] = str(cache_dir)
    try:
        ingest.ingest(
            target=str(fixture_dest),
            root=store_root,
            out_dir=ing_dir,
            date_str="2026-12-03",
        )
        ingest_receipt = json.loads((ing_dir / "ingest.json").read_text(encoding="utf-8"))
        source_id = ingest_receipt["sources"][0]["source_id"]
        art_sha = ingest_receipt["sources"][0]["artifact_sha256"]
        promote.promote(
            ingest_dir=ing_dir,
            out_dir=prom_dir,
            root=store_root,
            use_label_stage=False,
            run_audit=False,
        )
    finally:
        if old_cache is None:
            os.environ.pop("ARCHIVE_CACHE", None)
        else:
            os.environ["ARCHIVE_CACHE"] = old_cache

    batch = [json.loads(line) for line in (prom_dir / "batch.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    parent_models = [
        {
            "id": "model-synthdna-fixture",
            "kind": "model",
            "name": "SynthDNA",
            "description": "Fixture parent model for SynthDNA configurations.",
            "status": "source_checked",
            "facets": {"areas": ["dna-genomes"], "contexts": ["research"]},
            "source_ids": [source_id],
            "links": [],
            "attributes": {"depth_tier": 1, "entity_level": "family"},
        },
        {
            "id": "model-linearkmer-fixture",
            "kind": "model",
            "name": "LinearKmer",
            "description": "Fixture parent model for LinearKmer baseline configuration.",
            "status": "source_checked",
            "facets": {"areas": ["dna-genomes"], "contexts": ["research"]},
            "source_ids": [source_id],
            "links": [],
            "attributes": {"depth_tier": 1, "entity_level": "family"},
        },
    ]
    (store_root / "data/entities/models.jsonl").write_text(
        "".join(json.dumps(m) + "\n" for m in parent_models),
        encoding="utf-8",
    )

    store_cache = store_root / "data/archive/cache" / art_sha[:2]
    store_cache.mkdir(parents=True, exist_ok=True)
    cache_src = cache_dir / art_sha[:2] / f"{art_sha}.gz"
    if cache_src.is_file():
        (store_cache / f"{art_sha}.gz").write_bytes(cache_src.read_bytes())
    else:
        (store_cache / f"{art_sha}.gz").write_bytes(gzip.compress(raw_xml.encode("utf-8")))

    grounded_batch: list[dict[str, Any]] = []
    for rec in batch:
        rec_copy = copy.deepcopy(rec)
        if rec_copy.get("kind") == "configuration":
            rec_copy["links"] = [{"relation": "configuration_of", "target_id": _parent_model_id_for_config(rec_copy)}]
        grounded_batch.append(rec_copy)

    grounded_prom = work_dir / "grounded_promoted"
    grounded_prom.mkdir(parents=True, exist_ok=True)
    (grounded_prom / "batch.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in grounded_batch),
        encoding="utf-8",
    )
    if (prom_dir / "promote.json").is_file():
        (grounded_prom / "promote.json").write_text((prom_dir / "promote.json").read_text(encoding="utf-8"), encoding="utf-8")

    return {
        "ingest_dir": ing_dir,
        "promoted_dir": grounded_prom,
        "ungrounded_dir": prom_dir,
        "store_root": store_root,
        "batch": grounded_batch,
        "raw_xml": raw_xml,
        "source_id": source_id,
        "artifact_sha256": art_sha,
    }


def _find_layer_span(layer_info: verify.TextLayerInfo, exact: str, context_hint: str = "") -> dict[str, Any]:
    start = -1
    if context_hint:
        anchor = layer_info.text.find(context_hint)
        if anchor >= 0:
            start = layer_info.text.find(exact, anchor)
    if start < 0:
        start = layer_info.text.find(exact)
    if start < 0:
        raise ValueError(f"Could not find {exact!r} in independent layer")
    end = start + len(exact)
    byte_start = len(layer_info.text[:start].encode("utf-8"))
    byte_end = byte_start + len(exact.encode("utf-8"))
    return {
        "exact": exact,
        "layer_sha256": layer_info.sha256,
        "start": start,
        "end": end,
        "byte_start": byte_start,
        "byte_end": byte_end,
    }


def _add_table_claim(
    batch: list[dict[str, Any]],
    layer_info: verify.TextLayerInfo,
    *,
    tag: str,
    label: str,
    idx: int,
    row: str,
    col: str,
    col_header: list[str] | None = None,
    printed: str,
    numeric: str,
    metric: str,
    unit: str,
    direction: str,
    split: str = "",
    metric_qualifier: str = "",
    span_exact: str | None = None,
    span_hint: str = "",
    prot_text: str | None = None,
    ds_name: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    base_res = next(r for r in batch if r["kind"] == "result" and "Table 1" in r["attributes"]["source_locator"])
    base_eval = next(r for r in batch if r["kind"] == "evaluation" and r["id"] == base_res["links"][0]["target_id"])
    prot_id = next(l["target_id"] for l in base_eval["links"] if l["relation"] == "assessment")
    ds_id = next(l["target_id"] for l in base_eval["links"] if l["relation"] == "data")
    cfg_id = next(l["target_id"] for l in base_eval["links"] if l["relation"] == "system")
    base_prot = next(r for r in batch if r["id"] == prot_id)
    base_ds = next(r for r in batch if r["id"] == ds_id)
    cfg = next(r for r in batch if r["id"] == cfg_id)

    prot = copy.deepcopy(base_prot)
    prot["id"] = f"protocol-case-{tag}"
    prot["name"] = f"{label}: {prot_text or 'benchmark evaluation'}"
    prot["attributes"]["protocol"] = prot_text or "SynthDNA-Base evaluation."
    prot["attributes"]["source_locator"] = label
    prot["attributes"]["pipeline_table"] = {
        "created_from": "single_table",
        "matched_to_shared_task": False,
        "source_id": base_prot["source_ids"][0],
        "table_index": idx,
        "table_label": label,
    }

    ds = copy.deepcopy(base_ds)
    ds["id"] = f"dataset-subset-case-{tag}"
    ds["name"] = ds_name or label
    ds["attributes"]["source_locator"] = label

    ev = copy.deepcopy(base_eval)
    ev["id"] = f"evaluation-case-{tag}"
    ev["links"] = [
        {"relation": "assessment", "target_id": prot["id"]},
        {"relation": "data", "target_id": ds["id"]},
        {"relation": "system", "target_id": cfg["id"]},
    ]
    if split:
        ev["attributes"].setdefault("comparison", {})["split"] = split
    else:
        ev["attributes"].setdefault("comparison", {}).pop("split", None)
    ev["attributes"]["source_locator"] = label

    res = copy.deepcopy(base_res)
    res["id"] = f"result-case-{tag}"
    res["links"] = [{"relation": "evaluation", "target_id": ev["id"]}]
    attrs = res["attributes"]
    attrs.pop("candidate_id", None)
    attrs.update({
        "printed_value": printed,
        "numeric_value": numeric,
        "metric": metric,
        "unit": unit,
        "metric_direction": direction,
        "source_locator": f"{label}, row '{row}', column '{col}'",
        "span": _find_layer_span(layer_info, span_exact if span_exact is not None else printed, context_hint=span_hint or label),
    })
    if metric_qualifier:
        attrs["metric_qualifier"] = metric_qualifier
    return [cfg, prot, ds, ev, res], res["id"]


def seed_error_into_batch(batch: list[dict[str, Any]], error_type: str) -> list[dict[str, Any]]:
    """Return a copy of `batch` seeded with one specific attachment or value error."""
    mutated = copy.deepcopy(batch)
    results = [r for r in mutated if r.get("kind") == "result"]
    evals = {r["id"]: r for r in mutated if r.get("kind") == "evaluation"}
    by_id = {r["id"]: r for r in mutated}
    if not results:
        raise ValueError("Cannot seed errors into a batch with no result records")

    if error_type == "swap_columns":
        pearson_pair = [r for r in results if (r.get("attributes") or {}).get("metric") == "pearson-correlation"]
        r_a, r_b = pearson_pair[0], pearson_pair[1]
        for field in ("printed_value", "numeric_value", "uncertainty", "span", "candidate_id"):
            va = copy.deepcopy(r_a["attributes"].get(field))
            vb = copy.deepcopy(r_b["attributes"].get(field))
            if vb is None:
                r_a["attributes"].pop(field, None)
            else:
                r_a["attributes"][field] = vb
            if va is None:
                r_b["attributes"].pop(field, None)
            else:
                r_b["attributes"][field] = va
        return mutated

    if error_type == "shift_rows_down":
        by_eval: dict[str, list[dict[str, Any]]] = {}
        for r in results:
            if "Table 2" not in (r.get("attributes") or {}).get("source_locator", ""):
                continue
            eid = next((l["target_id"] for l in r.get("links", []) if l.get("relation") == "evaluation"), "")
            by_eval.setdefault(eid, []).append(r)
        for grp in by_eval.values():
            if len(grp) < 2:
                continue
            snap = [
                {k: copy.deepcopy(r["attributes"].get(k)) for k in ("printed_value", "numeric_value", "uncertainty", "span", "candidate_id")}
                for r in grp
            ]
            for idx, rec in enumerate(grp):
                donor = snap[(idx - 1) % len(grp)]
                for k, val in donor.items():
                    if val is None:
                        rec["attributes"].pop(k, None)
                    else:
                        rec["attributes"][k] = val
        return mutated

    t1_res = next(r for r in results if "Table 1" in r["attributes"]["source_locator"] and r["attributes"]["metric"] == "auroc")
    t1_eval = evals[next(l["target_id"] for l in t1_res["links"] if l["relation"] == "evaluation")]

    if error_type == "relabel_metric":
        t1_res["attributes"]["metric"] = "spearman-correlation"
        return mutated

    if error_type == "change_unit":
        t1_res["attributes"]["unit"] = "percent"
        return mutated

    if error_type == "wrong_split":
        t1_eval.setdefault("attributes", {}).setdefault("comparison", {})["split"] = "validation"
        return mutated

    if error_type == "alter_digit":
        p_val = str(t1_res["attributes"].get("printed_value") or "")
        n_val = str(t1_res["attributes"].get("numeric_value") or "")
        def bump_last_digit(txt: str) -> str:
            m = re.search(r"(\d)(?=\D*$)", txt)
            d = "0" if m and m.group(1) == "9" else (str(int(m.group(1)) + 1) if m else "1")
            return (txt[:m.start()] + d + txt[m.end():]) if m else (txt + "1")
        new_num = bump_last_digit(n_val)
        t1_res["attributes"]["numeric_value"] = new_num
        t1_res["attributes"]["printed_value"] = p_val.replace(n_val, new_num, 1) if n_val in p_val else bump_last_digit(p_val)
        return mutated

    if error_type == "wrong_dataset_subset_link":
        t2_ds = next(r["id"] for r in mutated if r["kind"] == "dataset_subset" and "Table 2" in r["attributes"].get("source_locator", ""))
        for lnk in t1_eval["links"]:
            if lnk["relation"] == "data":
                lnk["target_id"] = t2_ds
        return mutated

    if error_type == "wrong_protocol_text":
        t1_prot_id = next(l["target_id"] for l in t1_eval["links"] if l["relation"] == "assessment")
        by_id[t1_prot_id]["attributes"]["protocol"] = "Regression on promoter activity (wrong task)"
        return mutated

    if error_type == "split_echoed_in_condition":
        t1_prot_id = next(l["target_id"] for l in t1_eval["links"] if l["relation"] == "assessment")
        by_id[t1_prot_id]["attributes"]["pipeline_table"]["condition"] = "validation set"
        t1_eval.setdefault("attributes", {}).setdefault("comparison", {})["split"] = "validation"
        return mutated

    if error_type == "wrong_model_grounding":
        lk_cfg = next(
            r for r in mutated
            if r["kind"] == "configuration" and "linearkmer" in str((r.get("attributes") or {}).get("reported_name") or "").lower()
        )
        lk_cfg["links"] = [{"relation": "configuration_of", "target_id": "model-synthdna-fixture"}]
        return mutated

    if error_type == "partial_table_omission":
        return [
            r for r in mutated
            if not (r["kind"] == "result" and "Table 1" in r["attributes"]["source_locator"] and r["id"] != t1_res["id"])
        ]

    if error_type == "wrong_span_offsets":
        sp = t1_res["attributes"]["span"]
        sp["start"] = 0
        sp["end"] = len(sp["exact"])
        sp["byte_start"] = 0
        sp["byte_end"] = len(sp["exact"].encode("utf-8"))
        return mutated

    raise ValueError(f"Unknown seeded error type: {error_type}")


def _build_case_inputs(prep: dict[str, Any], ext_prep: dict[str, Any], case_name: str, work: Path, idx: int) -> tuple[Path, Path, Path, Path | None]:
    """Return `(ingest_dir, promoted_dir, store_root, promote_json_or_none)` for one catch-rate case."""
    case_dir = work / f"case_{idx}_{case_name}"
    case_prom = case_dir / "promoted"
    case_prom.mkdir(parents=True, exist_ok=True)
    ing_dir: Path = prep["ingest_dir"]
    store_root: Path = prep["store_root"]
    base_batch: list[dict[str, Any]] = prep["batch"]

    if case_name in {
        "swap_columns", "shift_rows_down", "relabel_metric", "change_unit",
        "wrong_split", "alter_digit", "wrong_dataset_subset_link",
        "wrong_protocol_text", "split_echoed_in_condition",
        "wrong_model_grounding", "partial_table_omission", "wrong_span_offsets",
    }:
        mutated = seed_error_into_batch(base_batch, case_name)
        (case_prom / "batch.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in mutated), encoding="utf-8")
        if (prep["promoted_dir"] / "promote.json").is_file():
            (case_prom / "promote.json").write_text((prep["promoted_dir"] / "promote.json").read_text(encoding="utf-8"), encoding="utf-8")
        return ing_dir, case_prom, store_root, case_dir / "verdicts"

    if case_name in {"upstream_rows_shifted", "upstream_columns_swapped"}:
        # Corrupt the extractor's candidates.jsonl copy BEFORE promotion.
        corrupt_ing = case_dir / "corrupt_ingest"
        corrupt_ing.mkdir(parents=True, exist_ok=True)
        (corrupt_ing / "ingest.json").write_text((ing_dir / "ingest.json").read_text(encoding="utf-8"), encoding="utf-8")
        cands = [json.loads(l) for l in (ing_dir / "candidates.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        if case_name == "upstream_rows_shifted":
            t2_cands = [c for c in cands if (c.get("anchor") or {}).get("index") == 1]
            # Shift row_label one metric row down cyclically across Table 2 candidates.
            row_names = ["Spearman", "Pearson", "RMSE"]
            for c in t2_cands:
                cur = c.get("row_label", "")
                if cur in row_names:
                    nxt = row_names[(row_names.index(cur) + 1) % len(row_names)]
                    c["row_label"] = nxt
                    c["source_locator"] = c["source_locator"].replace(f"row '{cur}'", f"row '{nxt}'")
        else:
            # Swap column_header AUROC <-> AUPRC in Table 1 candidates.
            for c in cands:
                if (c.get("anchor") or {}).get("index") != 0:
                    continue
                col_h = c.get("column_header") or []
                if col_h == ["AUROC"]:
                    c["column_header"] = ["AUPRC"]
                    c["source_locator"] = c["source_locator"].replace("column 'AUROC'", "column 'AUPRC'")
                elif col_h == ["AUPRC"]:
                    c["column_header"] = ["AUROC"]
                    c["source_locator"] = c["source_locator"].replace("column 'AUPRC'", "column 'AUROC'")
        (corrupt_ing / "candidates.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cands), encoding="utf-8")
        promote.promote(ingest_dir=corrupt_ing, out_dir=case_prom, root=store_root, use_label_stage=False, run_audit=False)
        re_batch = [json.loads(l) for l in (case_prom / "batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        for rec in re_batch:
            if rec.get("kind") == "configuration":
                rec["links"] = [{"relation": "configuration_of", "target_id": _parent_model_id_for_config(rec)}]
        (case_prom / "batch.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in re_batch), encoding="utf-8")
        return corrupt_ing, case_prom, store_root, case_dir / "verdicts"

    # Extended Table 4..8 single-defect cases with independent layer spans computed on the extended XML.
    layer_info = verify.compute_independent_text_layer(ext_prep["raw_xml"].encode("utf-8"), "application/xml")
    ext_base = ext_prep["batch"]
    specs = {
        "metric_unrecognised_score": dict(
            label="Table 4", idx=3, row="SynthDNA-Base", col="Score", printed="0.812", numeric="0.812",
            metric="auroc", unit="unitless", direction="higher", prot_text="Scores on enhancer task", ds_name="Enhancer task", span_hint="Table 4",
        ),
        "section_rows_wrong_split": dict(
            label="Table 5", idx=4, row="SynthDNA-Base", col="AUROC", printed="0.951", numeric="0.951",
            metric="auroc", unit="unitless", direction="higher", split="test", prot_text="AUROC on validation set", ds_name="Test and validation sets", span_hint="Validation set",
        ),
        "section_rows_ignored": dict(
            label="Table 5", idx=4, row="SynthDNA-Base", col="AUROC", printed="0.905", numeric="0.905",
            metric="auroc", unit="unitless", direction="higher", split="", prot_text="AUROC on the test and validation sets", ds_name="AUROC on the test and validation sets", span_hint="Test set",
        ),
        "caption_only_percent_as_fraction": dict(
            label="Table 6", idx=5, row="SynthDNA-Base", col="Accuracy", printed="86.4", numeric="86.4",
            metric="accuracy", unit="fraction", direction="higher", prot_text="Accuracy on held-out enhancers", ds_name="Held-out enhancers", span_hint="Table 6",
        ),
        "glued_footnote_digit": dict(
            label="Table 7", idx=6, row="SynthDNA-Base", col="AUROC", printed="0.9121", numeric="0.9121",
            metric="auroc", unit="unitless", direction="higher", span_exact="0.912", prot_text="AUROC on held-out enhancers", ds_name="Held-out enhancers", span_hint="Table 7",
        ),
        "val_claimed_as_test": dict(
            label="Table 8", idx=7, row="SynthDNA-Base", col="Val", col_header=["AUROC", "Val"], printed="0.702", numeric="0.702",
            metric="auroc", unit="unitless", direction="higher", split="test", prot_text="Held-out performance", ds_name="Held-out performance", span_hint="Table 8",
        ),
        "merged_header_wrong_parent_metric": dict(
            label="Table 8", idx=7, row="SynthDNA-Base", col="Val", col_header=["AUPRC", "Val"], printed="0.704", numeric="0.704",
            metric="auroc", unit="unitless", direction="higher", split="validation", prot_text="Held-out performance", ds_name="Held-out performance", span_hint="Table 8",
        ),
    }
    kw = specs[case_name]
    case_records, _ = _add_table_claim(ext_base, layer_info, tag=case_name, **kw)
    (case_prom / "batch.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in case_records), encoding="utf-8")
    return ext_prep["ingest_dir"], case_prom, ext_prep["store_root"], case_dir / "verdicts"


def confirmed_replies_for_batch(batch: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a recorded all-confirmed model reply map strictly for isolated unit-test refusal checks."""
    return {
        "*": {
            "outcomes": [
                {
                    "result_id": r["id"],
                    "verdict": "confirmed",
                    "reason": "",
                    "mismatched_fields": [],
                }
                for r in batch
                if r.get("kind") == "result"
            ]
        }
    }


def measure_catch_rate(
    *,
    mode: str = "live",
    model_id: str = verify.DEFAULT_MODEL,
    model_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run expanded seeded + reviewer missed + upstream parse error suite and report caught/missed per case."""
    if mode == "live" and model_fn is None and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        raise RuntimeError("ANTHROPIC_API_KEY is required for live catch-rate measurement.")

    with tempfile.TemporaryDirectory(prefix="catch-rate-") as tmp_str:
        work = Path(tmp_str)
        prep = prepare_grounded_fixture(work / "base", extended=False)
        ext_prep = prepare_grounded_fixture(work / "ext", extended=True)

        report_rows: list[dict[str, Any]] = []
        for idx, (case_name, target_idx, expected_verdicts, category) in enumerate(CATCH_RATE_SPECS):
            ing_dir, case_prom, store_root, case_verdicts = _build_case_inputs(prep, ext_prep, case_name, work, idx)
            out_dir = work / f"out_{idx}_{case_name}"
            replies = None
            if mode == "recorded":
                case_batch = [json.loads(l) for l in (case_prom / "batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
                replies = confirmed_replies_for_batch(case_batch)

            summary = verify.verify_batch(
                ing_dir,
                case_prom,
                root=store_root,
                verdict_dir=case_verdicts,
                out_dir=out_dir,
                replies_map=replies,
                model_id=model_id,
                allow_live_model=(mode == "live"),
                date_str="2026-12-03",
                model_fn=model_fn,
            )
            target_tbl = next((t for t in summary["tables"] if t["table_index"] == target_idx and t["promoted_cells"] > 0), None)
            if target_tbl is None:
                promoted_tables = [t for t in summary["tables"] if t["promoted_cells"] > 0]
                target_tbl = promoted_tables[0] if promoted_tables else None
            tbl_verdict = str(target_tbl["verdict"]) if target_tbl else "unsure"
            outcomes = (target_tbl or {}).get("outcomes") or []

            det_verdicts = [(o.get("deterministic") or {}).get("verdict", "unsure") for o in outcomes]
            any_ungrounded = any((o.get("grounding") or {}).get("grounded") is False for o in outcomes)
            any_unexplained_omission = any(
                u.get("outcome") == "not_promoted" for u in ((target_tbl or {}).get("unpromoted_candidates") or [])
            )
            if expected_verdicts == ("rejected",):
                det_caught = any(v == "contradicted" for v in det_verdicts) or any_ungrounded
                det_verdict = "rejected" if det_caught else "missed"
            else:
                # For missing-evidence / partial-table cases requiring 'unsure', deterministic reader itself
                # (or whole-table omission / grounding) must decline to confirm without leaning on model 'unsure'.
                det_caught = any(v in {"contradicted", "unsure"} for v in det_verdicts) or any_ungrounded or any_unexplained_omission
                det_verdict = "contradicted" if any(v == "contradicted" for v in det_verdicts) else (
                    "unsure" if det_caught else "confirmed"
                )

            model_verdicts = [(o.get("model") or {}).get("verdict", "unsure") for o in outcomes]
            if mode == "live":
                if expected_verdicts == ("rejected",):
                    model_caught: bool | None = any(v == "contradicted" for v in model_verdicts)
                else:
                    model_caught = any(v in {"contradicted", "unsure"} for v in model_verdicts)
            else:
                model_caught = None

            det_only_reasons = [
                r
                for o in outcomes
                for r in ((o.get("deterministic") or {}).get("reasons") or []) + (
                    [(o.get("grounding") or {}).get("reason")] if not (o.get("grounding") or {}).get("grounded") else []
                )
                if r
            ]
            if not det_only_reasons and any_unexplained_omission:
                det_only_reasons = [
                    f"unpromoted candidate without exclusion: {u.get('row_label')} {u.get('column_header')}={u.get('printed_value')}"
                    for u in ((target_tbl or {}).get("unpromoted_candidates") or [])
                    if u.get("outcome") == "not_promoted"
                ]
            all_reasons = list(dict.fromkeys(
                det_only_reasons + [r for o in outcomes for r in (o.get("reasons") or []) if r != "no model reader response available"]
            ))
            verifier_caught = (tbl_verdict in expected_verdicts) if mode != "det-only" else det_caught
            report_rows.append({
                "error_type": case_name,
                "category": category,
                "target_table_index": target_idx,
                "expected": list(expected_verdicts),
                "det_verdict": det_verdict,
                "verdict": tbl_verdict,
                "verifier_caught": verifier_caught,
                "deterministic_caught": det_caught,
                "model_caught": model_caught,
                "reasons": all_reasons[:5],
            })

    total = len(report_rows)
    return {
        "mode": mode,
        "model_id": model_id if mode == "live" else ("deterministic-only" if mode == "det-only" else "recorded-confirmed"),
        "model_catch_rate_measured": mode == "live",
        "total_seeded": total,
        "verifier_caught": sum(1 for row in report_rows if row["verifier_caught"]),
        "verifier_missed": sum(1 for row in report_rows if not row["verifier_caught"]),
        "deterministic_caught": sum(1 for row in report_rows if row["deterministic_caught"]),
        "deterministic_missed": sum(1 for row in report_rows if not row["deterministic_caught"]),
        "model_caught": sum(1 for row in report_rows if row["model_caught"]) if mode == "live" else None,
        "model_missed": sum(1 for row in report_rows if not row["model_caught"]) if mode == "live" else None,
        "cases": report_rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure verifier catch rate over seeded, reviewer-missed, and upstream-parse error cases.")
    parser.add_argument("--mode", choices=("live", "det-only", "recorded"), default="live", help="live uses ANTHROPIC_API_KEY; det-only runs deterministic reader alone")
    parser.add_argument("--model", default=verify.DEFAULT_MODEL, help="Model ID for live verification")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout")
    args = parser.parse_args(argv)

    try:
        result = measure_catch_rate(mode=args.mode, model_id=args.model)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            f"mode={result['mode']} model={result['model_id']} "
            f"det={result['deterministic_caught']}/{result['total_seeded']} "
            f"verifier={result['verifier_caught']}/{result['total_seeded']} "
            f"model={result['model_caught']}/{result['total_seeded']}"
        )
        for case in result["cases"]:
            print(
                f"  {case['error_type']:34s} [{case['category']:14s}] "
                f"verdict={case['verdict']:8s} det={case['deterministic_caught']} model={case['model_caught']}"
            )
    return 0 if result["verifier_missed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
