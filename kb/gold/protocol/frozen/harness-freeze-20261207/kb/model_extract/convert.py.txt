"""Convert kept model results into the candidate and record shapes the benchmark scores.

Every kept result becomes a candidate. A candidate is promoted to a result record when its
printed metric resolves to a metric concept, it names a system, and a unit can be decided; the
mapping uses the pipeline's own resolvers (`resolve_metric_heading`, the metric directions and
`promote._unit_for_cell`) so "promoted" means what it means for the rule pipeline. Three cases
are refused rather than promoted:
- nothing is refused for a missing unit. A unit comes only from the paper (cell, header, caption,
  or the extractor's reading of a methods statement). A metric whose concept records a physical
  dimension (rb:physicalDimension in the metric vocabulary) and has no printed unit gets
  "unit-unreported", never a guessed unit or the pipeline's "unitless"; dimensionless concepts
  keep the pipeline's rule;
- a difference or change between results (a "Change" row, a "Δ" column) whose metric did not
  resolve to a difference concept, since its value is not the named metric's value;
- a value from running text or a figure legend (no table cell and no row label) that repeats a
  value already promoted for the same system and metric. Values read from a figure's data with
  rows and blocks count as table values, so equal values under different blocks are all kept.

Row identity: the row's own label cells are joined with " / " into `row_label` and kept as a
list in `row_label_parts`; section or block headings the row sits under go into `row_section`
and `span.prefix`, where the benchmark looks for a block name.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from typing import Any

import extract as kb_extract
import promote as kb_promote

_DIFF_WORD_ONLY_RE = re.compile(r"(?:change|delta|diff(?:erence)?|gain|improvement|drop|gap)s?", re.I)
_DIFF_KEY_RE = re.compile(r"(?:difference|delta|change|gain|improvement)$")
_FIGURE_RE = re.compile(r"^\s*(?:extended\s+data\s+|supplementary\s+)?fig(?:ure)?\b", re.I)
_LEAD_NUM_RE = re.compile(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?")


def _h(*parts: Any, n: int = 16) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:n]


@lru_cache(maxsize=1)
def _vocab() -> dict[str, Any]:
    metric_labels, metric_directions = kb_promote._load_metric_vocab()
    return {
        "metric_labels": metric_labels,
        "metric_directions": metric_directions,
        "unit_labels": kb_extract.load_scheme_labels("unit", kb_extract.REPO_ROOT),
        "valid_units": kb_promote._load_valid_concepts("unit"),
        "valid_metrics": kb_promote._load_valid_concepts("metric"),
    }


def numeric_of(value: str) -> str | None:
    for resource in (False, True):
        try:
            got = kb_extract.read_cell_value(value, resource_units=resource)
        except Exception:
            got = None
        if got is not None and got[0] is not None:
            return str(got[0])
    m = _LEAD_NUM_RE.search(value.replace("−", "-").replace(" ", "").replace(",", ""))
    return m.group(0).lstrip("+") if m else None


_AGGREGATE_RE = re.compile(r"^(?:mean|median|average|averaged|avg\.?|overall|global|total)\s+", re.I)
_TRAILING_STAT_RE = re.compile(r"\s+(?:mean|median|average|avg)$", re.I)


def _metric_forms(text: str) -> list[str]:
    """The printed metric, then the same name without an aggregation word or a bracketed note.

    "mean F1 score" names the F1 score averaged over runs; the average is a condition of the
    result, not a different measure. Every form is still resolved through the pipeline's own
    metric vocabulary, so nothing outside it is accepted.
    """
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return []
    forms = [t]
    no_paren = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t).strip()
    for f in (no_paren, _AGGREGATE_RE.sub("", t), _TRAILING_STAT_RE.sub("", t), _AGGREGATE_RE.sub("", no_paren)):
        if f and f not in forms:
            forms.append(f)
    return forms


def resolve_metric(rec: dict[str, Any]) -> tuple[str | None, str]:
    labels = _vocab()["metric_labels"]
    if rec.get("metric_key") and rec["metric_key"] in _vocab()["metric_directions"].keys() | _vocab()["valid_metrics"]:
        return rec["metric_key"], str(rec.get("metric") or rec["metric_key"])
    tries = [rec.get("metric") or ""]
    if rec.get("col_header"):
        tries += [rec["col_header"][-1], " ".join(rec["col_header"])]
    for t in tries:
        for form in _metric_forms(t):
            key, _n, _prefix = kb_extract.resolve_metric_heading(labels, form)
            if key:
                return key, form
    return None, str(rec.get("metric") or "")


def is_unresolved_difference(rec: dict[str, Any], metric_key: str | None) -> bool:
    """A change or difference between results whose metric is not a difference concept.

    The difference word must lead or end the printed metric or column header ("ACC change",
    "Δ AUROC", "Change in recall"), or be the whole row label ("Change"). A measure computed on
    differences, such as "Cell-type difference pearsonr", is not refused.
    """
    if metric_key and _DIFF_KEY_RE.search(metric_key):
        return False
    heads = [str(rec.get("metric") or "")] + [str(x) for x in list(rec.get("col_header") or [])[-1:]]
    for t in heads:
        words = re.findall(r"[^\s()\[\]:,]+", t)
        if not words:
            continue
        if words[0][:1] in ("\u0394", "\u2206") or _DIFF_WORD_ONLY_RE.fullmatch(words[0]) or _DIFF_WORD_ONLY_RE.fullmatch(words[-1]):
            return True
    rows = [str(x).strip() for x in list(rec.get("row_label") or [])[-1:]]
    return any(_DIFF_WORD_ONLY_RE.fullmatch(r) or r in ("\u0394", "\u2206") for r in rows)


def decide_unit(rec: dict[str, Any], metric_key: str, numeric: str, heading: str) -> tuple[str | None, str | None]:
    v = _vocab()
    printed_unit = str(rec.get("unit") or "").strip()
    decided = rec.get("unit_key") if rec.get("unit_key") in v["valid_units"] else None
    if printed_unit and decided is None:
        if "%" in printed_unit or printed_unit.lower() in ("percent", "percentage"):
            decided = "percent"
        else:
            decided, _ = kb_extract.lookup(v["unit_labels"], printed_unit)
    if decided is None and not printed_unit:
        # A unit printed in a bracket of the column header ("RMSD (Å)"), nearest level first.
        for level in reversed([str(x) for x in rec.get("col_header") or []]):
            par = kb_extract.trailing_parenthetical(level)
            if par:
                got = "percent" if par.strip() == "%" else kb_extract.lookup(v["unit_labels"], par)[0]
                if got in v["valid_units"]:
                    decided, printed_unit = got, par
                    break
    head = f"{heading} ({printed_unit})" if printed_unit and printed_unit not in heading else heading
    try:
        unit, detail = kb_promote._unit_for_cell(
            metric_key=metric_key,
            numeric_value=numeric,
            printed_value=rec["value"],
            metric_heading=head,
            decided_unit=decided,
            unit_labels=v["unit_labels"],
            valid_units=v["valid_units"],
            header_levels=rec.get("col_header") or [],
            caption=rec.get("caption") or "",
        )
    except (ValueError, TypeError) as exc:
        return None, f"unit_error:{exc}"
    if not _dimensions().get(metric_key) or "unit-unreported" not in v["valid_units"]:
        return unit, detail
    # A concept with a physical dimension takes its unit only from the paper; the pipeline's
    # "unitless" default would be an inferred unit, so an unprinted unit stays unit-unreported.
    if unit is None and str(detail or "").startswith("missing_resource_unit"):
        if decided and decided in kb_promote.RESOURCE_METRIC_ALLOWED_UNITS.get(metric_key, ()):
            return decided, "unit as the extractor read it from the paper"
        return "unit-unreported", "no unit printed"
    if unit == "unitless" and decided is None:
        return "unit-unreported", ("unrecognised printed unit: " + printed_unit[:40]) if printed_unit else "no unit printed"
    return unit, detail


@lru_cache(maxsize=1)
def _dimensions() -> dict[str, str]:
    """rb:physicalDimension of each metric concept, from the metric vocabulary."""
    text = (kb_extract.REPO_ROOT / "data" / "vocab" / "metric.ttl").read_text()
    out = {}
    for m in re.finditer(r"^:([a-z0-9-]+) a skos:Concept(.*?)\s\.\s*$", text, re.M | re.S):
        d = re.search(r'rb:physicalDimension "([a-z-]+)"', m.group(2))
        if d:
            out[m.group(1)] = d.group(1)
    return out


def _locator(rec: dict[str, Any], source_id: str) -> str:
    parts = []
    if rec.get("file") and rec["file"] != source_id:
        parts.append(rec["file"])
    if rec.get("table_label"):
        parts.append(rec["table_label"])
    if rec["kind"] == "grid":
        parts.append(f"sheet '{rec.get('sheet', '')}' cell {rec['cell']}")
    if rec.get("page") is not None:
        parts.append(f"page {rec['page']}")
    if rec["kind"] == "text":
        parts.append(f"text: {rec.get('context', '')[:200]}")
    else:
        if rec.get("row_group"):
            parts.append(f"block '{' / '.join(rec['row_group'])}'")
        if rec.get("row_label"):
            parts.append(f"row '{' / '.join(rec['row_label'])}'")
        if rec.get("col_header"):
            parts.append(f"column '{' | '.join(rec['col_header'])}'")
    return ", ".join(parts)


def _is_text_or_figure(rec: dict[str, Any]) -> bool:
    """A value from running text or a legend: no table cell, no row label. Values read from a figure's own data, with rows and blocks, are table values."""
    return rec.get("kind") == "text" or (not rec.get("row_label") and not rec.get("cell") and (not rec.get("table_label") or bool(_FIGURE_RE.match(str(rec.get("table_label") or "")))))


def _value_key(rec: dict[str, Any], metric_key: str | None) -> tuple:
    system = re.sub(r"\s+", "", str(rec.get("system") or "")).casefold()
    return (system, metric_key, numeric_of(str(rec.get("value") or "")))


def build_outputs(source_id: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    v = _vocab()
    table_index: dict[str, int] = {}
    candidates: list[dict[str, Any]] = []
    records: dict[str, dict[str, Any]] = {}
    tables: dict[int, dict[str, Any]] = {}
    seen_cids: set[str] = set()
    table_values: set[tuple] = set()
    for rec in results:
        if not _is_text_or_figure(rec):
            mk, _ = resolve_metric(rec)
            table_values.add(_value_key(rec, mk))
    for rec in results:
        tidx = table_index.setdefault(rec["table_key"], len(table_index))
        tbl = tables.setdefault(tidx, {"table_index": tidx, "label": rec.get("table_label", ""), "kept_cells": [], "excluded_cells": []})
        loc = _locator(rec, source_id)
        numeric = numeric_of(rec["value"])
        cid = "mx-" + _h(source_id, rec["unit_id"], rec["table_key"], loc, rec["value"])
        if cid in seen_cids:
            continue
        seen_cids.add(cid)
        cand = {
            "candidate_id": cid,
            "source_id": source_id,
            "source_locator": loc,
            "layer_sha256": rec.get("layer", ""),
            "anchor": {
                "kind": "table" if rec["kind"] != "text" else "text",
                "index": tidx,
                "table_index": tidx,
                "label": rec.get("table_label", ""),
                "caption": rec.get("caption", ""),
            },
            "row_label": " / ".join(rec.get("row_label") or []),
            "row_label_parts": list(rec.get("row_label") or []),
            "row_section": " / ".join(rec.get("row_group") or []),
            "column_header": list(rec.get("col_header") or []),
            "printed_value": rec["value"],
            "numeric_value": numeric,
            "span": {"prefix": " ".join(rec.get("row_group") or []), "exact": rec["value"], "suffix": ""},
            "metric": {"printed": rec.get("metric")},
            "model": {"printed": rec.get("system")},
            "fields": {k: rec.get(k) for k in ("dataset", "split", "conditions", "direction", "unit")},
        }
        if rec.get("cell"):
            cand["position"] = {"cell": rec["cell"], "sheet": rec.get("sheet", "")}
        if rec.get("page") is not None:
            cand["page"] = rec["page"]
        candidates.append(cand)

        if numeric is None:
            tbl["excluded_cells"].append({"candidate_id": cid, "reason": "no_numeric_value"})
            continue
        metric_key, heading = resolve_metric(rec)
        cand["metric"]["decided"] = metric_key
        if metric_key is None:
            tbl["excluded_cells"].append({"candidate_id": cid, "reason": "unresolved_metric"})
            continue
        if is_unresolved_difference(rec, metric_key):
            tbl["excluded_cells"].append({"candidate_id": cid, "reason": "difference_without_difference_metric"})
            continue
        system = str(rec.get("system") or "").strip()
        if not system:
            tbl["excluded_cells"].append({"candidate_id": cid, "reason": "no_system"})
            continue
        unit_key, unit_detail = decide_unit(rec, metric_key, numeric, heading)
        if unit_key is None:
            tbl["excluded_cells"].append({"candidate_id": cid, "reason": unit_detail or "no_unit"})
            continue
        if _is_text_or_figure(rec):
            vk = _value_key(rec, metric_key)
            if vk in table_values:
                tbl["excluded_cells"].append({"candidate_id": cid, "reason": "duplicate_result"})
                continue
            table_values.add(vk)
        model_dir = str(rec.get("direction") or "")
        direction = v["metric_directions"].get(metric_key) or (model_dir if model_dir in ("higher", "lower") else "unknown")

        sys_id = "configuration-mx-" + _h(source_id, system)
        cond = " | ".join(str(x) for x in (rec.get("dataset"), rec.get("split"), rec.get("conditions")) if x)
        eval_id = "evaluation-mx-" + _h(source_id, system, cond, rec["table_key"])
        res_id = "result-mx-" + _h(cid)
        records.setdefault(sys_id, {
            "id": sys_id, "kind": "configuration", "name": system, "source_ids": [source_id],
            "links": [], "attributes": {"reported_name": system},
        })
        records.setdefault(eval_id, {
            "id": eval_id, "kind": "evaluation", "name": f"{system}: {cond}"[:500], "source_ids": [source_id],
            "links": [{"relation": "system", "target_id": sys_id}],
            "attributes": {"dataset": rec.get("dataset"), "split": rec.get("split"), "protocol": cond},
        })
        res_attrs = {
            "candidate_id": cid,
            "metric": metric_key,
            "metric_direction": direction,
            "numeric_value": numeric,
            "printed_value": rec["value"],
            "source_locator": loc,
            "unit": unit_key,
            "promoted_by": "kb/model_extract",
        }
        if unit_detail:
            res_attrs["unit_detail"] = unit_detail
        if rec.get("split"):
            res_attrs["split"] = rec["split"]
        records[res_id] = {
            "id": res_id, "kind": "result", "name": f"{system}: {heading}"[:500], "source_ids": [source_id],
            "links": [{"relation": "evaluation", "target_id": eval_id}], "attributes": res_attrs,
        }
        tbl["kept_cells"].append({"candidate_id": cid, "result_id": res_id})
    return {
        "candidates": candidates,
        "records": list(records.values()),
        "promote_json": {"tables": [tables[k] for k in sorted(tables)]},
        "tables": len(table_index),
    }
