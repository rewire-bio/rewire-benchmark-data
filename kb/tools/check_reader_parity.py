#!/usr/bin/env python3
"""Verify byte-for-byte parity between Python (kb/extract.py) and TypeScript extractors.

Checks text layers, table grids, and candidates.jsonl on the fixture paper files
and pinned public-release structured-text sources across different publishers.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

KB_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = KB_DIR.parent
for _p in (str(REPO_ROOT), str(KB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import extract as kb_extract  # noqa: E402

# Seven pinned structured-text sources mirrored on GitHub Releases across
# distinct publishers and formats (HTML: arXiv, PMC/MDPI; XML: OUP, BMC, Nature, PLOS, bioRxiv).
DEFAULT_REAL_SOURCES: list[dict[str, str]] = [
    {
        "label": "arxiv-html",
        "source_id": "lit-otheromics-20261011-msgwild-source-liu2026",
        "object_sha256": "a0fbca1f8aaedc9aa0594faa3d7f69da4aa5301119bf5e4eabfb7e6b8c80491f",
        "copy_kind": "html",
        "media_type": "text/html",
    },
    {
        "label": "pmc-mdpi-html",
        "source_id": "uc-clinical-20261005-source-so-2024",
        "object_sha256": "7ec2df8c931cad81b408934d8da55ad35978d7907a34dad3877407c2447c9e94",
        "copy_kind": "html",
        "media_type": "text/html",
    },
    {
        "label": "oup-jats-xml",
        "source_id": "evidence-expansion-2ome-lm-2025-54fe4db6",
        "object_sha256": "54fe4db6f35c03d0d4f3ef4da720eb26a832199372c56d0956609ff07af750ee",
        "copy_kind": "xml",
        "media_type": "application/xml",
    },
    {
        "label": "bmc-jats-xml",
        "source_id": "clape-smb-2024",
        "object_sha256": "5ff537854494ba9db1e1b29f69ecc14acb2ad0a334d2987f3c5e9bba1ad311c5",
        "copy_kind": "xml",
        "media_type": "application/xml",
    },
    {
        "label": "nature-jats-xml",
        "source_id": "egfrnsclc-20261009-source-lin2025",
        "object_sha256": "09c67fcaf7b367d74500db5fd015968389371dcb9ee5a37ccc83241aa63c0f80",
        "copy_kind": "xml",
        "media_type": "application/xml",
    },
    {
        "label": "plos-jats-xml",
        "source_id": "qa-descriptions-20261011-d-source-gerp",
        "object_sha256": "b843d9b8b2e7ee9323c0236a727bf45a2a910830e8270a760c31cc1384a576a9",
        "copy_kind": "xml",
        "media_type": "application/xml",
    },
    {
        "label": "biorxiv-jats-xml",
        "source_id": "part2-vaxign-esm-2024",
        "object_sha256": "b76fff917addd0e9ff8a2fc843496132ecf832d3ceef248e3edf2dbc78baab5f",
        "copy_kind": "xml",
        "media_type": "application/xml",
    },
]

TS_PARITY_SCRIPT = r"""
import fs from "node:fs";
import path from "node:path";
import { layerOf, walk } from __LAYER_MOD__;
import { canonicalJson, readGrid } from __GRID_MOD__;
import { assessmentKinds, buildDecider, extractSource, gridCandidates, systemKinds } from __EXTRACT_MOD__;
import { indexLayer } from __OFFSETS_MOD__;
import { readKind } from __RECORDS_MOD__;

interface Spec {
  label: string;
  mode: "file" | "store";
  source_id: string;
  file?: string;
  media_type: string;
  out_dir: string;
}

const [specFile, storeRoot] = process.argv.slice(2);
const specs: Spec[] = JSON.parse(fs.readFileSync(specFile, "utf8"));
const kinds = new Set<string>([...systemKinds, ...assessmentKinds]);
const named = [...kinds].sort().flatMap((kind) => readKind(kind, storeRoot));
const vocabRoot = fs.existsSync(path.join(storeRoot, "data", "vocab")) ? storeRoot : ".";
const decider = buildDecider(named, vocabRoot);

for (const spec of specs) {
  fs.mkdirSync(spec.out_dir, { recursive: true });
  const raw = fs.readFileSync(spec.file!);
  const tree = layerOf(raw, { mediaType: spec.media_type });
  let textBytes = Buffer.alloc(0);
  let textSha = "";
  let gridBytes = Buffer.alloc(0);
  let gridSha = "";
  for (const { node } of walk(tree)) {
    if (node.layer && !node.grid && textBytes.length === 0) {
      textBytes = node.layer.bytes;
      textSha = node.layer.output_sha256;
    }
    if (node.grid && gridBytes.length === 0) {
      gridBytes = node.grid.bytes;
      gridSha = node.grid.output_sha256;
    }
  }
  fs.writeFileSync(path.join(spec.out_dir, "layer.txt"), textBytes);
  fs.writeFileSync(path.join(spec.out_dir, "grid.json"), gridBytes);

  let candidates;
  if (spec.mode === "store") {
    candidates = extractSource(spec.source_id, decider, storeRoot).candidates;
  } else {
    const grid = readGrid(gridBytes.toString("utf8"));
    const index = indexLayer(textBytes.toString("utf8"), textSha, spec.media_type === "text/html" ? "html-text@1" : "europepmc-fulltext-xml@1");
    candidates = gridCandidates({
      decider,
      sourceId: spec.source_id,
      index,
      grid,
      gridLayerSha256: gridSha,
      sanity: "pass",
    }).candidates;
  }
  const candText = candidates.map((c) => canonicalJson(c)).join("\n") + (candidates.length ? "\n" : "");
  fs.writeFileSync(path.join(spec.out_dir, "candidates.jsonl"), candText, "utf8");
}
"""


def _read_cached_object(root: Path, obj_sha: str) -> bytes:
    roots = [root / "data" / "archive" / "cache"]
    env = os.environ.get("ARCHIVE_CACHE")
    if env:
        roots.append(Path(env))
    for base in roots:
        gz = base / obj_sha[:2] / f"{obj_sha}.gz"
        if gz.is_file():
            raw = gzip.decompress(gz.read_bytes())
            if hashlib.sha256(raw).hexdigest() != obj_sha:
                raise RuntimeError(f"hash mismatch for cached object {gz}")
            return raw
    raise FileNotFoundError(f"cached object {obj_sha} not found in {[str(r) for r in roots]}")


def _first_diff(label: str, kind: str, py_b: bytes, ts_b: bytes) -> str:
    limit = min(len(py_b), len(ts_b))
    at = next((i for i in range(limit) if py_b[i] != ts_b[i]), limit)
    return (
        f"{label} {kind} mismatch (py={len(py_b)} bytes, ts={len(ts_b)} bytes) at byte {at}: "
        f"py={py_b[max(0, at - 40):at + 80]!r} vs ts={ts_b[max(0, at - 40):at + 80]!r}"
    )


def run_parity(root: Path, sources: list[dict[str, str]]) -> None:
    tsx_bin = REPO_ROOT / "node_modules" / ".bin" / "tsx"
    if not tsx_bin.is_file():
        raise FileNotFoundError(f"TSX binary not found at {tsx_bin}; run in an environment with npm dependencies installed.")

    store_records = kb_extract.load_store_entities(root)
    with tempfile.TemporaryDirectory(prefix="reader-parity-") as tmp:
        tdir = Path(tmp)
        specs: list[dict[str, Any]] = []
        py_outputs: dict[str, tuple[bytes, bytes, bytes]] = {}

        # 1. Fixture files (XML and HTML).
        fixture_dir = REPO_ROOT / "kb" / "tests" / "fixtures" / "ingest_paper"
        for label, fname, ckind, mtype, sid in [
            ("fixture-xml", "paper.xml", "xml", "application/xml", "source-fixture-xml"),
            ("fixture-html", "paper.html", "html", "text/html", "source-fixture-html"),
        ]:
            raw = (fixture_dir / fname).read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            raw_path = tdir / f"{label}.raw"
            raw_path.write_bytes(raw)
            py_res = kb_extract.extract_markup_candidates(
                raw_bytes=raw,
                copy_kind=ckind,
                source_id=sid,
                obj_sha=sha,
                root=root,
                store_records=store_records,
            )
            cand_b = "".join(kb_extract.canonical_json(c) + "\n" for c in py_res["candidates"]).encode("utf-8")
            py_outputs[label] = (
                py_res["layer_text"].encode("utf-8"),
                py_res["grid_bytes"] or b"",
                cand_b,
            )
            specs.append(
                {
                    "label": label,
                    "mode": "file",
                    "source_id": sid,
                    "file": str(raw_path),
                    "media_type": mtype,
                    "out_dir": str(tdir / "ts_out" / label),
                }
            )

        # 2. Pinned real structured-text sources registered in the store.
        for src in sources:
            label = src["label"]
            raw = _read_cached_object(root, src["object_sha256"])
            raw_path = tdir / f"{label}.raw"
            raw_path.write_bytes(raw)
            py_res = kb_extract.extract_markup_candidates(
                raw_bytes=raw,
                copy_kind=src["copy_kind"],
                source_id=src["source_id"],
                obj_sha=src["object_sha256"],
                root=root,
                store_records=store_records,
            )
            cand_b = "".join(kb_extract.canonical_json(c) + "\n" for c in py_res["candidates"]).encode("utf-8")
            py_outputs[label] = (
                py_res["layer_text"].encode("utf-8"),
                py_res["grid_bytes"] or b"",
                cand_b,
            )
            specs.append(
                {
                    "label": label,
                    "mode": "store",
                    "source_id": src["source_id"],
                    "file": str(raw_path),
                    "media_type": src["media_type"],
                    "out_dir": str(tdir / "ts_out" / label),
                }
            )

        spec_file = tdir / "specs.json"
        spec_file.write_text(json.dumps(specs), encoding="utf-8")
        ts_runner = tdir / "parity.ts"
        script_src = (
            TS_PARITY_SCRIPT
            .replace("__LAYER_MOD__", json.dumps(str(REPO_ROOT / "shared" / "archive" / "layers" / "index.ts")))
            .replace("__GRID_MOD__", json.dumps(str(REPO_ROOT / "shared" / "archive" / "layers" / "grid" / "index.ts")))
            .replace("__EXTRACT_MOD__", json.dumps(str(REPO_ROOT / "shared" / "omics" / "extract" / "index.ts")))
            .replace("__OFFSETS_MOD__", json.dumps(str(REPO_ROOT / "shared" / "omics" / "spans" / "offsets.ts")))
            .replace("__RECORDS_MOD__", json.dumps(str(REPO_ROOT / "scripts" / "omics" / "records.ts")))
        )
        ts_runner.write_text(script_src, encoding="utf-8")
        proc = subprocess.run(
            [str(tsx_bin), str(ts_runner), str(spec_file), str(root)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"TypeScript parity runner failed:\n{proc.stderr}\n{proc.stdout}")

        diffs: list[str] = []
        for spec in specs:
            label = spec["label"]
            ts_dir = Path(spec["out_dir"])
            py_layer, py_grid, py_cand = py_outputs[label]
            ts_layer = (ts_dir / "layer.txt").read_bytes()
            ts_grid = (ts_dir / "grid.json").read_bytes()
            ts_cand = (ts_dir / "candidates.jsonl").read_bytes()
            if py_layer != ts_layer:
                diffs.append(_first_diff(label, "text-layer", py_layer, ts_layer))
            if py_grid != ts_grid:
                diffs.append(_first_diff(label, "grid", py_grid, ts_grid))
            if py_cand != ts_cand:
                diffs.append(_first_diff(label, "candidates.jsonl", py_cand, ts_cand))
            if py_layer == ts_layer and py_grid == ts_grid and py_cand == ts_cand:
                n_cand = len(py_cand.splitlines())
                print(f"PARITY OK [{label}] ({spec['source_id']}): layer={len(py_layer)}B grid={len(py_grid)}B candidates={n_cand}")

        if diffs:
            raise AssertionError("Reader parity failures:\n" + "\n".join(diffs))


def main() -> int:
    parser = argparse.ArgumentParser(description="Check byte-level parity between kb/extract.py and TypeScript readers.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root containing store and registry.")
    args = parser.parse_args()
    run_parity(args.root.resolve(), DEFAULT_REAL_SOURCES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
