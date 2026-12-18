#!/usr/bin/env python3
"""Records from an extraction: step 3 of the ingestion pipeline (docs/ingestion.md).

One extraction document (kb/extractor/run.py) in, one batch of `needs_review` records out, plus the
entities the paper names that the store does not hold yet. No model is called.

For each extracted value:

- The value must parse as one number (a spread in brackets or after a plus-minus sign is allowed).
- The metric is resolved against the metric vocabulary from the value's labels, nearest first
  (kb/extract.py, as kb/promote.py does), then from the caption of its table when the caption
  names exactly one metric. A value whose metric does not resolve is not written; its printed
  metric name is counted in `metric_requests`.
- The system, benchmark and dataset are found with a matcher from kb/linking (`ranked` by default),
  with the paper's own records hidden, so a link is always to a record another paper supports.
- Every result gets an evaluation with exactly one system, assessment and data link
  (docs/record-contract.md). The system is a configuration named as the paper prints it,
  `configuration_of` the matched model or method when there is one. The assessment is a protocol
  for the table, figure or passage, `part_of` the matched benchmark when there is one. The data is
  the matched dataset, or a dataset subset for the protocol when there is none.
- A system with no match becomes an entity request: the name and where the paper uses it, for the
  entity intake agent (agents/intake.md) to research and add.

Every record carries `attributes.promoted_by`: this writer and the extractor version. Readers that
keep machine-written records out of gold data key on that attribute. A result also carries
`extraction_id`, the id of the extracted value it was written from.

    python kb/intake/records.py --extraction <doc.json> --source-id <id> --out <dir>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
KB = HERE.parent
ROOT = KB.parent
for p in (KB, KB / "linking", KB / "experiments"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from arms.captions import Captions  # noqa: E402,F401

WRITER = "kb/intake/records.py"
# Comparison fields the extraction does not carry yet. Null blocks automatic comparison.
UNREAD_COMPARISON = ("dataset_version", "split", "population", "inputs", "adaptation", "metric_implementation",
                     "aggregation", "budget")
_NUM = r"[-+\u2212]?(?:\d{1,3}(?:[,\u2009\u202f ]\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+\u2212]?\d+|\s*[x\u00d7]\s*10\^?[-+\u2212]?\d+)?|[-+\u2212]?\.\d+"
# A whole printed value: one number, an optional percent sign, then optionally a spread in
# brackets or after a plus-minus sign, and trailing footnote marks. Ranges, ratios, comparators
# and anything else do not parse.
_SPREAD = rf"(?:{_NUM})\s*%?(?:\s*(?:-|\u2013|\u2014|,|;|to)\s*(?:{_NUM})\s*%?)?"
NUMBER = re.compile(rf"^({_NUM})\s*(%)?(?:\s*(?:\(\s*{_SPREAD}\s*\)|\[\s*{_SPREAD}\s*\]|\u00b1\s*(?:{_NUM})\s*%?))?\s*[*\u2020\u2021\u00a7#]*$")


def short(*parts: str) -> str:
    return hashlib.sha256("\u0000".join(parts).encode()).hexdigest()[:12]


def numeric(printed: str) -> tuple[str | None, bool]:
    """The decimal string of a printed value, and whether it is printed as a percentage."""
    m = NUMBER.match(printed.strip())
    if not m:
        return None, False
    text = re.sub(r"[,\u2009\u202f ]", "", m.group(1)).replace("\u2212", "-")
    text = re.sub(r"[x\u00d7]10\^?", "e", text)
    try:
        return str(Decimal(text)), bool(m.group(2))
    except InvalidOperation:
        return None, False


class Vocab:
    def __init__(self):
        import extract as kb_extract
        self.kb_extract = kb_extract
        self.metrics = kb_extract.load_scheme_labels("metric", ROOT)
        self.directions = kb_extract.load_metric_directions(ROOT)
        ttl = (ROOT / "data/vocab/metric.ttl").read_text("utf-8")
        self.valid = set(re.findall(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", ttl, re.MULTILINE))

    def heading(self, text: str) -> str | None:
        """The one valid metric concept a heading names, or None."""
        if not text.strip():
            return None
        key, count, _ = self.kb_extract.resolve_metric_heading(self.metrics, text)
        return key if key and count <= 1 and key in self.valid else None

    def in_caption(self, caption: str) -> str | None:
        """The metric a caption names, when it names exactly one."""
        low = caption.casefold()
        found = {k for label, keys in self.metrics.items() if len(label) > 2
                 and re.search(r"(?<![\w-])" + re.escape(label) + r"(?![\w-])", low) for k in keys}
        found &= self.valid
        return found.pop() if len(found) == 1 else None

    def metric(self, pred: dict, caption: str = "") -> tuple[str | None, str, str]:
        """The metric concept of a value, where it was read (its own labels, nearest first, then the
        caption of its table) and the label that named it."""
        for text in [pred.get("metric") or ""] + list(reversed(pred.get("labels") or [])):
            if text.strip():
                key, count, _ = self.kb_extract.resolve_metric_heading(self.metrics, text)
                if key and count <= 1:
                    return (key, "label", text) if key in self.valid else (None, "", "")
        key = self.in_caption(caption) if caption else None
        return (key, "caption", "") if key else (None, "", "")


def locate(pred: dict) -> dict:
    """Where a value is, as fields: file, then table, figure or passage, with the row and column
    labels that select the cell. Empty fields are left out."""
    table = pred.get("table_ref") or (pred.get("context") if pred["kind"] == "table" else None)
    fields = {
        "file": pred["file"], "table": table, "figure": pred.get("figure_id"), "panel": pred.get("panel"),
        "cell": pred.get("address"),
        "row_labels": [x for x in pred.get("row_labels") or [] if x],
        "column_labels": [x for x in pred.get("column_labels") or [] if x],
        "sentence": pred.get("context") if pred["kind"] == "text" else None,
    }
    if not fields["row_labels"] and not fields["column_labels"]:
        fields["labels"] = [x for x in pred.get("labels") or [] if x]  # extractions before the labels were split
    return {k: v for k, v in fields.items() if v}


def where(pred: dict) -> str:
    """The locator as one line, rendered from `locate`."""
    loc = locate(pred)
    parts = [f"file {loc['file']}"]
    if "table" in loc:
        parts.append(f"table {loc['table']}")
    if "figure" in loc:
        parts.append(f"figure {loc['figure']}" + (f" panel {loc['panel']}" if "panel" in loc else ""))
    if "cell" in loc:
        parts.append(f"cell {loc['cell']}")
    if "row_labels" in loc:
        parts.append("row " + " / ".join(loc["row_labels"])[:200])
    if "column_labels" in loc:
        parts.append("column " + " / ".join(loc["column_labels"])[:200])
    if "labels" in loc:
        parts.append("labels " + " / ".join(loc["labels"])[:200])
    if "sentence" in loc:
        parts.append(f'sentence "{loc["sentence"][:200]}"')
    return "; ".join(parts)


COPIED = re.compile(r"\b(taken|copied|adopted|cited|quoted|reproduced|borrowed) from\b|\bas reported (in|by)\b"
                    r"|\breported (in|by) (the )?(original|respective|their|prior|previous)\b"
                    r"|\bfrom the (original|respective) (paper|papers|publication|publications|work|works)\b", re.I)


def origin_of(pred: dict, caption: str) -> str:
    """Who produced a number. A caption or label that says values come from other work makes it a
    compilation; a caption without that makes it the authors' own; with no caption it is unreported."""
    text = " ".join([caption, *(pred.get("labels") or []), pred.get("context") or ""])
    if COPIED.search(text):
        return "paper_compilation"
    return "author_reported" if caption or pred["kind"] == "text" else "unreported"


def group_of(pred: dict) -> str:
    """What one protocol covers: a table, a figure, or the paper's running text in one file."""
    if pred["kind"] == "text":
        return f"{pred['file']}#text"
    return f"{pred['file']}#{pred.get('table_ref') or pred.get('figure_id') or pred.get('context') or pred['kind']}"


def system_label(pred: dict, vocab: "Vocab | None" = None) -> str:
    """The system a value belongs to: the extractor's system, else the first label, skipping labels
    that name a metric (tables with metrics in rows)."""
    for text in [pred.get("system") or ""] + list(pred.get("labels") or []):
        text = text.strip()
        if text and not (vocab and vocab.heading(text)):
            return text
    return ""


def build(doc: dict, source_id: str, title: str, catalogue, matcher, vocab: Vocab, captions=None) -> dict:
    """`captions(pred)` gives the caption of a value's table for extractions that do not carry one."""
    work = short(source_id)
    version = doc["extractor_version"]
    stamp = {"promoted_by": f"{WRITER} from kb/extractor/run.py {version}"}
    out: dict[str, dict] = {}
    requests: dict[str, dict] = {}
    unknown_metrics: dict[str, int] = {}
    counts = {"values": 0, "written": 0, "no_metric": 0, "not_numeric": 0, "no_system_label": 0,
              "duplicate": 0, "metric_from_caption": 0, "system_linked": 0, "benchmark_linked": 0, "dataset_linked": 0}
    seen: set[tuple] = set()

    def put(rec: dict) -> str:
        out.setdefault(rec["id"], rec)
        return rec["id"]

    for pred in doc["records"]:
        counts["values"] += 1
        printed = pred["value"].strip()
        number, percent = numeric(printed)
        if number is None:
            counts["not_numeric"] += 1
            continue
        caption = pred.get("caption") or (captions(pred) if captions else "")
        metric, read_from, metric_label = vocab.metric(pred, caption)
        if not metric:
            counts["no_metric"] += 1
            printed_metric = (pred.get("metric") or "").strip()
            if printed_metric:
                unknown_metrics[printed_metric] = unknown_metrics.get(printed_metric, 0) + 1
            continue
        counts["metric_from_caption"] += read_from == "caption"
        label = system_label(pred, vocab)
        if not label:
            counts["no_system_label"] += 1
            continue
        loc = where(pred)
        match = matcher({"labels": [x for x in pred.get("labels") or [] if x], "locator": loc,
                         "paper": source_id, "paper_title": title}, catalogue)
        group = group_of(pred)

        parent = match.get("system")
        config_id = f"intake-{work}-config-{short(label.casefold())}"
        put({"id": config_id, "kind": "configuration", "name": label[:500],
             "description": f"{label}; settings beyond the label are not extracted.",
             "status": "needs_review", "facets": {}, "source_ids": [source_id],
             "links": [{"relation": "configuration_of", "target_id": parent}] if parent else [],
             "attributes": {"configuration_type": "reported_configuration", "reported_name": label,
                            "source_locator": loc, "provenance_note": f"System label read from {loc}.",
                            "missing_metadata": {"checkpoint_revision": {"reason": "unextracted"},
                                                 "parameters": {"reason": "unextracted"}}, **stamp}})
        if not parent:
            req = requests.setdefault(label.casefold(), {"name": label, "kind": "model or method",
                                                         "work_id": doc["work_id"], "where": []})
            if len(req["where"]) < 3 and loc not in req["where"]:
                req["where"].append(loc)

        benchmark = match.get("benchmark")
        proto_id = f"intake-{work}-protocol-{short(group)}"
        name = (pred.get("context") if pred["kind"] != "text" else None) or group.split("#", 1)[1]
        put({"id": proto_id, "kind": "protocol", "name": f"{name}"[:500],
             "description": f"Evaluation reported in {group.replace('#', ', ')}."[:180],
             "status": "needs_review", "facets": {}, "source_ids": [source_id],
             "links": [{"relation": "part_of", "target_id": benchmark}] if benchmark else [],
             "attributes": {"protocol": name[:500], "source_locator": loc,
                            "task_link_exemption": "Written from one extraction; not matched to a shared task.",
                            **stamp}})

        dataset = match.get("dataset")
        linked_dataset = bool(dataset)
        if not dataset:
            dataset = put({"id": f"intake-{work}-subset-{short(group)}", "kind": "dataset_subset",
                           "name": f"Data of {name}"[:500],
                           "description": f"Source-defined evaluation data for {name[:300].rstrip('.')}.",
                           "status": "needs_review", "facets": {}, "source_ids": [source_id],
                           "links": [{"relation": "used_in", "target_id": proto_id}],
                           "attributes": {"source_locator": loc, **stamp,
                                          "missing_metadata": {"split_manifest": {"reason": "unextracted"}}}})

        eval_id = f"intake-{work}-eval-{short(config_id, proto_id, dataset)}"
        put({"id": eval_id, "kind": "evaluation", "name": f"{label}: {name}"[:500],
             "description": f"Evaluation of {label} under {name[:250].rstrip('.')}.",
             "status": "needs_review", "facets": {}, "source_ids": [source_id],
             "links": [{"relation": "assessment", "target_id": proto_id},
                       {"relation": "data", "target_id": dataset},
                       {"relation": "system", "target_id": config_id}],
             "attributes": {"comparison": {"protocol_id": proto_id, **dict.fromkeys(UNREAD_COMPARISON)},
                            "origin": origin_of(pred, caption),
                            "protocol": name[:500], "source_locator": loc, **stamp,
                            "missing_metadata": {"budget": {"reason": "unreported"},
                                                 "checkpoint_revision": {"reason": "unextracted"},
                                                 "split_manifest": {"reason": "unextracted"}}}})

        # A label that is only the metric's name adds nothing; "AUROC (test)" stays, as it tells two results apart.
        bare = metric_label if metric_label.strip().casefold() in vocab.metrics else None
        qualifier = [x for x in pred.get("labels") or [] if x and x not in (label, bare)]
        key = (eval_id, metric, "; ".join(qualifier)[:300])
        if key in seen:
            # Two values the store could not tell apart: same evaluation, metric and qualifier.
            counts["duplicate"] += 1
            continue
        seen.add(key)
        place = locate(pred)
        res_id = f"intake-{work}-result-{short(json.dumps(place, sort_keys=True, ensure_ascii=False), label.casefold(), metric)}"
        if res_id in out:
            counts["duplicate"] += 1
            continue
        put({"id": res_id, "kind": "result", "name": f"{label}: {metric} on {name}"[:500],
             "description": f"Extracted value {printed} for {metric}.",
             "status": "needs_review", "facets": {}, "source_ids": [source_id],
             "links": [{"relation": "evaluation", "target_id": eval_id}],
             "attributes": {"printed_value": printed, "numeric_value": number, "metric": metric,
                            **({"metric_qualifier": "; ".join(qualifier)[:300]} if qualifier else {}),
                            "metric_direction": vocab.directions.get(metric, "unknown"),
                            "unit": "percent" if percent else "unit-unreported",
                            "source_locator": loc, "locator": place, "extraction_id": pred["pred_id"], **stamp,
                            "missing_metadata": {"uncertainty": {"reason": "unextracted"},
                                                 "eligible_count": {"reason": "unextracted"},
                                                 "scored_count": {"reason": "unextracted"}}}})
        counts["written"] += 1
        counts["system_linked"] += bool(parent)
        counts["benchmark_linked"] += bool(benchmark)
        counts["dataset_linked"] += linked_dataset

    return {"work_id": doc["work_id"], "extractor_version": version, "counts": counts,
            "records": sorted(out.values(), key=lambda r: r["id"]),
            "entity_requests": sorted(requests.values(), key=lambda r: r["name"].casefold()),
            "metric_requests": sorted(({"printed": k, "values": n} for k, n in unknown_metrics.items()),
                                      key=lambda r: -r["values"])}


def catalogue_and_matcher(name: str = "ranked"):
    import link_match
    import link_store
    from link_catalogue import Catalogue
    store = link_store.Store()
    catalogue = Catalogue(store, store.reach())
    catalogue.store = store
    return catalogue, link_match.MATCHERS[name]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--extraction", type=Path, required=True)
    ap.add_argument("--source-id", required=True, help="the paper's source record, whose own records are hidden from the matcher")
    ap.add_argument("--title", default="")
    ap.add_argument("--matcher", default="ranked")
    ap.add_argument("--folder", type=Path, help="the paper's source folder, for table captions")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    catalogue, matcher = catalogue_and_matcher(args.matcher)
    result = build(json.loads(args.extraction.read_text()), args.source_id, args.title, catalogue, matcher, Vocab(),
                   Captions(args.folder) if args.folder else None)
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "batch.jsonl").open("w") as fh:
        for rec in result["records"]:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    (args.out / "entity-requests.json").write_text(json.dumps(result["entity_requests"], indent=1, ensure_ascii=False) + "\n")
    (args.out / "receipt.json").write_text(json.dumps({k: result[k] for k in ("work_id", "extractor_version", "counts", "metric_requests")}, indent=1) + "\n")
    print(json.dumps(result["counts"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
