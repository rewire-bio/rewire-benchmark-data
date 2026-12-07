"""What may be committed or published about held-back papers.

The repository, its CI logs and its artifacts are public. Anything about held-back (test) papers
that leaves a run is built here from an explicit allowlist of totals over the whole clean
held-back set (held-back papers not seen during development). Everything else about the
held-back half stays in the uncommitted full scorecard.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common import PAPERS_PATH, sha256_canonical

AGREEMENT_FIELDS = ("reported_name", "metric", "direction", "unit")

# Every key a committed or published held-back block may carry.
HELD_BACK_ALLOWLIST: dict[str, Any] = {
    "papers": None,
    "gold_results": None,
    "found": None,
    "recall_headline": None,
    "found_and_promoted": None,
    "promoted_results": None,
    "agreement": {f: None for f in AGREEMENT_FIELDS},
    "repeatability": {"papers_checked": None, "hashes_equal": None},
    "digest": {"tool_agnostic_sha256": None, "pipeline_output_sha256": None},
}

# Top-level keys of a committed or published set that includes held-back papers.
HELD_BACK_SET_KEYS = frozenset({"schema_version", "set", "stages", "paper_counts", "held_back", "input_hashes", "scorecard_sha256"})
PUBLISHED_EXTRA_KEYS = frozenset({"run_mode", "metadata", "failed_stages", "stage_status", "cost"})


def load_papers(path: Path = PAPERS_PATH) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def clean_held_back_ids(scorecard: dict[str, Any], papers: list[dict[str, Any]]) -> list[str]:
    """Held-back papers in this run that were not seen during development."""
    in_run = {r["source_id"] for r in (scorecard.get("metrics") or {}).get("stage2", {}).get("per_paper") or []}
    in_run |= set(((scorecard.get("metrics") or {}).get("stage6") or {}).get("paper_hashes") or {})
    return sorted(
        p["source_id"]
        for p in papers
        if p["split"] == "test" and not p.get("seen_in_development") and p["source_id"] in in_run
    )


def seen_held_back_count(scorecard: dict[str, Any], papers: list[dict[str, Any]]) -> int:
    in_run = {r["source_id"] for r in (scorecard.get("metrics") or {}).get("stage2", {}).get("per_paper") or []}
    return sum(1 for p in papers if p["split"] == "test" and p.get("seen_in_development") and p["source_id"] in in_run)


def held_back_totals(scorecard: dict[str, Any], papers: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Allowlisted totals over the clean held-back papers of a full scorecard, or None if it has none."""
    m = scorecard.get("metrics") or {}
    clean = clean_held_back_ids(scorecard, papers)
    if not clean:
        return None
    ids = set(clean)
    out: dict[str, Any] = {"papers": len(clean)}
    s2_rows = {r["source_id"]: r for r in (m.get("stage2") or {}).get("per_paper") or [] if r["source_id"] in ids}
    if s2_rows:
        gold = sum(int(r.get("gold_results") or 0) for r in s2_rows.values())
        found = sum(int(r.get("matched_total") or 0) for r in s2_rows.values())
        out.update({"gold_results": gold, "found": found, "recall_headline": round(found / gold, 4) if gold else None})
    s3_rows = [r for r in (m.get("stage3") or {}).get("per_paper") or [] if r["source_id"] in ids]
    if s3_rows:
        out["found_and_promoted"] = sum(int(r.get("matched_and_promoted") or 0) for r in s3_rows)
        out["promoted_results"] = sum(int(r.get("promoted_results") or 0) for r in s3_rows)
        agreement: dict[str, Any] = {}
        for field in AGREEMENT_FIELDS:
            agree = sum(int(((r.get("fields") or {}).get(field) or {}).get("agree") or 0) for r in s3_rows)
            both = sum(int(((r.get("fields") or {}).get(field) or {}).get("both_missing") or 0) for r in s3_rows)
            compared = sum(int(((r.get("fields") or {}).get(field) or {}).get("compared") or 0) for r in s3_rows)
            agreement[field] = round((agree + both) / compared, 4) if compared else None
        out["agreement"] = agreement
    s6 = m.get("stage6") or {}
    hashes = {sid: e for sid, e in (s6.get("paper_hashes") or {}).items() if sid in ids}
    if hashes:
        mismatched = {mm.get("source_id") for mm in s6.get("mismatches") or []}
        out["repeatability"] = {"papers_checked": len(hashes), "hashes_equal": sum(1 for sid in hashes if sid not in mismatched)}
        out["digest"] = {
            "tool_agnostic_sha256": sha256_canonical([[sid, hashes[sid].get("tool_agnostic_sha256")] for sid in sorted(hashes)]),
            "pipeline_output_sha256": sha256_canonical([[sid, hashes[sid].get("pipeline_output_sha256")] for sid in sorted(hashes)]),
        }
    return out


def held_back_set(scorecard: dict[str, Any], papers: list[dict[str, Any]]) -> dict[str, Any]:
    """The committed form of a set that includes held-back papers: allowlisted totals only."""
    out: dict[str, Any] = {
        "schema_version": scorecard["schema_version"],
        "set": scorecard["set"],
        "stages": scorecard["stages"],
        "paper_counts": scorecard["paper_counts"],
        "scorecard_sha256": scorecard["scorecard_sha256"],
        "held_back": held_back_totals(scorecard, papers),
    }
    if scorecard.get("input_hashes"):
        out["input_hashes"] = scorecard["input_hashes"]
    return out


def published_scorecard(scorecard: dict[str, Any], papers: list[dict[str, Any]]) -> dict[str, Any]:
    """What a public CI artifact may carry for a run that includes held-back papers."""
    out = held_back_set(scorecard, papers)
    out["run_mode"] = scorecard.get("run_mode")
    meta = scorecard.get("metadata") or {}
    out["metadata"] = {k: meta[k] for k in ("benchmark_date", "python", "platform", "generated_at_utc") if k in meta}
    out["failed_stages"] = list(scorecard.get("failed_stages") or [])
    out["stage_status"] = {
        name: {"status": (st or {}).get("status")} for name, st in (scorecard.get("stage_status") or {}).items()
    }
    cost = scorecard.get("cost") or {}
    out["cost"] = {k: cost[k] for k in ("total_wall_seconds", "workers") if k in cost}
    return out


def published_markdown(pub: dict[str, Any], seen_count: int | None = None) -> str:
    hb = pub.get("held_back") or {}
    lines = [
        f"# Intake benchmark ({pub.get('set')}, held-back totals only)",
        "",
        "This run includes held-back papers, so only totals over the clean held-back set are published.",
        "",
        f"- Paper counts: {pub.get('paper_counts')}",
    ]
    if seen_count is not None:
        lines.append(f"- Held-back papers seen during development (left out of these totals): {seen_count}")
    for key in ("papers", "gold_results", "found", "recall_headline", "found_and_promoted", "promoted_results"):
        if key in hb:
            lines.append(f"- Clean held-back {key}: {hb[key]}")
    if "agreement" in hb:
        lines.append(f"- Clean held-back agreement: {hb['agreement']}")
    if "repeatability" in hb:
        lines.append(f"- Clean held-back repeatability: {hb['repeatability']['hashes_equal']}/{hb['repeatability']['papers_checked']}")
    lines.append(f"- Failed stages: {pub.get('failed_stages') or 'none'}")
    lines.append(f"- Total wall seconds: {(pub.get('cost') or {}).get('total_wall_seconds')}")
    return "\n".join(lines) + "\n"


def allowlist_problems(node: Any, allow: Any, path: str) -> list[str]:
    """Keys in a held-back block that are not on the allowlist."""
    if allow is None:
        return [f"{path} should be a plain value"] if isinstance(node, (dict, list)) else []
    if node is None:
        return []
    if not isinstance(node, dict):
        return [f"{path} should be an object"]
    problems = []
    for key, val in node.items():
        if key not in allow:
            problems.append(f"{path}.{key} is not allowlisted")
        else:
            problems.extend(allowlist_problems(val, allow[key], f"{path}.{key}"))
    return problems


def held_back_set_problems(entry: dict[str, Any], name: str, extra_keys: frozenset[str] = frozenset()) -> list[str]:
    problems = [f"{name}.{k} is not allowlisted" for k in entry if k not in HELD_BACK_SET_KEYS | extra_keys]
    if entry.get("held_back") is not None:
        problems.extend(allowlist_problems(entry["held_back"], HELD_BACK_ALLOWLIST, f"{name}.held_back"))
    return problems


def contains_any(node: Any, needles: set[str]) -> list[str]:
    found: list[str] = []

    def walk(n: Any) -> None:
        if isinstance(n, dict):
            for k, v in n.items():
                if k in needles:
                    found.append(k)
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
        elif isinstance(n, str) and n in needles:
            found.append(n)

    walk(node)
    return found


def has_test_rows(node: Any) -> bool:
    if isinstance(node, dict):
        if node.get("split") == "test":
            return True
        return any(has_test_rows(v) for v in node.values())
    if isinstance(node, list):
        return any(has_test_rows(v) for v in node)
    return False
