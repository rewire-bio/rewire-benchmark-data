"""Sort keys that order strings as JavaScript's Intl.Collator("en") does.

The TypeScript serving builder sorts names with `localeCompare` and with
`new Intl.Collator("en", { numeric: true })`. Both use ICU's root collation, which
compares every character's primary weight first (letters, digits, symbols), then
accents, then case and compatibility variants. The keys here rebuild those three
levels for the characters listed below. Their orders were read from Node, and
`kb/tests/fixtures/collation.mjs` writes the cases `kb/tests/test_collation.py`
checks against.

Handled: printable ASCII, tab, line feed, vertical tab, form feed and carriage return; the symbols in SYMBOLS; Latin letters with the accents in
MARKS; ł, ø, æ and ß and their capitals; the Greek alphabet; Hangul; hiragana other
than the small kana; the CJK Unified Ideographs block (4E00 to 9FFF, in the order
of HAN_ORDER_FILE); the compatibility forms in COMPAT; and the zero-width characters
and soft hyphen, which sort as if absent. Any other character raises
UnsortableCharacter, naming it and the string, rather than guessing its place.
"""
from __future__ import annotations

import unicodedata
from functools import lru_cache
from pathlib import Path

HAN_ORDER_FILE = Path(__file__).resolve().parent / "collation_han.txt"

# Primary order of the symbols, from Node. Spaces and punctuation sort before digits,
# digits before letters, Latin before Greek, Greek before Hangul, hiragana and Han.
SYMBOLS = "\t\n\x0b\x0c\r _-‐–—,;:!¡?¿.。·'\"()[]{}§¶@*/\\&#%‰†‡•′`^°©®→↑↓∂∆∇∈∏∑+±÷×<=>¬|¦~−∗√∞∩∪∫≈≡≤≥⊂⊃⋆¢$£¥€"
SYMBOL_RANK = {ch: i for i, ch in enumerate(SYMBOLS)}

# Accents in ICU's secondary order, from Node.
MARKS = "̸̷̵゙゚̧̨̛̣̓̔́̀̆̂̌̊͂̈̋̃̇̄ͅ"
MARK_RANK = {ch: i + 1 for i, ch in enumerate(MARKS)}
COMMON = 0
AE_SECONDARY = 0x100
SZ_SECONDARY = 0x101
# Curly quotes share the straight quote's primary weight and differ from it at the
# secondary level, after every accent.
QUOTE_SECONDARY = {"‘": ("'", 0x200), "’": ("'", 0x201), "“": ('"', 0x200), "”": ('"', 0x201)}

# Tertiary weights, in the order of the Unicode Collation Algorithm's tertiary table.
LOWER, WIDE, COMPAT_T, FONT, CIRCLE, UPPER = 0x02, 0x03, 0x04, 0x05, 0x06, 0x08
TERTIARY = {"": LOWER, "<wide>": WIDE, "<compat>": COMPAT_T, "<font>": FONT, "<circle>": CIRCLE,
            "<super>": 0x14, "<sub>": 0x15, "<noBreak>": 0x1B}
TERTIARY_UPPER = {LOWER: UPPER, WIDE: 0x09, COMPAT_T: 0x0A, FONT: 0x0B, CIRCLE: 0x0C, 0x14: 0x1D, 0x15: 0x1D}
FINAL = 0x19

IGNORABLE = frozenset("­​‌‍⁠﻿")

# Compatibility characters that sort as their NFKD form with a tertiary difference.
# Fullwidth digits are left out: ICU may read them as numbers in numeric collation.
COMPAT = frozenset(
    "¹²³⁰⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉ªºᵃⁿ"
    "µ…″℃™ ‑"
    + "".join(chr(c) for c in range(0xFF01, 0xFF5F) if not 0xFF10 <= c <= 0xFF19)
)

# Letters ICU writes as a base letter plus a secondary weight.
SPECIAL = {
    "ł": [("l", LOWER), "̵"], "Ł": [("l", UPPER), "̵"],
    "ø": [("o", LOWER), "̸"], "Ø": [("o", UPPER), "̸"],
    "æ": [("a", COMPAT_T), AE_SECONDARY, ("e", COMPAT_T)], "Æ": [("a", 0x0A), AE_SECONDARY, ("e", 0x0A)],
    "ß": [("s", COMPAT_T), SZ_SECONDARY, ("s", COMPAT_T)], "ẞ": [("s", 0x0A), SZ_SECONDARY, ("s", 0x0A)],
}

SMALL_KANA = frozenset("ぁぃぅぇぉっゃゅょゎゕゖ")

GROUP_SYMBOL, GROUP_DIGIT, GROUP_LATIN, GROUP_GREEK, GROUP_HANGUL, GROUP_KANA, GROUP_HAN = range(1, 8)


class UnsortableCharacter(ValueError):
    """A character whose place in JavaScript's order kb/collation.py does not know."""


@lru_cache(maxsize=1)
def _han_rank() -> dict[str, int]:
    text = HAN_ORDER_FILE.read_text("utf-8").replace("\n", "")
    return {ch: i for i, ch in enumerate(text)}


def _refuse(ch: str, s: str) -> UnsortableCharacter:
    name = unicodedata.name(ch, "unnamed")
    return UnsortableCharacter(
        f"Cannot sort {s!r} as JavaScript does: {ch!r} (U+{ord(ch):04X} {name}) is not a character "
        "kb/collation.py handles. Add it there, with cases in kb/tests/fixtures/collation.mjs."
    )


def _elements(s: str, numeric: bool) -> list[tuple[tuple[int, ...] | None, int, int]]:
    """Collation elements as (primary or None, secondary, tertiary)."""
    out: list[tuple[tuple[int, ...] | None, int, int]] = []
    _append(unicodedata.normalize("NFD", s), s, numeric, None, out)
    return out


def _append(text: str, s: str, numeric: bool, tag: int | None, out: list) -> None:
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in IGNORABLE:
            i += 1
            continue
        if "0" <= ch <= "9":
            if numeric and tag is None:
                j = i
                while j < n and "0" <= text[j] <= "9":
                    j += 1
                # Leading zeros do not count: "a01" and "a1" are equal to the numeric collator.
                out.append(((GROUP_DIGIT, 0, int(text[i:j])), COMMON, LOWER))
                i = j
                continue
            # A digit outside a number, or a superscript or subscript digit, sorts after every number.
            out.append(((GROUP_DIGIT, 1, ord(ch) - 48), COMMON, tag or LOWER))
            i += 1
            continue
        i += 1
        if ch in MARK_RANK:
            out.append((None, MARK_RANK[ch], LOWER))
        elif "a" <= ch <= "z":
            out.append(((GROUP_LATIN, ord(ch), 0), COMMON, tag or LOWER))
        elif "A" <= ch <= "Z":
            out.append(((GROUP_LATIN, ord(ch) + 32, 0), COMMON, TERTIARY_UPPER.get(tag or LOWER, UPPER)))
        elif ch in SYMBOL_RANK:
            out.append(((GROUP_SYMBOL, SYMBOL_RANK[ch], 0), COMMON, tag or LOWER))
        elif ch in QUOTE_SECONDARY:
            base, secondary = QUOTE_SECONDARY[ch]
            out.append(((GROUP_SYMBOL, SYMBOL_RANK[base], 0), secondary, tag or LOWER))
        elif ch in SPECIAL:
            for part in SPECIAL[ch]:
                if isinstance(part, int):
                    out.append((None, part, LOWER))
                elif isinstance(part, str):
                    out.append((None, MARK_RANK[part], LOWER))
                else:
                    letter, tertiary = part
                    out.append(((GROUP_LATIN, ord(letter), 0), COMMON, tertiary))
        elif ch in COMPAT:
            decomposition = unicodedata.decomposition(ch)
            kind = decomposition.split(" ", 1)[0] if decomposition.startswith("<") else ""
            if kind not in TERTIARY:
                raise _refuse(ch, s)
            _append(unicodedata.normalize("NFD", unicodedata.normalize("NFKD", ch)), s, numeric, TERTIARY[kind], out)
        elif "α" <= ch <= "ω":
            if ch == "ς":  # final sigma: sigma with a tertiary difference
                out.append(((GROUP_GREEK, 0x03C3, 0), COMMON, FINAL))
            else:
                out.append(((GROUP_GREEK, ord(ch), 0), COMMON, tag or LOWER))
        elif "Α" <= ch <= "Ω" and ch != "΢":
            out.append(((GROUP_GREEK, ord(ch) + 32, 0), COMMON, TERTIARY_UPPER.get(tag or LOWER, UPPER)))
        elif "ᄀ" <= ch <= "ᄒ" or "ᅡ" <= ch <= "ᅵ" or "ᆨ" <= ch <= "ᇂ":
            # Hangul syllables arrive here as conjoining jamo (NFD), which ICU orders by code point.
            out.append(((GROUP_HANGUL, ord(ch), 0), COMMON, tag or LOWER))
        elif "あ" <= ch <= "ん" and ch not in SMALL_KANA:
            out.append(((GROUP_KANA, ord(ch), 0), COMMON, tag or LOWER))
        elif "一" <= ch <= "鿿":
            out.append(((GROUP_HAN, _han_rank()[ch], 0), COMMON, tag or LOWER))
        else:
            raise _refuse(ch, s)


def _key(s: str, numeric: bool) -> tuple:
    elements = _elements(s, numeric)
    return (
        tuple(p for p, _, _ in elements if p is not None),
        tuple(sec for _, sec, _ in elements),
        tuple(t for _, _, t in elements),
    )


@lru_cache(maxsize=100_000)
def locale_key_simple(s: str) -> tuple:
    """Sort key for a.localeCompare(b): Intl.Collator("en") without numeric collation."""
    return _key(s, False)


@lru_cache(maxsize=100_000)
def collator_key_numeric(s: str) -> tuple:
    """Sort key for new Intl.Collator("en", { numeric: true })."""
    return _key(s, True)
