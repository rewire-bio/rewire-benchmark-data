"""Value equivalence for the extraction gold standard (protocol Section 8).

`canonical(printed, marker)` turns a printed value into components: point, error, interval low
and high, and a secondary value. Components are compared as exact strings. The same function is
applied to gold cells and to every arm's output, so no side gets a looser rule.

Nothing here rounds, rescales or converts between percent and fraction, and nothing matches on a
leading number: "6 × 10−3" becomes "6e-3", which never equals "6".
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, asdict

SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
SUP_CHARS = "⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺"
MARKER_CHARS = "*†‡§¶#"
NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"


@dataclass(frozen=True)
class Value:
    point: str | None
    error: str | None = None
    low: str | None = None
    high: str | None = None
    secondary: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def _strip_marker(s: str, marker: str | None) -> str:
    if marker:
        for m in [x for x in marker.split(",") if x]:
            for form in (f"^{{{m}}}", m):
                if s.endswith(form):
                    s = s[: -len(form)].rstrip()
                elif s.startswith(form):
                    s = s[len(form):].lstrip()
    # Symbol markers are never part of a value (rule 1 with protocol 4.3 test 3).
    s = s.rstrip(MARKER_CHARS + " ")
    s = s.lstrip(MARKER_CHARS + " ")
    # A trailing ^{...} that is not an exponent of 10 is a marker.
    m = re.search(r"\^\{([^}]*)\}$", s)
    if m and not re.search(r"(?:×|\b)10\^\{[^}]*\}$", s):
        s = s[: m.start()].rstrip()
    return s


def _thousands(s: str) -> str:
    pat = re.compile(r"(?<![\d.,])([1-9]\d{0,2})((?:[,   ]\d{3})+)(\.\d+)?(?![\d,])")
    return pat.sub(lambda m: m.group(1) + re.sub(r"[,   ]", "", m.group(2)) + (m.group(3) or ""), s)


def _exp(sign: str, digits: str) -> str:
    n = int(digits)
    return ("-" if sign == "-" and n != 0 else "") + str(n)


def _exponents(s: str) -> str:
    # Unicode superscript runs become ^{...}.
    s = re.sub(f"[{SUP_CHARS}]+", lambda m: "^{" + m.group(0).translate(SUPERSCRIPT) + "}", s)
    # mantissa × 10^{e}, mantissa × 10^e, mantissa × 10e (text layer that lost the superscript)
    s = re.sub(r"(\d+(?:\.\d+)?)×10(?:\^\{([-+]?)(\d+)\}|\^([-+]?)(\d+)|([-+]?)(\d+))",
               lambda m: m.group(1) + "e" + _exp(m.group(2) or m.group(4) or m.group(6) or "",
                                                 m.group(3) or m.group(5) or m.group(7)), s)
    # bare 10^{e}
    s = re.sub(r"(?<![\d.e])10\^\{([-+]?)(\d+)\}", lambda m: "1e" + _exp(m.group(1), m.group(2)), s)
    s = re.sub(r"(?<![\d.e])10\^([-+]?)(\d+)", lambda m: "1e" + _exp(m.group(1), m.group(2)), s)
    # E or e notation, canonical exponent
    s = re.sub(r"(\d+(?:\.\d+)?|\.\d+)[eE]([-+]?)(\d+)(?![\d.])", lambda m: m.group(1) + "e" + _exp(m.group(2), m.group(3)), s)
    return s


def _num_token(s: str) -> str | None:
    s = s.strip()
    return s if re.fullmatch(NUM + r"(?:e-?\d+)?%?", s) else None


def _split_interval(inner: str) -> tuple[str, str] | None:
    inner = re.sub(r"^(?:\d+(?:\.\d+)?%)?[A-Za-z][A-Za-z.]*[:=]?", "", inner)
    for sep in (",", ";", "to"):
        parts = inner.split(sep)
        if len(parts) == 2 and all(_num_token(p) for p in parts):
            return parts[0], parts[1]
    m = re.fullmatch(r"(" + NUM + r"(?:e-?\d+)?%?)[-–](" + NUM + r"(?:e-?\d+)?%?)", inner)
    if m:
        return m.group(1), m.group(2)
    return None


def canonical(printed: str | None, marker: str | None = None) -> Value:
    """Components of a printed value under protocol Section 8."""
    if printed is None:
        return Value(None)
    s = unicodedata.normalize("NFC", str(printed))
    s = _strip_marker(s.strip(), marker)
    if not re.search(r"\d", s):
        # Protocol 1.2, section 8 rule 10: a value with no digit is compared after rules 1 to 3 only.
        return Value(re.sub(r"\s+", "", s).replace("\u2212", "-") or None)
    s = _thousands(s)
    s = re.sub(r"\s+", "", s)
    s = s.replace("−", "-")
    s = _exponents(s)
    if "±" in s:
        point, _, err = s.partition("±")
        return Value(point or None, error=err or None)
    m = re.fullmatch(r"(.*?)[(\[]([^()\[\]]*)[)\]]", s)
    if m:
        point = m.group(1) or None
        inner = m.group(2)
        iv = _split_interval(inner)
        if iv:
            return Value(point, low=iv[0], high=iv[1])
        if _num_token(inner):
            return Value(point, secondary=inner)
    return Value(s)


def equal(a: Value, b: Value) -> bool:
    """Point decides a match; both points must be present and identical."""
    return a.point is not None and a.point == b.point


def components(v: Value) -> list[tuple[str, str]]:
    """Every numeric component, for the split-component rule of the scorer."""
    return [(k, x) for k, x in (("point", v.point), ("error", v.error), ("low", v.low), ("high", v.high),
                                ("secondary", v.secondary)) if x is not None]
