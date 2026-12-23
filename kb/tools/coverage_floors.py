"""Holds each folder's test coverage at or above its floor, and lets a floor only rise.

Reads a coverage.py JSON report (`coverage json`), adds the statements up by folder (the first two
parts of a path, or the folder itself for a file directly in it) and compares each folder with
kb/coverage-floors.json. A folder below its floor, or a folder with no floor, fails, and the lines
no test ran in it are listed. The floors
are whole percentages, rounded down, so a run a fraction lower than the last one still passes.

    python3 kb/tools/coverage_floors.py coverage.json            # check, and print the table
    python3 kb/tools/coverage_floors.py coverage.json --rewrite  # raise floors to what was measured

--rewrite never lowers a floor. To lower one, edit the file by hand and say why in the pull request.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

FLOORS = Path(__file__).resolve().parents[1] / "coverage-floors.json"


def folder_of(path: str) -> str:
    parts = Path(path).parts
    return "/".join(parts[:2]) if len(parts) > 2 else f"{parts[0]}/*" if len(parts) == 2 else path


def measured(report: dict) -> dict[str, dict[str, int]]:
    """Statements and covered statements for each folder in a coverage.py JSON report."""
    out: dict[str, dict[str, int]] = {}
    for path, entry in report["files"].items():
        row = out.setdefault(folder_of(path), {"statements": 0, "covered": 0})
        row["statements"] += entry["summary"]["num_statements"]
        row["covered"] += entry["summary"]["covered_lines"]
    return out


def percent(row: dict[str, int]) -> int:
    return 100 if not row["statements"] else row["covered"] * 100 // row["statements"]


def check(folders: dict[str, dict[str, int]], floors: dict[str, int]) -> list[str]:
    """One line for each folder that is below its floor or has none."""
    problems = []
    for name in sorted(folders):
        got = percent(folders[name])
        if name not in floors:
            problems.append(f"{name}: no floor (measured {got}%); add it to {FLOORS.name}")
        elif got < floors[name]:
            problems.append(f"{name}: {got}% is below its floor of {floors[name]}%")
    return problems


def missed(report: dict, names: set[str]) -> list[str]:
    """The lines no test ran, for each file in the named folders, so a failed run says where to look."""
    out = []
    for path in sorted(report["files"]):
        lines = report["files"][path].get("missing_lines") or []
        if lines and folder_of(path) in names:
            out.append(f"  {path}: lines {', '.join(str(n) for n in lines)}")
    return out


def raised(folders: dict[str, dict[str, int]], floors: dict[str, int]) -> dict[str, int]:
    """The floors after a rewrite: measured folders only, each at the higher of its floor and its measurement."""
    return {name: max(percent(folders[name]), floors.get(name, 0)) for name in sorted(folders)}


def table(folders: dict[str, dict[str, int]], floors: dict[str, int]) -> str:
    lines = ["| Folder | Statements | Covered | Floor |", "| --- | --- | --- | --- |"]
    for name in sorted(folders):
        floor = f"{floors[name]}%" if name in floors else "none"
        lines.append(f"| `{name}` | {folders[name]['statements']} | {percent(folders[name])}% | {floor} |")
    total = {key: sum(row[key] for row in folders.values()) for key in ("statements", "covered")}
    lines.append(f"| All | {total['statements']} | {percent(total)}% | |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="coverage.py JSON report")
    parser.add_argument("--floors", type=Path, default=FLOORS)
    parser.add_argument("--rewrite", action="store_true", help="raise the floors to what was measured")
    args = parser.parse_args(argv)
    report = json.loads(args.report.read_text("utf-8"))
    folders = measured(report)
    floors = json.loads(args.floors.read_text("utf-8")) if args.floors.exists() else {}
    if args.rewrite:
        floors = raised(folders, floors)
        args.floors.write_text(json.dumps(floors, indent=2) + "\n", "utf-8")
    print(table(folders, floors))
    problems = check(folders, floors)
    for line in problems + missed(report, {line.split(":")[0] for line in problems}):
        print(line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
