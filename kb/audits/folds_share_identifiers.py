"""Audit 9: archived benchmark split files whose folds share identifiers."""

from __future__ import annotations

import collections
import csv
import io
import re
import zipfile
from typing import Any

from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables
from kb.audits.archive import ArchivedLayer, read_archived_bytes, resolve_benchmark_files

IDENTIFIER_COLUMNS = (
    "id",
    "identifier",
    "molecule_id",
    "compound_id",
    "sample_id",
    "spectrum_id",
    "variant_id",
    "protein_id",
    "gene_id",
    "sequence_id",
    "inchikey",
    "inchi_key",
    "smiles",
    "canonical_smiles",
    "accession",
    "uniprot_id",
    "pdb_id",
    "entry_id",
)

FOLD_COLUMNS = ("fold", "split", "cv_fold", "partition", "subset")
FOLD_NAME_RE = re.compile(r"(train|val|valid|validation|test|fold[_-]?\d+|cv[_-]?\d+)", re.IGNORECASE)


def _infer_fold_from_name(label: str) -> str:
    low = label.lower()
    if match := FOLD_NAME_RE.search(low):
        return match.group(1)
    return low


def _pick_column(header: list[str], candidates: tuple[str, ...]) -> int | None:
    normed = [h.strip().lower().lstrip("\ufeff") for h in header]
    for cand in candidates:
        if cand in normed:
            return normed.index(cand)
    return None


def _parse_delimited(text: str) -> tuple[list[str], list[list[str]]]:
    sample = "\n".join(text.splitlines()[:5])
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return [], []
    return rows[0], rows[1:]


def _iter_tables_from_layer(layer: ArchivedLayer) -> list[tuple[str, bytes]]:
    raw = read_archived_bytes(layer)
    if raw is None:
        return []
    label = layer.container_path or layer.origin or layer.object_sha256
    if label.lower().endswith(".zip") or zipfile.is_zipfile(io.BytesIO(raw)):
        out: list[tuple[str, bytes]] = []
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for member in sorted(zf.namelist()):
                if member.lower().endswith((".csv", ".tsv")) and not member.endswith("/"):
                    out.append((member, zf.read(member)))
        return out
    return [(label, raw)]


def _check_benchmark_layers(bm_id: str, bm_name: str, layers: list[ArchivedLayer]) -> tuple[str, list[Finding]]:
    """Inspect locally available split layers for bm_id.

    Returns (status, findings) where status is 'checked' or 'unusable'.
    """
    fold_ids: dict[str, set[str]] = collections.defaultdict(set)
    id_col_used: str | None = None
    tables_checked = 0

    for layer in layers:
        for table_label, raw in _iter_tables_from_layer(layer):
            try:
                text = raw.decode("utf-8", errors="replace")
            except Exception:
                continue
            header, data_rows = _parse_delimited(text)
            if not header or not data_rows:
                continue
            id_idx = _pick_column(header, IDENTIFIER_COLUMNS)
            if id_idx is None:
                continue
            tables_checked += 1
            id_col_used = header[id_idx].strip()
            fold_idx = _pick_column(header, FOLD_COLUMNS)
            file_fold = _infer_fold_from_name(table_label)
            for row in data_rows:
                if id_idx >= len(row):
                    continue
                ident = row[id_idx].strip()
                if not ident:
                    continue
                if fold_idx is not None and fold_idx < len(row) and row[fold_idx].strip():
                    fold_label = row[fold_idx].strip().lower()
                else:
                    fold_label = file_fold
                fold_ids[fold_label].add(ident)

    if tables_checked == 0 or len(fold_ids) < 2:
        return "unusable", []

    id_to_folds: dict[str, list[str]] = collections.defaultdict(list)
    for fold_name in sorted(fold_ids):
        for ident in fold_ids[fold_name]:
            id_to_folds[ident].append(fold_name)

    shared = sorted((ident, folds) for ident, folds in id_to_folds.items() if len(folds) >= 2)
    if not shared:
        return "checked", []

    overlap_pairs: collections.Counter[tuple[str, str]] = collections.Counter()
    for _, folds in shared:
        for i, f1 in enumerate(folds):
            for f2 in folds[i + 1 :]:
                overlap_pairs[(f1, f2)] += 1

    finding = Finding(
        audit_id="folds-share-identifiers",
        rule="shared-fold-identifier",
        record_ids=[bm_id],
        values={
            "benchmark_id": bm_id,
            "benchmark_name": bm_name,
            "identifier_column": id_col_used,
            "folds": sorted(fold_ids),
            "shared_identifier_count": len(shared),
            "fold_pair_overlaps": {f"{a}+{b}": cnt for (a, b), cnt in sorted(overlap_pairs.items())},
            "sample_shared_identifiers": [ident for ident, _ in shared[:10]],
        },
        action=(
            f"Deduplicate {bm_id} ({bm_name}): {len(shared)} identifiers in column "
            f"{id_col_used!r} appear in more than one fold."
        ),
    )
    return "checked", [finding]


def run(ctx: AuditContext) -> AuditResult:
    needs = [
        "record",
        "record_source",
        "link",
        "data/archive/objects/*.jsonl",
        "data/omics/layers/registry.jsonl",
        "archived:split_files",
    ]
    tables = existing_tables(ctx.db)
    missing_db = [t for t in ("record", "record_source", "link") if t not in tables]
    if missing_db:
        return AuditResult(
            audit_id="folds-share-identifiers",
            statement="Training, validation, and test split files of a benchmark share row identifiers across folds.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing_db)}",
        )

    resolution = resolve_benchmark_files(ctx.db, ctx.root, "split_files", cache_dir=ctx.archive_cache)
    if resolution.missing_reason:
        return AuditResult(
            audit_id="folds-share-identifiers",
            statement="Training, validation, and test split files of a benchmark share row identifiers across folds.",
            status="not checked",
            needs=needs,
            reason=f"no archived split files ({resolution.missing_reason})",
        )

    benchmarks_run: list[str] = []
    benchmarks_skipped: list[str] = []
    benchmarks_unusable: list[str] = []
    findings: list[Finding] = []

    for bm_id, layers in sorted(resolution.by_benchmark.items()):
        local_layers = [layer for layer in layers if layer.available_locally]
        if not local_layers:
            benchmarks_skipped.append(bm_id)
            continue
        status, bm_findings = _check_benchmark_layers(bm_id, local_layers[0].benchmark_name, local_layers)
        if status == "checked":
            benchmarks_run.append(bm_id)
            findings.extend(bm_findings)
        else:
            benchmarks_unusable.append(bm_id)

    summary: dict[str, Any] = {
        "benchmarks_with_split_files_in_manifest": sorted(resolution.by_benchmark),
        "benchmarks_run": benchmarks_run,
        "benchmarks_skipped_unfetched": benchmarks_skipped,
        "benchmarks_without_usable_id_folds": benchmarks_unusable,
    }

    if not benchmarks_run:
        if not resolution.cache_present or benchmarks_skipped:
            reason = "no archived split files (private archive not reachable from CI)"
        elif benchmarks_unusable:
            reason = "archived split files lacked a recognized identifier column across multiple folds"
        else:
            reason = "no archived split files matched in manifest and registry"
        return AuditResult(
            audit_id="folds-share-identifiers",
            statement="Training, validation, and test split files of a benchmark share row identifiers across folds.",
            status="not checked",
            needs=needs,
            findings=[],
            reason=reason,
            summary=summary,
        )

    findings.sort(key=lambda f: f.record_ids)
    return AuditResult(
        audit_id="folds-share-identifiers",
        statement="Training, validation, and test split files of a benchmark share row identifiers across folds.",
        status="checked",
        needs=needs,
        findings=findings,
        summary=summary,
    )


AUDIT = Audit(
    id="folds-share-identifiers",
    statement="Training, validation, and test split files of a benchmark share row identifiers across folds.",
    needs=[
        "record",
        "record_source",
        "link",
        "data/archive/objects/*.jsonl",
        "data/omics/layers/registry.jsonl",
        "archived:split_files",
    ],
    run=run,
    needs_archived_files="split_files",
)
