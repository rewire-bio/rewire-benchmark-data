"""MetaLead: results of NLP papers as (task, train dataset, test dataset, metric, value, experiment type).

A gold tuple is one target: its value, with the metric and the test dataset as names to find on the
row that carries the value. Task, train dataset and experiment type are not scored.
"""

import json
import pathlib
import re

NAME = "metalead"
CHECKS = ("metric", "dataset")
FIELD_OF = {"metric": "metric", "dataset": "test_dataset"}

NUM = re.compile(r"-?\d+(?:\.\d+)?")

METRICS = {
    "f1": r"\bf ?-? ?1\b|\bf ?-? ?score|\bf ?-? ?measure",
    "accuracy": r"\bacc\b|accuracy|\bacc\.",
    "rouge1": r"\br(?:ouge|g)? ?-? ?1\b",
    "rouge2": r"\br(?:ouge|g)? ?-? ?2\b",
    "rougel": r"\br(?:ouge|g)? ?-? ?l\b",
    "bleu": r"bleu",
    "bleu4": r"bleu ?-? ?4|\bb ?-? ?4\b",
    "perplexity": r"perplexity|\bppl\b|\bpp\b",
    "precision": r"\bprec(?:ision)?\b",
    "recall": r"\brec(?:all)?\b",
    "avg": r"\bavg|average|\bmean\b",
    "sentaccuracy": (
        r"(?:sent|sentence|overall|frame|semantic).{0,20}\bacc(?:uracy|\.)?\b"
        r"|\bacc(?:uracy|\.)?\b.{0,20}(?:sent|sentence|overall|frame|semantic)"
    ),
    "overallaccuracy": (
        r"(?:overall|sent|sentence|frame|semantic).{0,20}\bacc(?:uracy|\.)?\b"
        r"|\bacc(?:uracy|\.)?\b.{0,20}(?:overall|sent|sentence|frame|semantic)"
    ),
    "em": r"\bem\b|exact",
    "fnmi": r"nmi",
    "fbc": r"b ?-? ?cubed|\bfbc\b|b3",
    "spearman": r"spearman|\b\u03c1|correlation|\bcorr",
    "meteor": r"meteor|\bmtr\b",
    "fs": r"\bf ?-? ?s\b|f ?-? ?score",
    "vm": r"\bv ?-? ?m\b|v ?-? ?measure",
    "las": r"\blas\b|labell?ed attachment",
    "uas": r"\buas\b|unlabell?ed attachment",
    "mcc": r"\bmcc\b|matthew",
    "berts": r"bert ?-? ?s",
    "ter": r"\bter\b",
    "nist4": r"nist",
}
GOLD_METRIC = {
    "F1": "f1",
    "Accuracy": "accuracy",
    "ROGUE-1": "rouge1",
    "ROUGE-1": "rouge1",
    "ROGUE-2": "rouge2",
    "ROUGE-2": "rouge2",
    "ROGUE-L": "rougel",
    "ROUGE-L": "rougel",
    "BLEU": "bleu",
    "BLEU-4": "bleu4",
    "Perplexity": "perplexity",
    "Precision": "precision",
    "Recall": "recall",
    "AVG": "avg",
    "Sent-Accuracy": "sentaccuracy",
    "Overall-Accuracy": "overallaccuracy",
    "Exact Match (EM)": "em",
    "Fuzzy normalized mutual information (FNMI)": "fnmi",
    "Fuzzy B-Cubed (FBC)": "fbc",
    "Spearman Correlation": "spearman",
    "METEOR": "meteor",
    "F-Score (F-S)": "fs",
    "V-Measure (V-M)": "vm",
    "Labeled Attachment Score": "las",
    "Unlabeled Attachment Score": "uas",
    "Matthew's Correlation Coefficient (MCC)": "mcc",
    "Matthews Correlation Coefficient (MCC)": "mcc",
    "BERT-S": "berts",
    "BERTScore": "berts",
    "TER": "ter",
    "NIST-4": "nist4",
}
DROP = {"english", "dev", "test", "the", "corpus", "dataset", "task", "v", "of", "and"}


def number(text):
    m = NUM.search(str(text).replace(",", ""))
    return float(m.group()) if m else None


def same(a, b):
    return a is not None and b is not None and (abs(a - b) < 1e-9 or abs(a * 100 - b) < 1e-6 or abs(a - b * 100) < 1e-6)


def compact(text):
    return re.sub(r"[^a-z0-9]", "", text.lower().replace("\u2192", "").replace("\u2019", ""))


def metric_named(gold, text):
    key = GOLD_METRIC.get(gold)
    if key:
        return bool(re.search(METRICS[key], text.lower()))
    gold_compact = compact(gold)
    return bool(gold_compact) and gold_compact == compact(text)


def dataset_named(gold, text):
    """Every word of the gold name (or of its bracketed short form) is printed in the text."""
    clean_text = text.lower().replace("\u2019", "")
    body_tokens = set(re.findall(r"[a-z]+|\d+", clean_text))
    body_compact = compact(text)
    short = re.findall(r"\(([^)]+)\)", gold)
    forms = [re.sub(r"\([^)]*\)", " ", gold), *short]
    for form in forms:
        words = [w for w in re.findall(r"[a-z]+|\d+", form.lower().replace("\u2019", "")) if w not in DROP]
        if not words:
            continue
        ok = True
        for w in words:
            alts = [w] + ([w[2:]] if re.fullmatch(r"(19|20)\d\d", w) else [])
            if not any((a in body_compact if len(a) >= 6 else a in body_tokens) for a in alts):
                ok = False
        if ok:
            return True
    return False


def table_no(text):
    m = re.search(r"tab(?:le|\.)?\s*(\d+)", (text or "").lower())
    return m.group(1) if m else None


def gold(folder, paper):
    ann = json.loads(pathlib.Path(folder, "dataset/annotations/metalead_annotations.json").read_text())
    out = []
    for g in ann[paper if paper in ann else paper + ".pdf"]["TDMs"]:
        out.append(
            {
                "field": "value",
                "number": g["Result"],
                "names": {"metric": g["Metric"], "dataset": g["Test-Dataset"]},
                "table": table_no(g.get("Notes") or g.get("notes")),
            }
        )
    return out


def papers(folder, which):
    split = json.loads(pathlib.Path(folder, "split.json").read_text())
    ids = split["dev"] + split["test"] if which == "all" else split[which]
    return [p.removesuffix(".pdf") for p in ids]


def cells(row):
    """The values of one predicted row: (field, number)."""
    return [("value", number(row["fields"].get("value")))]


def named(check, gold_name, text):
    return metric_named(gold_name, text) if check == "metric" else dataset_named(gold_name, text)
