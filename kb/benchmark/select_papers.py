#!/usr/bin/env python3
"""Select the stratified benchmark paper set for the paper intake pipeline.

Cohort v1 is the original 40 papers (20 dev, 20 test), chosen by fixed quotas.
Cohort v2 adds papers from the remaining eligible pool, by the same split rule and
ordering, until dev reaches DEV_TARGET and test reaches TEST_TARGET or the pool runs out.

Usage:
    python3 kb/benchmark/select_papers.py [--out kb/benchmark/papers.jsonl]
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = Path(__file__).resolve().parent / "papers.jsonl"

# Two JATS XML papers used directly during reader and pipeline development:
# pinned to dev and excluded from test.
DEV_PINNED_SOURCES: dict[str, dict[str, str]] = {
    "2ome-lm-2025": {
        "stratum": "jats_xml",
        "subtype": "jats_table_grid",
        "selection_rule": "pinned_dev_reader_development_paper",
    },
    "clape-smb-2024": {
        "stratum": "jats_xml",
        "subtype": "jats_table_grid",
        "selection_rule": "pinned_dev_reader_development_paper",
    },
}

# Parity, test fixture, and MassSpecGym design papers excluded from sampling so
# neither dev nor test overlaps with existing development fixtures or Stage 5
# design sets.
EXCLUDED_SOURCE_IDS: set[str] = {
    "evidence-expansion-2ome-lm-2025-54fe4db6",
    "evidence-expansion-clape-smb-2024-21591924",
    "lit-otheromics-20261011-msgwild-source-liu2026",
    "msgwild-v2-20261202-source-liu2026-v2",
    "uc-clinical-20261005-source-so-2024",
    "egfrnsclc-20261009-source-lin2025",
    "qa-descriptions-20261011-d-source-gerp",
    "part2-vaxign-esm-2024",
    "lit20261011-khoo2026-source-arxiv-2610-02249v1",
    "model-execution-20261011-source-aspidova2026-moderngena",
    "part2-massspecgym-arxiv-v1",
}

EXCLUDED_DOIS: set[str] = {
    "10.48550/arxiv.2606.19624",
    "10.48550/arxiv.2410.23326",
    "10.48550/arxiv.2610.02249",
    "10.1038/s41698-025-00935-4",
    "10.1101/2024.09.04.611295",
}

# Exact per-(stratum, subtype, split) quotas totalling 40 unique DOIs (20 dev, 20 test).
QUOTAS: list[tuple[str, str, str, int]] = [
    ("jats_xml", "jats_table_grid", "dev", 3),
    ("jats_xml", "xml_no_grid", "dev", 2),
    ("jats_xml", "jats_table_grid", "test", 3),
    ("jats_xml", "xml_no_grid", "test", 2),
    ("html", "html_table_grid", "dev", 2),
    ("html", "html_table_grid", "test", 2),
    ("html", "html_no_grid", "test", 2),
    ("html_403", "html_interstitial", "dev", 1),
    ("html_403", "html_interstitial", "test", 2),
    ("spreadsheet_or_csv", "xlsx", "dev", 5),
    ("spreadsheet_or_csv", "zip_container", "dev", 1),
    ("spreadsheet_or_csv", "xlsx", "test", 3),
    ("spreadsheet_or_csv", "csv", "test", 1),
    ("spreadsheet_or_csv", "zip_container", "test", 1),
    ("pdf_only", "pdf", "dev", 4),
    ("pdf_only", "pdf", "test", 4),
]


# Cohort v2 sizes. The held-back target is a ceiling: if fewer papers are eligible, all are taken.
DEV_TARGET = 40
TEST_TARGET = 100
STRATUM_PRIORITY: list[str] = ["html_403", "html", "jats_xml", "pdf_only", "spreadsheet_or_csv"]
STRATUM_FLOOR = 4
# A paper above this share of its split's gold results is kept but reported.
GOLD_SHARE_CAP = 0.15


def split_from_doi(doi: str) -> str:
    """Deterministically assign dev or test from a SHA-256 hash of the lowercase DOI."""
    digest = hashlib.sha256(doi.strip().lower().encode("utf-8")).hexdigest()
    return "dev" if int(digest[:8], 16) % 2 == 0 else "test"


def rank_key(stratum: str, source_id: str) -> str:
    """Deterministic pseudorandom ordering key within a stratum."""
    return hashlib.sha256(f"bench-v1:{stratum}:{source_id}".encode("utf-8")).hexdigest()


def is_massspecgym_design(source_id: str, doi: str) -> bool:
    sid = source_id.lower()
    if "massspecgym" in sid or "msgwild" in sid or "-batch9-" in sid:
        return True
    if doi.strip().lower() in EXCLUDED_DOIS:
        return True
    return sid in EXCLUDED_SOURCE_IDS


def result_from_promote(record: dict[str, Any]) -> bool:
    attrs = record.get("attributes") or {}
    if attrs.get("promoted_by"):
        return True
    prov = attrs.get("provenance")
    if isinstance(prov, dict):
        step = str(prov.get("step") or "")
        if "promote" in step:
            return True
    elif isinstance(prov, list):
        for entry in prov:
            if isinstance(entry, dict) and "promote" in str(entry.get("step") or ""):
                return True
    return False


def load_store_metadata(root: Path) -> tuple[
    dict[str, dict[str, Any]],
    collections.Counter[str],
    dict[str, list[dict[str, Any]]],
    dict[str, list[str]],
]:
    sources: dict[str, dict[str, Any]] = {}
    for line in (root / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            sources[rec["id"]] = rec

    checked_counts: collections.Counter[str] = collections.Counter()
    promoted_sources: set[str] = set()
    for path in sorted(glob.glob(str(root / "data/evidence/results/*.jsonl"))):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("kind") != "result":
                    continue
                if result_from_promote(rec):
                    for sid in rec.get("source_ids") or []:
                        promoted_sources.add(sid)
                    continue
                if rec.get("status") in ("source_checked", "reproduced"):
                    for sid in rec.get("source_ids") or []:
                        checked_counts[sid] += 1

    for sid in promoted_sources:
        checked_counts.pop(sid, None)

    objs_by_source: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for path in sorted((root / "data/archive/objects").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                obj = json.loads(line)
                for sid in obj.get("source_ids") or []:
                    objs_by_source[sid].append(obj)

    norms_by_sha: dict[str, list[str]] = collections.defaultdict(list)
    reg_path = root / "data/omics/layers/registry.jsonl"
    if reg_path.exists():
        for line in reg_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                deriv = (row.get("derivation") or "").split()
                if deriv:
                    norms_by_sha[row["derived_from"]].append(deriv[0])

    return sources, checked_counts, objs_by_source, norms_by_sha


def classify_object(
    obj: dict[str, Any],
    norms: list[str],
    doi_objs: list[dict[str, Any]],
) -> tuple[str, str] | None:
    """Classify one archive object into (stratum, subtype)."""
    mt = (obj.get("media_type") or "").lower()
    origin = (obj.get("origin") or "").lower()
    size = int(obj.get("bytes") or 0)
    norm_set = set(norms)

    # Check OOXML spreadsheets before generic XML because OOXML media types
    # contain the substring "xml" ("openxmlformats-officedocument...").
    if "ooxml-sheet-tsv@1" in norm_set or "spreadsheetml" in mt or ".xlsx" in origin or ".xls" in origin:
        return ("spreadsheet_or_csv", "xlsx")

    if "ooxml-document-text@1" in norm_set or ".docx" in origin or "atom+xml" in mt:
        return None

    if mt in ("application/xml", "text/xml") or "europepmc-fulltext-xml@1" in norm_set or "jats-table-grid@1" in norm_set:
        subtype = "jats_table_grid" if "jats-table-grid@1" in norm_set else "xml_no_grid"
        return ("jats_xml", subtype)

    if "html" in mt or "html-text@1" in norm_set or "html-table-grid@1" in norm_set:
        if "zenodo.org/records/" in origin:
            return None
        if "html-table-grid@1" in norm_set:
            return ("html", "html_table_grid")
        if size < 30000 and ("pmc.ncbi.nlm.nih.gov" in origin or "transit" in origin):
            return ("html_403", "html_interstitial")
        return ("html", "html_no_grid")

    if "csv" in mt or "tab-separated" in mt or ".csv" in origin or ".tsv" in origin:
        return ("spreadsheet_or_csv", "csv")

    if "zip" in mt or ".zip" in origin:
        return ("spreadsheet_or_csv", "zip_container")

    if "pdf" in mt or "pdf-text-layer@1" in norm_set:
        # Only place under pdf_only when every archived object for the DOI is PDF.
        if doi_objs and all("pdf" in (o.get("media_type") or "").lower() for o in doi_objs):
            return ("pdf_only", "pdf")

    return None


def build_candidate_pool(root: Path = REPO_ROOT) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str], list[dict[str, Any]]]]:
    """Return the pinned dev rows and the eligible candidate rows per (stratum, subtype, split)."""
    sources, checked_counts, objs_by_source, norms_by_sha = load_store_metadata(root)

    objs_by_doi: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for sid, src in sources.items():
        doi = ((src.get("attributes") or {}).get("doi") or "").strip().lower()
        if doi:
            objs_by_doi[doi].extend(objs_by_source.get(sid, []))

    selected: list[dict[str, Any]] = []
    used_dois: set[str] = set()
    used_sources: set[str] = set()

    # 1. Add pinned reader-development papers as dev.
    for sid, meta in DEV_PINNED_SOURCES.items():
        src = sources[sid]
        attrs = src.get("attributes") or {}
        doi = (attrs.get("doi") or "").strip()
        objs = objs_by_source.get(sid, [])
        pref_sha = attrs.get("artifact_sha256")
        chosen_obj = next((o for o in objs if o["sha256"] == pref_sha), None) or (objs[0] if objs else None)
        if chosen_obj is None:
            raise RuntimeError(f"Pinned source {sid} has no archived object")
        selected.append({
            "source_id": sid,
            "doi": doi,
            "archive_key": chosen_obj["sha256"],
            "stratum": meta["stratum"],
            "subtype": meta["subtype"],
            "split": "dev",
            "number_of_gold_results": int(checked_counts[sid]),
            "mirrors": list(chosen_obj.get("mirrors") or []),
            "media_type": chosen_obj.get("media_type") or "",
            "bytes": int(chosen_obj.get("bytes") or 0),
            "origin": chosen_obj.get("origin") or "",
            "selection_rule": meta["selection_rule"],
        })
        used_dois.add(doi.lower())
        used_sources.add(sid)

    # 2. Build candidate pool per (stratum, subtype, split), keeping one canonical
    #    candidate per (source_id, stratum, subtype).
    buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for sid, gold_n in sorted(checked_counts.items()):
        if gold_n < 10 or sid in used_sources:
            continue
        src = sources.get(sid)
        if not src:
            continue
        attrs = src.get("attributes") or {}
        doi = (attrs.get("doi") or "").strip()
        if not doi or is_massspecgym_design(sid, doi):
            continue
        src_objs = objs_by_source.get(sid, [])
        if not src_objs:
            continue
        doi_objs = objs_by_doi.get(doi.lower(), src_objs)
        pref_sha = attrs.get("artifact_sha256")
        doi_split = split_from_doi(doi)
        seen_tags: set[tuple[str, str]] = set()
        # Sort objects stably with artifact_sha256 preferred except for interstitials
        ordered_objs = sorted(
            src_objs,
            key=lambda o: (0 if o["sha256"] == pref_sha else 1, o["sha256"]),
        )
        for obj in ordered_objs:
            cls = classify_object(obj, norms_by_sha.get(obj["sha256"], []), doi_objs)
            if cls is None or cls in seen_tags:
                continue
            seen_tags.add(cls)
            stratum, subtype = cls
            buckets[(stratum, subtype, doi_split)].append({
                "source_id": sid,
                "doi": doi,
                "archive_key": obj["sha256"],
                "stratum": stratum,
                "subtype": subtype,
                "split": doi_split,
                "number_of_gold_results": int(gold_n),
                "mirrors": list(obj.get("mirrors") or []),
                "media_type": obj.get("media_type") or "",
                "bytes": int(obj.get("bytes") or 0),
                "origin": obj.get("origin") or "",
                "selection_rule": f"sha256_doi_mod2_{doi_split}:{stratum}:{subtype}",
            })

    return selected, buckets


def select_cohort_v1(
    selected: list[dict[str, Any]],
    buckets: dict[tuple[str, str, str], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    used_dois = {r["doi"].lower() for r in selected}
    used_sources = {r["source_id"] for r in selected}

    # 3. Fill quotas deterministically without repeating a DOI.
    #    Prioritize html_403 first so shared DOIs with readable HTML are assigned to html_403.
    quota_order = sorted(QUOTAS, key=lambda q: (0 if q[0] == "html_403" else 1, q[0], q[1], q[2]))
    chosen_by_quota: list[dict[str, Any]] = []
    for stratum, subtype, split, target_n in quota_order:
        pool = sorted(
            buckets.get((stratum, subtype, split), []),
            key=lambda row: rank_key(f"{stratum}:{subtype}", row["source_id"]),
        )
        taken = 0
        for row in pool:
            doi_key = row["doi"].lower()
            if doi_key in used_dois or row["source_id"] in used_sources:
                continue
            used_dois.add(doi_key)
            used_sources.add(row["source_id"])
            chosen_by_quota.append(row)
            taken += 1
            if taken >= target_n:
                break
        if taken != target_n:
            raise RuntimeError(
                f"Could only find {taken}/{target_n} candidates for {(stratum, subtype, split)}"
            )

    rows = [dict(r, cohort="v1") for r in selected + chosen_by_quota]
    return rows


def assign_primary_stratum(
    buckets: dict[tuple[str, str, str], list[dict[str, Any]]],
    exclude_dois: set[str],
    exclude_sources: set[str],
) -> dict[str, dict[str, Any]]:
    """Give each eligible DOI one candidate row.

    A DOI whose archived objects fall in several strata takes the first stratum in
    STRATUM_PRIORITY, the order cohort v1 filled its quotas in. Within that stratum the
    source and object with the lowest rank key win.
    """
    by_doi: dict[str, dict[str, Any]] = {}
    for (stratum, subtype, _split), rows in buckets.items():
        for row in rows:
            doi_key = row["doi"].lower()
            if doi_key in exclude_dois or row["source_id"] in exclude_sources:
                continue
            key = (STRATUM_PRIORITY.index(stratum), rank_key(f"{stratum}:{subtype}", row["source_id"]))
            current = by_doi.get(doi_key)
            if current is None or key < current[0]:
                by_doi[doi_key] = (key, row)
    return {doi: row for doi, (_key, row) in by_doi.items()}


def allocate_targets(
    pool: dict[str, int],
    kept: dict[str, int],
    total: int,
    floor: int = STRATUM_FLOOR,
) -> dict[str, int]:
    """Per-stratum targets for one split.

    Targets are proportional to the eligible pool (kept papers plus new candidates),
    by largest remainder, with a floor of `floor` papers where the pool allows. A target
    never falls below the papers a stratum already keeps or rises above its pool.
    """
    pool_total = sum(pool.values())
    if total >= pool_total:
        return dict(pool)
    minimum = {s: max(kept.get(s, 0), min(floor, pool[s])) for s in pool}
    targets = dict(minimum)
    remaining = total - sum(targets.values())
    if remaining <= 0:
        return targets
    # Share the remaining places in proportion to each stratum's pool beyond its minimum.
    spare = {s: pool[s] - targets[s] for s in pool}
    ideal = {s: total * pool[s] / pool_total for s in pool}
    while remaining > 0:
        open_strata = [s for s in pool if spare[s] > 0]
        if not open_strata:
            break
        best = max(open_strata, key=lambda s: (ideal[s] - targets[s], s))
        targets[best] += 1
        spare[best] -= 1
        remaining -= 1
    return targets


def select_cohort_v2(
    v1_rows: list[dict[str, Any]],
    buckets: dict[tuple[str, str, str], list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Add cohort v2 papers and return them with a counts-only report of the pool."""
    used_dois = {r["doi"].lower() for r in v1_rows}
    used_sources = {r["source_id"] for r in v1_rows}
    candidates = assign_primary_stratum(buckets, used_dois, used_sources)

    rows: list[dict[str, Any]] = []
    report: dict[str, Any] = {}
    for split, total in (("dev", DEV_TARGET), ("test", TEST_TARGET)):
        kept = collections.Counter(r["stratum"] for r in v1_rows if r["split"] == split)
        new_by_stratum: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for row in candidates.values():
            if row["split"] == split:
                new_by_stratum[row["stratum"]].append(row)
        pool = {s: kept.get(s, 0) + len(new_by_stratum.get(s, [])) for s in STRATUM_PRIORITY}
        targets = allocate_targets(pool, dict(kept), total)
        for stratum in STRATUM_PRIORITY:
            ordered = sorted(
                new_by_stratum.get(stratum, []),
                key=lambda r: rank_key(f"{r['stratum']}:{r['subtype']}", r["source_id"]),
            )
            take = max(0, targets[stratum] - kept.get(stratum, 0))
            for row in ordered[:take]:
                rows.append(dict(row, cohort="v2", selection_rule=f"cohort_v2:{row['selection_rule']}"))
        report[split] = {
            "target": total,
            "eligible_pool": sum(pool.values()),
            "pool_by_stratum": pool,
            "kept_v1_by_stratum": {s: kept.get(s, 0) for s in STRATUM_PRIORITY},
            "targets_by_stratum": targets,
        }
    return rows, report


def gold_share_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Largest single-paper share of each split's gold results, and papers over the cap."""
    out: dict[str, Any] = {}
    for split in ("dev", "test"):
        split_rows = [r for r in rows if r["split"] == split]
        gold = sum(r["number_of_gold_results"] for r in split_rows)
        largest = max((r["number_of_gold_results"] for r in split_rows), default=0)
        over = sorted(r["source_id"] for r in split_rows if gold and r["number_of_gold_results"] / gold > GOLD_SHARE_CAP)
        out[split] = {
            "gold_results": gold,
            "largest_share": round(largest / gold, 4) if gold else 0.0,
            "papers_over_cap": over if split == "dev" else len(over),
        }
        if split == "test":
            out[split]["seen_in_development"] = sum(1 for r in split_rows if r.get("seen_in_development"))
    return out


def mark_seen_in_development(rows: list[dict[str, Any]], root: Path) -> None:
    """Flag held-back papers whose DOI belongs to a Stage 5 known finding that ran on development runs.

    Every known finding ran on pull requests before cohort v2, except those on cohort v1 test papers,
    which were held back from the start. A held-back paper sharing a DOI with any other finding source
    was seen during development, so it is reported apart from the clean held-back papers.
    """
    kf_path = root / "kb/benchmark/known_findings.jsonl"
    if not kf_path.is_file():
        return
    doi_by_source: dict[str, str] = {}
    for line in (root / "data/entities/sources.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            doi = str((rec.get("attributes") or {}).get("doi") or "").strip().lower()
            if doi:
                doi_by_source[rec["id"]] = doi
    v1_test = {r["source_id"] for r in rows if r.get("cohort") == "v1" and r["split"] == "test"}
    seen_dois: set[str] = set()
    for line in kf_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        finding = json.loads(line)
        if finding.get("source_id") in v1_test:
            continue
        for sid in [finding.get("source_id"), *(finding.get("all_source_ids") or [])]:
            if sid in doi_by_source:
                seen_dois.add(doi_by_source[sid])
    for row in rows:
        if row["split"] == "test" and row["doi"].strip().lower() in seen_dois:
            row["seen_in_development"] = True


def select_papers_with_report(root: Path = REPO_ROOT) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    pinned, buckets = build_candidate_pool(root)
    v1_rows = select_cohort_v1(pinned, buckets)
    v2_rows, report = select_cohort_v2(v1_rows, buckets)
    all_rows = v1_rows + v2_rows
    mark_seen_in_development(all_rows, root)
    all_rows.sort(key=lambda r: (r["split"], r["stratum"], r["subtype"], r["source_id"]))
    report["gold_share"] = gold_share_report(all_rows)
    return all_rows, report


def select_papers(root: Path = REPO_ROOT) -> list[dict[str, Any]]:
    return select_papers_with_report(root)[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSONL path")
    args = parser.parse_args()

    rows, report = select_papers_with_report(args.root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    by_split = collections.Counter(r["split"] for r in rows)
    by_stratum = collections.Counter((r["cohort"], r["split"], r["stratum"], r["subtype"]) for r in rows)
    by_mirror = collections.Counter("github-release" if "github-release" in r["mirrors"] else "r2-only" for r in rows)
    print(f"Wrote {len(rows)} papers to {args.out}")
    print("Pool and targets (counts only):")
    print(json.dumps(report, indent=2, sort_keys=True))
    print(f"Splits: {dict(by_split)}, Mirrors: {dict(by_mirror)}")
    for k, v in sorted(by_stratum.items()):
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
