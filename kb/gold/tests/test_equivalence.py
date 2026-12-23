"""Protocol Section 8 examples, plus the pairs it says must not match."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from equivalence import Value, canonical, equal  # noqa: E402


@pytest.mark.parametrize("printed,marker,point", [
    ("0.92a", "a", "0.92"),
    ("0.92^{a}", "a", "0.92"),
    ("0.81**", None, "0.81"),
    ("0.70^{†}", None, "0.70"),
    ("0.70†", None, "0.70"),
    ("−0.4", None, "-0.4"),
    ("6 × 10−3", None, "6e-3"),
    ("6 × 10^{−3}", None, "6e-3"),
    ("6×10⁻³", None, "6e-3"),
    ("2.5×10^{4}", None, "2.5e4"),
    ("1.2E-03", None, "1.2e-3"),
    ("1.2e+05", None, "1.2e5"),
    ("10^{-3}", None, "1e-3"),
    ("3.1×10^{-4}", None, "3.1e-4"),
    ("12.3%", None, "12.3%"),
    ("1,234,567", None, "1234567"),
    ("1 234", None, "1234"),
    ("0,923", None, "0,923"),
    ("1,23", None, "1,23"),
    ("+2.7", None, "+2.7"),
    ("NA", None, "NA"),
])
def test_point(printed, marker, point):
    assert canonical(printed, marker).point == point


def test_plus_minus():
    assert canonical("74.5 ± 0.3") == Value("74.5", error="0.3")
    assert canonical("0.92 ± 0.03") == Value("0.92", error="0.03")


def test_intervals():
    assert canonical("1.42 (1.10, 1.83)") == Value("1.42", low="1.10", high="1.83")
    assert canonical("0.81 [95% CI 0.77 to 0.85]") == Value("0.81", low="0.77", high="0.85")
    assert canonical("0.81 (0.77–0.85)") == Value("0.81", low="0.77", high="0.85")
    assert canonical("0.5 (−0.2, 0.3)") == Value("0.5", low="-0.2", high="0.3")
    assert canonical("(0.77, 0.85)") == Value(None, low="0.77", high="0.85")


def test_secondary():
    assert canonical("45 (12.3%)") == Value("45", secondary="12.3%")


@pytest.mark.parametrize("a,b", [
    ("6 × 10−3", "6"),
    ("0.92", "0.925"),
    ("0.920", "0.92"),
    (".92", "0.92"),
    ("+2.7", "2.7"),
    ("6e-3", "0.006"),
    ("12.3%", "12.3"),
    ("12.3%", "0.123"),
    ("0,92", "0.92"),
    ("–0.4", "-0.4"),
])
def test_not_equal(a, b):
    assert not equal(canonical(a), canonical(b))


@pytest.mark.parametrize("a,b", [
    ("−0.4", "-0.4"),
    ("6 × 10−3", "6e-3"),
    ("6×10^{-3}", "6E-03"),
    ("1,234", "1234"),
    ("0.92a", "0.92"),
])
def test_equal(a, b):
    marker = "a" if a.endswith("a") else None
    assert equal(canonical(a, marker), canonical(b))


def test_plus_minus_ascii_is_not_plus_minus():
    assert canonical("0.9+/-0.1").error is None


def test_non_numeric_values():
    assert canonical("not  detected").point == canonical("not detected").point
    assert canonical("Yes^{a}", "a").point == "Yes"
    assert canonical("Yes").point != canonical("yes").point
    assert canonical("✓").point != canonical("✔").point
    assert canonical("−").point == "-"
