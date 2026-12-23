"""Audit 1: sources from the same work not linked as companions or by DOI."""

from __future__ import annotations

import collections
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables

ARXIV_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:|10\.48550/arxiv\.)(\d{4}\.\d{4,5})(?:v(\d+))?",
    re.IGNORECASE,
)
BIORXIV_RE = re.compile(
    r"(?:biorxiv|medrxiv)\.org/content/(10\.\d{4,9}/[^\s/?#v]+?)(?:v(\d+))?(?:\.(?:full|pdf)|[/?#]|$)",
    re.IGNORECASE,
)
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;\"'<>()\[\]{}]+)", re.IGNORECASE)
GENERIC_TITLE_WORDS = {"readme", "supplementary data", "supplementary information", "supplementary tables"}


def _clean_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    val = doi.strip().lower().rstrip(".,;)")
    val = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", val)
    return val or None


def normalize_title(title: str | None) -> str:
    if not title:
        return ""
    cleaned = re.sub(r"\s*\([^)]*(?:arxiv|biorxiv|medrxiv|v\d+)[^)]*\)\s*$", "", title, flags=re.IGNORECASE)
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    return cleaned


def extract_preprint_keys(
    url: str | None,
    artifact_url: str | None,
    doi: str | None,
    extra_text: str,
) -> set[tuple[str, str]]:
    """Return canonical (kind, base_id) pairs for arXiv/bioRxiv/medRxiv works."""
    keys: set[tuple[str, str]] = set()
    for text in (url or "", artifact_url or "", doi or "", extra_text):
        for match in ARXIV_RE.finditer(text):
            keys.add(("arxiv", match.group(1)))
        for match in BIORXIV_RE.finditer(text):
            keys.add(("biorxiv", match.group(1).lower().rstrip(".,;")))
    clean_d = _clean_doi(doi)
    if clean_d and (clean_d.startswith("10.1101/") or clean_d.startswith("10.64898/")):
        # Strip trailing version suffix if present.
        base = re.sub(r"v\d+$", "", clean_d, flags=re.IGNORECASE)
        keys.add(("biorxiv", base))
    return keys


def _extract_named_dois(description: str | None, extra: str | None, top_extra: str | None) -> set[str]:
    out: set[str] = set()
    for chunk in (description or "", extra or "", top_extra or ""):
        for match in DOI_RE.finditer(chunk):
            cleaned = _clean_doi(match.group(1))
            if cleaned:
                out.add(cleaned)
    return out


def _result_cited_sources(db: sqlite3.Connection) -> set[str]:
    rows = db.execute(
        """
        SELECT DISTINCT rs.source_id
        FROM record r
        JOIN record_source rs ON rs.record_id = r.id
        JOIN record s ON s.id = rs.source_id
        WHERE r.kind IN ('result', 'evaluation')
          AND r.status NOT IN ('excluded', 'superseded')
          AND s.kind = 'source'
          AND s.status NOT IN ('excluded', 'superseded')
        """
    ).fetchall()
    return {row[0] for row in rows}


def _load_sources(db: sqlite3.Connection, active_only: bool = True) -> dict[str, dict[str, Any]]:
    status_filter = "AND r.status NOT IN ('excluded', 'superseded')" if active_only else ""
    rows = db.execute(
        f"""
        SELECT r.id, r.name, r.description, r.extra, r.top_extra,
               s.url, s.artifact_url, s.doi, s.version, s.publication_status
        FROM record r
        JOIN source s ON s.id = r.id
        WHERE r.kind = 'source' {status_filter}
        """
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        sid, name, desc, extra, top_extra, url, art_url, doi, ver, pub_status = row
        clean_d = _clean_doi(doi)
        out[sid] = {
            "id": sid,
            "name": name or "",
            "description": desc or "",
            "extra": extra or "",
            "top_extra": top_extra or "",
            "url": url or "",
            "artifact_url": art_url or "",
            "doi": clean_d,
            "version": ver or "",
            "publication_status": pub_status or "",
            "preprint_keys": extract_preprint_keys(url, art_url, doi, ""),
            "named_preprint_keys": extract_preprint_keys("", "", "", f"{desc or ''} {extra or ''} {top_extra or ''}"),
            "named_dois": _extract_named_dois(desc, extra, top_extra),
            "norm_title": normalize_title(name),
        }
    return out


def _same_rewire_repo_subpath(s1: dict[str, Any], s2: dict[str, Any]) -> bool:
    u1 = s1["url"].lower()
    u2 = s2["url"].lower()
    prefix = "https://github.com/rewire-bio/rewire-benchmarks"
    return u1.startswith(prefix) and u2.startswith(prefix) and u1 != u2


def find_paper_version_pairs(db: sqlite3.Connection) -> dict[tuple[str, str], list[str]]:
    """Return all active result-cited source pairs sharing preprint IDs, normalized titles, or preprint/journal DOI links.

    Includes pairs that are already linked via companion_of or same DOI (used by version-cell-drift).
    """
    sources = _load_sources(db, active_only=True)
    cited = _result_cited_sources(db)
    sources = {sid: info for sid, info in sources.items() if sid in cited}

    reasons: dict[tuple[str, str], set[str]] = collections.defaultdict(set)

    # Same preprint base id from primary address or DOI.
    by_preprint: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
    for sid, info in sources.items():
        for key in info["preprint_keys"]:
            by_preprint[key].append(sid)
    for key, sids in by_preprint.items():
        sids = sorted(set(sids))
        for i, a in enumerate(sids):
            for b in sids[i + 1 :]:
                reasons[(a, b)].add(f"preprint:{key[0]}:{key[1]}")

    # Preprint record mentioning a published DOI (or vice versa) that matches another active source.
    by_doi: dict[str, list[str]] = collections.defaultdict(list)
    for sid, info in sources.items():
        if info["doi"]:
            by_doi[info["doi"]].append(sid)
    for sid, info in sources.items():
        for target_doi in info["named_dois"]:
            if target_doi == info["doi"]:
                continue
            for other in by_doi.get(target_doi, ()):
                if other == sid:
                    continue
                pair = (min(sid, other), max(sid, other))
                reasons[pair].add(f"named-doi:{target_doi}")
        for key in info["named_preprint_keys"]:
            for other in by_preprint.get(key, ()):
                if other == sid:
                    continue
                pair = (min(sid, other), max(sid, other))
                reasons[pair].add(f"named-preprint:{key[0]}:{key[1]}")

    # Normalized title match on distinct sources.
    by_title: dict[str, list[str]] = collections.defaultdict(list)
    for sid, info in sources.items():
        nt = info["norm_title"]
        if len(nt) >= 15 and nt not in GENERIC_TITLE_WORDS:
            by_title[nt].append(sid)
    for nt, sids in by_title.items():
        sids = sorted(set(sids))
        for i, a in enumerate(sids):
            for b in sids[i + 1 :]:
                if _same_rewire_repo_subpath(sources[a], sources[b]):
                    continue
                reasons[(a, b)].add("same-title")

    return {k: sorted(v) for k, v in sorted(reasons.items())}


def _companion_pairs(db: sqlite3.Connection) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for a, b in db.execute(
        "SELECT from_id, to_id FROM link WHERE relation IN ('companion_of', 'supersedes')"
    ):
        out.add((min(a, b), max(a, b)))
    return out


def _co_cited_pairs(
    db: sqlite3.Connection,
    sources: dict[str, dict[str, Any]],
    source_study: dict[str, str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Find (no_doi_source, doi_source) pairs co-cited by a result or its evaluation."""
    # Gather sources attached to each active result and evaluation.
    rs_by_rec: dict[str, set[str]] = collections.defaultdict(set)
    for rid, sid in db.execute(
        """
        SELECT rs.record_id, rs.source_id
        FROM record_source rs
        JOIN record r ON r.id = rs.record_id
        WHERE r.kind IN ('result', 'evaluation')
          AND r.status NOT IN ('excluded', 'superseded')
        """
    ):
        if sid in sources:
            rs_by_rec[rid].add(sid)

    eval_of_obs = dict(
        db.execute(
            """
            SELECT o.id, o.evaluation_id
            FROM observation o
            JOIN record r ON r.id = o.id
            WHERE r.status NOT IN ('excluded', 'superseded')
              AND o.evaluation_id IS NOT NULL
            """
        ).fetchall()
    )

    pair_records: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for rid, r_srcs in rs_by_rec.items():
        combined = set(r_srcs)
        eid = eval_of_obs.get(rid)
        if eid and eid in rs_by_rec:
            combined |= rs_by_rec[eid]
        if len(combined) < 2:
            continue
        no_doi = [s for s in combined if not sources[s]["doi"] and not _is_aggregator(sources[s])]
        with_doi = [s for s in combined if sources[s]["doi"]]
        for s_no in no_doi:
            for s_doi in with_doi:
                if source_study.get(s_no) == source_study.get(s_doi):
                    continue
                pair = (min(s_no, s_doi), max(s_no, s_doi))
                pair_records[pair].add(rid)

    return {
        pair: {"shared_record_count": len(rids), "sample_records": sorted(rids)[:5]}
        for pair, rids in sorted(pair_records.items())
    }


def _is_aggregator(info: dict[str, Any]) -> bool:
    """Exclude general benchmark repositories or leaderboards when pairing by co-citation."""
    url = info["url"].lower()
    if "github.com/" in url or "huggingface.co/" in url:
        return True
    name_low = info["name"].lower()
    return "leaderboard" in name_low or "benchmark repository" in name_low


def _count_inflation(
    pairs: list[tuple[str, str]],
    boards_path: Path | None,
    discrepancies_path: Path | None,
) -> dict[str, Any]:
    """Count current discrepancies and board rows where both sources of a pair appear on one side."""
    pair_set = {(min(a, b), max(a, b)) for a, b in pairs}
    disc_inflated: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
    board_inflated: dict[tuple[str, str], list[tuple[str, str]]] = collections.defaultdict(list)
    all_disc_ids: set[str] = set()
    all_board_rows: set[tuple[str, str]] = set()

    if discrepancies_path and discrepancies_path.is_file():
        data = json.loads(discrepancies_path.read_text(encoding="utf-8"))
        for disc in data.get("discrepancies", []):
            if disc.get("resolved"):
                continue
            by_role: dict[str, list[tuple[str, set[str]]]] = collections.defaultdict(list)
            for st in disc.get("studies", []):
                role = str(st.get("role") or "")
                sids = set(st.get("source_ids") or [])
                by_role[role].append((str(st.get("key") or ""), sids))
            for role, entries in by_role.items():
                if len(entries) < 2:
                    continue
                for i, (k1, s1) in enumerate(entries):
                    for k2, s2 in entries[i + 1 :]:
                        if k1 == k2:
                            continue
                        for a in s1:
                            for b in s2:
                                pair = (min(a, b), max(a, b))
                                if pair in pair_set:
                                    disc_inflated[pair].append(disc["id"])
                                    all_disc_ids.add(disc["id"])
        disc_status: str | int = len(all_disc_ids)
    else:
        disc_status = "not checked: discrepancies.json absent"

    if boards_path and boards_path.is_file():
        data = json.loads(boards_path.read_text(encoding="utf-8"))
        for board in data.get("boards", []):
            uc_id = str(board.get("use_case_id") or board.get("use_case") or "")
            study_sources = {
                k: set(v.get("source_ids") or [])
                for k, v in (board.get("studies") or {}).items()
            }
            for row in board.get("rows", []):
                model_id = str(row.get("model_id") or "")
                row_keys = list((row.get("studies") or {}).keys())
                if len(row_keys) < 2:
                    continue
                for i, k1 in enumerate(row_keys):
                    s1 = study_sources.get(k1, set())
                    for k2 in row_keys[i + 1 :]:
                        s2 = study_sources.get(k2, set())
                        for a in s1:
                            for b in s2:
                                pair = (min(a, b), max(a, b))
                                if pair in pair_set:
                                    board_inflated[pair].append((uc_id, model_id))
                                    all_board_rows.add((uc_id, model_id))
        board_status: str | int = len(all_board_rows)
    else:
        board_status = "not checked: boards.json absent"

    return {
        "discrepancies_inflated": disc_status,
        "board_rows_inflated": board_status,
        "discrepancy_ids": sorted(all_disc_ids),
        "board_rows": sorted(all_board_rows),
        "by_pair_discrepancies": {k: sorted(set(v)) for k, v in disc_inflated.items()},
        "by_pair_board_rows": {k: sorted(set(v)) for k, v in board_inflated.items()},
    }


def run(ctx: AuditContext) -> AuditResult:
    needs = [
        "record",
        "record_source",
        "source",
        "source_study",
        "link",
        "observation",
        "optional:boards.json",
        "optional:discrepancies.json",
    ]
    tables = existing_tables(ctx.db)
    missing = [t for t in ("record", "record_source", "source", "source_study", "link", "observation") if t not in tables]
    if missing:
        return AuditResult(
            audit_id="split-studies",
            statement="Two sources from the same work lack a companion link or shared DOI, splitting one study into two.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    source_study = dict(ctx.db.execute("SELECT source_id, study_id FROM source_study").fetchall())
    companions = _companion_pairs(ctx.db)
    sources = _load_sources(ctx.db, active_only=True)
    cited = _result_cited_sources(ctx.db)
    active_sources = {sid: info for sid, info in sources.items() if sid in cited}

    version_pairs = find_paper_version_pairs(ctx.db)
    co_cited = _co_cited_pairs(ctx.db, active_sources, source_study)

    findings: list[Finding] = []
    seen_rule_pair: set[tuple[str, tuple[str, str]]] = set()
    candidate_pairs: list[tuple[str, str]] = []

    def _eligible(a: str, b: str) -> bool:
        if source_study.get(a) == source_study.get(b):
            return False
        if (min(a, b), max(a, b)) in companions:
            return False
        da, db_doi = active_sources[a]["doi"], active_sources[b]["doi"]
        if da and da == db_doi:
            return False
        return True

    for (a, b), signals in version_pairs.items():
        if a not in active_sources or b not in active_sources or not _eligible(a, b):
            continue
        has_title = "same-title" in signals
        other_signals = [s for s in signals if s != "same-title"]
        if other_signals:
            rule = "preprint-version"
            seen_rule_pair.add((rule, (a, b)))
            candidate_pairs.append((a, b))
            findings.append(
                Finding(
                    audit_id="split-studies",
                    rule=rule,
                    record_ids=[a, b],
                    values={
                        "sources": [a, b],
                        "titles": [active_sources[a]["name"], active_sources[b]["name"]],
                        "urls": [active_sources[a]["url"], active_sources[b]["url"]],
                        "dois": [active_sources[a]["doi"], active_sources[b]["doi"]],
                        "studies": [source_study.get(a), source_study.get(b)],
                        "signals": signals,
                    },
                    action=(
                        f"Link {a} and {b} with companion_of or give both the canonical DOI "
                        "so boards and discrepancies merge them into one study."
                    ),
                )
            )
        if has_title and not other_signals:
            rule = "same-title"
            seen_rule_pair.add((rule, (a, b)))
            candidate_pairs.append((a, b))
            findings.append(
                Finding(
                    audit_id="split-studies",
                    rule=rule,
                    record_ids=[a, b],
                    values={
                        "sources": [a, b],
                        "titles": [active_sources[a]["name"], active_sources[b]["name"]],
                        "urls": [active_sources[a]["url"], active_sources[b]["url"]],
                        "dois": [active_sources[a]["doi"], active_sources[b]["doi"]],
                        "studies": [source_study.get(a), source_study.get(b)],
                        "signals": signals,
                    },
                    action=(
                        f"Verify whether {a} and {b} are the same work (identical title) and "
                        "link them with companion_of or a shared DOI if so."
                    ),
                )
            )

    for (a, b), meta in co_cited.items():
        if not _eligible(a, b):
            continue
        if ("preprint-version", (a, b)) in seen_rule_pair or ("same-title", (a, b)) in seen_rule_pair:
            continue
        candidate_pairs.append((a, b))
        findings.append(
            Finding(
                audit_id="split-studies",
                rule="co-cited-paper",
                record_ids=[a, b],
                values={
                    "sources": [a, b],
                    "titles": [active_sources[a]["name"], active_sources[b]["name"]],
                    "urls": [active_sources[a]["url"], active_sources[b]["url"]],
                    "dois": [active_sources[a]["doi"], active_sources[b]["doi"]],
                    "studies": [source_study.get(a), source_study.get(b)],
                    "shared_record_count": meta["shared_record_count"],
                    "sample_records": meta["sample_records"],
                },
                action=(
                    f"Link no-DOI source {a if not active_sources[a]['doi'] else b} with "
                    f"companion_of or add the shared DOI from {b if not active_sources[a]['doi'] else a}."
                ),
            )
        )

    boards_path = ctx.boards_path or (ctx.root / "kb" / "build" / "boards.json")
    disc_path = ctx.discrepancies_path or (ctx.root / "kb" / "build" / "discrepancies.json")
    inflation = _count_inflation(candidate_pairs, boards_path, disc_path)

    for f in findings:
        pair = (f.record_ids[0], f.record_ids[1])
        discs = inflation["by_pair_discrepancies"].get(pair, [])
        brows = inflation["by_pair_board_rows"].get(pair, [])
        if isinstance(inflation["discrepancies_inflated"], int):
            f.values["inflated_discrepancies"] = discs
        else:
            f.values["inflated_discrepancies"] = inflation["discrepancies_inflated"]
        if isinstance(inflation["board_rows_inflated"], int):
            f.values["inflated_board_rows_count"] = len(brows)
            f.values["inflated_board_rows"] = [f"{uc}:{m}" for uc, m in brows[:10]]
        else:
            f.values["inflated_board_rows"] = inflation["board_rows_inflated"]

    findings.sort(
        key=lambda f: (
            -(
                (len(f.values["inflated_discrepancies"]) if isinstance(f.values.get("inflated_discrepancies"), list) else 0)
                + (f.values.get("inflated_board_rows_count", 0))
            ),
            f.rule,
            f.record_ids,
        )
    )

    return AuditResult(
        audit_id="split-studies",
        statement="Two sources from the same work lack a companion link or shared DOI, splitting one study into two.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={
            "pairs_total": len(findings),
            "by_rule": dict(collections.Counter(f.rule for f in findings)),
            "discrepancies_inflated": inflation["discrepancies_inflated"],
            "inflated_discrepancy_ids": inflation["discrepancy_ids"],
            "board_rows_inflated": inflation["board_rows_inflated"],
        },
    )


AUDIT = Audit(
    id="split-studies",
    statement="Two sources from the same work lack a companion link or shared DOI, splitting one study into two.",
    needs=[
        "record",
        "record_source",
        "source",
        "source_study",
        "link",
        "observation",
        "optional:boards.json",
        "optional:discrepancies.json",
    ],
    run=run,
)
