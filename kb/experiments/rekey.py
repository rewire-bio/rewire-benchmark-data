#!/usr/bin/env python3
"""Copy cached page-image answers from their byte-keyed name to the name keyed by file, page and dpi.

Answers cached before llm.IMAGE_IDS were keyed by the PNG bytes, which differ between machines.
Run this once where those answers were made (the Linux runner of extraction-experiment.yml): it
walks the image arms over the dev folders, makes no model call, and for each page computes both
keys and copies the answer to the new one.

    python kb/experiments/rekey.py --folders <dir>/folders --prepass <dir>/prepass --cache kb/experiments/.cache
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent / "gold", HERE.parent / "benchmark"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import llm  # noqa: E402
from arms import figure_values, pdf_table_pages  # noqa: E402


class Rekey:
    def __init__(self, cache: Path):
        self.cache, self.counts = cache / "llm", {"copied": 0, "present": 0, "missing": 0}

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=64000):
        new = self.cache / f"{llm.call_key(model, effort, system, content, schema, repeat)}.json"
        saved = dict(llm.IMAGE_IDS)
        llm.IMAGE_IDS.clear()
        old = self.cache / f"{llm.call_key(model, effort, system, content, schema, repeat)}.json"
        llm.IMAGE_IDS.update(saved)
        if new.exists():
            self.counts["present"] += 1
        elif old.exists():
            shutil.copyfile(old, new)
            self.counts["copied"] += 1
        else:
            self.counts["missing"] += 1
        return {"data": None, "stop_reason": "rekey", "usage": {}, "cost_usd": 0.0, "cached": True}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--folders", required=True, type=Path)
    ap.add_argument("--prepass", required=True, type=Path)
    ap.add_argument("--cache", type=Path, default=HERE / ".cache")
    ap.add_argument("--repeats", type=int, default=1)
    args = ap.parse_args(argv)
    session = Rekey(args.cache)
    for arm in (figure_values, pdf_table_pages):
        for paper in sorted(p.name for p in args.folders.iterdir() if p.is_dir()):
            for rep in range(args.repeats):
                arm.extract(args.folders / paper, args.prepass / paper, {}, session, rep)
    print(session.counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
