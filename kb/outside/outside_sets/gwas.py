"""GWAS Catalog associations: one target per catalogued association of a paper, found by its
variant id. Name checks on the row that carries the variant: the p value (the catalogue keeps one
significant digit, so a printed 4.2e-22 or 3.6e-22 matches 4e-22) and the effect size (odds ratio or
beta, compared as printed, ignoring direction; an odds ratio also matches its reciprocal).
Trait, mapped gene and ontology ids are not scored yet. The catalogue keeps only the lead variants
that pass its rule, so precision is a weak floor here.
"""

import json
import math
import pathlib
import re

NAME = "gwas"
CHECKS = ("p_value", "effect")
FIELD_OF = {"p_value": "p_value", "effect": None}
RS = re.compile(r"\brs\d{3,}\b", re.I)
PVAL = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[x\u00d7*\u00b7]\s*10\s*\^?\s*|e)\s*\(?\s*([-\u2212\u2013])\s*(\d+)", re.I)
NUM = re.compile(r"\d+\.\d+|\d+")


def same(pred, gold):
    return pred is not None and pred == gold


def table_no(text):
    m = re.search(r"tab(?:le|\.)?\s*(\d+)", (text or "").lower())
    return m.group(1) if m else None


def pvalues(text):
    out = [(float(m.group(1)), -int(m.group(3))) for m in PVAL.finditer(text)]
    for m in re.finditer(r"\b0\.0\d+\b", text):  # a plain decimal such as 0.00003
        v = float(m.group())
        if not v:
            continue
        e = math.floor(math.log10(v))
        out.append((v / 10**e, e))
    return out


def effect_matches(gold_value, text):
    """Whether a printed number in `text` matches `gold_value` (or its reciprocal) at its decimals."""
    if gold_value is None:
        return True
    cleaned = re.sub(r"[{}^$\\]|</?sup>", "", str(text).replace(",", ""))
    for t in NUM.findall(cleaned):
        dec = len(t.split(".")[1]) if "." in t else 0
        x = float(t)
        if x == 0:
            continue
        if dec == 0:
            if x == gold_value or (gold_value >= 2 and round(1.0 / x) == gold_value):
                return True
            continue
        candidates = (gold_value, 1 / gold_value) if gold_value else (gold_value,)
        for g in candidates:
            if dec == 1 and abs(g - 1.0) < 0.2 and g != gold_value:
                continue
            if abs(round(g, dec) - x) < 1e-12 or abs(math.floor(g * 10**dec) / 10**dec - x) < 1e-12:
                return True
    return False


def named(check, gold_value, text):
    text = re.sub(r"[{}^$\\]|</?sup>", "", str(text).replace(",", ""))
    if check == "p_value":
        m, e = gold_value
        for pm, pe in pvalues(text):
            while pm >= 10:
                pm, pe = pm / 10, pe + 1
            if (pe == e and (round(pm) == m or math.floor(pm) == m)) or (pe == e - 1 and round(pm) == 10 and m == 1):
                return True
        return False
    return effect_matches(gold_value, text)


def _targets(rows):
    out = []
    for r in rows:
        ids = [s.get("rs_id") or "" for s in r.get("snp_allele") or []]
        eff = r.get("or_value")
        if eff in (None, "") and r.get("beta"):
            m = NUM.search(str(r["beta"]))
            eff = m.group() if m else None
        out.append(
            {
                "field": "rsid",
                "number": ids[0].lower() if ids and ids[0] else None,
                "table": None,
                "names": {
                    "p_value": (r.get("pvalue_mantissa"), r.get("pvalue_exponent")),
                    "effect": float(eff) if eff not in (None, "") else None,
                },
            }
        )
    return out


def gold(folder, paper):
    """Each target is marked in_files when its variant id is printed in the article files given to
    the method; the rest of the catalogue's rows come from supplementary files."""
    out = _targets(json.loads(pathlib.Path(folder, "gold", f"{paper}.json").read_text()))
    paper_dir = pathlib.Path(folder, "papers", paper)
    parts = []
    for name in ("article.xml", "article.html", "article.txt", "article.md"):
        candidate = paper_dir / name
        if candidate.is_file():
            parts.append(candidate.read_text(errors="replace").lower())
    text = "\n".join(parts)
    for g in out:
        g["in_files"] = bool(g["number"]) and g["number"] in text
    return out


def papers(folder, which):
    return json.loads(pathlib.Path(folder, "split.json").read_text())[which]


def prepare(rows):
    """Values a pipeline read one by one are gathered into one row per variant, table and stage, so
    the p value and the effect size printed on a variant's line are read together."""
    out, groups = [], {}
    for row in rows:
        f = row["fields"]
        if "value" not in f or f.get("rsid"):
            out.append(row)
            continue
        vals = (f.get("value"), row.get("raw"), *(v for k, v in f.items() if k != "value"))
        text = " ; ".join(str(t) for t in vals if t)
        ids = sorted({m.lower() for m in RS.findall(text)})
        for rsid in ids[:1] if len(ids) == 1 else []:
            key = (rsid, row.get("context") or row.get("caption"), row.get("stage", "written"))
            g = groups.setdefault(
                key,
                {
                    "table": "associations",
                    "fields": {"rsid": rsid},
                    "stage": key[2],
                    "labels": "",
                    "context": row.get("context"),
                    "kind": row.get("kind", "table"),
                    "fate": row.get("fate"),
                },
            )
            g["labels"] += " ; " + str(f.get("value")) + " | " + " ".join(str(v) for k, v in f.items() if k != "value")
    return out + list(groups.values())


def cells(row):
    rsid = row["fields"].get("rsid")
    ids = RS.findall(str(rsid or "")) or ([str(rsid)] if rsid else [])
    return [("rsid", i.lower()) for i in ids]
