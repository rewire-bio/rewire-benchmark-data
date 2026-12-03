"""Gold-set builders for Stage 4 (grounding) and Stage 5 (known findings)."""
from __future__ import annotations

import collections
import json
from pathlib import Path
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
    """Build non-circular grounding gold from git e8832746^ configurations and kb/curation/grounding.jsonl."""
    snap = snapshot or StoreSnapshot.load(root)

    # 1. Pre-PR-554 configurations from git show e8832746^:data/entities/configurations.jsonl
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

    # 2. kb/curation/grounding.jsonl
    curation_path = root / "kb/curation/grounding.jsonl"
    curation_rows = [json.loads(l) for l in curation_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    curation_cases: list[dict[str, Any]] = []
    curation_exclusions: dict[str, int] = collections.Counter()
    curation_exclusions["total_rows"] = len(curation_rows)

    for row in curation_rows:
        obs_id = row["observation_id"]
        res = snap.results_by_id.get(obs_id)
        if not res:
            curation_exclusions["missing_observation"] += 1
            continue
        ev_id = next((l["target_id"] for l in (res.get("links") or []) if l.get("relation") == "evaluation"), None)
        ev = snap.evals_by_id.get(ev_id) if ev_id else None
        sys_id = next((l["target_id"] for l in ((ev or {}).get("links") or []) if l.get("relation") == "system"), None)
        if not sys_id:
            curation_exclusions["missing_system_link"] += 1
            continue
        sys_rec = snap.systems_by_id.get(sys_id)
        if not sys_rec:
            curation_exclusions["missing_system_record"] += 1
            continue
        if sys_rec.get("kind") in CATALOGUE_ROOT_KINDS:
            curation_exclusions["system_is_already_root"] += 1
            continue
        pre_rec = pre_configs.get(sys_id) or sys_rec
        if (pre_rec.get("attributes") or {}).get("promoted_by"):
            curation_exclusions["promoted_by_rule_excluded"] += 1
            continue
        direct_parent_id = next(
            (l["target_id"] for l in (pre_rec.get("links") or []) if l.get("relation") in DIRECT_PARENT_RELS),
            None,
        )
        if not direct_parent_id:
            curation_exclusions["no_parent_link"] += 1
            continue
        root_id = _trace_active_root(direct_parent_id, merged_for_trace)
        if not root_id:
            curation_exclusions["no_active_root_on_main"] += 1
            continue
        attrs = sys_rec.get("attributes") or {}
        reported_name = attrs.get("reported_name") or attrs.get("reported_configuration") or sys_rec.get("name") or ""
        curation_cases.append({
            "case_id": f"{obs_id}::{sys_id}",
            "observation_id": obs_id,
            "config_id": sys_id,
            "system_key": row.get("system_key"),
            "system_label": row.get("system_label"),
            "gold_parent_id": direct_parent_id,
            "gold_root_id": root_id,
            "gold_root_name": snap.records_by_id[root_id].get("name") or root_id,
            "reported_name": reported_name,
            "source_ids": list(sys_rec.get("source_ids") or []),
            "stripped_record": _strip_parent_links(sys_rec),
            "dataset": "curation_grounding_jsonl",
        })

    return {
        "pre554_configurations": e883_cases,
        "pre554_exclusions": dict(exclusions),
        "curation_grounding": curation_cases,
        "curation_exclusions": dict(curation_exclusions),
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
) -> dict[str, Any]:
    """Catalog all known findings and MassSpecGym design papers for Stage 5."""
    snap = snapshot or StoreSnapshot.load(root)
    by_sha, objs_by_source = load_archive_index(root)
    norms_by_sha: dict[str, list[str]] = collections.defaultdict(list)
    reg_path = root / "data/omics/layers/registry.jsonl"
    if reg_path.exists():
        for line in reg_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                deriv = (row.get("derivation") or "").split()
                if deriv:
                    norms_by_sha[row["derived_from"]].append(deriv[0])

    # 1. discrepancy_review claims (all claims + deduplicated latest per discrepancy_id)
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

    latest_dr_cases: list[dict[str, Any]] = []
    latest_outcome_counts: collections.Counter[str] = collections.Counter()
    for did, group in sorted(by_discrepancy.items()):
        active = [c for c in group if c.get("status") not in ("superseded", "excluded")] or group
        chosen = sorted(active, key=lambda c: c["id"])[-1]
        attrs = chosen.get("attributes") or {}
        outcome = str(attrs.get("value") or "unknown")
        latest_outcome_counts[outcome] += 1
        src_ids = list(chosen.get("source_ids") or [])
        prim_sid, obj = _pick_primary_source_for_claim(src_ids, snap, objs_by_source, norms_by_sha)
        latest_dr_cases.append({
            "finding_id": f"discrepancy_review:{did}",
            "category": "discrepancy_review",
            "discrepancy_id": did,
            "claim_id": chosen["id"],
            "outcome": outcome,
            "source_id": prim_sid,
            "all_source_ids": src_ids,
            "archive_key": obj["sha256"] if obj else None,
            "norms": norms_by_sha.get(obj["sha256"], []) if obj else [],
            "is_massspecgym": any(is_massspecgym_source(s) for s in src_ids),
        })

    # 2. AlphaGenome off-by-one (Alavi 2026)
    alavi_cases: list[dict[str, Any]] = []
    for sid, label in ALAVI_SOURCES:
        obj = _pick_best_object(sid, snap, objs_by_source, norms_by_sha)
        alavi_cases.append({
            "finding_id": f"alphagenome_off_by_one:{sid}",
            "category": "alphagenome_off_by_one",
            "label": label,
            "source_id": sid,
            "all_source_ids": [sid],
            "archive_key": obj["sha256"] if obj else None,
            "norms": norms_by_sha.get(obj["sha256"], []) if obj else [],
            "is_massspecgym": False,
        })

    # 3. Bergquist 2025 copy of Pejaver 2022
    bergquist_cases: list[dict[str, Any]] = []
    for sid, label in BERGQUIST_SOURCES:
        obj = _pick_best_object(sid, snap, objs_by_source, norms_by_sha, prefer_html_grid=True)
        bergquist_cases.append({
            "finding_id": f"bergquist_copy_pejaver:{sid}",
            "category": "bergquist_copy_of_pejaver",
            "label": label,
            "source_id": sid,
            "all_source_ids": [sid],
            "archive_key": obj["sha256"] if obj else None,
            "norms": norms_by_sha.get(obj["sha256"], []) if obj else [],
            "is_massspecgym": False,
        })

    # 4. evidence_concerns on sources
    concern_cases: list[dict[str, Any]] = []
    for sid, src in sorted(snap.sources_by_id.items()):
        concerns = (src.get("attributes") or {}).get("evidence_concerns")
        if not concerns:
            continue
        obj = _pick_best_object(sid, snap, objs_by_source, norms_by_sha)
        concern_cases.append({
            "finding_id": f"evidence_concerns:{sid}",
            "category": "evidence_concerns",
            "source_id": sid,
            "all_source_ids": [sid],
            "archive_key": obj["sha256"] if obj else None,
            "norms": norms_by_sha.get(obj["sha256"], []) if obj else [],
            "concern_count": len(concerns) if isinstance(concerns, list) else 1,
            "is_massspecgym": is_massspecgym_source(sid),
        })

    # 5. MassSpecGym design set (reported in its own row, never in recall denominator)
    msg_cases: list[dict[str, Any]] = []
    for sid in MASSSPECGYM_DESIGN_SOURCES:
        if sid not in snap.sources_by_id:
            continue
        obj = _pick_best_object(sid, snap, objs_by_source, norms_by_sha, prefer_html_grid=True)
        msg_cases.append({
            "finding_id": f"massspecgym_design:{sid}",
            "category": "massspecgym_design_set",
            "source_id": sid,
            "all_source_ids": [sid],
            "archive_key": obj["sha256"] if obj else None,
            "norms": norms_by_sha.get(obj["sha256"], []) if obj else [],
            "is_massspecgym": True,
        })

    return {
        "discrepancy_review_claims": dr_claims,
        "discrepancy_review_outcome_counts": dict(outcome_counts),
        "discrepancy_review_latest_outcome_counts": dict(latest_outcome_counts),
        "discrepancy_review_cases": latest_dr_cases,
        "alphagenome_off_by_one": alavi_cases,
        "bergquist_copy_of_pejaver": bergquist_cases,
        "evidence_concerns": concern_cases,
        "massspecgym_design_set": msg_cases,
    }
