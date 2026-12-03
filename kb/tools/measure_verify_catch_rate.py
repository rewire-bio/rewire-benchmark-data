"""Seed synthetic attachment errors into a promoted batch and measure catch rate.

In CI (`test_verify.py`), this module's error seeders run with a recorded
confirmed model response, which checks deterministic and end-to-end rejection
without an API key (leaving the live model reader's own catch rate unmeasured).

Run directly with `ANTHROPIC_API_KEY` set to measure the live model reader's
catch rate independently and combined with the deterministic reader:

    python3 kb/tools/measure_verify_catch_rate.py --json
"""

from __future__ import annotations

import argparse
import copy
import gzip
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


ERROR_TYPES = (
    "swap_columns",
    "shift_rows_down",
    "relabel_metric",
    "change_unit",
    "wrong_split",
    "alter_digit",
)


def prepare_grounded_fixture(work_dir: Path) -> dict[str, Any]:
    """Ingest the XML fixture paper, promote Table 2, and ground its configurations."""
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

    fixture_dest = store_root / "kb/tests/fixtures/ingest_paper/paper.xml"
    fixture_dest.parent.mkdir(parents=True, exist_ok=True)
    fixture_dest.write_bytes((ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes())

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
    # Add a grounded parent model inside work_dir store files.
    parent_model = {
        "id": "model-synthdna-fixture",
        "kind": "model",
        "name": "SynthDNA",
        "description": "Fixture parent model for grounding.",
        "status": "source_checked",
        "facets": {"areas": ["dna-genomes"], "contexts": ["research"]},
        "source_ids": [source_id],
        "links": [],
        "attributes": {"depth_tier": 1, "entity_level": "family"},
    }
    (store_root / "data/entities/models.jsonl").write_text(json.dumps(parent_model) + "\n", encoding="utf-8")

    # Link fixture configurations to the parent model and persist raw XML in archive cache.
    store_cache = store_root / "data/archive/cache" / art_sha[:2]
    store_cache.mkdir(parents=True, exist_ok=True)
    cache_src = cache_dir / art_sha[:2] / f"{art_sha}.gz"
    if cache_src.is_file():
        (store_cache / f"{art_sha}.gz").write_bytes(cache_src.read_bytes())
    else:
        raw_fixture = (ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes()
        (store_cache / f"{art_sha}.gz").write_bytes(gzip.compress(raw_fixture))

    grounded_batch: list[dict[str, Any]] = []
    for rec in batch:
        rec_copy = copy.deepcopy(rec)
        if rec_copy.get("kind") == "configuration":
            rec_copy["links"] = [{"relation": "configuration_of", "target_id": parent_model["id"]}]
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
    }


def seed_error_into_batch(batch: list[dict[str, Any]], error_type: str) -> list[dict[str, Any]]:
    """Return a copy of `batch` seeded with one specific attachment or value error."""
    mutated = copy.deepcopy(batch)
    results = [r for r in mutated if r.get("kind") == "result"]
    evals = {r["id"]: r for r in mutated if r.get("kind") == "evaluation"}
    configs = {r["id"]: r for r in mutated if r.get("kind") == "configuration"}
    if not results:
        raise ValueError("Cannot seed errors into a batch with no result records")

    if error_type == "swap_columns":
        # Swap values and locators between distinct system columns on the first metric row.
        ev_to_sys = {
            eid: next((l["target_id"] for l in ev.get("links", []) if l.get("relation") == "system"), "")
            for eid, ev in evals.items()
        }
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in results:
            metric = str((r.get("attributes") or {}).get("metric") or "")
            groups.setdefault(metric, []).append(r)
        pair = next((grp for grp in groups.values() if len(grp) >= 2), None)
        if pair is None or len(ev_to_sys) < 2:
            raise ValueError("Need at least two columns to swap")
        r_a, r_b = pair[0], pair[1]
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
        # Within each column, shift result values down by one row cyclically.
        by_eval: dict[str, list[dict[str, Any]]] = {}
        for r in results:
            eid = next((l["target_id"] for l in r.get("links", []) if l.get("relation") == "evaluation"), "")
            by_eval.setdefault(eid, []).append(r)
        shifted_any = False
        for grp in by_eval.values():
            if len(grp) < 2:
                continue
            shifted_any = True
            snap = [
                {
                    k: copy.deepcopy(r["attributes"].get(k))
                    for k in ("printed_value", "numeric_value", "uncertainty", "span", "candidate_id")
                }
                for r in grp
            ]
            for idx, rec in enumerate(grp):
                donor = snap[(idx - 1) % len(grp)]
                for k, val in donor.items():
                    if val is None:
                        rec["attributes"].pop(k, None)
                    else:
                        rec["attributes"][k] = val
        if not shifted_any:
            raise ValueError("Need at least two rows in a column to shift rows")
        return mutated

    if error_type == "relabel_metric":
        target = results[0]
        cur_metric = str(target["attributes"].get("metric") or "")
        replacement = "spearman-correlation" if cur_metric != "spearman-correlation" else "auroc"
        target["attributes"]["metric"] = replacement
        return mutated

    if error_type == "change_unit":
        target = results[0]
        cur_unit = str(target["attributes"].get("unit") or "")
        target["attributes"]["unit"] = "percent" if cur_unit != "percent" else "kilocalorie-per-mole"
        return mutated

    if error_type == "wrong_split":
        target = results[0]
        eid = next((l["target_id"] for l in target.get("links", []) if l.get("relation") == "evaluation"), "")
        ev = evals[eid]
        comp = ev.setdefault("attributes", {}).setdefault("comparison", {})
        cur_split = str(comp.get("split") or "").lower()
        comp["split"] = "train" if "validation" in cur_split else "validation"
        return mutated

    if error_type == "alter_digit":
        target = results[0]
        p_val = str(target["attributes"].get("printed_value") or "")
        n_val = str(target["attributes"].get("numeric_value") or "")
        def bump_last_digit(txt: str) -> str:
            m = re.search(r"(\d)(?=\D*$)", txt)
            if not m:
                m = re.search(r"(\d)", txt)
            if not m:
                return txt + "1"
            d = "0" if m.group(1) == "9" else str(int(m.group(1)) + 1)
            return txt[:m.start()] + d + txt[m.end():]
        # Bump leading token's last digit so both printed_value leading number and numeric_value change consistently.
        new_num = bump_last_digit(n_val)
        new_printed = p_val.replace(n_val, new_num, 1) if n_val and n_val in p_val else bump_last_digit(p_val)
        target["attributes"]["numeric_value"] = new_num
        target["attributes"]["printed_value"] = new_printed
        return mutated

    raise ValueError(f"Unknown seeded error type: {error_type}")


def confirmed_replies_for_batch(batch: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a recorded all-confirmed model reply keyed by `*` for fixture CI tests."""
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
    replies_factory: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run all 6 seeded error types on the grounded fixture and report caught/missed."""
    if mode == "live" and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        raise RuntimeError("ANTHROPIC_API_KEY is required for live catch-rate measurement.")

    with tempfile.TemporaryDirectory(prefix="catch-rate-") as tmp_str:
        work = Path(tmp_str)
        prep = prepare_grounded_fixture(work)
        ing_dir: Path = prep["ingest_dir"]
        store_root: Path = prep["store_root"]
        base_batch: list[dict[str, Any]] = prep["batch"]

        report_rows: list[dict[str, Any]] = []
        for idx, err_type in enumerate(ERROR_TYPES):
            mutated = seed_error_into_batch(base_batch, err_type)
            case_dir = work / f"case_{idx}_{err_type}"
            case_prom = case_dir / "promoted"
            case_verdicts = case_dir / "verdicts"
            case_prom.mkdir(parents=True, exist_ok=True)
            (case_prom / "batch.jsonl").write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in mutated),
                encoding="utf-8",
            )
            if (prep["promoted_dir"] / "promote.json").is_file():
                (case_prom / "promote.json").write_text(
                    (prep["promoted_dir"] / "promote.json").read_text(encoding="utf-8"),
                    encoding="utf-8",
                )

            replies_map = confirmed_replies_for_batch(mutated) if mode == "recorded" else (
                replies_factory(mutated) if replies_factory else None
            )
            summary = verify.verify_batch(
                ing_dir,
                case_prom,
                root=store_root,
                verdict_dir=case_verdicts,
                out_dir=case_dir,
                replies_map=replies_map,
                model_id=model_id,
                allow_live_model=(mode == "live"),
                date_str="2026-12-03",
            )
            promoted_tables = [t for t in summary["tables"] if t["promoted_cells"] > 0]
            any_rejected = any(t["verdict"] == "rejected" for t in promoted_tables)
            any_unsure = any(t["verdict"] == "unsure" for t in promoted_tables)
            verifier_verdict = "rejected" if any_rejected else ("unsure" if (any_unsure or not promoted_tables) else "cleared")
            det_rejected = any(
                (o.get("deterministic") or {}).get("verdict") == "contradicted"
                for t in promoted_tables
                for o in (t.get("outcomes") or [])
            )
            model_rejected = any(
                (o.get("model") or {}).get("verdict") == "contradicted"
                for t in promoted_tables
                for o in (t.get("outcomes") or [])
            )
            report_rows.append({
                "error_type": err_type,
                "verdict": verifier_verdict,
                "verifier_caught": verifier_verdict == "rejected",
                "deterministic_caught": det_rejected,
                "model_caught": model_rejected,
                "reasons": [r for t in promoted_tables for o in t["outcomes"] for r in o.get("reasons", [])],
            })

    total = len(report_rows)
    return {
        "mode": mode,
        "model_id": model_id if mode == "live" else "recorded-confirmed",
        "model_catch_rate_measured": mode == "live",
        "total_seeded": total,
        "verifier_caught": sum(1 for row in report_rows if row["verifier_caught"]),
        "verifier_missed": sum(1 for row in report_rows if not row["verifier_caught"]),
        "deterministic_caught": sum(1 for row in report_rows if row["deterministic_caught"]),
        "model_caught": sum(1 for row in report_rows if row["model_caught"]) if mode == "live" else None,
        "model_missed": sum(1 for row in report_rows if not row["model_caught"]) if mode == "live" else None,
        "cases": report_rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure verifier catch rate over 6 seeded table error types.")
    parser.add_argument("--mode", choices=("live", "recorded"), default="live", help="live uses ANTHROPIC_API_KEY; recorded replays confirmed reply")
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
        print(f"mode={result['mode']} model={result['model_id']} verifier_caught={result['verifier_caught']}/{result['total_seeded']}")
        for case in result["cases"]:
            print(
                f"  {case['error_type']:16s} verdict={case['verdict']:8s} "
                f"det={case['deterministic_caught']} model={case['model_caught']}"
            )
    return 0 if result["verifier_missed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
