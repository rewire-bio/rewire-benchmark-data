// The orders kb/collation.py must reproduce, read from JavaScript itself.
//   node kb/tests/fixtures/collation.mjs
// writes kb/tests/fixtures/collation.json (the test cases, each list in the order the
// collator gives, with a flag for each string that compares equal to the one before it)
// and kb/collation_han.txt (the CJK Unified Ideographs block in the collator's order).
// tests/serving-collation.test.ts checks both against the Node that CI runs.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
export const fixtureFile = path.join(here, "collation.json");
export const hanFile = path.join(here, "..", "..", "collation_han.txt");

const SYMBOLS = "\t\n\x0b\x0c\r _-‐–—,;:!¡?¿.。·'\"()[]{}§¶@*/\\&#%‰†‡•′`^°©®→↑↓∂∆∇∈∏∑+±÷×<=>¬|¦~−∗√∞∩∪∫≈≡≤≥⊂⊃⋆¢$£¥€";
const MARKS = "̸̷̵゙゚̧̨̛̣̓̔́̀̆̂̌̊͂̈̋̃̇̄ͅ";
const COMPAT = "¹²³⁰⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉ªºᵃⁿµ…″℃™ ‑（），：；％＋ａＡｚＺ";

export const cases = [
  // ł, ø, ß and æ, with their capitals
  "l", "L", "ł", "Ł", "ła", "lz", "m", "Łódź", "Lodz", "lodz", "ľ", "ĺ", "ło", "Ło",
  "o", "O", "ø", "Ø", "øa", "oz", "Ørsted", "Orsted", "orsted", "p", "ö", "ó", "o̸",
  "s", "ss", "SS", "Ss", "ß", "ẞ", "sß", "st", "sr", "Straße", "Strasse", "strasse", "STRASSE",
  "a", "A", "ae", "AE", "Ae", "æ", "Æ", "æa", "aez", "af", "ad", "ä", "aé", "b", "B",
  // Greek
  ..."αβγδεζηθικλμνξοπρσςτυφχψω", ..."ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ",
  "alpha", "z", "αβ", "ά", "Ά", "ί", "ϊ", "ΐ", "α-synuclein", "alpha-synuclein", "IFN-γ", "IFN-g", "ρ ↑", "ρ ↓",
  "βίος", "Βίος", "σa", "ςa", "∆", "Δ", "|ψ|", "πAI-Lab", "SEELEΔ/00",
  // ±, °, µ
  "±", "±1", "+1", "-1", "−1", "+", "°", "°C", "°c", "℃", "1°", "1 °C", "1°C", "1 C",
  "µ", "μ", "Μ", "µm", "μm", "um", "mm", "Mm", "µa", "μa",
  // soft hyphen and zero-width characters, which sort as if absent
  "co­op", "coop", "co-op", "co op", "co op",
  "a​b", "a‌b", "a‍b", "a⁠b", "a﻿b", "ab", "a b", "a b", "​a",
  // digits, with and without numeric collation
  "a1", "a2", "a10", "a01", "a001", "a1b", "a01b", "a 1", "a_1", "a-1", "a:1", "a.1",
  "1.5", "1.10", "1,000", "10", "9", "0", "00", "007", "7", "2a", "02a",
  "x²", "x2", "x3", "x10", "x²3", "R²", "R2", "²", "₂", "2", "x₂",
  "v1.2.10", "v1.10.2", "v1.2.9", "SpliceAI 1.3.1", "SpliceAI 1.3.10", "SpliceAI 1.3.2",
  "9999999999999999999", "10000000000000000000", "b9999999999999999999", "b10000000000000000000",
  "DNABERT-2", "DNABERT-2ᵃ", "DNABERT-2a", "DNABERT-2b", "HG002 35× WGS", "HG002 35x WGS", "HG002 35 WGS",
  // accents and letters in today's names
  ..."àáåçèéíïóöüăćŝůżžơưạậÅeêëẹ", "Adrià", "Adria", "César", "Cesar", "Lévy", "Levy", "Bůžková", "Buzkova",
  "Luận Lương Văn", "Luan Luong Van", "Gia Khang Tạ", "Naïve", "Naive", "ŝMD", "sMD", "Schrödinger", "Schrodinger",
  // symbols in today's names
  "SpliceAI 1.3.1 · mask 0", "SpliceAI 1.3.1 mask 0", "ProkBERT-mini-long†", "ProkBERT-mini-long", "PIDE‡", "PIDE",
  "2′-O-methylation", "2'-O-methylation", "enhancer–gene", "enhancer-gene", "enhancer—gene", "Interface‐Aware", "Semantic‑Topological",
  "Runs N’ Poses", "Runs N' Poses", "Runs N‘ Poses", "“quoted”", "\"quoted\"",
  "≤0.34", "<0.34", "≥0.56", ">0.56", "⋆ T5", "* T5", "CPA ∗ (noAdv)", "CPA * (noAdv)", "A → B", "A -> B",
  "。。。", "...", "…", "....", "″", "′′", "™", "TM", "tm",
  // Hangul, hiragana and Han
  "가", "각", "가나", "가가", "가a", "가中", "각a", "나", "힣", "가 ", "가:", "가あ", "동우 고1", "이채린", "변희근 Byun", "호빈 전", "정 서진",
  "あ", "い", "の", "ゆ", "が", "か", "は", "ば", "ぱ", "ん", "Anna Xie (ゆい)", "Anna Xie (yui)", "NienieのPan",
  "一", "丁", "下", "不", "中", "亜", "龥", "机器复习", "机器比我会学习", "不想在双非读医", "书斌 曹", "林克da魔王", "林克大大大魔王x1", "王爱媛", "王子木", "黄龙", "郭润楠 郭",
  "（番茄学术高武，你管这叫天坑专业）", "(番茄", "（a", "(a", "，", ",",
  // line breaks and tabs in today's names
  "Track @1bp\n(log1p scale pearsonr)", "Track @1bp (log1p scale pearsonr)", "Track @1bp\t(x)", "Track @1bp\r\n(x)", "learn\n [submission r9nT]", "learn [submission r9nT]",
  // case
  "ab", "Ab", "aB", "AB", "a1", "A1",
  // every symbol, accent and compatibility form kb/collation.py lists
  ...SYMBOLS, ...[...MARKS].map((mark) => "o" + mark), ...[...MARKS].map((mark) => "e" + mark), ...COMPAT,
];

function ordered(compare) {
  const unique = [...new Set(cases)];
  const sorted = unique.sort(compare);
  return sorted.map((value, i) => [value, i > 0 && compare(sorted[i - 1], value) === 0]);
}

// One string per line, so a change in order reads as a small diff.
export function format(fixture) {
  const list = (pairs) => pairs.map((pair) => "    " + JSON.stringify(pair)).join(",\n");
  return [
    "{",
    ...["generated_by", "node", "icu", "unicode"].map((key) => `  ${JSON.stringify(key)}: ${JSON.stringify(fixture[key])},`),
    `  "locale_compare": [\n${list(fixture.locale_compare)}\n  ],`,
    `  "numeric": [\n${list(fixture.numeric)}\n  ]`,
    "}",
    "",
  ].join("\n");
}

export function build() {
  const han = [];
  for (let code = 0x4e00; code <= 0x9fff; code++) han.push(String.fromCodePoint(code));
  const collator = new Intl.Collator("en");
  han.sort(collator.compare);
  const lines = [];
  for (let i = 0; i < han.length; i += 64) lines.push(han.slice(i, i + 64).join(""));
  return {
    fixture: {
      generated_by: "node kb/tests/fixtures/collation.mjs",
      node: process.version,
      icu: process.versions.icu,
      unicode: process.versions.unicode,
      // a.localeCompare(b) with the default locale, as the TypeScript builder calls it
      locale_compare: ordered((a, b) => a.localeCompare(b)),
      numeric: ordered(new Intl.Collator("en", { numeric: true }).compare),
    },
    han: lines.join("\n") + "\n",
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { fixture, han } = build();
  fs.writeFileSync(fixtureFile, format(fixture));
  fs.writeFileSync(hanFile, han);
  console.log(`Wrote ${fixtureFile} (${fixture.locale_compare.length} strings) and ${hanFile}`);
}
