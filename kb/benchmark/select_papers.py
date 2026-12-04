#!/usr/bin/env python3
"""Select the stratified 40-paper benchmark set for the paper intake pipeline.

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

    if "html" in mt or "html-text@1" in norm_set or "html-table-grid@2" in norm_set or "html-table-grid@1" in norm_set:
        if "zenodo.org/records/" in origin:
            return None
        if "html-table-grid@2" in norm_set or "html-table-grid@1" in norm_set:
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


def select_papers(root: Path = REPO_ROOT) -> list[dict[str, Any]]:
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

    all_rows = selected + chosen_by_quota
    all_rows.sort(key=lambda r: (r["split"], r["stratum"], r["subtype"], r["source_id"]))
    return all_rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSONL path")
    args = parser.parse_args()

    rows = select_papers(args.root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    by_split = collections.Counter(r["split"] for r in rows)
    by_stratum = collections.Counter((r["stratum"], r["subtype"], r["split"]) for r in rows)
    by_mirror = collections.Counter("github-release" if "github-release" in r["mirrors"] else "r2-only" for r in rows)
    print(f"Wrote {len(rows)} papers to {args.out}")
    print(f"Splits: {dict(by_split)}, Mirrors: {dict(by_mirror)}")
    for k, v in sorted(by_stratum.items()):
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
