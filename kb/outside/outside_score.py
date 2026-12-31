"""Score a method's rows on the outside benchmark sets.

usage: outside_score.py --pred <predictions dir> [--sets metalead,enzyme] [--split dev|test] [--detail] [--label TEXT]

Predictions are read from <predictions dir>/<set>/<paper id>.jsonl (see scoring.py for the row format).
The answer keys are not in the repository: the JSON file OUTSIDE_BENCH names maps each set to the
folder that holds its key and split. The split is dev unless --split test is given; a test score
prints totals and per-paper means only, and every test score is appended to test-runs.jsonl beside
the keys. --detail is for dev papers.
"""

import argparse
import collections
import datetime
import importlib
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import scoring as core

SETS = ("metalead", "enzyme", "gwas")


def share(a, b):
    return f"{a / b:.3f}" if b else "n/a"


def score_set(name, folder, pred, which, detail):
    mod = importlib.import_module(f"outside_sets.{name}")
    total, per, missing = collections.Counter(), [], []
    for paper in mod.papers(folder, which):
        found = [
            *pathlib.Path(pred, name).glob(f"{paper}.jsonl"),
            *pathlib.Path(pred, name).glob(f"{name}_{paper}-*.jsonl"),
        ]
        if not found:
            missing.append(paper)
            continue
        f = max(found, key=lambda x: x.stat().st_mtime)
        rows = [json.loads(line) for line in f.read_text().splitlines() if line.strip()]
        for row in rows:  # commentary_temp is read as commentary[temp]
            row["fields"] = {
                (f"commentary[{k[11:]}]" if k.startswith("commentary_") else k): v for k, v in row["fields"].items()
            }
        rows = getattr(mod, "prepare", lambda r: r)(rows)
        c, rows_detail = core.score_paper(mod, mod.gold(folder, paper), rows)
        if not c["gold"]:
            continue
        total.update(c)
        per.append(c)
        if detail:
            print(paper, dict(c))
            fate = collections.Counter((h.get("fate") or "not extracted") for _, h in rows_detail if not h["recorded"])
            print("  not recorded:", dict(fate))
            for g, _h in [x for x in rows_detail if not x[1]["extracted"]][:6]:
                print("  not extracted:", g["field"], g["number"], g["names"])
            for k in mod.CHECKS:
                for g, _h in [x for x in rows_detail if x[1]["recorded"] and not x[1][k]][:5]:
                    print(f"  {k} not named:", g["number"], g["names"])
    steps = ("extracted", "recorded", *mod.CHECKS, "all")
    n = len(per)
    out = {
        "set": name,
        "split": which,
        "papers": n,
        "papers_without_predictions": len(missing),
        "gold": total["gold"],
        "values": total["values"],
        "written": total["written"],
        "steps": {
            k: {
                "count": total[k],
                "share": total[k] / total["gold"] if total["gold"] else None,
                "paper_mean": sum(c[k] / c["gold"] for c in per) / n if n else None,
            }
            for k in steps
        },
        "precision_floor_all": [total["written_matched"], total["written"]],
        "precision_floor_cited": [total["written_cited_matched"], total["written_cited"]],
    }
    print(f"\n{name} {which}: {n} papers scored, {len(missing)} without predictions {missing if detail else ''}")
    print(f"gold targets {total['gold']}, predicted values {total['values']}, written {total['written']}")
    print("| step | pooled | share | per-paper mean |\n|---|---|---|---|")
    for k in steps:
        s = out["steps"][k]
        print(
            f"| {k} | {s['count']} of {total['gold']} | {share(s['count'], total['gold'])}"
            f" | {s['paper_mean'] or 0:.3f} |"
        )
    if total["in_files"]:
        with_any = [c for c in per if c["in_files"]]
        out["in_files"] = {
            "gold": total["in_files"],
            "papers": len(with_any),
            "steps": {k: total["in_files_" + k] for k in steps},
        }
        print(
            f"\nOnly the {total['in_files']} targets printed in the files the method was given"
            f" ({len(with_any)} papers):"
        )
        print("| step | pooled | share | per-paper mean |\n|---|---|---|---|")
        for k in steps:
            mean = sum(c["in_files_" + k] / c["in_files"] for c in with_any) / len(with_any)
            print(
                f"| {k} | {total['in_files_' + k]} of {total['in_files']}"
                f" | {share(total['in_files_' + k], total['in_files'])} | {mean:.3f} |"
            )
    if total["written_cited"]:
        cited_share = share(total["written_cited_matched"], total["written_cited"])
        print(
            "precision floor, written values in tables the key cites: "
            f"{total['written_cited_matched']} of {total['written_cited']} = {cited_share}"
        )
    all_share = share(total["written_matched"], total["written"])
    print(f"precision floor, all written values: {total['written_matched']} of {total['written']} = {all_share}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pred", required=True)
    ap.add_argument("--sets", default="")
    ap.add_argument("--split", default="dev", choices=("dev", "test"))
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--label", default="")
    a = ap.parse_args(argv)
    if a.detail and a.split != "dev":
        raise SystemExit("--detail is for dev papers only")
    conf = pathlib.Path(os.environ["OUTSIDE_BENCH"])
    folders = json.loads(conf.read_text())
    names = [s for s in (a.sets.split(",") if a.sets else SETS) if s in folders]
    results = [score_set(n, folders[n], a.pred, a.split, a.detail) for n in names]
    if a.split == "test":
        with open(conf.parent / "test-runs.jsonl", "a") as f:
            f.write(
                json.dumps(
                    {
                        "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
                        "pred": str(pathlib.Path(a.pred).resolve()),
                        "label": a.label,
                        "results": results,
                    }
                )
                + "\n"
            )


if __name__ == "__main__":
    main()
