"""kb/collation.py against orders read from JavaScript (kb/tests/fixtures/collation.mjs)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))

import collation  # noqa: E402
import serving  # noqa: E402

FIXTURE = json.loads((Path(__file__).resolve().parent / "fixtures" / "collation.json").read_text("utf-8"))


class CollationTests(unittest.TestCase):
    def check(self, name: str, key) -> None:
        expected = FIXTURE[name]
        for (previous, _), (current, tie) in zip(expected, expected[1:]):
            with self.subTest(collator=name, previous=previous, current=current):
                if tie:
                    self.assertEqual(key(previous), key(current), f"JavaScript finds {previous!r} and {current!r} equal")
                else:
                    self.assertLess(key(previous), key(current), f"JavaScript puts {previous!r} before {current!r}")

    def test_locale_compare_order(self) -> None:
        self.check("locale_compare", collation.locale_key_simple)

    def test_numeric_collator_order(self) -> None:
        self.check("numeric", collation.collator_key_numeric)

    def test_serving_uses_these_keys(self) -> None:
        self.assertIs(serving.locale_key_simple, collation.locale_key_simple)
        self.assertIs(serving.collator_key_numeric, collation.collator_key_numeric)

    def test_named_cases(self) -> None:
        # A few orders from the fixture, spelled out.
        key = collation.locale_key_simple
        self.assertLess(key("ł"), key("ła"))
        self.assertLess(key("ła"), key("lz"))
        self.assertEqual(key("co­op"), key("coop"))
        self.assertEqual(key("a​b"), key("ab"))
        self.assertLess(key("SS"), key("ß"))
        self.assertLess(key("ß"), key("st"))
        self.assertLess(key("z"), key("α"))
        self.assertLess(key("μ"), key("µ"))
        number = collation.collator_key_numeric
        self.assertEqual(number("a01"), number("a1"))
        self.assertLess(number("a2"), number("a10"))
        self.assertLess(number("x10"), number("x²"))

    def test_unknown_characters_raise_naming_the_character_and_string(self) -> None:
        for text, char in [("Жук", "Ж"), ("a¨b", "¨"), ("ぁ", "ぁ"), ("ア", "ア"), ("㐀", "㐀"), ("x１", "１"), ("ŀ", "ŀ")]:
            for key in (collation.locale_key_simple, collation.collator_key_numeric):
                with self.subTest(text=text, key=key.__name__):
                    with self.assertRaises(collation.UnsortableCharacter) as caught:
                        key(text)
                    message = str(caught.exception)
                    self.assertIn(repr(text), message)
                    self.assertIn(f"U+{ord(char):04X}", message)


if __name__ == "__main__":
    unittest.main()
