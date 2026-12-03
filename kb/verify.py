"""Independent two-reader verifier for promoted benchmark tables.

Takes an ingestion output (`ingest.json` and `candidates.jsonl`) and its
promoted batch (`batch.jsonl` and optionally `promote.json`), re-reads the raw
source artifact and text layer independently of `kb/extract.py` and
`kb/promote.py`, checks row, column, metric, direction, unit, split and parent
model grounding for each promoted table, combines a deterministic reader with a
model reader, stores content-addressed per-table verdicts under
`data/omics/reviews/table-verdicts/`, and optionally applies `cleared` verdicts
only through `npm run records -- change`.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import html.parser
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable


VERIFIER_VERSION = "kb/verify.py@1"
VERDICT_VERSION_DIR = "v1"
VERDICT_STORE_REL = Path("data/omics/reviews/table-verdicts")
DETERMINISTIC_READER_ID = "deterministic:independent-source-and-text-layer@1"
PROMPT_REL_PATH = Path("prompts/verify/table.v1.md")
DEFAULT_MODEL = os.environ.get("REWIRE_VERIFY_MODEL") or os.environ.get("ANTHROPIC_MODEL") or "claude-haiku-4-5-20251001"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
PROMOTED_BY_VALUE = "kb/promote.py"
VERIFY_REVIEW_METHOD = "two-reader-table-verification"
VERIFY_REVIEW_AGENT = "rewire-table-verifier"

SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
RECORD_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SPLIT_NUM_RE = re.compile(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?")
ROW_COL_LOCATOR_RE = re.compile(r"(row|column)\s+'([^']+)'")
TABLE_LOCATOR_RE = re.compile(r"^((?:Supplementary |Extended Data |Appendix )?Table\s+[A-Za-z0-9.-]+)", re.IGNORECASE)
SUP_TAG_SUFFIX_RE = re.compile(r"^(.*?)(?:[*†‡§¶]+)$")


@dataclass
class TableCell:
    row: int
    col: int
    text: str


@dataclass
class ParsedTable:
    table_index: int
    label: str
    caption: str
    header_rows: int
    column_headers: list[list[str]]
    rows: list[list[str]]
    footnotes: list[str]
    source_format: str
    text_block: str


@dataclass
class VocabRules:
    metric_aliases: dict[str, set[str]]
    metric_default_direction: dict[str, str]
    unit_keys: set[str]
    unit_aliases: dict[str, str]


@dataclass
class ClaimSpec:
    result_id: str
    candidate_id: str
    source_id: str
    artifact_sha256: str
    table_index: int
    table_label: str
    row_label: str
    column_header: list[str]
    reported_system: str
    system_id: str
    system_kind: str
    metric: str
    metric_direction: str
    unit: str
    unit_detail: str
    metric_qualifier: str
    split: str
    printed_value: str
    numeric_value: str
    source_locator: str
    span_exact: str
    span_layer_sha256: str
    span_start: int | None
    span_end: int | None
    pipeline_condition: str


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def _norm_key(text: str) -> str:
    cleaned = _norm_ws(text).lower()
    cleaned = re.sub(r"[\u2010-\u2015]", "-", cleaned)
    cleaned = re.sub(r"\s*\((?:ours|our model|proposed)\)\s*", " ", cleaned)
    cleaned = re.sub(r"[*†‡§¶]+$", "", cleaned)
    cleaned = re.sub(r"[^a-z0-9.%+-]+", " ", cleaned)
    return _norm_ws(cleaned)


def _strip_parens_and_arrows(text: str) -> str:
    out = re.sub(r"\([^)]*\)", " ", text or "")
    out = re.sub(r"[↑↓]", " ", out)
    return _norm_key(out)


def _load_ttl_blocks(path: Path) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    blocks: list[tuple[str, str]] = []
    cur_key: str | None = None
    cur_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("@prefix") or line.startswith("#"):
            continue
        m = re.match(r"^:([A-Za-z0-9_-]+)\s+a\s+skos:Concept\b", line)
        if m:
            if cur_key is not None:
                blocks.append((cur_key, "\n".join(cur_lines)))
            cur_key = m.group(1)
            cur_lines = [line]
        elif cur_key is not None:
            cur_lines.append(line)
            if line.endswith(" ."):
                blocks.append((cur_key, "\n".join(cur_lines)))
                cur_key = None
                cur_lines = []
    if cur_key is not None:
        blocks.append((cur_key, "\n".join(cur_lines)))
    return blocks


def load_vocab_rules(root: Path) -> VocabRules:
    repo_root = Path(__file__).resolve().parent.parent
    vocab_dir = (root / "data/vocab") if (root / "data/vocab/metric.ttl").exists() else (repo_root / "data/vocab")
    metric_aliases: dict[str, set[str]] = {}
    metric_dir: dict[str, str] = {}

    def add_alias(alias: str, concept: str) -> None:
        key = _norm_key(alias)
        if not key:
            return
        metric_aliases.setdefault(key, set()).add(concept)

    for key, body in _load_ttl_blocks(vocab_dir / "metric.ttl"):
        add_alias(key.replace("-", " "), key)
        add_alias(key, key)
        for label in re.findall(r'skos:(?:pref|alt)Label\s+"([^"]+)"', body):
            add_alias(label, key)
        dir_m = re.search(r"rb:defaultDirection\s+<[^>]*/direction/([A-Za-z0-9_-]+)>", body)
        if dir_m:
            metric_dir[key] = dir_m.group(1)

    extra_metric_aliases = {
        "auroc": ["roc-auc", "roc auc", "auc-roc", "auc roc", "auroc", "roc", "area under roc", "area under the receiver operating characteristic curve"],
        "auprc": ["pr-auc", "pr auc", "auc-pr", "auc pr", "auprc", "aupr", "area under pr", "area under precision-recall"],
        "average-precision": ["ap", "average precision"],
        "accuracy": ["acc", "accuracy", "top-1 acc"],
        "f1-score": ["f1", "f1 score", "f1-score", "f-score"],
        "macro-f1": ["macro f1", "macro-f1", "f1 macro"],
        "weighted-f1": ["weighted f1", "weighted-f1", "w-f1"],
        "matthews-correlation-coefficient": ["mcc", "matthews", "matthews correlation"],
        "pearson-correlation": ["pearson", "pearson r", "pearson's r", "r", "pcc"],
        "spearman-correlation": ["spearman", "spearman rho", "spearman's rho", "rho", "srcc", "scc"],
        "pearson-r-squared": ["r2", "r^2", "r-squared"],
        "root-mean-squared-error": ["rmse", "rms error", "root mean squared error", "root mean square error"],
        "mean-absolute-error": ["mae", "mean absolute error"],
        "mean-squared-error": ["mse", "mean squared error"],
        "precision": ["prec", "precision", "ppv"],
        "recall": ["recall", "sensitivity", "tpr"],
        "specificity": ["spec", "specificity", "tnr"],
        "tm-score": ["tm-score", "tm score", "tm"],
        "rmsd": ["rmsd"],
        "precision-at-k": ["p@k", "precision@k"],
        "recall-at-k": ["r@k", "recall@k"],
    }
    for concept, aliases in extra_metric_aliases.items():
        if concept in metric_dir or concept.replace("-", " ") in metric_aliases:
            for alias in aliases:
                add_alias(alias, concept)

    unit_keys: set[str] = set()
    unit_aliases: dict[str, str] = {}
    for key, body in _load_ttl_blocks(vocab_dir / "unit.ttl"):
        unit_keys.add(key)
        unit_aliases[_norm_key(key)] = key
        unit_aliases[_norm_key(key.replace("-", " "))] = key
        for label in re.findall(r'skos:(?:pref|alt)Label\s+"([^"]+)"', body):
            unit_aliases[_norm_key(label)] = key

    unit_aliases.update({
        "%": "percent",
        "pct": "percent",
        "percentage": "percent",
        "kcal/mol": "kilocalorie-per-mole",
        "kcal mol-1": "kilocalorie-per-mole",
        "ms": "millisecond",
        "msec": "millisecond",
        "sec": "second",
        "s": "second",
        "ev": "electronvolt",
        "angstrom": "angstrom",
        "nm": "nanometre",
        "um": "micromolar",
        "gb": "gigabyte",
        "mb": "megabyte",
    })

    return VocabRules(
        metric_aliases=metric_aliases,
        metric_default_direction=metric_dir,
        unit_keys=unit_keys,
        unit_aliases=unit_aliases,
    )


def resolve_archive_object(root: Path, sha256_key: str, origin_url: str = "") -> bytes | None:
    """Locate and SHA-verify raw source bytes from archive cache or local fixture."""
    if not SHA256_RE.match(sha256_key or ""):
        return None
    candidates: list[Path] = []
    cache_env = os.environ.get("ARCHIVE_CACHE")
    if cache_env:
        candidates.append(Path(cache_env) / sha256_key[:2] / f"{sha256_key}.gz")
    candidates.append(root / "data" / "archive" / "cache" / sha256_key[:2] / f"{sha256_key}.gz")
    for gz_path in candidates:
        if gz_path.is_file():
            raw = gzip.decompress(gz_path.read_bytes())
            if _sha256_bytes(raw) == sha256_key:
                return raw
            raise ValueError(f"Archive cache hash mismatch for {gz_path}")
    prefix = "https://inbox.rewire.it/local/"
    if origin_url.startswith(prefix):
        rel = origin_url[len(prefix):].lstrip("/")
        local_path = (root / rel).resolve()
        try:
            local_path.relative_to(root.resolve())
        except ValueError:
            local_path = None
        if local_path is not None and local_path.is_file():
            raw = local_path.read_bytes()
            if _sha256_bytes(raw) == sha256_key:
                return raw
    return None


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _xml_inline_text(elem: ET.Element) -> str:
    """Collect visible text in an XML element independently of kb/extract.py."""
    parts: list[str] = []
    block_tags = {"p", "break", "br", "tr", "div", "li"}

    def walk(node: ET.Element) -> None:
        tag = _local_tag(node.tag).lower()
        if tag in {"break", "br"}:
            parts.append(" ")
        if node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
            if _local_tag(child.tag).lower() in block_tags:
                parts.append(" ")
            if child.tail:
                parts.append(child.tail)

    walk(elem)
    return _norm_ws("".join(parts))


def _expand_tr_rows(tr_elems: list[ET.Element], cell_text_fn: Callable[[ET.Element], str]) -> list[list[str]]:
    """Build a dense 2D string grid honoring rowspan and colspan."""
    grid: list[list[str]] = []
    occupied: dict[tuple[int, int], str] = {}
    max_cols = 0

    for r_idx, tr in enumerate(tr_elems):
        row_cells: dict[int, str] = {}
        c_idx = 0
        for cell in tr:
            if _local_tag(cell.tag).lower() not in {"th", "td"}:
                continue
            while (r_idx, c_idx) in occupied:
                row_cells[c_idx] = occupied[(r_idx, c_idx)]
                c_idx += 1
            text = cell_text_fn(cell)
            try:
                rowspan = max(1, int(cell.attrib.get("rowspan") or "1"))
            except ValueError:
                rowspan = 1
            try:
                colspan = max(1, int(cell.attrib.get("colspan") or "1"))
            except ValueError:
                colspan = 1
            for dc in range(colspan):
                row_cells[c_idx + dc] = text
                for dr in range(1, rowspan):
                    occupied[(r_idx + dr, c_idx + dc)] = text
            c_idx += colspan
            max_cols = max(max_cols, c_idx)
        while (r_idx, c_idx) in occupied:
            row_cells[c_idx] = occupied[(r_idx, c_idx)]
            c_idx += 1
            max_cols = max(max_cols, c_idx)
        grid.append([row_cells.get(col, "") for col in range(max_cols)])

    for row in grid:
        if len(row) < max_cols:
            row.extend([""] * (max_cols - len(row)))
    return grid


def _build_column_headers(all_rows: list[list[str]], header_count: int) -> list[list[str]]:
    if not all_rows:
        return []
    ncols = len(all_rows[0])
    count = min(max(header_count, 0), len(all_rows))
    headers: list[list[str]] = []
    for c in range(ncols):
        path_parts: list[str] = []
        for r in range(count):
            val = all_rows[r][c]
            if val and (not path_parts or path_parts[-1] != val):
                path_parts.append(val)
        headers.append(path_parts)
    return headers


def _format_table_text(label: str, caption: str, col_headers: list[list[str]], body_rows: list[list[str]], footnotes: list[str]) -> str:
    lines: list[str] = []
    head_line = " - ".join(p for p in (label, caption) if p)
    if head_line:
        lines.append(head_line)
    if col_headers:
        lines.append("Columns: " + " | ".join(" / ".join(h) if h else f"col_{i}" for i, h in enumerate(col_headers)))
    for r in body_rows:
        lines.append(" | ".join(r))
    if footnotes:
        lines.append("Footnotes: " + " ; ".join(footnotes))
    return "\n".join(lines)


def _parse_jats_xml_tables(raw_bytes: bytes) -> tuple[list[ParsedTable], str]:
    root = ET.fromstring(raw_bytes.decode("utf-8", errors="replace"))
    full_text = _norm_ws(" ".join(root.itertext()))
    tables: list[ParsedTable] = []

    seen_table_elems: set[int] = set()
    for tw in root.iter():
        if _local_tag(tw.tag).lower() != "table-wrap":
            continue
        tbl = next((el for el in tw.iter() if _local_tag(el.tag).lower() == "table"), None)
        if tbl is None:
            continue
        seen_table_elems.add(id(tbl))
        label_el = next((el for el in tw if _local_tag(el.tag).lower() == "label"), None)
        cap_el = next((el for el in tw if _local_tag(el.tag).lower() == "caption"), None)
        label = _xml_inline_text(label_el) if label_el is not None else ""
        caption = _xml_inline_text(cap_el) if cap_el is not None else ""
        footnotes: list[str] = []
        for fn_wrap in tw:
            if _local_tag(fn_wrap.tag).lower() == "table-wrap-foot":
                fn_text = _xml_inline_text(fn_wrap)
                if fn_text:
                    footnotes.append(fn_text)

        thead_trs: list[ET.Element] = []
        tbody_trs: list[ET.Element] = []
        for child in tbl:
            ctag = _local_tag(child.tag).lower()
            if ctag == "thead":
                thead_trs.extend(tr for tr in child if _local_tag(tr.tag).lower() == "tr")
            elif ctag == "tbody":
                tbody_trs.extend(tr for tr in child if _local_tag(tr.tag).lower() == "tr")
            elif ctag == "tr":
                tbody_trs.append(child)

        if not thead_trs and tbody_trs:
            # Promote leading rows whose cells are all <th>.
            while tbody_trs:
                cells = [c for c in tbody_trs[0] if _local_tag(c.tag).lower() in {"th", "td"}]
                if cells and all(_local_tag(c.tag).lower() == "th" for c in cells):
                    thead_trs.append(tbody_trs.pop(0))
                else:
                    break

        combined = _expand_tr_rows(thead_trs + tbody_trs, _xml_inline_text)
        header_count = len(thead_trs) if thead_trs else (1 if combined else 0)
        col_headers = _build_column_headers(combined, header_count)
        body_rows = combined[header_count:] if combined else []
        idx = len(tables)
        if not label:
            label = f"Table {idx + 1}"
        tables.append(ParsedTable(
            table_index=idx,
            label=label,
            caption=caption,
            header_rows=header_count,
            column_headers=col_headers,
            rows=body_rows,
            footnotes=footnotes,
            source_format="jats_xml",
            text_block=_format_table_text(label, caption, col_headers, body_rows, footnotes),
        ))

    return tables, full_text


class _HtmlTableParser(html.parser.HTMLParser):
    IGNORED = {"script", "style", "nav", "aside", "footer", "header", "svg", "template", "iframe", "noscript", "canvas", "dialog"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ignore_depth = 0
        self.text_tokens: list[str] = []
        self.tables: list[dict[str, Any]] = []
        self.cur_table: dict[str, Any] | None = None
        self.in_caption = False
        self.caption_parts: list[str] = []
        self.section: str = "body"
        self.in_row = False
        self.cur_row: list[dict[str, Any]] = []
        self.cur_cell: dict[str, Any] | None = None
        self.last_p_parts: list[str] = []
        self.capturing_p = False
        self.recent_paragraphs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.IGNORED:
            self.ignore_depth += 1
            return
        if self.ignore_depth:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in {"p", "figcaption", "h1", "h2", "h3", "h4"} and self.cur_table is None:
            self.capturing_p = True
            self.last_p_parts = []
        if t == "table" and self.cur_table is None:
            preceding = ""
            for cand in reversed(self.recent_paragraphs[-3:]):
                if re.match(r"^(?:Supplementary |Extended Data )?Table\s+", cand, re.IGNORECASE):
                    preceding = cand
                    break
            self.cur_table = {"caption": "", "preceding": preceding, "thead": [], "tbody": []}
            self.section = "body"
        elif self.cur_table is not None:
            if t == "caption":
                self.in_caption = True
                self.caption_parts = []
            elif t == "thead":
                self.section = "head"
            elif t == "tbody":
                self.section = "body"
            elif t == "tr":
                self.in_row = True
                self.cur_row = []
            elif t in {"th", "td"} and self.in_row:
                self.cur_cell = {
                    "tag": t,
                    "rowspan": attr_map.get("rowspan", "1"),
                    "colspan": attr_map.get("colspan", "1"),
                    "parts": [],
                }
            elif t == "br" and self.cur_cell is not None:
                self.cur_cell["parts"].append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.IGNORED:
            self.ignore_depth = max(0, self.ignore_depth - 1)
            return
        if self.ignore_depth:
            return
        if t in {"p", "figcaption", "h1", "h2", "h3", "h4"} and self.capturing_p:
            para = _norm_ws("".join(self.last_p_parts))
            if para:
                self.recent_paragraphs.append(para)
            self.capturing_p = False
            self.last_p_parts = []
        if self.cur_table is None:
            return
        if t == "caption":
            self.cur_table["caption"] = _norm_ws("".join(self.caption_parts))
            self.in_caption = False
        elif t in {"th", "td"} and self.cur_cell is not None:
            self.cur_cell["text"] = _norm_ws("".join(self.cur_cell["parts"]))
            self.cur_row.append(self.cur_cell)
            self.cur_cell = None
        elif t == "tr" and self.in_row:
            if self.cur_row:
                if self.section == "head":
                    self.cur_table["thead"].append(self.cur_row)
                else:
                    self.cur_table["tbody"].append(self.cur_row)
            self.in_row = False
            self.cur_row = []
        elif t in {"thead", "tbody"}:
            self.section = "body"
        elif t == "table":
            self.tables.append(self.cur_table)
            self.cur_table = None

    def handle_data(self, data: str) -> None:
        if self.ignore_depth:
            return
        self.text_tokens.append(data)
        if self.capturing_p:
            self.last_p_parts.append(data)
        if self.in_caption:
            self.caption_parts.append(data)
        if self.cur_cell is not None:
            self.cur_cell["parts"].append(data)


def _expand_dict_rows(rows: list[list[dict[str, Any]]]) -> list[list[str]]:
    grid: list[list[str]] = []
    occupied: dict[tuple[int, int], str] = {}
    max_cols = 0
    for r_idx, row in enumerate(rows):
        row_cells: dict[int, str] = {}
        c_idx = 0
        for cell in row:
            while (r_idx, c_idx) in occupied:
                row_cells[c_idx] = occupied[(r_idx, c_idx)]
                c_idx += 1
            text = cell["text"]
            try:
                rowspan = max(1, int(cell.get("rowspan") or "1"))
            except ValueError:
                rowspan = 1
            try:
                colspan = max(1, int(cell.get("colspan") or "1"))
            except ValueError:
                colspan = 1
            for dc in range(colspan):
                row_cells[c_idx + dc] = text
                for dr in range(1, rowspan):
                    occupied[(r_idx + dr, c_idx + dc)] = text
            c_idx += colspan
            max_cols = max(max_cols, c_idx)
        while (r_idx, c_idx) in occupied:
            row_cells[c_idx] = occupied[(r_idx, c_idx)]
            c_idx += 1
            max_cols = max(max_cols, c_idx)
        grid.append([row_cells.get(c, "") for c in range(max_cols)])
    for row in grid:
        if len(row) < max_cols:
            row.extend([""] * (max_cols - len(row)))
    return grid


def _parse_html_tables(raw_bytes: bytes) -> tuple[list[ParsedTable], str]:
    parser = _HtmlTableParser()
    parser.feed(raw_bytes.decode("utf-8", errors="replace"))
    parser.close()
    full_text = _norm_ws(" ".join(parser.text_tokens))
    tables: list[ParsedTable] = []
    for raw_tbl in parser.tables:
        thead = list(raw_tbl["thead"])
        tbody = list(raw_tbl["tbody"])
        while not thead and tbody and all(c["tag"] == "th" for c in tbody[0]):
            thead.append(tbody.pop(0))
        combined = _expand_dict_rows(thead + tbody)
        header_count = len(thead) if thead else (1 if combined else 0)
        col_headers = _build_column_headers(combined, header_count)
        body_rows = combined[header_count:] if combined else []
        raw_cap = raw_tbl["caption"] or raw_tbl["preceding"]
        label = f"Table {len(tables) + 1}"
        caption = raw_cap
        m = re.match(r"^((?:Supplementary |Extended Data |Appendix )?Table\s+[A-Za-z0-9.-]+)\s*[:.]\s*(.*)$", raw_cap, re.IGNORECASE)
        if m:
            label = m.group(1).strip()
            caption = m.group(2).strip()
        tables.append(ParsedTable(
            table_index=len(tables),
            label=label,
            caption=caption,
            header_rows=header_count,
            column_headers=col_headers,
            rows=body_rows,
            footnotes=[],
            source_format="html",
            text_block=_format_table_text(label, caption, col_headers, body_rows, []),
        ))
    return tables, full_text


def _parse_ooxml_tables(raw_bytes: bytes) -> tuple[list[ParsedTable], str]:
    tables: list[ParsedTable] = []
    all_lines: list[str] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if _local_tag(si.tag) == "si":
                    shared_strings.append(_norm_ws("".join(si.itertext())))
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_names = [el.attrib.get("name", f"Sheet {i + 1}") for i, el in enumerate(wb_root.iter()) if _local_tag(el.tag) == "sheet"]
        sheet_files = sorted(n for n in zf.namelist() if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))
        for idx, sheet_path in enumerate(sheet_files):
            label = sheet_names[idx] if idx < len(sheet_names) else f"Table {idx + 1}"
            s_root = ET.fromstring(zf.read(sheet_path))
            rows: list[list[str]] = []
            for row_el in s_root.iter():
                if _local_tag(row_el.tag) != "row":
                    continue
                row_vals: list[str] = []
                for c_el in row_el:
                    if _local_tag(c_el.tag) != "c":
                        continue
                    ctype = c_el.attrib.get("t", "")
                    v_el = next((ch for ch in c_el if _local_tag(ch.tag) == "v"), None)
                    val = v_el.text if (v_el is not None and v_el.text is not None) else ""
                    if ctype == "s" and val.isdigit() and int(val) < len(shared_strings):
                        val = shared_strings[int(val)]
                    elif ctype == "inlineStr":
                        val = _norm_ws("".join(c_el.itertext()))
                    row_vals.append(_norm_ws(val))
                if any(row_vals):
                    rows.append(row_vals)
                    all_lines.append(" | ".join(row_vals))
            if not rows:
                continue
            width = max(len(r) for r in rows)
            norm_rows = [r + [""] * (width - len(r)) for r in rows]
            col_headers = _build_column_headers(norm_rows, 1)
            body_rows = norm_rows[1:]
            tables.append(ParsedTable(
                table_index=len(tables),
                label=label,
                caption=label,
                header_rows=1,
                column_headers=col_headers,
                rows=body_rows,
                footnotes=[],
                source_format="xlsx",
                text_block=_format_table_text(label, "", col_headers, body_rows, []),
            ))
    return tables, _norm_ws(" ".join(all_lines))


def _parse_delimited_tables(raw_bytes: bytes, media_type: str) -> tuple[list[ParsedTable], str]:
    text = raw_bytes.decode("utf-8", errors="replace")
    delim = "\t" if "tab" in media_type or "\t" in text[:4096] else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows = [[_norm_ws(c) for c in row] for row in reader if any(_norm_ws(c) for c in row)]
    if not rows:
        return [], _norm_ws(text)
    width = max(len(r) for r in rows)
    norm_rows = [r + [""] * (width - len(r)) for r in rows]
    col_headers = _build_column_headers(norm_rows, 1)
    body_rows = norm_rows[1:]
    tbl = ParsedTable(
        table_index=0,
        label="Table 1",
        caption="",
        header_rows=1,
        column_headers=col_headers,
        rows=body_rows,
        footnotes=[],
        source_format="delimited",
        text_block=_format_table_text("Table 1", "", col_headers, body_rows, []),
    )
    return [tbl], _norm_ws(text)


def parse_source_document(raw_bytes: bytes, media_type: str) -> tuple[list[ParsedTable], str]:
    """Parse tables and plain full text independently of kb/extract.py."""
    mt = (media_type or "").lower()
    if "spreadsheetml" in mt or "excel" in mt or raw_bytes[:2] == b"PK":
        return _parse_ooxml_tables(raw_bytes)
    if "xml" in mt or raw_bytes.lstrip().startswith(b"<article") or raw_bytes.lstrip().startswith(b"<?xml"):
        return _parse_jats_xml_tables(raw_bytes)
    if "html" in mt:
        return _parse_html_tables(raw_bytes)
    if "tab-separated" in mt or "csv" in mt or "text/plain" in mt:
        return _parse_delimited_tables(raw_bytes, mt)
    raise ValueError(f"Unsupported media type for independent table verification: {media_type}")


def compute_table_content_hash(
    *,
    verifier_version: str,
    source_id: str,
    artifact_sha256: str,
    table_index: int,
    results: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
) -> str:
    """Compute a deterministic content hash covering all scientific claims in a table.

    Excludes mutable post-verification review fields (`status` and
    `attributes.review`) so applying a `cleared` verdict via `records -- change`
    keeps the hash valid, while any change to value, row, column, metric,
    direction, unit, split, locator, span, or links invalidates the verdict.
    """
    canonical_results: list[dict[str, Any]] = []
    referenced: dict[str, dict[str, Any]] = {}

    def snapshot_record(rec: dict[str, Any], *, keep_status: bool) -> dict[str, Any]:
        attrs = dict(rec.get("attributes") or {})
        attrs.pop("review", None)
        snap: dict[str, Any] = {
            "id": rec.get("id"),
            "kind": rec.get("kind"),
            "name": rec.get("name"),
            "source_ids": sorted(rec.get("source_ids") or []),
            "links": sorted([list((lnk.get("relation"), lnk.get("target_id"))) for lnk in (rec.get("links") or [])]),
            "attributes": attrs,
        }
        if keep_status:
            snap["status"] = rec.get("status")
        return snap

    for res in sorted(results, key=lambda r: str(r.get("id") or "")):
        canonical_results.append(snapshot_record(res, keep_status=False))
        eval_id = next((l.get("target_id") for l in (res.get("links") or []) if l.get("relation") == "evaluation"), None)
        if eval_id and eval_id in records_by_id:
            ev = records_by_id[eval_id]
            referenced.setdefault(eval_id, snapshot_record(ev, keep_status=False))
            for link in ev.get("links") or []:
                tid = link.get("target_id")
                if tid and tid in records_by_id:
                    target = records_by_id[tid]
                    referenced.setdefault(tid, snapshot_record(target, keep_status=False))
                    # Also bind one parent hop so parent grounding changes invalidate verdicts.
                    for p_link in target.get("links") or []:
                        ptid = p_link.get("target_id")
                        if ptid and ptid in records_by_id:
                            referenced.setdefault(ptid, {
                                "id": records_by_id[ptid].get("id"),
                                "kind": records_by_id[ptid].get("kind"),
                                "status": records_by_id[ptid].get("status"),
                                "links": sorted([list((pl.get("relation"), pl.get("target_id"))) for pl in (records_by_id[ptid].get("links") or [])]),
                            })

    payload = {
        "verifier_version": verifier_version,
        "source_id": source_id,
        "artifact_sha256": artifact_sha256,
        "table_index": table_index,
        "results": canonical_results,
        "referenced": [referenced[k] for k in sorted(referenced)],
    }
    return _sha256_text(_canonical_json(payload))


def load_store_records(root: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for folder in (root / "data" / "entities", root / "data" / "evidence"):
        if not folder.exists():
            continue
        for jsonl in sorted(folder.rglob("*.jsonl")):
            for line in jsonl.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                rid = rec.get("id")
                if rid:
                    records[rid] = rec
    return records


def load_db_records(db_path: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    if not db_path.is_file():
        return records
    conn = sqlite3.connect(str(db_path))
    try:
        links_by_src: dict[str, list[dict[str, str]]] = {}
        try:
            for src, rel, tgt in conn.execute("SELECT from_id, relation, to_id FROM link"):
                links_by_src.setdefault(src, []).append({"relation": rel, "target_id": tgt})
        except sqlite3.Error:
            pass
        for rid, kind, name, status in conn.execute("SELECT id, kind, name, status FROM record"):
            records[rid] = {
                "id": rid,
                "kind": kind,
                "name": name,
                "status": status,
                "attributes": {},
                "links": links_by_src.get(rid, []),
                "source_ids": [],
            }
    finally:
        conn.close()
    return records


def check_configuration_grounding(system_id: str, records_by_id: dict[str, dict[str, Any]]) -> tuple[bool, str]:
    """Reject unparented configurations so they never reach a board via clearing."""
    sys_rec = records_by_id.get(system_id)
    if not sys_rec:
        return False, "configuration is not grounded"
    kind = sys_rec.get("kind")
    if kind in {"model", "method", "pipeline", "service"}:
        return True, ""
    if kind != "configuration":
        return False, "configuration is not grounded"

    parent_relations = {"configuration_of", "variant_of", "family", "alias_of"}
    visited = {system_id}
    queue = [link.get("target_id") for link in (sys_rec.get("links") or []) if link.get("relation") in parent_relations]
    while queue:
        cur_id = queue.pop(0)
        if not cur_id or cur_id in visited:
            continue
        visited.add(cur_id)
        cur = records_by_id.get(cur_id)
        if not cur or cur.get("status") in {"excluded", "superseded"}:
            continue
        if cur.get("kind") in {"model", "method", "pipeline", "service"}:
            return True, ""
        if cur.get("kind") == "configuration":
            for link in cur.get("links") or []:
                if link.get("relation") in parent_relations:
                    queue.append(link.get("target_id"))
    return False, "configuration is not grounded"


def _parse_locator_selectors(locator: str) -> tuple[str, str, str]:
    table_m = TABLE_LOCATOR_RE.match((locator or "").strip())
    table_lbl = table_m.group(1).strip() if table_m else ""
    row_lbl = ""
    col_lbl = ""
    for kind, val in ROW_COL_LOCATOR_RE.findall(locator or ""):
        if kind == "row":
            row_lbl = val
        elif kind == "column":
            col_lbl = val
    return table_lbl, row_lbl, col_lbl


def _extract_leading_number(text: str) -> Decimal | None:
    cleaned = (text or "").replace(",", "").replace("±", " +/- ").strip()
    m = SPLIT_NUM_RE.search(cleaned)
    if not m:
        return None
    try:
        return Decimal(m.group(0))
    except InvalidOperation:
        return None


def _cell_matches_printed_value(cell_text: str, printed_value: str, numeric_value: str) -> tuple[bool, str]:
    cell_norm = _norm_ws(cell_text)
    printed_norm = _norm_ws(printed_value)
    if not printed_norm:
        return False, "claimed printed_value is empty"

    cell_no_fn = SUP_TAG_SUFFIX_RE.sub(r"\1", cell_norm).strip()
    if cell_norm == printed_norm or cell_no_fn == printed_norm:
        pass
    else:
        # Handle inline footnote text joined without spaces vs spaced.
        cell_compact = re.sub(r"\s+", "", cell_no_fn)
        printed_compact = re.sub(r"\s+", "", printed_norm)
        if cell_compact != printed_compact:
            cell_num = _extract_leading_number(cell_no_fn)
            printed_num = _extract_leading_number(printed_norm)
            if cell_num is None or printed_num is None or cell_num != printed_num:
                return False, f"value mismatch: table cell prints '{cell_norm}', record claims '{printed_norm}'"
            return False, f"printed_value mismatch: table cell prints '{cell_norm}', record claims '{printed_norm}'"

    if numeric_value:
        try:
            claimed_dec = Decimal(numeric_value.strip())
        except InvalidOperation:
            return False, f"invalid numeric_value '{numeric_value}'"
        cell_num = _extract_leading_number(cell_no_fn)
        printed_num = _extract_leading_number(printed_norm)
        if printed_num is None or printed_num != claimed_dec:
            return False, f"numeric_value mismatch: printed_value '{printed_norm}' disagrees with numeric_value '{numeric_value}'"
        if cell_num is None or cell_num != claimed_dec:
            return False, f"numeric_value mismatch: cell '{cell_norm}' disagrees with numeric_value '{numeric_value}'"
    return True, ""


def _resolve_metrics_in_text(text: str, vocab: VocabRules) -> set[str]:
    candidates = {_norm_key(text), _strip_parens_and_arrows(text)}
    matched: set[str] = set()
    for cand in list(candidates):
        if not cand:
            continue
        if cand in vocab.metric_aliases:
            matched.update(vocab.metric_aliases[cand])
        for tok in re.split(r"[,;/|]+", cand):
            tok_norm = _norm_key(tok)
            if tok_norm in vocab.metric_aliases:
                matched.update(vocab.metric_aliases[tok_norm])
    # Also scan known multi-word and single-word metric phrases by word boundary.
    padded = f" {_strip_parens_and_arrows(text)} "
    if not matched:
        for alias, concepts in vocab.metric_aliases.items():
            if len(alias) >= 3 and f" {alias} " in padded:
                matched.update(concepts)
    return matched


def _detect_unit_hint(cell_text: str, header_parts: list[str], caption: str, metric: str, vocab: VocabRules) -> str | None:
    cell_norm = _norm_ws(cell_text)
    header_joined = " ".join(header_parts)
    combined_local = f"{header_joined} {cell_norm}"

    if "%" in cell_norm or "(%)" in header_joined or re.search(r"\bpercent(?:age)?\b", header_joined, re.IGNORECASE):
        return "percent"

    paren_tokens = re.findall(r"\(([^)]+)\)", header_joined + " " + caption)
    for token in paren_tokens:
        tkey = _norm_key(token)
        if tkey in vocab.unit_aliases:
            return vocab.unit_aliases[tkey]

    slash_m = re.search(r"\b(kcal/mol|kJ/mol|ms|sec|bp|kb|mb|gb)\b", combined_local, re.IGNORECASE)
    if slash_m:
        tkey = _norm_key(slash_m.group(1))
        if tkey in vocab.unit_aliases:
            return vocab.unit_aliases[tkey]
    return None


def _extract_split_buckets(text: str) -> set[str]:
    low = _norm_ws(text).lower()
    if not low:
        return set()
    buckets: set[str] = set()
    if re.search(r"\b(?:held[\s-]?out|hold[\s-]?out|holdout)\b", low):
        buckets.add("held_out")
    if re.search(r"\b(?:test(?:ing)?(?:\s+set)?|independent\s+test|external\s+test)\b", low):
        buckets.add("test")
    if re.search(r"\b(?:valid(?:ation)?(?:\s+set)?|val(?:\s+set)?|dev(?:\s+set)?|development)\b", low):
        buckets.add("validation")
    if re.search(r"\b(?:train(?:ing)?(?:\s+set)?)\b", low):
        buckets.add("train")
    fold_m = re.search(r"\b(\d+)[\s-]*fold\b", low)
    if fold_m:
        buckets.add(f"cv:{fold_m.group(1)}fold")
    elif re.search(r"\b(?:cross[\s-]?validation|leave[\s-]*one[\s-]*out|loocv)\b", low):
        buckets.add("cv")
    return buckets


def _match_header_path(col_headers: list[list[str]], col_selector: str) -> list[int]:
    if not col_selector:
        return []
    target = _norm_key(col_selector)
    exact_matches: list[int] = []
    leaf_matches: list[int] = []
    for idx, path_parts in enumerate(col_headers):
        joined = _norm_key(" / ".join(path_parts))
        leaf = _norm_key(path_parts[-1]) if path_parts else ""
        if joined == target:
            exact_matches.append(idx)
        elif leaf == target or any(_norm_key(p) == target for p in path_parts):
            leaf_matches.append(idx)
    return exact_matches or leaf_matches


def _match_rows(rows: list[list[str]], row_selector: str) -> list[int]:
    if not row_selector:
        return []
    target = _norm_key(row_selector)
    hits: list[int] = []
    for r_idx, row in enumerate(rows):
        if not row:
            continue
        first = _norm_key(row[0])
        if first == target:
            hits.append(r_idx)
    return hits


def run_deterministic_claim_check(
    claim: ClaimSpec,
    table: ParsedTable | None,
    full_text: str,
    vocab: VocabRules,
) -> tuple[str, list[str]]:
    """Independently check all attachment dimensions of one promoted result."""
    if table is None:
        return "unsure", [f"table '{claim.table_label or claim.table_index}' not found in independent source parse"]

    reasons: list[str] = []
    _, loc_row, loc_col = _parse_locator_selectors(claim.source_locator)
    row_sel = loc_row or claim.row_label
    col_sel = loc_col or (" / ".join(claim.column_header) if claim.column_header else "")

    row_hits = _match_rows(table.rows, row_sel)
    col_hits = _match_header_path(table.column_headers, col_sel)

    if not row_hits:
        reasons.append(f"row attachment mismatch: row '{row_sel}' not present in parsed {table.label}")
    if not col_hits:
        reasons.append(f"column attachment mismatch: column '{col_sel}' not present in parsed {table.label}")

    matched_row_idx: int | None = None
    matched_col_idx: int | None = None
    if row_hits and col_hits:
        value_hits: list[tuple[int, int]] = []
        first_err = ""
        for r_idx in row_hits:
            for c_idx in col_hits:
                if c_idx >= len(table.rows[r_idx]):
                    continue
                ok, err = _cell_matches_printed_value(table.rows[r_idx][c_idx], claim.printed_value, claim.numeric_value)
                if ok:
                    value_hits.append((r_idx, c_idx))
                elif not first_err:
                    first_err = err
        if len(value_hits) == 1:
            matched_row_idx, matched_col_idx = value_hits[0]
        elif len(value_hits) > 1:
            matched_row_idx, matched_col_idx = value_hits[0]
        else:
            reasons.append(first_err or f"cell value '{claim.printed_value}' does not match ({row_sel}, {col_sel})")

    if matched_row_idx is not None and matched_col_idx is not None:
        cell_text = table.rows[matched_row_idx][matched_col_idx]
        table_row_label = table.rows[matched_row_idx][0] if table.rows[matched_row_idx] else ""
        table_col_path = table.column_headers[matched_col_idx] if matched_col_idx < len(table.column_headers) else []

        # Text layer span presence check.
        if claim.span_exact and _norm_ws(claim.span_exact) not in full_text:
            reasons.append(f"span text '{claim.span_exact}' not found in independent source text")

        # Determine whether system matches row label, column header, or single-system caption + condition row.
        sys_key = _norm_key(claim.reported_system)
        row_key = _norm_key(table_row_label)
        col_keys = [_norm_key(p) for p in table_col_path]
        system_in_row = bool(sys_key and row_key == sys_key)
        system_in_col = bool(sys_key and sys_key in col_keys)
        cap_padded = f" {_norm_key(table.caption)} "
        cond_key = _norm_key(claim.pipeline_condition)
        system_in_caption = bool(
            sys_key
            and f" {sys_key} " in cap_padded
            and row_key == _norm_key(row_sel)
            and (not cond_key or row_key in cond_key or any(ck in cond_key for ck in col_keys if ck))
        )

        if not system_in_row and not system_in_col and not system_in_caption:
            reasons.append(
                f"axis attachment mismatch: system '{claim.reported_system}' matches neither row '{table_row_label}' nor column {table_col_path}"
            )

        # Metric and metric_qualifier checks.
        header_metric_candidates: list[str] = []
        if system_in_col:
            header_metric_candidates = [table_row_label, " ".join(table_col_path), table.caption]
        elif system_in_row or system_in_caption:
            header_metric_candidates = [" / ".join(table_col_path), table_row_label, table.caption]
        else:
            header_metric_candidates = [" / ".join(table_col_path), table_row_label, table.caption]

        resolved_src_metrics: set[str] = set()
        for snippet in header_metric_candidates[:2]:
            hits = _resolve_metrics_in_text(snippet, vocab)
            if hits:
                resolved_src_metrics = hits
                break
        if not resolved_src_metrics and header_metric_candidates:
            resolved_src_metrics = _resolve_metrics_in_text(header_metric_candidates[-1], vocab)

        if resolved_src_metrics and claim.metric not in resolved_src_metrics:
            reasons.append(
                f"metric mismatch: source table indicates {sorted(resolved_src_metrics)}, record claims '{claim.metric}'"
            )

        # Direction check against explicit table arrows and vocabulary default.
        combined_dir_text = f"{table_row_label} {' '.join(table_col_path)} {table.caption}"
        if "↑" in combined_dir_text or re.search(r"\bhigher\s+is\s+better\b", combined_dir_text, re.IGNORECASE):
            if claim.metric_direction != "higher":
                reasons.append(f"direction mismatch: source indicates higher is better, record claims '{claim.metric_direction}'")
        elif "↓" in combined_dir_text or re.search(r"\blower\s+is\s+better\b", combined_dir_text, re.IGNORECASE):
            if claim.metric_direction != "lower":
                reasons.append(f"direction mismatch: source indicates lower is better, record claims '{claim.metric_direction}'")
        else:
            default_dir = vocab.metric_default_direction.get(claim.metric)
            if default_dir in {"higher", "lower"} and claim.metric_direction != default_dir:
                reasons.append(
                    f"direction mismatch: metric '{claim.metric}' defaults to '{default_dir}', record claims '{claim.metric_direction}'"
                )

        # Unit check.
        unit_hint = _detect_unit_hint(cell_text, [table_row_label] + table_col_path, table.caption, claim.metric, vocab)
        unitless_only_metrics = {
            "auroc",
            "auroc-difference",
            "tm-score",
            "ndcg",
            "ndcg-at-10-percent",
            "adjusted-ndcg-at-100",
            "matthews-correlation-coefficient",
            "macro-mcc",
            "pearson-correlation",
            "pearson-r-squared",
            "spearman-correlation",
            "absolute-spearman-correlation",
            "spearman-correlation-difference",
        }
        no_percent_metrics = unitless_only_metrics | {"auprc", "auprc-ratio", "auprc-relative-difference"}
        if unit_hint and unit_hint != claim.unit:
            if not (unit_hint == "percent" and claim.unit == "unitless" and claim.unit_detail == "printed x100"):
                reasons.append(f"unit mismatch: source cell/header indicates '{unit_hint}', record claims '{claim.unit}'")
        elif claim.unit and claim.unit != "unitless":
            # Guard against invented non-unitless units or percent without any % mark.
            if claim.unit == "percent" and claim.metric in no_percent_metrics:
                reasons.append(f"unit mismatch: metric '{claim.metric}' should be 'unitless', record claims '{claim.unit}'")
            elif claim.unit == "fraction" and claim.metric in unitless_only_metrics:
                reasons.append(f"unit mismatch: metric '{claim.metric}' should be 'unitless', record claims '{claim.unit}'")
            elif claim.unit == "percent":
                local_text = f"{cell_text} {table_row_label} {' '.join(table_col_path)} {table.caption}"
                if "%" not in local_text and not re.search(r"\bpercent(?:age)?\b", local_text, re.IGNORECASE):
                    reasons.append("unit mismatch: record claims 'percent' with no percent marker in cell, header, or caption")
            elif claim.unit != "fraction" and unit_hint != claim.unit:
                reasons.append(f"unit mismatch: source table lacks marker for specialized unit '{claim.unit}'")

        # Split check.
        claimed_split = (claim.split or "").strip()
        if claimed_split:
            src_split_text = " ".join([
                " ".join(table_col_path),
                table_row_label,
                table.caption,
                " ".join(table.footnotes),
                claim.pipeline_condition,
            ])
            src_buckets = _extract_split_buckets(src_split_text)
            claimed_buckets = _extract_split_buckets(claimed_split)
            if claimed_buckets:
                if not src_buckets:
                    reasons.append(
                        f"split mismatch: record claims split '{claimed_split}' which does not appear in source table"
                    )
                elif not (claimed_buckets & src_buckets):
                    # Allow compatible held_out <-> test unless source explicitly contrasts validation/train.
                    compatible = (claimed_buckets == {"held_out"} and "test" in src_buckets) or (
                        claimed_buckets == {"test"} and "held_out" in src_buckets
                    )
                    if not compatible:
                        reasons.append(
                            f"split mismatch: source table states {sorted(src_buckets)}, record claims '{claimed_split}'"
                        )
            elif _norm_key(claimed_split) not in _norm_key(src_split_text):
                reasons.append(f"split mismatch: claimed split '{claimed_split}' absent from table text")

    if reasons:
        return "contradicted", reasons
    return "confirmed", []


def _extract_model_json(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("outcomes"), list):
        raise ValueError("Model reply JSON must be an object with an 'outcomes' list")
    return parsed


def _reviewer_concepts_for_model(model_id: str) -> list[str]:
    low = (model_id or "").lower()
    if "sonnet" in low:
        return [VERIFY_REVIEW_AGENT, "claude-sonnet"]
    if low.startswith("claude") or "anthropic" in low:
        return [VERIFY_REVIEW_AGENT, "claude"]
    return [VERIFY_REVIEW_AGENT]


def call_anthropic_verifier(
    *,
    prompt_text: str,
    user_payload: str,
    model_id: str,
    api_key: str,
    timeout: int = 120,
) -> dict[str, Any]:
    body = json.dumps({
        "model": model_id,
        "max_tokens": 4096,
        "temperature": 0,
        "system": prompt_text,
        "messages": [{"role": "user", "content": user_payload}],
    }).encode("utf-8")
    req = urllib.request.Request(
        ANTHROPIC_URL,
        data=body,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = [block.get("text", "") for block in (data.get("content") or []) if block.get("type") == "text"]
    return _extract_model_json("\n".join(parts))


def _render_model_user_message(table: ParsedTable, claims: list[ClaimSpec]) -> str:
    payload_claims = [
        {
            "result_id": c.result_id,
            "printed_value": c.printed_value,
            "numeric_value": c.numeric_value,
            "row_label": c.row_label,
            "column_header": c.column_header,
            "reported_system": c.reported_system,
            "metric": c.metric,
            "metric_direction": c.metric_direction,
            "unit": c.unit,
            "split": c.split,
            "source_locator": c.source_locator,
        }
        for c in claims
    ]
    return (
        f"Source table:\n{table.text_block}\n\n"
        f"Promoted claims JSON:\n{json.dumps(payload_claims, indent=2, ensure_ascii=False)}\n"
    )


def _lookup_recorded_reply(
    replies: dict[str, Any] | None,
    *,
    source_id: str,
    table_index: int,
    table_label: str,
    table_content_hash: str,
) -> dict[str, Any] | None:
    if not replies:
        return None
    for key in (
        table_content_hash,
        f"{source_id}:{table_index}",
        f"{table_index}:{table_label}",
        str(table_index),
        table_label,
        "*",
    ):
        if key in replies:
            return replies[key]
    return None


def _run_model_reader_for_table(
    *,
    root: Path,
    table: ParsedTable | None,
    claims: list[ClaimSpec],
    source_id: str,
    table_index: int,
    table_label: str,
    table_content_hash: str,
    model_id: str,
    replies: dict[str, Any] | None,
    allow_live_model: bool,
    model_fn: Callable[..., dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    prompt_path = root / PROMPT_REL_PATH
    if not prompt_path.is_file():
        prompt_path = Path(__file__).resolve().parent.parent / PROMPT_REL_PATH
    prompt_text = prompt_path.read_text(encoding="utf-8") if prompt_path.is_file() else ""
    prompt_sha = _sha256_text(prompt_text)

    if table is None:
        outcomes = {
            c.result_id: {"verdict": "unsure", "reasons": ["source table unavailable for model reader"], "mismatched_fields": ["missing_evidence"]}
            for c in claims
        }
        return outcomes, {"id": "unavailable", "prompt_path": str(PROMPT_REL_PATH), "prompt_sha256": prompt_sha, "mode": "unavailable"}

    raw_reply = _lookup_recorded_reply(
        replies,
        source_id=source_id,
        table_index=table_index,
        table_label=table_label,
        table_content_hash=table_content_hash,
    )
    mode = "recorded"
    used_model_id = f"recorded:{model_id}" if raw_reply is not None else model_id

    if raw_reply is None:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        caller = model_fn or call_anthropic_verifier
        if not allow_live_model or (model_fn is None and not api_key):
            outcomes = {
                c.result_id: {"verdict": "unsure", "reasons": ["no model reader response available"], "mismatched_fields": []}
                for c in claims
            }
            return outcomes, {"id": "unavailable", "prompt_path": str(PROMPT_REL_PATH), "prompt_sha256": prompt_sha, "mode": "unavailable"}
        mode = "live"
        user_msg = _render_model_user_message(table, claims)
        try:
            raw_reply = caller(prompt_text=prompt_text, user_payload=user_msg, model_id=model_id, api_key=api_key)
        except Exception as exc:  # noqa: BLE001
            outcomes = {
                c.result_id: {"verdict": "unsure", "reasons": [f"model reader call failed: {exc}"], "mismatched_fields": []}
                for c in claims
            }
            return outcomes, {"id": model_id, "prompt_path": str(PROMPT_REL_PATH), "prompt_sha256": prompt_sha, "mode": "error"}

    by_id: dict[str, dict[str, Any]] = {}
    for entry in raw_reply.get("outcomes") or []:
        rid = str(entry.get("result_id") or "")
        if rid:
            v = str(entry.get("verdict") or "unsure").lower()
            if v not in {"confirmed", "contradicted", "unsure"}:
                v = "unsure"
            reason = str(entry.get("reason") or "").strip()
            fields = [str(f) for f in (entry.get("mismatched_fields") or [])]
            by_id[rid] = {
                "verdict": v,
                "reasons": [reason] if reason else ([] if v == "confirmed" else ["model reader reported mismatch"]),
                "mismatched_fields": fields,
            }

    outcomes_out: dict[str, dict[str, Any]] = {}
    for c in claims:
        outcomes_out[c.result_id] = by_id.get(
            c.result_id,
            {"verdict": "unsure", "reasons": [f"model reader omitted {c.result_id}"], "mismatched_fields": []},
        )
    return outcomes_out, {
        "id": used_model_id,
        "prompt_path": str(PROMPT_REL_PATH),
        "prompt_sha256": prompt_sha,
        "mode": mode,
    }


def _compute_deterministic_digest(
    verifier_version: str,
    table_content_hash: str,
    det_rows: list[tuple[str, str, list[str]]],
) -> str:
    payload = {
        "verifier_version": verifier_version,
        "table_content_hash": table_content_hash,
        "outcomes": [[rid, verdict, sorted(reasons)] for rid, verdict, reasons in sorted(det_rows, key=lambda x: x[0])],
    }
    return _sha256_text(_canonical_json(payload))


def _resolve_table_for_group(
    tables: list[ParsedTable],
    table_index: int,
    table_label: str,
) -> ParsedTable | None:
    if not tables:
        return None
    norm_lbl = _norm_key(table_label)
    if norm_lbl:
        lbl_hits = [t for t in tables if _norm_key(t.label) == norm_lbl]
        if len(lbl_hits) == 1:
            return lbl_hits[0]
    if 0 <= table_index < len(tables):
        cand = tables[table_index]
        if not norm_lbl or _norm_key(cand.label) == norm_lbl or cand.label.startswith("Table "):
            return cand
    return None


def _build_claim_spec(
    res: dict[str, Any],
    records_by_id: dict[str, dict[str, Any]],
    cand_by_id: dict[str, dict[str, Any]],
    artifact_by_source: dict[str, str],
) -> tuple[ClaimSpec, str, int, str]:
    attrs = res.get("attributes") or {}
    eval_id = next((l.get("target_id") for l in (res.get("links") or []) if l.get("relation") == "evaluation"), "")
    ev = records_by_id.get(eval_id) or {}
    ev_attrs = ev.get("attributes") or {}
    comp = ev_attrs.get("comparison") or {}
    sys_id = next((l.get("target_id") for l in (ev.get("links") or []) if l.get("relation") == "system"), "")
    prot_id = next((l.get("target_id") for l in (ev.get("links") or []) if l.get("relation") == "assessment"), "")
    sys_rec = records_by_id.get(sys_id) or {}
    prot_rec = records_by_id.get(prot_id) or {}
    prot_attrs = prot_rec.get("attributes") or {}
    ptable = prot_attrs.get("pipeline_table") or {}

    source_ids = res.get("source_ids") or []
    source_id = str(ptable.get("source_id") or (source_ids[0] if source_ids else ""))
    cand_id = str(attrs.get("candidate_id") or "")
    cand = cand_by_id.get(cand_id) or {}
    cand_anchor = cand.get("anchor") or {}

    if "table_index" in ptable:
        table_index = int(ptable["table_index"])
    elif "index" in cand_anchor:
        table_index = int(cand_anchor["index"])
    else:
        t_lbl, _, _ = _parse_locator_selectors(str(attrs.get("source_locator") or ""))
        m = re.search(r"(\d+)$", t_lbl)
        table_index = (int(m.group(1)) - 1) if m else 0

    table_label = str(ptable.get("table_label") or cand_anchor.get("label") or "")
    if not table_label:
        table_label, _, _ = _parse_locator_selectors(str(attrs.get("source_locator") or ""))

    locator = str(attrs.get("source_locator") or "")
    _, loc_row, loc_col = _parse_locator_selectors(locator)
    row_label = loc_row or str(cand.get("row_label") or "")
    col_header = [loc_col] if loc_col else list(cand.get("column_header") or [])
    reported_sys = str((sys_rec.get("attributes") or {}).get("reported_name") or sys_rec.get("name") or "")
    span = attrs.get("span") or {}
    art_sha = str(artifact_by_source.get(source_id) or (records_by_id.get(source_id, {}).get("attributes") or {}).get("artifact_sha256") or "")

    spec = ClaimSpec(
        result_id=str(res.get("id") or ""),
        candidate_id=cand_id,
        source_id=source_id,
        artifact_sha256=art_sha,
        table_index=table_index,
        table_label=table_label,
        row_label=row_label,
        column_header=col_header,
        reported_system=reported_sys,
        system_id=sys_id,
        system_kind=str(sys_rec.get("kind") or ""),
        metric=str(attrs.get("metric") or ""),
        metric_direction=str(attrs.get("metric_direction") or ""),
        unit=str(attrs.get("unit") or ""),
        unit_detail=str(attrs.get("unit_detail") or ""),
        metric_qualifier=str(attrs.get("metric_qualifier") or ""),
        split=str(comp.get("split") or ""),
        printed_value=str(attrs.get("printed_value") or ""),
        numeric_value="" if attrs.get("numeric_value") is None else str(attrs.get("numeric_value")),
        source_locator=locator,
        span_exact=str(span.get("exact") or ""),
        span_layer_sha256=str(span.get("layer_sha256") or ""),
        span_start=span.get("start"),
        span_end=span.get("end"),
        pipeline_condition=str(ptable.get("condition") or ""),
    )
    return spec, source_id, table_index, table_label


def recheck_deterministic(
    *,
    root: Path,
    source_id: str,
    artifact_sha256: str,
    origin_url: str,
    media_type: str,
    table_index: int,
    table_label: str,
    table_content_hash: str,
    results: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Re-run the deterministic reader from archived bytes for PR checks."""
    raw = resolve_archive_object(root, artifact_sha256, origin_url=origin_url)
    if raw is None:
        return {"available": False, "reason": "archive object not cached locally"}
    vocab = load_vocab_rules(root)
    tables, full_text = parse_source_document(raw, media_type)
    table = _resolve_table_for_group(tables, table_index, table_label)

    art_map = {source_id: artifact_sha256}
    det_rows: list[tuple[str, str, list[str]]] = []
    grounding_failures: list[tuple[str, str]] = []
    for res in sorted(results, key=lambda r: str(r.get("id") or "")):
        claim, _, _, _ = _build_claim_spec(res, records_by_id, {}, art_map)
        det_verdict, det_reasons = run_deterministic_claim_check(claim, table, full_text, vocab)
        det_rows.append((claim.result_id, det_verdict, det_reasons))
        grounded, g_reason = check_configuration_grounding(claim.system_id, records_by_id)
        if not grounded:
            grounding_failures.append((claim.result_id, g_reason))

    digest = _compute_deterministic_digest(VERIFIER_VERSION, table_content_hash, det_rows)
    return {
        "available": True,
        "digest": digest,
        "outcomes": {rid: {"verdict": v, "reasons": r} for rid, v, r in det_rows},
        "grounding_failures": grounding_failures,
    }


def _classify_unpromoted_candidate(cand: dict[str, Any], exclusion_reason: str) -> tuple[str, str]:
    printed = _norm_ws(str(cand.get("printed_value") or ""))
    low = printed.lower()
    if low in {"n/a", "na", "-", "--", "---", "none", "nd", "n.d.", ""}:
        return "not_promoted_non_numeric", f"non-numeric placeholder cell '{printed}' skipped"
    if exclusion_reason:
        return "not_promoted_excluded", exclusion_reason
    return "not_promoted", "candidate cell was not promoted into batch.jsonl"


def _verdict_file_path(verdict_store: Path, table_content_hash: str) -> Path:
    return verdict_store / VERDICT_VERSION_DIR / f"{table_content_hash}.json"


def _verdict_receipt_str(verdict_path: Path, root: Path) -> str:
    try:
        return verdict_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return verdict_path.as_posix()


def verify_batch(
    ingest_dir: Path,
    batch_dir_or_file: Path,
    *,
    root: Path = Path("."),
    db_path: Path | None = None,
    verdict_dir: Path | None = None,
    out_dir: Path | None = None,
    replies_path: Path | None = None,
    replies_map: dict[str, Any] | None = None,
    model_id: str = DEFAULT_MODEL,
    allow_live_model: bool = True,
    refresh_cache: bool = False,
    date_str: str | None = None,
    model_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify every table in an ingestion + promoted batch and store per-table verdicts."""
    ingest_receipt = json.loads((ingest_dir / "ingest.json").read_text(encoding="utf-8"))
    cand_rows = [json.loads(line) for line in (ingest_dir / "candidates.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    cand_by_id = {str(c.get("candidate_id") or ""): c for c in cand_rows if c.get("candidate_id")}

    batch_file = batch_dir_or_file if batch_dir_or_file.is_file() else (batch_dir_or_file / "batch.jsonl")
    batch_dir = batch_file.parent
    promote_json_path = batch_dir / "promote.json"
    promote_receipt = json.loads(promote_json_path.read_text(encoding="utf-8")) if promote_json_path.is_file() else {}

    batch_records = [json.loads(line) for line in batch_file.read_text(encoding="utf-8").splitlines() if line.strip()]

    records_by_id: dict[str, dict[str, Any]] = {}
    records_by_id.update(load_store_records(root))
    if db_path is not None and db_path.is_file():
        for rid, rec in load_db_records(db_path).items():
            records_by_id.setdefault(rid, rec)
    for rec in batch_records:
        records_by_id[rec["id"]] = rec

    source_info_by_id = {s["source_id"]: s for s in (ingest_receipt.get("sources") or []) if s.get("source_id")}
    artifact_by_source = {sid: str(info.get("artifact_sha256") or "") for sid, info in source_info_by_id.items()}

    loaded_replies = dict(replies_map) if replies_map is not None else None
    if loaded_replies is None and replies_path is not None and replies_path.is_file():
        loaded_replies = json.loads(replies_path.read_text(encoding="utf-8"))

    vocab = load_vocab_rules(root)
    resolved_verdict_dir = verdict_dir if verdict_dir is not None else (root / VERDICT_STORE_REL)
    resolved_verdict_dir.mkdir(parents=True, exist_ok=True)
    today = date_str or dt.datetime.now(dt.timezone.utc).date().isoformat()
    verified_at = f"{today}T00:00:00Z" if date_str else dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Parse every source document referenced in ingest.json once.
    parsed_docs: dict[str, tuple[list[ParsedTable], str] | Exception | None] = {}
    for sid, sinfo in source_info_by_id.items():
        art_sha = str(sinfo.get("artifact_sha256") or "")
        origin_url = str(sinfo.get("origin_url") or "")
        media_type = str(sinfo.get("media_type") or "")
        raw_bytes = resolve_archive_object(root, art_sha, origin_url=origin_url)
        if raw_bytes is None:
            parsed_docs[sid] = None
        else:
            try:
                parsed_docs[sid] = parse_source_document(raw_bytes, media_type)
            except Exception as exc:  # noqa: BLE001
                parsed_docs[sid] = exc

    # Group promoted results by (source_id, table_index).
    promoted_results = [r for r in batch_records if r.get("kind") == "result"]
    claims_by_table: dict[tuple[str, int], list[tuple[dict[str, Any], ClaimSpec]]] = {}
    for res in promoted_results:
        claim, sid, tidx, _ = _build_claim_spec(res, records_by_id, cand_by_id, artifact_by_source)
        claims_by_table.setdefault((sid, tidx), []).append((res, claim))

    # Index candidates and exclusions per table.
    cands_by_table: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for cand in cand_rows:
        sid = str(cand.get("source_id") or "")
        anchor = cand.get("anchor") or {}
        tidx = int(anchor.get("index", 0))
        cands_by_table.setdefault((sid, tidx), []).append(cand)

    exclusions_by_cand: dict[str, str] = {}
    for tbl_info in promote_receipt.get("tables") or []:
        for ex in tbl_info.get("excluded_cells") or []:
            cid = str(ex.get("candidate_id") or "")
            if cid:
                exclusions_by_cand[cid] = str(ex.get("reason") or "")

    # Collect all table keys from parsed documents, ingest tables, candidates, and promoted results.
    table_keys: set[tuple[str, int]] = set(claims_by_table.keys()) | set(cands_by_table.keys())
    for sid, parsed in parsed_docs.items():
        if isinstance(parsed, tuple):
            for tbl in parsed[0]:
                table_keys.add((sid, tbl.table_index))

    table_summaries: list[dict[str, Any]] = []
    cache_hits = 0
    model_calls = 0

    for sid, tidx in sorted(table_keys):
        sinfo = source_info_by_id.get(sid) or {}
        art_sha = str(sinfo.get("artifact_sha256") or "")
        paired = claims_by_table.get((sid, tidx), [])
        table_results = [p[0] for p in paired]
        table_claims = [p[1] for p in paired]
        parsed_entry = parsed_docs.get(sid)
        parsed_tables = parsed_entry[0] if isinstance(parsed_entry, tuple) else []
        full_text = parsed_entry[1] if isinstance(parsed_entry, tuple) else ""

        claim_lbl = next((c.table_label for c in table_claims if c.table_label), "")
        if not claim_lbl:
            cands = cands_by_table.get((sid, tidx), [])
            if cands:
                claim_lbl = str((cands[0].get("anchor") or {}).get("label") or "")
        resolved_table = _resolve_table_for_group(parsed_tables, tidx, claim_lbl)
        table_label = resolved_table.label if resolved_table is not None else (claim_lbl or f"Table {tidx + 1}")

        content_hash = compute_table_content_hash(
            verifier_version=VERIFIER_VERSION,
            source_id=sid,
            artifact_sha256=art_sha,
            table_index=tidx,
            results=table_results,
            records_by_id=records_by_id,
        )
        v_path = _verdict_file_path(resolved_verdict_dir, content_hash)

        promoted_cids = {c.candidate_id for c in table_claims if c.candidate_id}
        unpromoted: list[dict[str, Any]] = []
        for cand in cands_by_table.get((sid, tidx), []):
            cid = str(cand.get("candidate_id") or "")
            if cid and cid in promoted_cids:
                continue
            outcome_tag, ex_reason = _classify_unpromoted_candidate(cand, exclusions_by_cand.get(cid, ""))
            unpromoted.append({
                "candidate_id": cid,
                "row_label": str(cand.get("row_label") or ""),
                "column_header": list(cand.get("column_header") or []),
                "printed_value": str(cand.get("printed_value") or ""),
                "outcome": outcome_tag,
                "reason": ex_reason,
            })

        # Reuse stored verdict when cached for (table_content_hash, verifier_version).
        if not refresh_cache and v_path.is_file():
            cached = json.loads(v_path.read_text(encoding="utf-8"))
            if cached.get("table_content_hash") == content_hash and cached.get("verifier_version") == VERIFIER_VERSION:
                cache_hits += 1
                cached_rel = _verdict_receipt_str(v_path, root)
                table_summaries.append({
                    "source_id": sid,
                    "table_index": tidx,
                    "table_label": cached.get("table_label") or table_label,
                    "table_content_hash": content_hash,
                    "verdict": cached.get("verdict"),
                    "verdict_file": cached_rel,
                    "cached": True,
                    "promoted_cells": len(cached.get("result_ids") or []),
                    "unpromoted_cells": len(cached.get("unpromoted_candidates") or []),
                    "outcomes": cached.get("outcomes") or [],
                    "unpromoted_candidates": cached.get("unpromoted_candidates") or [],
                })
                continue

        # Handle tables with no promoted results or missing/unreadable source layer.
        if not table_claims:
            table_verdict = {
                "schema_version": "1",
                "verifier_version": VERIFIER_VERSION,
                "table_content_hash": content_hash,
                "verdict": "unsure",
                "reason": "no promoted results in batch for table",
                "date": today,
                "verified_at": verified_at,
                "study_key": ingest_receipt.get("study_key") or "",
                "source_id": sid,
                "artifact_sha256": art_sha,
                "table_index": tidx,
                "table_label": table_label,
                "result_ids": [],
                "readers": {
                    "deterministic": {"id": DETERMINISTIC_READER_ID, "digest": _compute_deterministic_digest(VERIFIER_VERSION, content_hash, []), "mode": "no-promoted-results"},
                    "model": {"id": "not-called", "prompt_path": str(PROMPT_REL_PATH), "prompt_sha256": "", "mode": "not-called"},
                },
                "outcomes": [],
                "unpromoted_candidates": unpromoted,
            }
            v_path.parent.mkdir(parents=True, exist_ok=True)
            v_path.write_text(json.dumps(table_verdict, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
            table_summaries.append({
                "source_id": sid,
                "table_index": tidx,
                "table_label": table_label,
                "table_content_hash": content_hash,
                "verdict": "unsure",
                "verdict_file": _verdict_receipt_str(v_path, root),
                "cached": False,
                "promoted_cells": 0,
                "unpromoted_cells": len(unpromoted),
                "outcomes": [],
                "unpromoted_candidates": unpromoted,
            })
            continue

        if parsed_entry is None or isinstance(parsed_entry, Exception):
            missing_reason = (
                f"source archive object missing for {sid} ({art_sha})"
                if parsed_entry is None
                else f"source parse error: {parsed_entry}"
            )
            det_rows = [(c.result_id, "unsure", [missing_reason]) for c in table_claims]
            outcomes_list = [
                {
                    "result_id": c.result_id,
                    "candidate_id": c.candidate_id,
                    "verdict": "unsure",
                    "reasons": [missing_reason],
                    "deterministic": {"verdict": "unsure", "reasons": [missing_reason]},
                    "model": {"verdict": "unsure", "reasons": [missing_reason], "mismatched_fields": ["missing_evidence"]},
                    "grounding": {"grounded": False, "reason": ""},
                }
                for c in table_claims
            ]
            table_verdict = {
                "schema_version": "1",
                "verifier_version": VERIFIER_VERSION,
                "table_content_hash": content_hash,
                "verdict": "unsure",
                "date": today,
                "verified_at": verified_at,
                "study_key": ingest_receipt.get("study_key") or "",
                "source_id": sid,
                "artifact_sha256": art_sha,
                "table_index": tidx,
                "table_label": table_label,
                "result_ids": sorted(c.result_id for c in table_claims),
                "readers": {
                    "deterministic": {"id": DETERMINISTIC_READER_ID, "digest": _compute_deterministic_digest(VERIFIER_VERSION, content_hash, det_rows), "mode": "missing-layer"},
                    "model": {"id": "unavailable", "prompt_path": str(PROMPT_REL_PATH), "prompt_sha256": "", "mode": "unavailable"},
                },
                "outcomes": outcomes_list,
                "unpromoted_candidates": unpromoted,
            }
            v_path.parent.mkdir(parents=True, exist_ok=True)
            v_path.write_text(json.dumps(table_verdict, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
            table_summaries.append({
                "source_id": sid,
                "table_index": tidx,
                "table_label": table_label,
                "table_content_hash": content_hash,
                "verdict": "unsure",
                "verdict_file": _verdict_receipt_str(v_path, root),
                "cached": False,
                "promoted_cells": len(table_claims),
                "unpromoted_cells": len(unpromoted),
                "outcomes": outcomes_list,
                "unpromoted_candidates": unpromoted,
            })
            continue

        # Run deterministic reader on every claim in this table.
        det_by_id: dict[str, tuple[str, list[str]]] = {}
        det_rows = []
        grounding_by_id: dict[str, tuple[bool, str]] = {}
        for claim in sorted(table_claims, key=lambda c: c.result_id):
            dv, dr = run_deterministic_claim_check(claim, resolved_table, full_text, vocab)
            det_by_id[claim.result_id] = (dv, dr)
            det_rows.append((claim.result_id, dv, dr))
            grounding_by_id[claim.result_id] = check_configuration_grounding(claim.system_id, records_by_id)

        # Run model reader cleanly without re-using kb/promote.py.
        model_outcomes, model_meta = _run_model_reader_for_table(
            root=root,
            table=resolved_table,
            claims=sorted(table_claims, key=lambda c: c.result_id),
            source_id=sid,
            table_index=tidx,
            table_label=table_label,
            table_content_hash=content_hash,
            model_id=model_id,
            replies=loaded_replies,
            allow_live_model=allow_live_model,
            model_fn=model_fn,
        )
        if model_meta.get("mode") == "live":
            model_calls += 1

        # Combine per-cell outcomes: cleared ONLY when deterministic + model confirm AND configuration is grounded.
        combined_outcomes: list[dict[str, Any]] = []
        has_rejected = False
        has_unsure = False
        for claim in sorted(table_claims, key=lambda c: c.result_id):
            dv, dr = det_by_id[claim.result_id]
            mo = model_outcomes[claim.result_id]
            mv = mo["verdict"]
            mr = list(mo.get("reasons") or [])
            grounded, g_reason = grounding_by_id[claim.result_id]

            reasons: list[str] = []
            if dv == "contradicted" or mv == "contradicted":
                cell_verdict = "rejected"
                has_rejected = True
                if dv == "contradicted":
                    reasons.extend(dr)
                if mv == "contradicted":
                    reasons.extend(mr)
            elif not grounded:
                cell_verdict = "unsure"
                has_unsure = True
                reasons.append(g_reason or "configuration is not grounded")
                if dv != "confirmed":
                    reasons.extend(dr)
                if mv != "confirmed":
                    reasons.extend(mr)
            elif dv == "confirmed" and mv == "confirmed":
                cell_verdict = "cleared"
            else:
                cell_verdict = "unsure"
                has_unsure = True
                reasons.extend(dr)
                reasons.extend(mr)

            combined_outcomes.append({
                "result_id": claim.result_id,
                "candidate_id": claim.candidate_id,
                "verdict": cell_verdict,
                "reasons": list(dict.fromkeys(r for r in reasons if r)),
                "deterministic": {"verdict": dv, "reasons": dr},
                "model": {"verdict": mv, "reasons": mr, "mismatched_fields": list(mo.get("mismatched_fields") or [])},
                "grounding": {"grounded": grounded, "reason": g_reason},
            })

        if has_rejected:
            overall = "rejected"
        elif has_unsure or not combined_outcomes:
            overall = "unsure"
        else:
            overall = "cleared"

        table_verdict = {
            "schema_version": "1",
            "verifier_version": VERIFIER_VERSION,
            "table_content_hash": content_hash,
            "verdict": overall,
            "date": today,
            "verified_at": verified_at,
            "study_key": ingest_receipt.get("study_key") or "",
            "source_id": sid,
            "artifact_sha256": art_sha,
            "table_index": tidx,
            "table_label": table_label,
            "result_ids": [c["result_id"] for c in combined_outcomes],
            "readers": {
                "deterministic": {
                    "id": DETERMINISTIC_READER_ID,
                    "digest": _compute_deterministic_digest(VERIFIER_VERSION, content_hash, det_rows),
                    "mode": f"independent-{resolved_table.source_format}-and-text-layer" if resolved_table else "missing-table",
                },
                "model": model_meta,
            },
            "outcomes": combined_outcomes,
            "unpromoted_candidates": unpromoted,
        }
        v_path.parent.mkdir(parents=True, exist_ok=True)
        v_path.write_text(json.dumps(table_verdict, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")

        table_summaries.append({
            "source_id": sid,
            "table_index": tidx,
            "table_label": table_label,
            "table_content_hash": content_hash,
            "verdict": overall,
            "verdict_file": _verdict_receipt_str(v_path, root),
            "cached": False,
            "promoted_cells": len(combined_outcomes),
            "unpromoted_cells": len(unpromoted),
            "outcomes": combined_outcomes,
            "unpromoted_candidates": unpromoted,
        })

    counts = {"cleared": 0, "rejected": 0, "unsure": 0}
    for tbl in table_summaries:
        v = str(tbl.get("verdict") or "unsure")
        counts[v] = counts.get(v, 0) + 1

    summary = {
        "schema_version": "1",
        "verifier_version": VERIFIER_VERSION,
        "study_key": ingest_receipt.get("study_key") or "",
        "ingest_output_sha256": ingest_receipt.get("output_sha256") or "",
        "batch_sha256": _sha256_bytes(batch_file.read_bytes()),
        "date": today,
        "cache_hits": cache_hits,
        "model_calls": model_calls,
        "counts": counts,
        "tables": table_summaries,
    }
    resolved_out = out_dir if out_dir is not None else batch_dir
    resolved_out.mkdir(parents=True, exist_ok=True)
    (resolved_out / "verify.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return summary


def apply_cleared_verdicts(
    summary: dict[str, Any],
    batch_dir_name: str,
    *,
    root: Path = Path("."),
    records_cmd: list[str] | None = None,
) -> list[str]:
    """Apply `cleared` table verdicts only through `npm run records -- change`."""
    results_dir = root / "data" / "evidence" / "results"
    if not results_dir.exists():
        raise FileNotFoundError(f"Missing results directory in store: {results_dir}")

    # Load exact raw lines so base_sha256 matches the store's provenance SHA-256 byte-for-byte.
    stored_lines: dict[str, tuple[str, dict[str, Any]]] = {}
    for file in sorted(results_dir.glob("*.jsonl")):
        for raw_line in file.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            rec = json.loads(stripped)
            stored_lines[rec["id"]] = (stripped, rec)

    applied_ids: list[str] = []
    for tbl in summary.get("tables") or []:
        if tbl.get("verdict") != "cleared":
            continue
        verdict_rel = str(tbl.get("verdict_file") or "")
        verdict_path = Path(verdict_rel) if Path(verdict_rel).is_absolute() else (root / verdict_rel)
        verdict_doc = json.loads(verdict_path.read_text(encoding="utf-8"))
        model_info = (verdict_doc.get("readers") or {}).get("model") or {}
        det_info = (verdict_doc.get("readers") or {}).get("deterministic") or {}
        used_model = str(model_info.get("id") or "unavailable")
        review_date = str(verdict_doc.get("date") or summary.get("date") or "")
        reviewed_at = str(verdict_doc.get("verified_at") or f"{review_date}T00:00:00Z")
        source_id = str(verdict_doc.get("source_id") or "")
        art_sha = str(verdict_doc.get("artifact_sha256") or "")

        change_lines: list[dict[str, Any]] = []
        for outcome in verdict_doc.get("outcomes") or []:
            if outcome.get("verdict") != "cleared":
                continue
            rid = str(outcome["result_id"])
            if rid not in stored_lines:
                raise KeyError(f"Cleared result {rid} not found in {results_dir}")
            raw_line, rec = stored_lines[rid]
            if rec.get("status") == "source_checked":
                # Already applied with the same verdict.
                existing_rev = (rec.get("attributes") or {}).get("review") or {}
                if existing_rev.get("receipt") == verdict_rel:
                    continue
            next_rec = json.loads(raw_line)
            next_rec["status"] = "source_checked"
            attrs = next_rec.setdefault("attributes", {})
            review_obj: dict[str, Any] = {
                "method": [VERIFY_REVIEW_METHOD, "deterministic-table-parse", "ai-assisted-source-review"],
                "reviewer": _reviewer_concepts_for_model(used_model),
                "date": review_date,
                "reviewed_at": reviewed_at,
                "receipt": verdict_rel,
                "method_note": f"{VERIFIER_VERSION}; deterministic={det_info.get('id', DETERMINISTIC_READER_ID)}; model={used_model}",
            }
            if source_id and RECORD_ID_RE.match(source_id):
                review_obj["source_id"] = source_id
            if art_sha and SHA256_RE.match(art_sha):
                review_obj["artifact_sha256"] = art_sha
            attrs["review"] = review_obj

            next_line = json.dumps(next_rec, ensure_ascii=False, separators=(",", ":"))
            change_lines.append({
                "id": rid,
                "base_sha256": _sha256_text(raw_line),
                "sha256": _sha256_text(next_line),
                "record": next_rec,
            })

        if not change_lines:
            continue

        changes_file = verdict_path.with_suffix(".changes.jsonl")
        changes_file.write_text("".join(json.dumps(cl, ensure_ascii=False) + "\n" for cl in change_lines), encoding="utf-8")
        try:
            cmd = list(records_cmd) if records_cmd is not None else ["npm", "run", "-s", "records", "--"]
            cmd.extend(["change", verdict_rel, batch_dir_name, "--changes", str(changes_file)])
            if root != Path("."):
                cmd.extend(["--root", str(root)])
            subprocess.run(cmd, check=True)
            applied_ids.extend(cl["id"] for cl in change_lines)
        finally:
            changes_file.unlink(missing_ok=True)
    return applied_ids


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Verify promoted benchmark tables against independent source parsing and a model reader.")
    p.add_argument("ingest_dir", type=Path, help="Directory holding ingest.json and candidates.jsonl")
    p.add_argument("promoted", type=Path, help="Promoted batch directory (holding batch.jsonl) or path to batch.jsonl")
    p.add_argument("--root", type=Path, default=Path("."), help="Repository or scratch store root (default: .)")
    p.add_argument("--db", type=Path, default=None, help="Optional kb.sqlite path for additional parent lookup")
    p.add_argument("--verdict-dir", type=Path, default=None, help="Directory storing table verdicts (default: <root>/data/omics/reviews/table-verdicts)")
    p.add_argument("--out", type=Path, default=None, help="Directory for verify.json summary (default: promoted directory)")
    p.add_argument("--replies", type=Path, default=None, help="Recorded JSON replies for the model reader")
    p.add_argument("--model", default=DEFAULT_MODEL, help="Model ID for live model verification calls")
    p.add_argument("--no-model", action="store_true", help="Disable live API calls (never clears without recorded/cached reply)")
    p.add_argument("--refresh", action="store_true", help="Re-evaluate tables even if a matching cached verdict exists")
    p.add_argument("--date", default=None, help="Override verification date YYYY-MM-DD")
    p.add_argument("--apply", action="store_true", help="Apply cleared verdicts through npm run records -- change")
    p.add_argument("--batch-name", default=None, help="Batch name recorded in provenance changed_by.inputs when using --apply")
    p.add_argument("--json", action="store_true", help="Print verify.json summary to stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    summary = verify_batch(
        args.ingest_dir,
        args.promoted,
        root=args.root,
        db_path=args.db,
        verdict_dir=args.verdict_dir,
        out_dir=args.out,
        replies_path=args.replies,
        model_id=args.model,
        allow_live_model=not args.no_model,
        refresh_cache=args.refresh,
        date_str=args.date,
    )
    if args.apply:
        batch_label = args.batch_name or (args.promoted.parent.name if args.promoted.is_file() else args.promoted.name)
        applied = apply_cleared_verdicts(summary, batch_label, root=args.root)
        summary["applied_result_ids"] = applied
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        c = summary["counts"]
        print(
            f"study={summary['study_key']} cleared={c.get('cleared', 0)} "
            f"rejected={c.get('rejected', 0)} unsure={c.get('unsure', 0)} "
            f"cache_hits={summary['cache_hits']} model_calls={summary['model_calls']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
