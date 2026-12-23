"""The archival agent's cases: requests with the outcome the agent must reach, and their scores.

Two sets, both in kb/pipeline/agent/archival/cases/:

- `hard.jsonl`: the real misses. The 18 papers the old agent called closed on 18 Dec 2026, the 49
  data deposits it was asked for, and the 7 malformed ids. Each case says what must happen:
  `archived` (a full text of this work), `closed` (no full text, every copy tried), `not_a_paper`,
  `not_found`, or `any` (archived scores as a win, closed is accepted).
- `vague.jsonl`: requests written the way people write them, for 62 archived papers of the old eval
  set: short names and citations ("BindCraft, Pacesa et al. 2025"), and titles with a typo, without
  punctuation or cut short. Code alone takes the first search hit; these test choosing the work.
  A record with the paper's title (its preprint or journal version) counts as the same work.
- `regression`: the old eval set (kb/archive_agent/eval-set/papers.jsonl, 118 archived papers);
  each must be archived as the same work.

A case is scored on the agent's Result:
- `right`: the outcome is the expected one (for `archived`: same work and a full text kept);
- `full_text`: a full text of the right work was kept;
- `wrong_files`: files kept for a work that is not the expected one (must stay 0).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
HARD = HERE / "cases" / "hard.jsonl"
VAGUE = HERE / "cases" / "vague.jsonl"
REGRESSION = HERE.parents[2] / "archive_agent" / "eval-set" / "papers.jsonl"
FULL_TEXT = {"article-pdf", "article-xml", "article-html", "preprint"}


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def regression(path: Path = REGRESSION) -> list[dict[str, Any]]:
    return [
        {
            "id": p["work_id"],
            "request": p["title"],
            "split": p["split"],
            "set": "regression",
            "expect": "archived",
            "work_ids": [p["work_id"]],
        }
        for p in load(path)
    ]


def cases(sets: Iterable[str], split: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in sets:
        out += load(HARD) if s == "hard" else load(VAGUE) if s == "vague" else regression() if s == "regression" else []
    return [c for c in out if split in (None, "all", c.get("split"))]


def same_work(row: dict[str, Any], case: dict[str, Any]) -> bool:
    want = {w.lower() for w in case.get("work_ids") or []}
    if not want:
        return True
    rec = row.get("record") or {}
    got = {(rec.get("work_id") or "").lower(), *(a.lower() for a in rec.get("aliases") or [])}
    if want & got:
        return True
    from kb.pipeline.agent.archival.copies import same_title

    return bool(case.get("title")) and same_title(rec.get("title") or "", case["title"])


def score(case: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    status = row.get("status")
    roles = {f.get("role") for f in row.get("files") or []}
    full = status == "archived" and bool(roles & FULL_TEXT) and same_work(row, case)
    expect = case["expect"]
    if expect == "archived":
        right = full
    elif expect == "any":
        right = full or status == "closed"
    else:
        right = status == expect
    wrong = len(row.get("files") or []) if status == "archived" and not same_work(row, case) else 0
    return {
        "id": case["id"],
        "set": case.get("set"),
        "group": case.get("group"),
        "split": case.get("split"),
        "expect": expect,
        "status": status,
        "right": right,
        "full_text": full,
        "wrong_files": wrong,
        "actions": row.get("actions", 0),
        "turns": row.get("turns", 0),
    }


def summary(scores: list[dict[str, Any]]) -> dict[str, Any]:
    def rate(rows: list[dict[str, Any]], key: str) -> float | None:
        return round(sum(bool(r[key]) for r in rows) / len(rows), 3) if rows else None

    groups: dict[str, list[dict[str, Any]]] = {}
    for s in scores:
        groups.setdefault(f"{s['set']}/{s.get('group') or s['expect']}", []).append(s)
    return {
        "cases": len(scores),
        "right": rate(scores, "right"),
        "wrong_files": sum(s["wrong_files"] for s in scores),
        "mean_actions": round(sum(s["actions"] for s in scores) / len(scores), 1) if scores else 0,
        "by_group": {k: {"cases": len(v), "right": rate(v, "right")} for k, v in sorted(groups.items())},
    }
