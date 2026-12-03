"""Shared grounding normalisation, alias collection, and version/variant token rules.

Both `kb/verify.py` and `kb/ground.py` import these functions so the grounding
gate and automated verification always apply the same name and variant rules.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
from typing import Any

PARENT_RELATIONS = ("configuration_of", "variant_of", "alias_of", "family")
ROOT_SYSTEM_KINDS = {"model", "method", "pipeline", "service"}
PUBLIC_ENTITY_STATUSES = frozenset({"discovered", "needs_review", "source_checked", "reproduced"})
GENERIC_ARCHITECTURES_PATH = Path(__file__).resolve().parent / "curation" / "generic_architecture_names.txt"

FOOTNOTE_TAIL_RE = re.compile(
    r"^(.*?)([*†‡§¶‖#]+|[\u00b2\u00b3\u00b9\u2070\u2074-\u2079\u1d43-\u1d5b\u207f]+)$"
)

VERSION_VARIANT_TAIL_TOKENS = frozenset({
    "msa", "st", "rnn", "cnn", "gpt", "bert", "promoter", "star", "spatial",
    "evotuned", "turbo", "mini", "nano", "preview", "pro", "ultra", "plus",
    "max", "lite", "flash", "instruct", "chat", "s", "x", "c", "r",
})

TAIL_ONLY_BLOCKED_TOKENS = frozenset({
    "fine", "tuned", "finetuned", "finetune",
    "probe", "probed", "probing",
    "ensemble", "ensembles",
    "with", "without",
    "forest", "init",
})


@lru_cache(maxsize=1)
def load_generic_architecture_names(path: Path = GENERIC_ARCHITECTURES_PATH) -> frozenset[str]:
    """Load lowercase normalised generic neural architecture names from data file."""
    names: set[str] = set()
    if not path.is_file():
        return frozenset()
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped:
            continue
        norm = _norm_model_tokens(stripped)
        if norm:
            names.add(norm)
            names.add("".join(norm.split()).replace(".", ""))
    return frozenset(names)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def _strip_role_and_footnotes_raw(text: str) -> str:
    cleaned = _norm_ws(text)
    cleaned = re.sub(r"[\u2010-\u2015]", "-", cleaned)
    cleaned = re.sub(r"\s*\((?:ours|our model|proposed|baseline|reference)\)\s*", " ", cleaned, flags=re.IGNORECASE)
    cleaned = FOOTNOTE_TAIL_RE.sub(r"\1", cleaned)
    return _norm_ws(cleaned)


def _norm_model_raw_token_spans(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    cleaned = _strip_role_and_footnotes_raw(text)
    spans: list[tuple[int, int, str]] = []
    for m in re.finditer(r"[A-Za-z0-9.]+", cleaned):
        tok = m.group(0).strip(".")
        if tok:
            spans.append((m.start(), m.end(), tok))
    return cleaned, spans


def _norm_model_raw_tokens(text: str) -> list[str]:
    _, spans = _norm_model_raw_token_spans(text)
    return [tok for _, _, tok in spans]


def _norm_model_tokens(text: str) -> str:
    return " ".join(t.lower() for t in _norm_model_raw_tokens(text))


def _is_param_size_token(raw_tok: str) -> bool:
    if re.fullmatch(r"\d+(?:\.\d+)?(?:[kKmM]|[kKmMgG][bB]|[bB][pP])", raw_tok):
        return True
    if re.fullmatch(r"\d+(?:\.\d+)?B", raw_tok):
        return True
    if re.fullmatch(r"\d+\.\d+[bB]", raw_tok):
        return True
    return False


def _is_version_or_variant_tail_token(raw_tok: str, parent_token_set: set[str], strict: bool = False) -> bool:
    tl = raw_tok.lower()
    if strict and tl in TAIL_ONLY_BLOCKED_TOKENS:
        return True
    # "Random Forest" and "Random-Init" are not the parent "Random"; "Griffin / Random Forest" is still Griffin.
    if tl in {"forest", "init"} and "random" in parent_token_set:
        return True
    if re.fullmatch(r"\d+(?:\.\d+)*", tl):
        return True
    if re.fullmatch(r"(?:v|ver|version|rev|r)\d+(?:\.\d+)*[a-z]*", tl) or tl in {"v", "ver", "version"}:
        return True
    if re.fullmatch(r"\d+(?:\.\d+)*[a-z]+", tl) and not _is_param_size_token(raw_tok):
        return True
    if tl in VERSION_VARIANT_TAIL_TOKENS and tl not in parent_token_set:
        return True
    return False


def _fused_numeral_case_conflict(
    single_tok: str,
    multi_toks: list[str],
    clean_multi: str,
) -> bool:
    """Return True when a fused numeral acronym (such as GENIE3) clashes with a spaced name (Genie 3)."""
    if len(multi_toks) < 2 or "-" in clean_multi or not multi_toks[-1].isdigit():
        return False
    single_prefix = re.sub(r"\d+$", "", single_tok)
    multi_prefix = "".join(multi_toks[:-1])
    if not (any(c.isalpha() for c in single_prefix) and any(c.isalpha() for c in multi_prefix)):
        return False
    return single_prefix.isupper() != multi_prefix.isupper()


def _tail_has_disallowed_modifier(tail_str: str, raw_tail: list[str], p_set: set[str], strict: bool = False) -> bool:
    if strict and ("+" in tail_str or "_" in tail_str):
        return True
    return any(_is_version_or_variant_tail_token(rt, p_set, strict) for rt in raw_tail)


def _reported_name_matches_parent(reported_name: str, parent_aliases: list[str], strict: bool = False) -> bool:
    """Return True iff `reported_name` matches a parent name or alias with no version or variant tail.

    A version or variant tail names a different model, so it never matches. An adaptation tail
    ("fine-tuned", "probed", "ensemble", "+ MLP", "_LLR") names the same model used another way:
    it matches here, which is what checks an existing link, and does not match when `strict`,
    which is what decides a new link by rule.
    """
    clean_r, spans_r = _norm_model_raw_token_spans(reported_name)
    raw_r = [tok for _, _, tok in spans_r]
    r_tok = [t.lower() for t in raw_r]
    r_squash = "".join(r_tok).replace(".", "")
    if not r_tok or not r_squash:
        return False
    for alias in parent_aliases:
        clean_p = _strip_role_and_footnotes_raw(alias)
        raw_p = _norm_model_raw_tokens(alias)
        p_tok = [t.lower() for t in raw_p]
        p_squash = "".join(p_tok).replace(".", "")
        if not p_tok or not p_squash:
            continue
        if clean_r.lower() == clean_p.lower():
            return True
        if r_tok == p_tok:
            if strict and (
                ("+" in clean_r and not clean_r.endswith("++") and "+" not in clean_p)
                or ("_" in clean_r and "_" not in clean_p and r_tok[0] != p_tok[0])
            ):
                continue
            return True
        if r_squash == p_squash:
            if len(raw_r) == 1 and _fused_numeral_case_conflict(raw_r[0], raw_p, clean_p):
                continue
            if len(raw_p) == 1 and _fused_numeral_case_conflict(raw_p[0], raw_r, clean_r):
                continue
            return True
        if len(p_squash) < 3:
            continue
        raw_tail: list[str] | None = None
        prefix_end = 0
        if len(r_tok) > len(p_tok) and r_tok[:len(p_tok)] == p_tok:
            raw_tail = raw_r[len(p_tok):]
            prefix_end = spans_r[len(p_tok) - 1][1]
        elif len(p_tok) >= 2 and len(r_tok) > 1 and r_tok[0].replace(".", "") == p_squash:
            if _fused_numeral_case_conflict(raw_r[0], raw_p, clean_p):
                continue
            raw_tail = raw_r[1:]
            prefix_end = spans_r[0][1]
        if raw_tail is not None:
            tail_str = clean_r[prefix_end:]
            p_set = set(p_tok)
            if not _tail_has_disallowed_modifier(tail_str, raw_tail, p_set, strict):
                return True
    return False


def _compute_public_ids_from_dict(records_by_id: dict[str, dict[str, Any]]) -> set[str]:
    """Compute the public record ID set using the same transitive rules as kb/queries.py."""
    needs_review_eval_targets = {"configuration", "protocol", "dataset_subset"}
    kind_of: dict[str, str] = {}
    status_of: dict[str, str] = {}
    refs: dict[str, set[str]] = {}
    eval_results: dict[str, set[str]] = {}
    result_evals: dict[str, set[str]] = {}
    target_evals: dict[str, set[str]] = {}
    eval_targets: dict[str, set[str]] = {}
    allowed_non_result_statuses = PUBLIC_ENTITY_STATUSES | {"superseded"}

    for rid, rec in records_by_id.items():
        kind = str(rec.get("kind") or "")
        status = str(rec.get("status") or "")
        kind_of[rid] = kind
        status_of[rid] = status
        for sid in rec.get("source_ids") or []:
            refs.setdefault(str(sid), set()).add(rid)
        for lnk in rec.get("links") or []:
            rel = str(lnk.get("relation") or "")
            tid = str(lnk.get("target_id") or "")
            if not tid:
                continue
            refs.setdefault(tid, set()).add(rid)
            if kind == "result" and rel == "evaluation":
                eval_results.setdefault(tid, set()).add(rid)
                result_evals.setdefault(rid, set()).add(tid)
            if kind == "evaluation":
                target_evals.setdefault(tid, set()).add(rid)
                eval_targets.setdefault(rid, set()).add(tid)

    blocked: set[str] = set()
    for rid in records_by_id:
        kind = kind_of[rid]
        status = status_of[rid]
        if status in {"excluded", "disputed"}:
            blocked.add(rid)
        elif kind == "result":
            if status not in {"source_checked", "reproduced", "superseded"}:
                blocked.add(rid)
        elif status not in allowed_non_result_statuses:
            blocked.add(rid)

    for rid in records_by_id:
        if status_of[rid] == "needs_review":
            kind = kind_of[rid]
            if kind == "evaluation" and not any(r not in blocked for r in eval_results.get(rid, ())):
                blocked.add(rid)
            elif kind in needs_review_eval_targets and not any(ev not in blocked for ev in target_evals.get(rid, ())):
                blocked.add(rid)

    queue = list(blocked)
    while queue:
        cur = queue.pop()
        for dependent in refs.get(cur, ()):
            if dependent not in blocked:
                blocked.add(dependent)
                queue.append(dependent)
        if kind_of.get(cur) == "result":
            for ev in result_evals.get(cur, ()):
                if ev not in blocked and status_of.get(ev) == "needs_review" and not any(
                    res not in blocked for res in eval_results.get(ev, ())
                ):
                    blocked.add(ev)
                    queue.append(ev)
        if kind_of.get(cur) == "evaluation":
            for target in eval_targets.get(cur, ()):
                if (
                    target not in blocked
                    and status_of.get(target) == "needs_review"
                    and kind_of.get(target) in needs_review_eval_targets
                    and not any(ev not in blocked for ev in target_evals.get(target, ()))
                ):
                    blocked.add(target)
                    queue.append(target)
    return set(records_by_id.keys()) - blocked


def build_alias_children_index(records_by_id: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Index incoming alias_of records by target ID in a single pass."""
    children: dict[str, list[dict[str, Any]]] = {}
    for rec in records_by_id.values():
        for lnk in rec.get("links") or []:
            if lnk.get("relation") == "alias_of":
                tid = str(lnk.get("target_id") or "")
                if tid:
                    children.setdefault(tid, []).append(rec)
    return children


def _collect_parent_aliases(
    parent_rec: dict[str, Any],
    records_by_id: dict[str, dict[str, Any]],
    *,
    public_ids: set[str] | None = None,
    base_records_by_id: dict[str, dict[str, Any]] | None = None,
    base_public_ids: set[str] | None = None,
    alias_children: dict[str, list[dict[str, Any]]] | None = None,
) -> list[str]:
    """Collect canonical name and eligible recorded aliases for a root model/method/pipeline/service.

    `model_family` and `family_label` are never treated as aliases.
    `alias_of` records count only when they are public (at the base commit when
    supplied) and have status `source_checked`.
    """
    aliases: list[str] = []
    seen: set[str] = set()
    pub = public_ids if public_ids is not None else _compute_public_ids_from_dict(records_by_id)

    def add_name(val: Any) -> None:
        if isinstance(val, str):
            s = _norm_ws(val)
            if s and s not in seen:
                seen.add(s)
                aliases.append(s)

    def collect_from_record(rec: dict[str, Any]) -> None:
        add_name(rec.get("name"))
        attrs = rec.get("attributes") or {}
        for key in ("reported_name", "short_name"):
            add_name(attrs.get(key))
        raw_aliases = attrs.get("aliases")
        if isinstance(raw_aliases, list):
            for item in raw_aliases:
                add_name(item)
        elif isinstance(raw_aliases, str):
            add_name(raw_aliases)
        for cp in attrs.get("checkpoints") or []:
            if isinstance(cp, dict):
                cp_name = cp.get("checkpoint")
                add_name(cp_name)
                if isinstance(cp_name, str) and "/" in cp_name:
                    add_name(cp_name.split("/", 1)[1])

    def _alias_record_eligible(rec: dict[str, Any] | None) -> bool:
        if not rec:
            return False
        rid = str(rec.get("id") or "")
        if not rid or rid not in pub or rec.get("status") != "source_checked":
            return False
        if base_public_ids is not None:
            if rid not in base_public_ids:
                return False
        if base_records_by_id is not None:
            base_rec = base_records_by_id.get(rid)
            if not base_rec or base_rec.get("status") != "source_checked":
                return False
        return True

    parent_id = parent_rec.get("id")
    if base_records_by_id is not None:
        base_parent = base_records_by_id.get(parent_id) if parent_id else None
        if base_parent is None:
            return aliases
        collect_from_record(base_parent)
        link_parent = base_parent
        alias_pool = base_records_by_id
    else:
        collect_from_record(parent_rec)
        link_parent = parent_rec
        alias_pool = records_by_id

    if parent_id:
        for link in link_parent.get("links") or []:
            if link.get("relation") == "alias_of":
                tid = link.get("target_id") or ""
                if _alias_record_eligible(records_by_id.get(tid)):
                    target = alias_pool.get(tid)
                    if target is not None:
                        collect_from_record(target)
        candidates = alias_children.get(str(parent_id), ()) if alias_children is not None else alias_pool.values()
        for rec in candidates:
            rid = str(rec.get("id") or "")
            if any(
                lnk.get("relation") == "alias_of" and lnk.get("target_id") == parent_id
                for lnk in (rec.get("links") or [])
            ):
                if _alias_record_eligible(records_by_id.get(rid)):
                    collect_from_record(rec)
    return aliases


def _follow_first_parent(
    system_id: str,
    records_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[str], str]:
    """Follow kb/migrate.py's first-parent rule from `system_id` to a root system."""
    sys_rec = records_by_id.get(system_id)
    if not sys_rec or sys_rec.get("status") in {"excluded", "superseded"}:
        return None, [], "configuration is not grounded"
    kind = sys_rec.get("kind")
    if kind in ROOT_SYSTEM_KINDS:
        return sys_rec, [system_id], ""
    if kind != "configuration":
        return None, [], "configuration is not grounded"

    cur = sys_rec
    visited = [system_id]
    seen_set = {system_id}
    while True:
        first_link = next(
            (lnk for lnk in (cur.get("links") or []) if lnk.get("relation") in PARENT_RELATIONS),
            None,
        )
        if first_link is None:
            return None, visited, "configuration is not grounded"
        target_id = str(first_link.get("target_id") or "")
        if not target_id or target_id in seen_set:
            return None, visited, "configuration is not grounded"
        target = records_by_id.get(target_id)
        if not target or target.get("status") in {"excluded", "superseded"}:
            return None, visited, f"configuration is not grounded: first parent '{target_id}' is missing or excluded"
        visited.append(target_id)
        seen_set.add(target_id)
        tkind = target.get("kind")
        if tkind in ROOT_SYSTEM_KINDS:
            return target, visited, ""
        if tkind == "configuration":
            cur = target
            continue
        return None, visited, f"configuration is not grounded: invalid parent kind '{tkind}'"
