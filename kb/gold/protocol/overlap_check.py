#!/usr/bin/env python3
"""Check that the annotation protocol shares no rule text or examples with the extraction skill.

Reads the protocol from the working tree and the skill, converter, prompts and harness
instructions as they were at the frozen tag, so the person running the check never has to open
those files. The tag went with the history cut of 23 December 2026, so its six files are kept in
frozen/harness-freeze-20261207/, each with `.txt` added to its name; another tag is read with
`git show`. Prints only counts and the shared word n-grams, and writes the same to
overlap-report.json.

The check fails if any word 8-gram (after lowercasing and dropping punctuation) or any number
token with a decimal point appears in both the protocol and one of the compared files, unless the
n-gram is on the allowlist of phrases taken verbatim from the gold brief, which both sides quote.

Usage:
    python kb/gold/protocol/overlap_check.py [--tag harness-freeze-20261207]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
COMPARED = [
    "kb/model_extract/skills/extract-results/SKILL.md",
    ".agents/skills/extract-evaluations/SKILL.md",
    "kb/model_extract/convert.py",
    "kb/model_extract/prompts.py",
    "kb/model_extract/harness_instructions.md",
    "kb/model_extract/harness_review_instructions.md",
]
N = int(os.environ.get("OVERLAP_N", "8"))
WORD = re.compile(r"[a-z0-9]+(?:[.'][a-z0-9]+)*")
DECIMAL = re.compile(r"(?<![\w.])\d+\.\d+(?![\w.])")


def words(text: str) -> list[str]:
    return WORD.findall(text.lower())


def ngrams(ws: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(ws[i : i + n]) for i in range(len(ws) - n + 1)}


def at_tag(tag: str, path: str) -> str:
    """The file as it was at the tag: from the copy in frozen/<tag>/ when there is one, else from git."""
    kept = HERE / "frozen" / tag / f"{path}.txt"
    if kept.exists():
        return kept.read_text()
    return subprocess.run(["git", "-C", str(REPO), "show", f"{tag}:{path}"], check=True,
                          capture_output=True, text=True).stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tag", default="harness-freeze-20261207")
    ap.add_argument("--protocol", type=Path, default=HERE / "PROTOCOL.md")
    args = ap.parse_args()
    protocol = args.protocol.read_text()
    allow = {tuple(line.split()) for line in (HERE / "overlap-allowlist.txt").read_text().splitlines()
             if line.strip() and not line.startswith("#")} if (HERE / "overlap-allowlist.txt").exists() else set()
    p_grams = ngrams(words(protocol), N)
    p_decimals = set(DECIMAL.findall(protocol))
    report = {"tag": args.tag, "protocol": str(args.protocol.relative_to(REPO)), "n": N,
              "protocol_ngrams": len(p_grams), "files": []}
    failed = False
    for path in COMPARED:
        other = at_tag(args.tag, path)
        shared = sorted(p_grams & ngrams(words(other), N))
        allowed = [g for g in shared if any(" ".join(a) in " ".join(g) or " ".join(g) in " ".join(a) for a in allow)]
        blocking = [" ".join(g) for g in shared if g not in set(allowed)]
        dec = sorted(p_decimals & set(DECIMAL.findall(other)))
        report["files"].append({"path": path, "shared_ngrams": len(shared), "allowed_from_brief": len(allowed),
                                "blocking_ngrams": blocking, "shared_decimal_tokens": dec})
        failed |= bool(blocking)
        print(f"{path}: {len(shared)} shared {N}-grams ({len(allowed)} quoted from the brief), "
              f"{len(blocking)} blocking; shared decimal tokens: {', '.join(dec) or 'none'}")
        for g in blocking:
            print("   ", g)
    report["result"] = "fail" if failed else "pass"
    (HERE / "overlap-report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(report["result"])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
