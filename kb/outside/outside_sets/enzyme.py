"""Enzyme kinetics (the BRENDA-enzyme set of the Scientific Table Generation benchmark; expert key
from the Enzyme Co-Scientist golden benchmark).

A key row is one enzyme, variant and substrate with up to three constants: Km, kcat and kcat/Km.
Each constant is one target. The key gives every constant in mM, 1/s and 1/(mM s), so a printed
value also matches after a standard change of unit (micromolar, molar, per minute).
Name checks on the row that carries the value: which constant it is, the substrate, and the variant
(a wild-type row passes the variant check). Enzyme, organism and conditions are not scored.
"""

import json
import pathlib
import re

NAME = "enzyme"
CHECKS = ("constant", "substrate", "variant")
FIELD_OF = {"constant": None, "substrate": "substrate", "variant": "commentary[mutant]"}
VALUE_FIELDS = ("km", "kcat", "km_kcat")
NUM = re.compile(r"-?\d+(?:\.\d+)?(?:\s*[x\u00d7]\s*10\s*\^?\s*[-\u2212]?\d+|[eE][-+]?\d+)?")
FACTORS = (1, 1e-3, 1e3, 1 / 60, 60, 1e3 / 60, 1e-3 / 60, 1e-6, 1e6)
RATIO = r"k\s*cat\s*/\s*k\s*m|efficiency|specificity constant"
CONSTANT = {"km": r"\bk\s*m\b|michaelis|\b[ks]\s*0\.5\b", "kcat": r"\bk\s*cat\b|turnover", "km_kcat": RATIO}
UNIT_FIELD = {"km": "unit_km", "kcat": "unit_kcat", "km_kcat": "unit_km_kcat"}


def number(text):
    if text is None:
        return None
    s = str(text).replace(",", "").replace("\u2212", "-")
    m = NUM.search(s)
    if not m:
        return None
    t = re.sub(r"\s*[x\u00d7]\s*10\s*\^?\s*", "e", m.group())
    return float(t.replace(" ", ""))


def unit_factor(field, unit_text):
    """Scale factor converting a printed value in `unit_text` to the key's units (mM, 1/s, 1/(mM s))."""
    u = str(unit_text or "").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u").replace(" ", "")
    if not u:
        return None
    if field == "km":
        if "nm" in u:
            return 1e-6
        if "um" in u:
            return 1e-3
        if "mm" in u:
            return 1.0
        if u in ("m", "mol/l", "moll-1"):
            return 1e3
    if field == "kcat":
        if "min" in u:
            return 1.0 / 60.0
        if "s" in u:
            return 1.0
    return None


def same(pred, gold, factor=None):
    if pred is None or gold is None:
        return False
    factors = (factor,) if factor is not None else FACTORS
    return any(abs(pred * f - gold) <= max(abs(gold) * 2e-3, 6e-7) for f in factors)


def compact(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def table_no(text):
    m = re.search(r"tab(?:le|\.)?\s*(\d+)", (text or "").lower())
    return m.group(1) if m else None


def named(check, gold_name, text):
    if check == "constant":
        t = re.sub(r"[{}_^$\\]|</?su[bp]>|app\b", "", text.lower())
        if gold_name != "km_kcat":
            t = re.sub(RATIO, " ", t)
        return bool(re.search(CONSTANT[gold_name], t))
    body = compact(text)
    if check == "variant":
        if compact(gold_name) in ("wt", "wildtype", "na", ""):
            return not bool(re.search(r"\b[A-Z]\d{2,4}[A-Z*]\b", str(text)))
        return all(compact(p) in body for p in re.split(r"[/,+ ]+", gold_name) if compact(p))
    parts = [gold_name, *re.split(r"[,(]", gold_name)]
    return any(len(compact(p)) > 1 and compact(p) in body for p in parts)


def _targets(rows):
    out = []
    for f in rows:
        for field in VALUE_FIELDS:
            n = number(f.get(field)) if (f.get(field) or "NA").upper() not in ("NA", "N/A", "ND", "") else None
            if n is not None:
                out.append(
                    {
                        "field": field,
                        "number": n,
                        "table": None,
                        "names": {
                            "constant": field,
                            "substrate": f.get("substrate", ""),
                            "variant": f.get("commentary[mutant]", "WT"),
                        },
                    }
                )
    return out


def gold(folder, paper):
    for sub in ("gold-dev", "gold"):
        f = pathlib.Path(folder, sub, f"{paper}.jsonl")
        if f.exists():
            return _targets([json.loads(line)["fields"] for line in f.read_text().splitlines()])
    return []


def papers(folder, which):
    return json.loads(pathlib.Path(folder, "split.json").read_text())[which]


def cells(row):
    f = row["fields"]
    if "value" in f:
        return [("value", number(f["value"]))]
    return [(k, number(f[k])) for k in VALUE_FIELDS if f.get(k)]


def match(field, num, gold_number, row):
    """Compare a predicted number to the key using the row's unit field when it is recognized."""
    unit_key = UNIT_FIELD.get(field)
    unit_val = row["fields"].get(unit_key) if unit_key else None
    return same(num, gold_number, unit_factor(field, unit_val))
