"""Gold-set builders for Stage 4 (grounding) and Stage 5 (known findings)."""
from __future__ import annotations

import ast
import collections
import json
from pathlib import Path
import re
import subprocess
from typing import Any

from common import CATALOGUE_ROOT_KINDS, REPO_ROOT, StoreSnapshot, load_archive_index

PRE_PR554_COMMIT = "e8832746^"
PARENT_RELS = ("configuration_of", "variant_of", "alias_of", "family")
DIRECT_PARENT_RELS = ("configuration_of", "variant_of")
TABLE_NORMALISERS = ("jats-table-grid@1", "html-table-grid@1", "ooxml-sheet-tsv@1")

ALAVI_SOURCES = [
    ("rna-splicing-20261011-alavi2026-source-article", "Alavi 2026 v1 article PDF"),
    ("rna-splicing-20261011-alavi2026-source-supplementary-tables", "Alavi 2026 v1 supplementary"),
    ("rna-splicing-20261101-alavi2026-v2-source-supplementary-tables", "Alavi 2026 v2 supplementary"),
]

BERGQUIST_SOURCES = [
    ("vep-uc-20261014-source-bergquist2025", "Bergquist 2025 copy of Pejaver 2022 (PMC HTML)"),
    (
        "benchmark-pages-20261127-batch1-clingen-svi-calibration-of-computational-predictors-for-pp3-bp4-source-bergquist",
        "Bergquist 2025 copy of Pejaver 2022 (PMC XML)",
    ),
]

MASSSPECGYM_DESIGN_SOURCES = [
    "part2-massspecgym-arxiv-v1",
    "lit-otheromics-20261011-msgwild-source-liu2026",
    "msgwild-v2-20261202-source-bohde2025-diffms",
    "msgwild-v2-20261202-source-bohde2026-frigid-v3",
    "msgwild-v2-20261202-source-han2025-ms-bart",
    "msgwild-v2-20261202-source-liu2026-v2",
    "msgwild-v2-20261202-source-manjrekar2026-foam",
    "msgwild-v2-20261202-source-wang2025-madgen",
    "model-pages-20261127-batch9-jestr-source-paper",
    "model-pages-20261127-batch9-flare-source-paper",
    "model-pages-20261127-batch9-mvp-source-paper",
    "model-pages-20261127-batch9-molforge-source-msgwild",
]


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _derive_qc_checks_from_pipeline(pipeline_path: Path) -> set[str]:
    if not pipeline_path.is_file():
        return set()
    tree = ast.parse(pipeline_path.read_text(encoding="utf-8"), filename=str(pipeline_path))
    keys: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name != "run_paper_qc":
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Dict):
                continue
            kv: dict[str, str | None] = {}
            for k_node, v_node in zip(sub.keys, sub.values):
                k = _const_str(k_node)
                if k in ("rule", "severity"):
                    kv[k] = _const_str(v_node)
            if kv.get("rule") and kv.get("severity") in ("high", "medium"):
                keys.add(str(kv["rule"]))
    return keys


def _derive_discrepancy_checks(disc_path: Path) -> set[str]:
    if not disc_path.is_file():
        return set()
    tree = ast.parse(disc_path.read_text(encoding="utf-8"), filename=str(disc_path))
    keys: set[str] = set()
    for sub in ast.walk(tree):
        if not isinstance(sub, ast.Call):
            continue
        is_finding = (
            (isinstance(sub.func, ast.Name) and sub.func.id == "Finding")
            or (isinstance(sub.func, ast.Attribute) and sub.func.attr == "Finding")
        )
        if not is_finding:
            continue
        rule = _const_str(sub.args[0]) if sub.args else None
        if not rule:
            for kw in sub.keywords:
                if kw.arg == "rule":
                    rule = _const_str(kw.value)
                    break
        if rule:
            keys.update((rule, f"discrepancies:{rule}", "discrepancies"))
    return keys


def _derive_ts_check_keys(code_root: Path) -> set[str]:
    checks_dir = code_root / "scripts/omics/checks"
    if not checks_dir.is_dir():
        return set()
    stages_path = code_root / "kb/benchmark/stages.py"
    ts_files: list[Path] = []
    if stages_path.is_file():
        stages_src = stages_path.read_text(encoding="utf-8")
        # Follow the modules imported by _render_ts_checks_runner.
        runner_m = re.search(r"def _render_ts_checks_runner\b.*?(?=\ndef |\Z)", stages_src, re.DOTALL)
        snippet = runner_m.group(0) if runner_m else ""
        for mod in re.findall(r'checks_dir\s*/\s*"([A-Za-z0-9_]+)"', snippet):
            cand = checks_dir / f"{mod}.ts"
            if cand.is_file() and cand not in ts_files:
                ts_files.append(cand)
    if not ts_files:
        ts_files = sorted(checks_dir.glob("*.ts"))
    keys: set[str] = set()
    for tf in ts_files:
        text = tf.read_text(encoding="utf-8")
        id_m = re.search(r'\bid\s*:\s*"([^"]+)"', text)
        rules_m = re.search(r'\brules\s*:\s*\[([^\]]*)\]', text, re.DOTALL)
        if not id_m or not rules_m:
            continue
        chk_id = id_m.group(1)
        keys.add(chk_id)
        for rule in re.findall(r'"([^"]+)"', rules_m.group(1)):
            keys.add(rule)
            keys.add(f"{chk_id}:{rule}")
    return keys


def derive_implemented_check_keys(root: Path = REPO_ROOT) -> set[str]:
    """Derive the check keys the Stage 5 pipeline can actually emit from source code."""
    has_local_code = (
        (root / "kb/paper_pipeline.py").is_file()
        or (root / "kb/discrepancies.py").is_file()
        or (root / "scripts/omics/checks").is_dir()
    )
    code_root = root if has_local_code else REPO_ROOT
    keys: set[str] = set()
    keys.update(_derive_qc_checks_from_pipeline(code_root / "kb/paper_pipeline.py"))
    keys.update(_derive_discrepancy_checks(code_root / "kb/discrepancies.py"))
    keys.update(_derive_ts_check_keys(code_root))
    return keys


def _annotate_target_checks(row: dict[str, Any], implemented_checks: set[str]) -> dict[str, Any]:
    exp_checks = [str(x) for x in (row.get("expected_checks") or [])]
    impl_exp = [c for c in exp_checks if c in implemented_checks]
    miss_exp = [c for c in exp_checks if c not in implemented_checks]
    return {
        **row,
        "implemented_expected_checks": impl_exp,
        "missing_expected_checks": miss_exp,
        "has_implemented_check": bool(impl_exp) if exp_checks else True,
    }


def is_massspecgym_source(source_id: str) -> bool:
    low = source_id.lower()
    return (
        "massspecgym" in low
        or "msgwild" in low
        or source_id in MASSSPECGYM_DESIGN_SOURCES
        or low.startswith("model-pages-20261127-batch9-")
    )


def _trace_active_root(
    start_id: str,
    records_by_id: dict[str, dict[str, Any]],
) -> str | None:
    """Follow configuration_of/variant_of/alias_of to an active canonical root entity."""
    cur = start_id
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        rec = records_by_id.get(cur)
        if not rec:
            return None
        if rec.get("status") in ("superseded", "excluded"):
            # Follow supersedes if superseded, otherwise inactive
            sup = next((l["target_id"] for l in (rec.get("links") or []) if l.get("relation") == "supersedes"), None)
            if sup:
                cur = sup
                continue
            return None
        alias_nxt = next(
            (l["target_id"] for l in (rec.get("links") or []) if l.get("relation") == "alias_of"),
            None,
        )
        if alias_nxt and alias_nxt not in seen:
            alias_rec = records_by_id.get(alias_nxt)
            if (
                alias_rec
                and alias_rec.get("status") not in ("superseded", "excluded")
                and alias_rec.get("kind") in ("model", "method", "pipeline", "service")
            ):
                cur = alias_nxt
                continue
        if rec.get("kind") in ("model", "method", "pipeline", "service"):
            return cur
        nxt = next(
            (l["target_id"] for l in (rec.get("links") or []) if l.get("relation") in DIRECT_PARENT_RELS),
            None,
        )
        if not nxt:
            return None
        cur = nxt
    return None


def _strip_parent_links(record: dict[str, Any]) -> dict[str, Any]:
    attrs = dict(record.get("attributes") or {})
    # Populate reported_name cleanly when legacy records only used reported_configuration or name.
    if not attrs.get("reported_name"):
        attrs["reported_name"] = attrs.get("reported_configuration") or record.get("name") or ""
    clean = dict(record)
    clean["attributes"] = attrs
    clean["links"] = [l for l in (record.get("links") or []) if l.get("relation") not in PARENT_RELS]
    return clean


def build_stage4_gold(
    root: Path = REPO_ROOT,
    snapshot: StoreSnapshot | None = None,
) -> dict[str, Any]:
    """Build non-circular grounding gold from git e8832746^ configurations.

    curation_grounding is intentionally dropped because all 120 configurations in
    kb/curation/grounding.jsonl already appear in pre554_configurations (reweighted
    to 465 observations) and system_key encodes sub-entity variant slugs rather than
    canonical root IDs.
    """
    snap = snapshot or StoreSnapshot.load(root)

    # Legacy configurations before rule-based grounding from git show e8832746^:data/entities/configurations.jsonl
    raw_cfg = subprocess.check_output(
        ["git", "show", f"{PRE_PR554_COMMIT}:data/entities/configurations.jsonl"],
        cwd=str(root),
        text=True,
    )
    pre_configs: dict[str, dict[str, Any]] = {}
    for line in raw_cfg.splitlines():
        if line.strip():
            rec = json.loads(line)
            pre_configs[rec["id"]] = rec

    merged_for_trace = dict(snap.records_by_id)
    for cid, crec in pre_configs.items():
        merged_for_trace.setdefault(cid, crec)

    e883_cases: list[dict[str, Any]] = []
    exclusions: dict[str, int] = collections.Counter()
    exclusions["total_pre554_configs"] = len(pre_configs)

    for cid in sorted(pre_configs):
        rec = pre_configs[cid]
        attrs = rec.get("attributes") or {}
        if attrs.get("promoted_by"):
            exclusions["promoted_by_rule_excluded"] += 1
            continue
        direct_links = [l for l in (rec.get("links") or []) if l.get("relation") in DIRECT_PARENT_RELS]
        if not direct_links:
            exclusions["no_parent_link"] += 1
            continue
        if rec.get("status") in ("superseded", "excluded"):
            exclusions["inactive_config"] += 1
            continue
        direct_parent_id = direct_links[0]["target_id"]
        root_id = _trace_active_root(direct_parent_id, merged_for_trace)
        if not root_id:
            exclusions["no_active_root_on_main"] += 1
            continue
        reported_name = attrs.get("reported_name") or attrs.get("reported_configuration") or rec.get("name") or ""
        if not reported_name:
            exclusions["empty_reported_name"] += 1
            continue
        e883_cases.append({
            "case_id": cid,
            "gold_parent_id": direct_parent_id,
            "gold_root_id": root_id,
            "gold_root_name": snap.records_by_id[root_id].get("name") or root_id,
            "reported_name": reported_name,
            "source_ids": list(rec.get("source_ids") or []),
            "stripped_record": _strip_parent_links(rec),
            "dataset": "pre554_configurations",
        })

    return {
        "pre554_configurations": e883_cases,
        "pre554_exclusions": dict(exclusions),
        "curation_grounding_dropped": True,
        "curation_grounding_drop_reason": (
            "All 120 unique configurations in kb/curation/grounding.jsonl are already covered in "
            "pre554_configurations (merely observation-weighted to 465 rows), and system_key encodes "
            "sub-entity checkpoint/variant slugs rather than canonical root IDs."
        ),
    }


def _pick_best_object(
    source_id: str,
    snap: StoreSnapshot,
    objs_by_source: dict[str, list[dict[str, Any]]],
    norms_by_sha: dict[str, list[str]],
    prefer_html_grid: bool = False,
) -> dict[str, Any] | None:
    objs = objs_by_source.get(source_id, [])
    if not objs:
        return None
    art_sha = (snap.sources_by_id.get(source_id, {}).get("attributes") or {}).get("artifact_sha256")

    def score(obj: dict[str, Any]) -> tuple[int, int, int, str]:
        norms = set(norms_by_sha.get(obj["sha256"], []))
        if prefer_html_grid and "html-table-grid@1" in norms:
            has_table = 0
        elif any(n in norms for n in TABLE_NORMALISERS):
            has_table = 1
        elif "pdf-text-layer@1" in norms or "text-utf8@1" in norms:
            has_table = 2
        else:
            has_table = 3
        is_art = 0 if obj["sha256"] == art_sha else 1
        is_gh = 0 if "github-release" in (obj.get("mirrors") or []) else 1
        return (has_table, is_art, is_gh, obj["sha256"])

    return sorted(objs, key=score)[0]


def _pick_primary_source_for_claim(
    source_ids: list[str],
    snap: StoreSnapshot,
    objs_by_source: dict[str, list[dict[str, Any]]],
    norms_by_sha: dict[str, list[str]],
) -> tuple[str | None, dict[str, Any] | None]:
    candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    for sid in source_ids:
        obj = _pick_best_object(sid, snap, objs_by_source, norms_by_sha)
        if not obj:
            continue
        norms = set(norms_by_sha.get(obj["sha256"], []))
        has_grid = 0 if any(n in norms for n in TABLE_NORMALISERS) else 1
        has_pdf = 0 if "pdf-text-layer@1" in norms else 1
        candidates.append((has_grid, has_pdf, sid, obj))
    if not candidates:
        return (source_ids[0] if source_ids else None), None
    candidates.sort(key=lambda t: (t[0], t[1], t[2]))
    _, _, sid, obj = candidates[0]
    return sid, obj


def build_stage5_known_findings(
    root: Path = REPO_ROOT,
    snapshot: StoreSnapshot | None = None,
    *,
    split: str = "all",
    cohort: str = "all",
) -> dict[str, Any]:
    """Catalog Stage 5 known-issue targets, negative controls, and MassSpecGym design papers.

    Loads curated targets and 64 classified evidence concerns from
    kb/benchmark/known_findings.jsonl and kb/benchmark/evidence_concerns_classification.jsonl
    when present for this snapshot, and respects split=('dev'|'test'|'all') so test-paper
    known findings do not run on dev PR checks.
    """
    implemented_checks = derive_implemented_check_keys(root)
    snap = snapshot or StoreSnapshot.load(root)
    _by_sha, objs_by_source = load_archive_index(root)
    norms_by_sha: dict[str, list[str]] = collections.defaultdict(list)
    reg_path = root / "data/omics/layers/registry.jsonl"
    if reg_path.exists():
        for line in reg_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                deriv = (row.get("derivation") or "").split()
                if deriv:
                    norms_by_sha[row["derived_from"]].append(deriv[0])

    # papers.jsonl decides splits, by source and by DOI. With a cohort given, a development paper
    # of another cohort counts as external, but a held-back paper stays held back whatever its cohort.
    paper_split: dict[str, str] = {}
    doi_split: dict[str, str] = {}
    papers_path = root / "kb/benchmark/papers.jsonl"
    if papers_path.is_file():
        for line in papers_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                p = json.loads(line)
                in_cohort = cohort == "all" or p.get("cohort") == cohort
                p_split = p.get("split") or "external"
                if not in_cohort and p_split != "test":
                    p_split = "external"
                paper_split[p["source_id"]] = p_split
                doi = str(p.get("doi") or "").strip().lower()
                if doi and doi_split.get(doi) != "test":
                    doi_split[doi] = p_split

    def split_for_sources(source_ids: list[str], fallback: str = "external") -> str:
        """A finding is held back when any of its sources, or any source sharing a DOI with one, is."""
        found = {fallback}
        for sid in source_ids:
            if not sid:
                continue
            if sid in paper_split:
                found.add(paper_split[sid])
            src = snap.sources_by_id.get(sid) or {}
            doi = str((src.get("attributes") or {}).get("doi") or "").strip().lower()
            if doi in doi_split:
                found.add(doi_split[doi])
        for candidate in ("test", "dev"):
            if candidate in found:
                return candidate
        return "external"

    # Summarize all discrepancy_review claims in the snapshot
    dr_claims: list[dict[str, Any]] = []
    outcome_counts: collections.Counter[str] = collections.Counter()
    by_discrepancy: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for cid, claim in sorted(snap.claims_by_id.items()):
        attrs = claim.get("attributes") or {}
        if attrs.get("field") != "discrepancy_review":
            continue
        outcome = str(attrs.get("value") or "unknown")
        outcome_counts[outcome] += 1
        did = attrs.get("discrepancy_id") or next(
            (l["target_id"] for l in (claim.get("links") or []) if l.get("relation") == "discrepancy"),
            cid,
        )
        dr_claims.append({
            "claim_id": cid,
            "discrepancy_id": did,
            "outcome": outcome,
            "source_ids": list(claim.get("source_ids") or []),
            "target_id": attrs.get("target_id"),
            "status": claim.get("status"),
            "is_superseded": claim.get("status") == "superseded",
        })
        by_discrepancy[did].append(claim)

    latest_outcome_counts: collections.Counter[str] = collections.Counter()
    for did, group in sorted(by_discrepancy.items()):
        active = [c for c in group if c.get("status") not in ("superseded", "excluded")] or group
        chosen = sorted(active, key=lambda c: c["id"])[-1]
        outcome_counts_val = str((chosen.get("attributes") or {}).get("value") or "unknown")
        latest_outcome_counts[outcome_counts_val] += 1

    ec_cls_path = root / "kb/benchmark/evidence_concerns_classification.jsonl"
    ec_cls_counts: collections.Counter[str] = collections.Counter()
    ec_cls_rows: list[dict[str, Any]] = []
    if ec_cls_path.is_file():
        for line in ec_cls_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                ec_cls_rows.append(row)
                ec_cls_counts[row["category"]] += 1

    kf_path = root / "kb/benchmark/known_findings.jsonl"
    loaded_rows: list[dict[str, Any]] = []
    if kf_path.is_file():
        for line in kf_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("source_id") in snap.sources_by_id:
                    loaded_rows.append(row)

    # Build from committed file if it matches the snapshot; otherwise derive dynamically for mock repos.
    target_findings: list[dict[str, Any]] = []
    negative_controls: list[dict[str, Any]] = []
    skipped_test_findings: list[dict[str, Any]] = []

    def _keep_for_split(item_split: str) -> bool:
        if split == "all":
            return True
        if split == "dev":
            return item_split != "test"
        if split == "test":
            return item_split == "test"
        return True

    if loaded_rows:
        for row in loaded_rows:
            sid = row.get("source_id")
            item_split = split_for_sources([sid or "", *(row.get("all_source_ids") or [])], row.get("split") or "external")
            obj = _pick_best_object(sid, snap, objs_by_source, norms_by_sha, prefer_html_grid=("bergquist" in (sid or ""))) if sid else None
            hydrated = {
                **row,
                "category": row["bucket"],
                "split": item_split,
                "archive_key": row.get("archive_key") or (obj["sha256"] if obj else None),
                "norms": row.get("norms") or (norms_by_sha.get(obj["sha256"], []) if obj else []),
            }
            if not _keep_for_split(item_split):
                skipped_test_findings.append({
                    "finding_id": hydrated["finding_id"],
                    "bucket": hydrated["bucket"],
                    "polarity": hydrated["polarity"],
                    "source_id": sid,
                    "split": item_split,
                })
                continue
            if hydrated["polarity"] == "target":
                target_findings.append(_annotate_target_checks(hydrated, implemented_checks))
            else:
                negative_controls.append(hydrated)
    else:
        # Synthetic/mock repo fallback: build directly from snapshot claims/sources.
        for did, group in sorted(by_discrepancy.items()):
            active = [c for c in group if c.get("status") not in ("superseded", "excluded")] or group
            chosen = sorted(active, key=lambda c: c["id"])[-1]
            outcome = str((chosen.get("attributes") or {}).get("value") or "unknown")
            src_ids = list(chosen.get("source_ids") or [])
            prim_sid, obj = _pick_primary_source_for_claim(src_ids, snap, objs_by_source, norms_by_sha)
            item_split = split_for_sources([prim_sid or "", *src_ids])
            if not _keep_for_split(item_split):
                continue
            entry = {
                "finding_id": f"discrepancy_review:{did}",
                "dedup_group": f"discrepancy:{did}",
                "bucket": "discrepancy_review_error" if outcome in ("confirmed-error", "awaiting-correction") else "discrepancy_review_negative_control",
                "category": "discrepancy_review_error" if outcome in ("confirmed-error", "awaiting-correction") else "discrepancy_review_negative_control",
                "polarity": "target" if outcome in ("confirmed-error", "awaiting-correction") else "negative_control",
                "discrepancy_id": did,
                "discrepancy_outcome": outcome,
                "claim_id": chosen["id"],
                "source_id": prim_sid,
                "all_source_ids": src_ids,
                "archive_key": obj["sha256"] if obj else None,
                "norms": norms_by_sha.get(obj["sha256"], []) if obj else [],
                "split": item_split,
                "is_massspecgym": any(is_massspecgym_source(s) for s in src_ids),
                "expected_checks": ["discrepancies:ordering-reversal", "discrepancies:two-study-conflict", "discrepancies:gap-outlier", "cross-study-ordering-conflict", "cross-study-value-drift"],
                "target_record_ids": sorted(l["target_id"] for l in (chosen.get("links") or []) if l.get("relation") == "subject"),
                "target_values": [],
            }
            if entry["polarity"] == "target":
                target_findings.append(_annotate_target_checks(entry, implemented_checks))
            elif outcome in ("explained", "false-positive"):
                negative_controls.append(entry)

    # MassSpecGym design set (separate informational row, never in known-issue recall denominator)
    msg_cases: list[dict[str, Any]] = []
    for sid in MASSSPECGYM_DESIGN_SOURCES:
        if sid not in snap.sources_by_id:
            continue
        item_split = split_for_sources([sid])
        if not _keep_for_split(item_split):
            continue
        obj = _pick_best_object(sid, snap, objs_by_source, norms_by_sha, prefer_html_grid=True)
        msg_cases.append({
            "finding_id": f"massspecgym_design:{sid}",
            "category": "massspecgym_design_set",
            "bucket": "massspecgym_design_set",
            "source_id": sid,
            "all_source_ids": [sid],
            "archive_key": obj["sha256"] if obj else None,
            "norms": norms_by_sha.get(obj["sha256"], []) if obj else [],
            "split": item_split,
            "is_massspecgym": True,
        })

    # Also group targets by bucket for per-bucket summary reporting
    by_bucket: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for it in target_findings:
        by_bucket[it["bucket"]].append(it)

    no_check_targets = [
        {
            "finding_id": t["finding_id"],
            "source_id": t.get("source_id"),
            "bucket": t["bucket"],
            "split": t.get("split"),
            "missing_expected_checks": list(t.get("missing_expected_checks") or []),
        }
        for t in target_findings
        if not t.get("has_implemented_check", True)
    ]

    return {
        "split": split,
        "targets": target_findings,
        "negative_controls": negative_controls,
        "skipped_test_findings": skipped_test_findings,
        "targets_by_bucket": dict(by_bucket),
        "implemented_check_keys": sorted(implemented_checks),
        "no_check_implemented_targets": no_check_targets,
        "discrepancy_review_claims": dr_claims,
        "discrepancy_review_outcome_counts": dict(outcome_counts),
        "discrepancy_review_latest_outcome_counts": dict(latest_outcome_counts),
        "evidence_concerns_classification_counts": dict(ec_cls_counts),
        "evidence_concerns_classifications": ec_cls_rows,
        "massspecgym_design_set": msg_cases,
    }
