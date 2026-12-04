"""Rule-based grounding for promoted configurations and store configuration records.

Takes an ingestion directory (`ingest.json`, `candidates.jsonl`) and a promoted
batch (`batch.jsonl`, optional `promote.json`), or inspects active unparented
configurations in the store (`--store-unparented`), and writes one content-keyed
grounding decision per configuration under `data/omics/reviews/grounding-decisions/`.

Decisions are rule-decided in strict order:
  1. Reported name equals the name or recorded alias of exactly one public model.
  2. Reported name extends such a name with size or checkpoint tokens matching
     a checkpoint recorded on that model.
  3. The paper's own text ties the row to a citation, repository, or model
     identifier recorded on exactly one public model.
  4. Multiple candidates, version/variant tail differences, or missing evidence
     remain `undecided` (or `baseline_or_method` / `new_model` when detected).

Applying decisions (`--apply`) updates configurations in the store strictly
through `npm run records -- change`, using the decision file as the review.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import html.parser
import json
import os
import re
import subprocess
import sys
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from kb import grounding_rules as _gr  # noqa: E402
from kb import verify  # noqa: E402


GROUNDER_VERSION = "kb/ground.py@1"
DECISION_VERSION_DIR = "v1"
DECISION_STORE_REL = Path("data/omics/reviews/grounding-decisions")
GROUND_REVIEW_METHOD = "automated-source-review"
GROUND_REVIEW_AGENT = "rewire-deterministic-table-checker"
DEFAULT_TIEBREAK_MODEL = (
    os.environ.get("REWIRE_GROUND_MODEL")
    or os.environ.get("REWIRE_VERIFY_MODEL")
    or os.environ.get("ANTHROPIC_MODEL")
    or "claude-haiku-4-5-20251001"
)
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>)\],;]+", re.IGNORECASE)
GITHUB_REPO_RE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)
HF_REPO_RE = re.compile(
    r"(?:https?://)?huggingface\.co/(?:spaces/)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
SUBMISSION_SUFFIX_RE = re.compile(r"\[submission\s+[^\]]+\]\s*$", re.IGNORECASE)
OWNER_PREFIX_RE = re.compile(r"^[^():]{1,60}:\s+\S")
LEADING_NON_ASCII_RE = re.compile(r"^[^\x00-\x7f\s]")

CANONICAL_ROOT_STATUSES = frozenset({"discovered", "source_checked", "reproduced"})

REIMPL_MARKER_RE = re.compile(
    r"(?:[*∗†‡§¶‖#]+|[*∗†‡§¶‖#]\s*\([^)]*\))\s*$"
)
REIMPL_TEXT_RE = re.compile(
    r"\b(?:re-?implement\w*|reproduc\w*|re-?train\w*|adapted\s+by)\b",
    re.IGNORECASE,
)
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_STOP_SEP_RE = re.compile(
    r"(?:,\s+|;\s+|\band\s+|\bwith\s+|\bagainst\s+|\bversus\s+|\bvs\.?\s+|\bto\s+)",
    re.IGNORECASE,
)
_XREF_TAG_RE = re.compile(r"\[\[XREF:([^\]]+)\]\]")
_INLINE_PAREN_RE = re.compile(r"^\s*\(([^)]{4,180})\)")
_PROSE_WORDS_RE = re.compile(r"[A-Za-z]{2,}")
_COMMA_CAMEL_PAREN_RE = re.compile(r",\s*[A-Z][A-Za-z0-9-]+\s*\(")

ABLATION_RE = re.compile(
    r"(?:\bablation\b|\bw/o\b|\bwithout\b|\bexclude[-_\s]|\bno[-_\s]pretrain|"
    r"\bfrom\s+scratch\b|\brandom[-_\s]+init\b|\bshuffled\b|-no-)",
    re.IGNORECASE,
)
CLASSICAL_EXACT_NAMES = frozenset({
    "random",
    "random baseline",
    "random mutation floor",
    "random homolog pairing ceiling",
    "majority class",
    "zero rule",
    "mean baseline",
    "training mean control",
    "dummy",
    "dummy baseline",
    "baseline",
    "linear regression",
    "logistic regression",
    "ridge",
    "ridge regression",
    "lasso",
    "elasticnet",
    "elastic net",
    "svm",
    "svr",
    "random forest",
    "rf",
    "decision tree",
    "gradient boosting",
    "xgboost",
    "lightgbm",
    "catboost",
    "knn",
    "k nn",
    "naive bayes",
    "pca",
    "pssm",
    "blosum",
    "blosum62",
    "pwm",
    "position weight matrix",
    "reference",
    "oracle",
    "upper bound",
    "ground truth",
    "one hot ridge",
    "amino acid composition fixed ridge",
})
CLASSICAL_PART_RE = re.compile(
    r"\b(?:mlp|transformer|ridge(?:\s*cv)?|lasso|logistic\s+regression|linear\s+regression|"
    r"random\s+forest|xgboost|lightgbm|catboost|svm|svr|k-?nn|naive\s+bayes|"
    r"textcnn|glove|word2vec|tf-?idf|one-?hot|composition|control|floor|ceiling|oracle|baseline)\b",
    re.IGNORECASE,
)
# Tightened null/oracle control patterns so composites ("SimCLR + random forest"),
# random-init ablations ("Random-Init"), and classical trees ("Random Forest") do not get null_control.
STANDALONE_NULL_CONTROL_RE = re.compile(
    r"^(?:random|dummy|null\s+control|chance(?:\s+baseline)?|shuffle[d]?(?:\s+(?:control|labels?))?|"
    r"permuted(?:\s+(?:control|labels?))?|null\s+model|majority\s+class|zero\s+rule|mean\s+baseline)(?:\s*\([^)]*\))?$",
    re.IGNORECASE,
)
PHRASE_NULL_CONTROL_RE = re.compile(
    r"(?:\bseeded\s+random\b|\btraining[-\s]+mean\s+control\b|\bnull\s+control\b|"
    r"\brandom\s+(?:baseline|control|null\s+control|guess(?:\s+baseline)?|ranking(?:\s+control)?|"
    r"chemical\s+generation|mutations|pairing|sampling|mutation\s+floor)\b|"
    r"\bdummy(?:\s+baseline)?\b|\bmajority\s+class\b|\bzero\s+rule\b|"
    r"\bmean\s+baseline\b|\bshuffle\s+control\b|\bpermuted\s+control\b)",
    re.IGNORECASE,
)
ORACLE_CONTROL_RE = re.compile(
    r"(?:\boracle\b|\bground[-\s]*truth\b|\bupper[-\s]*bound\b|"
    r"\btheoretical\s+(?:ceiling|upper\s+bound)\b|\brandom\s+homolog\s+pairing\s+ceiling\b|\bleaked\b)",
    re.IGNORECASE,
)
NOT_ORACLE_MODEL_RE = re.compile(r"\bstability\s+oracle\b|\b[\w.]+-oracle\b", re.IGNORECASE)
INTRO_VERB_RE = re.compile(
    r"\b(?:we|this\s+(?:study|work|paper)|here\s+we)\s+(?:also\s+|hereby\s+)?"
    r"(?:propose|introduce|present|develop|design|build|construct|train|release|report)\b",
    re.IGNORECASE,
)
AVAIL_SECTION_RE = re.compile(
    r"(?:^|\b)(?:availability\s+and\s+implementation|availability\s+of\s+data|data\s+availability|"
    r"the\s+\S+\s+web\s+server\s+is\s+available|source\s+code\s+(?:can\s+be\s+obtained|is\s+available)|"
    r"datasets?\s+and\s+codes?\s+of\b)",
    re.IGNORECASE,
)
CITATION_AUTHOR_INTRO_RE = re.compile(
    r"(?:\bet\s+al\.|\(\d{4}\)|[A-Z][a-z]+\s+and\s+[A-Z][a-z]+\s+\(?\d{4}\)?)\s+(?:proposed|introduced|presented|developed)",
    re.IGNORECASE,
)
SIZE_WORD_MAP = {
    "tiny": "tiny",
    "mini": "mini",
    "small": "small",
    "base": "base",
    "medium": "medium",
    "large": "large",
    "xl": "xl",
    "xxl": "xxl",
}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _clean_doi(raw: str) -> str:
    s = (raw or "").strip()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.IGNORECASE)
    return s.rstrip(".,;:)]}").lower()


def _clean_github_repo(raw: str) -> str:
    m = GITHUB_REPO_RE.search(raw or "")
    if not m:
        return ""
    repo = m.group(1).rstrip(".,;:)]}/")
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    parts = repo.split("/")
    if len(parts) != 2:
        return ""
    return f"{parts[0].lower()}/{parts[1].lower()}"


def _clean_hf_id(raw: str) -> str:
    m = HF_REPO_RE.search(raw or "")
    if not m:
        return ""
    repo = m.group(1).rstrip(".,;:)]}/")
    parts = repo.split("/")
    if len(parts) != 2 or parts[0].lower() in {"datasets", "models", "spaces", "docs", "blog", "tasks"}:
        return ""
    return f"{parts[0].lower()}/{parts[1].lower()}"


def _clean_url(raw: str) -> str:
    return (raw or "").strip().rstrip(".,;:)]}/").lower()


def _extract_identifiers_from_text(text: str) -> dict[str, list[str]]:
    dois: list[str] = []
    githubs: list[str] = []
    hfs: list[str] = []
    urls: list[str] = []
    for m in DOI_RE.finditer(text or ""):
        d = _clean_doi(m.group(0))
        if d and d not in dois:
            dois.append(d)
    for m in URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,;:)]}")
        lu = _clean_url(u)
        if lu and "doi.org/" not in lu and "orcid.org/" not in lu and "creativecommons.org/" not in lu and "niso.org/" not in lu and "w3.org/" not in lu:
            if lu not in urls:
                urls.append(lu)
        gh = _clean_github_repo(u)
        if gh and gh not in githubs:
            githubs.append(gh)
        hf = _clean_hf_id(u)
        if hf and hf not in hfs:
            hfs.append(hf)
    return {"dois": sorted(dois), "github_repos": sorted(githubs), "huggingface_ids": sorted(hfs), "urls": sorted(urls)}


def _parse_param_count_token(tok: str) -> float | None:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kKmMbB])", tok.strip())
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    scale = {"k": 1e3, "m": 1e6, "b": 1e9}.get(unit)
    return val * scale if scale else None


@dataclass
class _ModelCandidateInfo:
    record: dict[str, Any]
    kind: str
    base_aliases: list[str]
    base_token_forms: list[tuple[list[str], str, str]]
    same_study_aliases: list[str]
    same_study_token_forms: list[tuple[list[str], str, str]]
    verify_aliases: list[str]
    checkpoints: list[dict[str, Any]]
    checkpoint_entries: list[tuple[str, set[str], list[str], float | None]]
    dois: set[str]
    github_repos: set[str]
    huggingface_ids: set[str]
    urls: set[str]
    source_ids: set[str]
    paper_dois: set[str]


@dataclass
class _StoreGroundIndex:
    records_by_id: dict[str, dict[str, Any]]
    public_ids: set[str]
    alias_children: dict[str, list[dict[str, Any]]]
    models_by_id: dict[str, _ModelCandidateInfo]
    squash_non_pipeline_collisions: dict[str, set[str]]
    models_by_doi: dict[str, list[str]]
    models_by_github: dict[str, list[str]]
    models_by_hf: dict[str, list[str]]
    models_by_url: dict[str, list[str]]
    source_dois: dict[str, str]
    source_urls: dict[str, list[str]]


def _collect_base_aliases_for_model(
    model_rec: dict[str, Any],
    records_by_id: dict[str, dict[str, Any]],
    public_ids: set[str],
    alias_children: dict[str, list[dict[str, Any]]],
    *,
    include_reported_name: bool | None = None,
) -> list[str]:
    """Collect root name and explicit aliases excluding checkpoint names."""
    aliases: list[str] = []
    seen: set[str] = set()
    if include_reported_name is None:
        include_reported_name = str(model_rec.get("kind") or "") == "model"

    def add(val: Any) -> None:
        if isinstance(val, str):
            s = _gr._norm_ws(val)
            if s and s not in seen:
                seen.add(s)
                aliases.append(s)

    def collect_rec(rec: dict[str, Any]) -> None:
        add(rec.get("name"))
        attrs = rec.get("attributes") or {}
        if include_reported_name:
            add(attrs.get("reported_name"))
        add(attrs.get("short_name"))
        raw_aliases = attrs.get("aliases")
        if isinstance(raw_aliases, list):
            for item in raw_aliases:
                add(item)
        elif isinstance(raw_aliases, str):
            add(raw_aliases)

    collect_rec(model_rec)
    mid = str(model_rec.get("id") or "")
    for ch in alias_children.get(mid, ()):
        cid = str(ch.get("id") or "")
        if cid in public_ids and ch.get("status") == "source_checked":
            collect_rec(ch)
    for lnk in model_rec.get("links") or []:
        if lnk.get("relation") == "alias_of":
            tid = str(lnk.get("target_id") or "")
            trec = records_by_id.get(tid)
            if trec and tid in public_ids and trec.get("status") == "source_checked":
                collect_rec(trec)
    return aliases


def _collect_checkpoints_for_model(
    model_rec: dict[str, Any],
    records_by_id: dict[str, dict[str, Any]],
    public_ids: set[str],
    alias_children: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Collect recorded checkpoints on the model and its eligible alias_of models."""
    out: list[dict[str, Any]] = []
    recs = [model_rec]
    mid = str(model_rec.get("id") or "")
    for ch in alias_children.get(mid, ()):
        cid = str(ch.get("id") or "")
        if cid in public_ids and ch.get("status") == "source_checked":
            recs.append(ch)
    for lnk in model_rec.get("links") or []:
        if lnk.get("relation") == "alias_of":
            tid = str(lnk.get("target_id") or "")
            trec = records_by_id.get(tid)
            if trec and tid in public_ids and trec.get("status") == "source_checked":
                recs.append(trec)
    seen: set[str] = set()
    for rec in recs:
        for cp in (rec.get("attributes") or {}).get("checkpoints") or []:
            if not isinstance(cp, dict):
                continue
            cname = str(cp.get("checkpoint") or "").strip()
            if not cname:
                continue
            key = f"{cname}|{cp.get('parameters')}"
            if key not in seen:
                seen.add(key)
                out.append(cp)
    return out


def _canonical_public_model_target(
    model_id: str,
    records_by_id: dict[str, dict[str, Any]],
    public_ids: set[str],
) -> str | None:
    """Resolve an alias_of chain among active canonical public root records."""
    cur = model_id
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        rec = records_by_id.get(cur)
        if not rec or cur not in public_ids or rec.get("status") not in CANONICAL_ROOT_STATUSES:
            return None
        next_alias = next(
            (
                str(lnk.get("target_id") or "")
                for lnk in (rec.get("links") or [])
                if lnk.get("relation") == "alias_of"
            ),
            "",
        )
        if not next_alias:
            return cur
        target = records_by_id.get(next_alias)
        if (
            not target
            or next_alias not in public_ids
            or target.get("kind") not in _gr.ROOT_SYSTEM_KINDS
            or target.get("status") not in CANONICAL_ROOT_STATUSES
        ):
            return cur
        # Alias chains among canonical public systems share root identity (kb/migrate.py root rule)
        cur = next_alias
    return cur


def _extract_model_identifiers(
    model_rec: dict[str, Any],
    extra_recs: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
    *,
    allow_source_dois: set[str],
) -> tuple[set[str], set[str], set[str], set[str]]:
    """Collect model-specific DOIs, GitHub repos, HF IDs, and URLs."""
    dois: set[str] = set()
    githubs: set[str] = set()
    hfs: set[str] = set()
    urls: set[str] = set()

    for rec in [model_rec, *extra_recs]:
        attrs = rec.get("attributes") or {}
        for cp in attrs.get("checkpoints") or []:
            if not isinstance(cp, dict):
                continue
            for key in ("code_url", "weights_url", "checkpoint"):
                val = str(cp.get(key) or "")
                gh = _clean_github_repo(val)
                if gh:
                    githubs.add(gh)
                hf = _clean_hf_id(val)
                if hf:
                    hfs.add(hf)
                if val.startswith("http"):
                    cu = _clean_url(val)
                    if cu:
                        urls.add(cu)
        for text_key in ("source_locator", "provenance_note"):
            val = str(attrs.get(text_key) or "")
            ext = _extract_identifiers_from_text(val)
            dois.update(d for d in ext["dois"] if d in allow_source_dois)
            githubs.update(ext["github_repos"])
            hfs.update(ext["huggingface_ids"])
        for sid in rec.get("source_ids") or []:
            srec = records_by_id.get(str(sid))
            if not srec or srec.get("kind") != "source":
                continue
            sattrs = srec.get("attributes") or {}
            d = _clean_doi(str(sattrs.get("doi") or ""))
            if d and d in allow_source_dois:
                dois.add(d)
            for ukey in ("url", "artifact_url"):
                uval = str(sattrs.get(ukey) or "")
                gh = _clean_github_repo(uval)
                if gh:
                    githubs.add(gh)
                hf = _clean_hf_id(uval)
                if hf:
                    hfs.add(hf)
                if uval.startswith("http"):
                    cu = _clean_url(uval)
                    if cu and "doi.org/" not in cu:
                        urls.add(cu)
    return dois, githubs, hfs, urls


def _aliases_to_token_forms(aliases: list[str]) -> list[tuple[list[str], str, str]]:
    forms: list[tuple[list[str], str, str]] = []
    for a in aliases:
        raw_a = _gr._norm_model_raw_tokens(a)
        p_tok = [t.lower() for t in raw_a]
        p_squash = "".join(p_tok).replace(".", "")
        if p_tok and p_squash:
            forms.append((p_tok, p_squash, a))
    return forms


def _extract_source_ids_and_dois(rec: dict[str, Any], source_dois: dict[str, str]) -> tuple[set[str], set[str]]:
    sids = {str(s).strip() for s in (rec.get("source_ids") or []) if str(s).strip()}
    dois = {source_dois[sid] for sid in sids if sid in source_dois}
    return sids, dois


def _is_same_study(
    cfg_rec: dict[str, Any] | None,
    root_info: _ModelCandidateInfo,
    store: _StoreGroundIndex,
) -> bool:
    if not cfg_rec:
        return False
    cfg_sids, cfg_dois = _extract_source_ids_and_dois(cfg_rec, store.source_dois)
    return bool((cfg_sids & root_info.source_ids) or (cfg_dois & root_info.paper_dois))


def _is_generic_architecture_label(text: str) -> bool:
    norm = _gr._norm_model_tokens(text)
    if not norm:
        return False
    generic_names = _gr.load_generic_architecture_names()
    squash = "".join(norm.split()).replace(".", "")
    return norm in generic_names or squash in generic_names


def build_store_index(records_by_id: dict[str, dict[str, Any]]) -> _StoreGroundIndex:
    """Build lookup tables over active public canonical model, method, pipeline, and service records."""
    pub_ids = _gr._compute_public_ids_from_dict(records_by_id)
    alias_children = _gr.build_alias_children_index(records_by_id)

    # Identify DOIs cited only by <= 2 canonical public roots (excluding survey DOIs cited by many models).
    doi_root_refs: dict[str, set[str]] = {}
    source_dois: dict[str, str] = {}
    source_urls: dict[str, list[str]] = {}
    for rid, rec in records_by_id.items():
        if rec.get("kind") == "source":
            sattrs = rec.get("attributes") or {}
            d = _clean_doi(str(sattrs.get("doi") or ""))
            if d:
                source_dois[rid] = d
            u_list = [_clean_url(str(sattrs.get(k) or "")) for k in ("url", "artifact_url") if sattrs.get(k)]
            if u_list:
                source_urls[rid] = [u for u in u_list if u]

    for rid in pub_ids:
        rec = records_by_id[rid]
        if rec.get("kind") not in _gr.ROOT_SYSTEM_KINDS or rec.get("status") not in CANONICAL_ROOT_STATUSES:
            continue
        canon = _canonical_public_model_target(rid, records_by_id, pub_ids) or rid
        for sid in rec.get("source_ids") or []:
            d = source_dois.get(str(sid))
            if d:
                doi_root_refs.setdefault(d, set()).add(canon)
    specific_dois = {d for d, mids in doi_root_refs.items() if len(mids) <= 2}

    canon_ids: set[str] = set()
    for rid in pub_ids:
        rec = records_by_id[rid]
        if rec.get("kind") in _gr.ROOT_SYSTEM_KINDS and rec.get("status") in CANONICAL_ROOT_STATUSES:
            canon = _canonical_public_model_target(rid, records_by_id, pub_ids)
            if canon:
                canon_ids.add(canon)

    models_by_id: dict[str, _ModelCandidateInfo] = {}
    squash_non_pipeline_collisions: dict[str, set[str]] = {}
    models_by_doi: dict[str, list[str]] = {}
    models_by_github: dict[str, list[str]] = {}
    models_by_hf: dict[str, list[str]] = {}
    models_by_url: dict[str, list[str]] = {}

    for mid in sorted(canon_ids):
        mrec = records_by_id[mid]
        kind = str(mrec.get("kind") or "")
        extra_aliases: list[dict[str, Any]] = []
        for ch in alias_children.get(mid, ()):
            cid = str(ch.get("id") or "")
            if cid in pub_ids and ch.get("status") == "source_checked" and ch.get("kind") in _gr.ROOT_SYSTEM_KINDS:
                extra_aliases.append(ch)
        base_aliases = _collect_base_aliases_for_model(
            mrec,
            records_by_id,
            pub_ids,
            alias_children,
            include_reported_name=(kind == "model"),
        )
        same_study_aliases = _collect_base_aliases_for_model(
            mrec,
            records_by_id,
            pub_ids,
            alias_children,
            include_reported_name=True,
        )
        verify_aliases = _gr._collect_parent_aliases(
            mrec,
            records_by_id,
            public_ids=pub_ids,
            alias_children=alias_children,
        )
        base_token_forms = _aliases_to_token_forms(base_aliases)
        same_study_token_forms = _aliases_to_token_forms(same_study_aliases)

        if kind in {"model", "method", "service"}:
            for _, p_squash, _ in base_token_forms:
                squash_non_pipeline_collisions.setdefault(p_squash, set()).add(mid)

        cps = _collect_checkpoints_for_model(mrec, records_by_id, pub_ids, alias_children)
        cp_entries: list[tuple[str, set[str], list[str], float | None]] = []
        base_tok_union = {t for p_tok, _, _ in base_token_forms for t in p_tok}
        for cp in cps:
            cp_name = str(cp.get("checkpoint") or "").strip()
            cp_short = cp_name.split("/")[-1] if "/" in cp_name else cp_name
            raw_cp_toks = _gr._norm_model_raw_tokens(cp_short)
            cp_tok_list = [t.lower() for t in raw_cp_toks]
            cp_tok_set = set(cp_tok_list)
            # Strip parent tokens to isolate size/variant suffix tokens on the checkpoint
            suffix_toks = {t for t in cp_tok_set if t not in base_tok_union}
            params_val = cp.get("parameters")
            p_num = float(params_val) if isinstance(params_val, (int, float)) and params_val > 0 else None
            cp_entries.append((cp_name, cp_tok_set | suffix_toks, cp_tok_list, p_num))

        dois, githubs, hfs, urls = _extract_model_identifiers(
            mrec, extra_aliases, records_by_id, allow_source_dois=specific_dois
        )
        for d in dois:
            models_by_doi.setdefault(d, []).append(mid)
        for g in githubs:
            models_by_github.setdefault(g, []).append(mid)
        for h in hfs:
            models_by_hf.setdefault(h, []).append(mid)
        for u in urls:
            models_by_url.setdefault(u, []).append(mid)

        sids, pdois = _extract_source_ids_and_dois(mrec, source_dois)
        models_by_id[mid] = _ModelCandidateInfo(
            record=mrec,
            kind=kind,
            base_aliases=base_aliases,
            base_token_forms=base_token_forms,
            same_study_aliases=same_study_aliases,
            same_study_token_forms=same_study_token_forms,
            verify_aliases=verify_aliases,
            checkpoints=cps,
            checkpoint_entries=cp_entries,
            dois=dois,
            github_repos=githubs,
            huggingface_ids=hfs,
            urls=urls,
            source_ids=sids,
            paper_dois=pdois,
        )

    return _StoreGroundIndex(
        records_by_id=records_by_id,
        public_ids=pub_ids,
        alias_children=alias_children,
        models_by_id=models_by_id,
        squash_non_pipeline_collisions=squash_non_pipeline_collisions,
        models_by_doi=models_by_doi,
        models_by_github=models_by_github,
        models_by_hf=models_by_hf,
        models_by_url=models_by_url,
        source_dois=source_dois,
        source_urls=source_urls,
    )


def _is_submission_or_prefixed_label(raw_name: str) -> bool:
    s = _gr._strip_role_and_footnotes_raw(raw_name)
    if not s:
        return True
    if SUBMISSION_SUFFIX_RE.search(s):
        return True
    if OWNER_PREFIX_RE.match(s):
        return True
    if LEADING_NON_ASCII_RE.match(s):
        return True
    return False


def _match_rule_1(
    reported_name: str,
    store: _StoreGroundIndex,
    *,
    cfg_rec: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Find canonical public systems whose name/alias equals `reported_name`.

    Canonical public `model`, `method`, and `service` records match globally by
    name or eligible alias. Generic architecture names and `pipeline` records
    require a same-study source link here; cross-study matches are blocked and
    noted. Fused numerals match only when unique and collision-free.
    """
    if _is_submission_or_prefixed_label(reported_name):
        return [], []
    raw_r = _gr._norm_model_raw_tokens(reported_name)
    r_tok = [t.lower() for t in raw_r]
    r_squash = "".join(r_tok).replace(".", "")
    if not r_tok or not r_squash:
        return [], []

    is_generic_reported = _is_generic_architecture_label(reported_name)
    exact_primary: list[tuple[str, str]] = []
    squash_primary: list[tuple[str, str]] = []
    exact_pipeline: list[tuple[str, str]] = []
    squash_pipeline: list[tuple[str, str]] = []
    blocked_notes: list[str] = []

    for mid, info in store.models_by_id.items():
        same_study = _is_same_study(cfg_rec, info, store)
        if info.kind == "pipeline" and not same_study:
            token_forms = info.base_token_forms
            for p_tok, p_squash, alias in token_forms:
                if r_tok == p_tok or r_squash == p_squash:
                    blocked_notes.append(
                        f"skipped cross-study pipeline match {reported_name!r} -> {mid} ({alias!r})"
                    )
                    break
            continue

        token_forms = info.same_study_token_forms if same_study else info.base_token_forms
        exact_alias = ""
        squash_alias = ""
        for p_tok, p_squash, alias in token_forms:
            if r_tok == p_tok:
                exact_alias = alias
                break
            if r_squash == p_squash and not squash_alias:
                if _gr._reported_name_matches_parent(reported_name, [alias], strict=True):
                    squash_alias = alias
                else:
                    blocked_notes.append(
                        f"skipped fused-numeral case mismatch {reported_name!r} -> {mid} ({alias!r})"
                    )

        chosen_alias = exact_alias or squash_alias
        if not chosen_alias:
            continue
        if (is_generic_reported or _is_generic_architecture_label(chosen_alias)) and not same_study:
            blocked_notes.append(
                f"skipped generic architecture name {reported_name!r} -> {mid} ({chosen_alias!r}) without same-study or source evidence"
            )
            continue

        target_list = (
            (exact_pipeline if info.kind == "pipeline" else exact_primary)
            if exact_alias
            else (squash_pipeline if info.kind == "pipeline" else squash_primary)
        )
        target_list.append((mid, chosen_alias))

    if exact_primary:
        return exact_primary, blocked_notes

    non_pipe_collisions = store.squash_non_pipeline_collisions.get(r_squash, set())
    if squash_primary:
        if len(squash_primary) == 1 and len(non_pipe_collisions) <= 1:
            return squash_primary, blocked_notes
        if len(non_pipe_collisions) > 1:
            blocked_notes.append(
                f"blocked squash collision on {reported_name!r} across {sorted(non_pipe_collisions)}"
            )
            return [], blocked_notes
        return squash_primary, blocked_notes

    if exact_pipeline and not non_pipe_collisions:
        return exact_pipeline, blocked_notes
    if squash_pipeline and not non_pipe_collisions and len(squash_pipeline) == 1:
        return squash_pipeline, blocked_notes
    return [], blocked_notes


def _tail_matches_checkpoint(
    raw_tail: list[str],
    cp_name: str,
    cp_tokens_set: set[str],
    cp_tok_list: list[str],
    cp_params: float | None,
    p_tok: list[str],
) -> bool:
    """Check whether extension `raw_tail` is fully explained by a recorded checkpoint."""
    tail_low = [t.lower() for t in raw_tail]
    if not tail_low:
        return False

    # Case A: every tail token appears in the recorded checkpoint tokens (excluding bare model base)
    if all(t in cp_tokens_set for t in tail_low):
        # Preserve sequential ordering on multi-token checkpoint tails when possible
        if len(tail_low) == 1 or " ".join(tail_low) in " ".join(cp_tok_list):
            return True

    # Case B: single size token (e.g. '640M', '300M') matching checkpoint parameter count within 15%
    if len(tail_low) == 1 and _gr._is_param_size_token(raw_tail[0]) and cp_params:
        parsed = _parse_param_count_token(raw_tail[0])
        if parsed and abs(parsed - cp_params) / max(cp_params, 1.0) <= 0.15:
            return True

    # Case C: exact match of checkpoint string against full reported name happens when parent_tok + tail == cp_tok_list
    if len(tail_low) == 1 and tail_low[0] in SIZE_WORD_MAP:
        size_w = SIZE_WORD_MAP[tail_low[0]]
        if size_w in cp_tokens_set and size_w not in set(p_tok):
            return True
    return False


def _match_rule_2(
    reported_name: str,
    store: _StoreGroundIndex,
    *,
    cfg_rec: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, str, str]], dict[str, str]]:
    """Find canonical public systems where `reported_name` extends a base name/alias
    with size or checkpoint tokens matching a recorded checkpoint on that parent.

    Also tracks every canonical public system whose base name/alias is an
    unambiguous prefix of `reported_name` (without version/variant/modifier conflict)
    so Rule 2 only grounds when that base parent itself is unique.
    """
    if _is_submission_or_prefixed_label(reported_name):
        return [], {}
    clean_r, spans_r = _gr._norm_model_raw_token_spans(reported_name)
    raw_r = [tok for _, _, tok in spans_r]
    r_tok = [t.lower() for t in raw_r]
    r_squash = "".join(r_tok).replace(".", "")
    if not r_tok or not r_squash:
        return [], {}

    is_generic_reported = _is_generic_architecture_label(reported_name)
    primary_hits: list[tuple[str, str, str]] = []
    primary_prefix: dict[str, str] = {}
    pipe_hits: list[tuple[str, str, str]] = []
    pipe_prefix: dict[str, str] = {}

    for mid, info in store.models_by_id.items():
        same_study = _is_same_study(cfg_rec, info, store)
        if info.kind == "pipeline" and not same_study:
            continue
        if not _gr._reported_name_matches_parent(reported_name, info.verify_aliases, strict=True):
            continue
        token_forms = info.same_study_token_forms if same_study else info.base_token_forms
        matched_cp: tuple[str, str, str] | None = None
        for p_tok, p_squash, alias in token_forms:
            if len(p_squash) < 3:
                continue
            if (is_generic_reported or _is_generic_architecture_label(alias)) and not same_study:
                continue
            raw_tail: list[str] | None = None
            prefix_end = 0
            if len(r_tok) > len(p_tok) and r_tok[:len(p_tok)] == p_tok:
                raw_tail = raw_r[len(p_tok):]
                prefix_end = spans_r[len(p_tok) - 1][1]
            elif len(p_tok) >= 2 and len(r_tok) > 1 and r_tok[0].replace(".", "") == p_squash:
                raw_tail = raw_r[1:]
                prefix_end = spans_r[0][1]
            if not raw_tail:
                continue
            tail_str = clean_r[prefix_end:]
            p_set = set(p_tok)
            if _gr._tail_has_disallowed_modifier(tail_str, raw_tail, p_set):
                continue
            target_prefix = pipe_prefix if info.kind == "pipeline" else primary_prefix
            target_prefix.setdefault(mid, alias)
            for cp_name, cp_tok_set, cp_tok_list, cp_params in info.checkpoint_entries:
                if r_tok == cp_tok_list or _tail_matches_checkpoint(
                    raw_tail, cp_name, cp_tok_set, cp_tok_list, cp_params, p_tok
                ):
                    matched_cp = (mid, alias, cp_name)
                    break
            if matched_cp:
                break
        if matched_cp:
            if info.kind == "pipeline":
                pipe_hits.append(matched_cp)
            else:
                primary_hits.append(matched_cp)

    if primary_prefix or primary_hits:
        return primary_hits, primary_prefix
    return pipe_hits, pipe_prefix


def _find_version_variant_conflicts(
    reported_name: str,
    store: _StoreGroundIndex,
    *,
    cfg_rec: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Find public systems whose name differs from `reported_name` by a version, variant, or modifier tail."""
    if _is_submission_or_prefixed_label(reported_name):
        return []
    clean_r, spans_r = _gr._norm_model_raw_token_spans(reported_name)
    raw_r = [tok for _, _, tok in spans_r]
    r_tok = [t.lower() for t in raw_r]
    r_squash = "".join(r_tok).replace(".", "")
    if not r_tok or not r_squash:
        return []

    conflicts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for mid, info in store.models_by_id.items():
        same_study = _is_same_study(cfg_rec, info, store)
        if info.kind == "pipeline" and not same_study:
            continue
        token_forms = info.same_study_token_forms if same_study else info.base_token_forms
        for p_tok, p_squash, alias in token_forms:
            if len(p_squash) < 3:
                continue
            if _is_generic_architecture_label(alias) and not same_study:
                continue
            raw_p = _gr._norm_model_raw_tokens(alias)
            clean_p = _gr._strip_role_and_footnotes_raw(alias)
            raw_tail: list[str] | None = None
            prefix_end = 0
            reason = ""
            if len(r_tok) > len(p_tok) and r_tok[:len(p_tok)] == p_tok:
                raw_tail = raw_r[len(p_tok):]
                prefix_end = spans_r[len(p_tok) - 1][1]
            elif len(p_tok) >= 2 and len(r_tok) > 1 and r_tok[0].replace(".", "") == p_squash:
                if _gr._fused_numeral_case_conflict(raw_r[0], raw_p, clean_p):
                    continue
                raw_tail = raw_r[1:]
                prefix_end = spans_r[0][1]
            if raw_tail is not None:
                tail_str = clean_r[prefix_end:]
                p_set = set(p_tok)
                bad_toks = [rt for rt in raw_tail if _gr._is_version_or_variant_tail_token(rt, p_set)]
                if bad_toks:
                    reason = f"differs from {alias!r} by version or variant tail token {bad_toks}"
                elif "+" in tail_str:
                    reason = f"composite or additive tail after {alias!r} ({tail_str.strip()!r})"
                elif "_" in tail_str:
                    reason = f"unrecorded underscore checkpoint tail after {alias!r} ({tail_str.strip()!r})"
            elif len(r_tok) >= 2 and len(r_tok) == len(p_tok) and r_tok[:-1] == p_tok[:-1] and r_tok[-1] != p_tok[-1]:
                stem_squash = "".join(r_tok[:-1]).replace(".", "")
                p_set = set(p_tok[:-1])
                if len(stem_squash) >= 3 and (
                    _gr._is_version_or_variant_tail_token(raw_r[-1], p_set)
                    and _gr._is_version_or_variant_tail_token(p_tok[-1], p_set)
                ):
                    reason = f"shares stem with {alias!r} but differs on version/variant token {raw_r[-1]!r} vs {p_tok[-1]!r}"
            elif len(p_tok) > len(r_tok) and p_tok[:len(r_tok)] == r_tok:
                p_tail = p_tok[len(r_tok):]
                r_set = set(r_tok)
                if len(r_squash) >= 3 and any(_gr._is_version_or_variant_tail_token(pt, r_set) for pt in p_tail):
                    reason = f"base name {reported_name!r} matches variant/version system {alias!r} (differs on {p_tail})"
            if reason and mid not in seen_ids:
                seen_ids.add(mid)
                conflicts.append({
                    "id": mid,
                    "kind": info.kind,
                    "name": str(info.record.get("name") or ""),
                    "aliases": list(info.verify_aliases),
                    "matched_by": "version_or_variant_conflict",
                    "reason": reason,
                })
                break
    return conflicts


@dataclass
class _SourceDocInfo:
    source_id: str
    artifact_sha256: str
    media_type: str
    paper_doi: str
    paper_title: str
    abstract_text: str
    refs_by_id: dict[str, dict[str, Any]]
    footnotes_by_id: dict[str, dict[str, Any]]
    paragraphs: list[tuple[str, list[str], list[str]]]
    table_row_xrefs: dict[tuple[int, str], list[str]]
    table_row_footnotes: dict[tuple[int, str], list[str]]
    availability_urls: list[str]
    availability_sentences: list[str]
    plain_text: str


def _collect_xml_xrefs_and_urls(elem: ET.Element) -> tuple[list[str], list[str]]:
    xrefs: list[str] = []
    urls: list[str] = []
    for node in elem.iter():
        tag = _local_tag(node.tag).lower()
        if tag == "xref":
            rid = str(node.attrib.get("rid") or "").strip()
            if rid:
                xrefs.extend(p.strip() for p in rid.split() if p.strip())
        for ak, av in node.attrib.items():
            if (ak == "href" or ak.endswith("}href")) and av:
                v = av.strip()
                if "doi.org/" in v.lower() or v.lower().startswith("10."):
                    d = _clean_doi(v)
                    if d:
                        urls.append(f"https://doi.org/{d}")
                elif v.startswith("http"):
                    urls.append(v)
        if tag == "pub-id" and node.attrib.get("pub-id-type") == "doi" and node.text:
            d = _clean_doi(node.text)
            if d:
                urls.append(f"https://doi.org/{d}")
    return list(dict.fromkeys(xrefs)), list(dict.fromkeys(urls))


def _parse_jats_source_info(raw_bytes: bytes, source_id: str, art_sha: str, media_type: str) -> _SourceDocInfo:
    root = ET.fromstring(raw_bytes.decode("utf-8", errors="replace"))
    paper_doi = ""
    for aid in root.iter():
        if _local_tag(aid.tag).lower() == "article-id" and aid.attrib.get("pub-id-type") == "doi" and aid.text:
            paper_doi = _clean_doi(aid.text)
            break
    title_el = next((el for el in root.iter() if _local_tag(el.tag).lower() == "article-title"), None)
    paper_title = verify._xml_inline_text(title_el) if title_el is not None else ""
    abs_el = next((el for el in root.iter() if _local_tag(el.tag).lower() == "abstract"), None)
    if abs_el is not None:
        abs_parts = [verify._xml_inline_text(p) for p in abs_el.iter() if _local_tag(p.tag).lower() == "p"]
        abstract_text = _gr._norm_ws(" ".join(x for x in abs_parts if x)) or verify._xml_inline_text(abs_el)
    else:
        abstract_text = ""

    refs_by_id: dict[str, dict[str, Any]] = {}
    for ref in root.iter():
        if _local_tag(ref.tag).lower() != "ref":
            continue
        rid = str(ref.attrib.get("id") or "").strip()
        if not rid:
            continue
        rtxt = verify._xml_inline_text(ref)
        _, ref_urls = _collect_xml_xrefs_and_urls(ref)
        ids = _extract_identifiers_from_text(rtxt + " " + " ".join(ref_urls))
        refs_by_id[rid] = {"id": rid, "text": rtxt, **ids}

    footnotes_by_id: dict[str, dict[str, Any]] = {}
    for fn in root.iter():
        if _local_tag(fn.tag).lower() != "fn":
            continue
        fid = str(fn.attrib.get("id") or "").strip()
        if not fid:
            continue
        ftxt = verify._xml_inline_text(fn)
        fxrefs, furls = _collect_xml_xrefs_and_urls(fn)
        ids = _extract_identifiers_from_text(ftxt + " " + " ".join(furls))
        footnotes_by_id[fid] = {"id": fid, "text": ftxt, "xrefs": fxrefs, **ids}

    table_row_xrefs: dict[tuple[int, str], list[str]] = {}
    table_row_footnotes: dict[tuple[int, str], list[str]] = {}
    t_idx = 0
    for tw in root.iter():
        if _local_tag(tw.tag).lower() != "table-wrap":
            continue
        tbl = next((el for el in tw.iter() if _local_tag(el.tag).lower() == "table"), None)
        if tbl is None:
            continue
        tw_fn_ids: list[str] = []
        for el in tw:
            if _local_tag(el.tag).lower() == "table-wrap-foot":
                for fn in el.iter():
                    if _local_tag(fn.tag).lower() == "fn" and fn.attrib.get("id"):
                        tw_fn_ids.append(str(fn.attrib["id"]))
        for tr in tbl.iter():
            if _local_tag(tr.tag).lower() != "tr":
                continue
            cells = [c for c in tr if _local_tag(c.tag).lower() in {"th", "td"}]
            if not cells:
                continue
            clean_stub = verify._xml_inline_text(cells[0], strip_sup_xref=True)
            row_xrefs: list[str] = []
            for c in cells:
                cx, _ = _collect_xml_xrefs_and_urls(c)
                row_xrefs.extend(cx)
            if clean_stub:
                key = (t_idx, _gr._norm_model_tokens(clean_stub))
                if row_xrefs:
                    table_row_xrefs.setdefault(key, []).extend(row_xrefs)
                if tw_fn_ids:
                    table_row_footnotes.setdefault(key, []).extend(tw_fn_ids)
        t_idx += 1

    paragraphs: list[tuple[str, list[str], list[str]]] = []
    availability_urls: list[str] = []
    availability_sentences: list[str] = []

    # Traverse sections and paragraphs outside table bodies to collect ordered inline associations
    for elem in root.iter():
        tag = _local_tag(elem.tag).lower()
        if tag in {"p", "sec", "notes"}:
            # Inspect paragraphs directly for tight window matching
            if tag != "p":
                continue
            ptxt = verify._xml_inline_text(elem)
            if not ptxt:
                continue
            pxrefs, purls = _collect_xml_xrefs_and_urls(elem)
            paragraphs.append((ptxt, pxrefs, purls))
            if any(k in ptxt.lower() for k in ("available at", "availability", "source code", "github.com", "huggingface.co")):
                availability_sentences.append(ptxt)
                availability_urls.extend(purls)
                availability_urls.extend(_extract_identifiers_from_text(ptxt)["urls"])

    # Build serialized text keeping inline xref markers visible next to words for local window matching
    plain_text = verify._norm_ws(" ".join(root.itertext()))
    return _SourceDocInfo(
        source_id=source_id,
        artifact_sha256=art_sha,
        media_type=media_type,
        paper_doi=paper_doi,
        paper_title=paper_title,
        abstract_text=abstract_text,
        refs_by_id=refs_by_id,
        footnotes_by_id=footnotes_by_id,
        paragraphs=paragraphs,
        table_row_xrefs=table_row_xrefs,
        table_row_footnotes=table_row_footnotes,
        availability_urls=list(dict.fromkeys(availability_urls)),
        availability_sentences=availability_sentences,
        plain_text=plain_text,
    )


class _HtmlRefParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[tuple[str, list[str], list[str]]] = []
        self._in_p = False
        self._parts: list[str] = []
        self._urls: list[str] = []
        self.title = ""
        self._in_title = False
        self._title_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in {"p", "li"} and not self._in_p:
            self._in_p = True
            self._parts = []
            self._urls = []
        elif t == "title":
            self._in_title = True
            self._title_parts = []
        elif t == "a" and self._in_p and attr_map.get("href", "").startswith("http"):
            self._urls.append(attr_map["href"])

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"p", "li"} and self._in_p:
            txt = _gr._norm_ws("".join(self._parts))
            if txt:
                self.paragraphs.append((txt, [], list(dict.fromkeys(self._urls))))
            self._in_p = False
        elif t == "title" and self._in_title:
            self.title = _gr._norm_ws("".join(self._title_parts))
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_p:
            self._parts.append(data)
        if self._in_title:
            self._title_parts.append(data)


def _load_source_doc_info(
    source_rec: dict[str, Any] | None,
    source_id: str,
    root: Path,
) -> _SourceDocInfo | None:
    if not source_rec:
        return None
    sattrs = source_rec.get("attributes") or {}
    art_sha = str(sattrs.get("artifact_sha256") or "")
    media_type = str(sattrs.get("media_type") or "")
    paper_doi = _clean_doi(str(sattrs.get("doi") or ""))
    if not art_sha or not verify.SHA256_RE.match(art_sha):
        return None
    raw_bytes = verify.resolve_archive_object(root, art_sha)
    if raw_bytes is None:
        return None
    mt = media_type.lower()
    head_bytes = raw_bytes.lstrip()[:512]
    if "xml" in mt or b"<article" in head_bytes or head_bytes.startswith((b"<?xml", b"<!DOCTYPE article")):
        try:
            info = _parse_jats_source_info(raw_bytes, source_id, art_sha, media_type)
            if not info.paper_doi and paper_doi:
                info.paper_doi = paper_doi
            return info
        except ET.ParseError:
            pass
    try:
        parsed_tables, plain_text = verify.parse_source_document(raw_bytes, media_type or "text/plain")
    except Exception:  # noqa: BLE001
        plain_text = _gr._norm_ws(raw_bytes.decode("utf-8", errors="replace"))
        parsed_tables = []

    paragraphs: list[tuple[str, list[str], list[str]]] = []
    title = ""
    if "html" in mt:
        hp = _HtmlRefParser()
        hp.feed(raw_bytes.decode("utf-8", errors="replace"))
        hp.close()
        paragraphs = hp.paragraphs
        title = hp.title
    else:
        for blk in re.split(r"\n{2,}", raw_bytes.decode("utf-8", errors="replace")):
            c = _gr._norm_ws(blk)
            if c:
                paragraphs.append((c, [], []))
    if parsed_tables:
        for tbl in parsed_tables:
            for fn in tbl.footnotes:
                if fn:
                    paragraphs.append((fn, [], []))

    avail_urls: list[str] = []
    avail_sents: list[str] = []
    for ptxt, _, purls in paragraphs:
        if any(k in ptxt.lower() for k in ("available", "github.com", "huggingface.co", "repository")):
            avail_sents.append(ptxt)
            avail_urls.extend(purls)
            avail_urls.extend(_extract_identifiers_from_text(ptxt)["urls"])

    return _SourceDocInfo(
        source_id=source_id,
        artifact_sha256=art_sha,
        media_type=media_type,
        paper_doi=paper_doi,
        paper_title=title,
        abstract_text="",
        refs_by_id={},
        footnotes_by_id={},
        paragraphs=paragraphs,
        table_row_xrefs={},
        table_row_footnotes={},
        availability_urls=list(dict.fromkeys(avail_urls)),
        availability_sentences=avail_sents,
        plain_text=plain_text,
    )


def _xml_inline_with_xref_tags(elem: ET.Element) -> str:
    """Serialize an XML paragraph keeping `[XREF:rid]` markers where <xref> appears."""
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        tag = _local_tag(node.tag).lower()
        if tag == "xref":
            rid = str(node.attrib.get("rid") or "").strip()
            rtype = str(node.attrib.get("ref-type") or "").strip()
            txt = "".join(node.itertext())
            if rid and (not rtype or rtype in {"bibr", "table-fn", "fn"}):
                for r in rid.split():
                    parts.append(f" [[XREF:{r}]] ")
            if txt:
                parts.append(txt)
            return
        if node.text:
            parts.append(node.text)
        for ch in node:
            walk(ch)
            if ch.tail:
                parts.append(ch.tail)

    walk(elem)
    return _gr._norm_ws("".join(parts))


def _doc_sentences_for_source(
    sid: str,
    doc: _SourceDocInfo,
    raw_xml_roots: dict[str, ET.Element],
    doc_sentence_cache: dict[str, list[tuple[str, str, bool]]] | None,
) -> list[tuple[str, str, bool]]:
    if doc_sentence_cache is not None and sid in doc_sentence_cache:
        return doc_sentence_cache[sid]
    xroot = raw_xml_roots.get(sid)
    marked_paras: list[str] = []
    if xroot is not None:
        for p in xroot.iter():
            if _local_tag(p.tag).lower() == "p":
                mp = _xml_inline_with_xref_tags(p)
                if mp:
                    marked_paras.append(mp)
    else:
        marked_paras = [p[0] for p in doc.paragraphs]
    sents: list[tuple[str, str, bool]] = [
        (sent, sent.lower(), sent.isascii())
        for mp in marked_paras
        for sent in _SENT_SPLIT_RE.split(mp)
    ]
    if doc_sentence_cache is not None:
        doc_sentence_cache[sid] = sents
    return sents


def _extract_source_evidence_for_row(
    reported_name: str,
    row_locations: list[tuple[str, int, str]],
    source_docs: dict[str, _SourceDocInfo],
    raw_xml_roots: dict[str, ET.Element],
    doc_sentence_cache: dict[str, list[tuple[str, str, bool]]] | None = None,
) -> dict[str, Any]:
    """Read the source layer and XML refs/footnotes tied to a reported row name."""
    clean = _gr._strip_role_and_footnotes_raw(reported_name)
    norm_tok = _gr._norm_model_tokens(clean)
    name_pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(clean)}(?![A-Za-z0-9])", re.IGNORECASE) if len(clean) >= 3 else None

    dois: list[str] = []
    github_repos: list[str] = []
    hf_ids: list[str] = []
    urls: list[str] = []
    citations: list[str] = []
    footnote_texts: list[str] = []
    ev_notes: list[str] = []

    def add_ids(src_dict: dict[str, Any], why: str) -> None:
        added = False
        for d in src_dict.get("dois") or []:
            if d not in dois:
                dois.append(d)
                added = True
        for g in src_dict.get("github_repos") or []:
            if g not in github_repos:
                github_repos.append(g)
                added = True
        for h in src_dict.get("huggingface_ids") or []:
            if h not in hf_ids:
                hf_ids.append(h)
                added = True
        for u in src_dict.get("urls") or []:
            if u not in urls:
                urls.append(u)
                added = True
        if added:
            ev_notes.append(why)

    seen_text_sids: list[str] = []
    seen_text_sid_set: set[str] = set()
    for sid, tidx, _loc in row_locations:
        doc = source_docs.get(sid)
        if not doc:
            continue
        if sid not in seen_text_sid_set:
            seen_text_sid_set.add(sid)
            seen_text_sids.append(sid)
        row_key = (tidx, norm_tok)
        # 1. Table cell <xref> and footnote references
        for rid in doc.table_row_xrefs.get(row_key, ()):
            if rid in doc.refs_by_id:
                ref = doc.refs_by_id[rid]
                if ref.get("text") and ref["text"] not in citations:
                    citations.append(ref["text"])
                add_ids(ref, f"table {tidx + 1} row xref {rid}")
            elif rid in doc.footnotes_by_id:
                fn = doc.footnotes_by_id[rid]
                fn_txt = str(fn.get("text") or "").strip()
                if fn_txt and fn_txt not in footnote_texts:
                    footnote_texts.append(fn_txt)
                add_ids(fn, f"table {tidx + 1} footnote {rid}")
                for sub_rid in fn.get("xrefs") or []:
                    if sub_rid in doc.refs_by_id:
                        add_ids(doc.refs_by_id[sub_rid], f"footnote {rid} xref {sub_rid}")

        for fid in doc.table_row_footnotes.get(row_key, ()):
            fn = doc.footnotes_by_id.get(fid)
            if not fn:
                continue
            fn_txt = str(fn.get("text") or "").strip()
            if fn_txt and fn_txt not in footnote_texts:
                footnote_texts.append(fn_txt)
            if name_pat and name_pat.search(fn_txt):
                add_ids(fn, f"table {tidx + 1} footnote {fid}")
                for sub_rid in fn.get("xrefs") or []:
                    if sub_rid in doc.refs_by_id:
                        add_ids(doc.refs_by_id[sub_rid], f"footnote {fid} xref {sub_rid}")

    # 2. Local window ties inside XML paragraphs / text layer around `clean` (once per unique source doc).
    if name_pat:
        clean_lower = clean.lower()
        clean_ascii = clean.isascii()
        for sid in seen_text_sids:
            doc = source_docs[sid]
            for sent, sent_lower, sent_ascii in _doc_sentences_for_source(sid, doc, raw_xml_roots, doc_sentence_cache):
                if clean_ascii and sent_ascii and clean_lower not in sent_lower:
                    continue
                if not name_pat.search(sent):
                    continue
                for m in name_pat.finditer(sent):
                    right = sent[m.end():]
                    # Stop at list separators or prepositions introducing comparators (e.g. "with P2Rank [12]")
                    stop_m = _STOP_SEP_RE.search(right)
                    local_r = right[:stop_m.start()] if stop_m else right
                    for xm in _XREF_TAG_RE.finditer(local_r[:28]):
                        prefix_between = local_r[:xm.start()]
                        if "," in prefix_between and "]" in prefix_between:
                            continue
                        # Do not attribute across arbitrary prose words before an xref
                        if _PROSE_WORDS_RE.search(_XREF_TAG_RE.sub("", prefix_between)):
                            continue
                        xid = xm.group(1).strip()
                        if xid in doc.refs_by_id:
                            ref = doc.refs_by_id[xid]
                            if ref.get("text") and ref["text"] not in citations:
                                citations.append(ref["text"])
                            add_ids(ref, f"text citation {xid} next to {clean!r}")

                    # Immediate parenthetical URL/repo right beside system name: e.g. BERT2OME (https://...)
                    paren_m = _INLINE_PAREN_RE.match(right)
                    if paren_m:
                        add_ids(_extract_identifiers_from_text(paren_m.group(1)), f"inline identifier beside {clean!r}")
                    elif (
                        any(k in sent_lower for k in ("source code", "repository", "weights", "web server", "datasets and codes", "code can be obtained"))
                        and not _COMMA_CAMEL_PAREN_RE.search(sent)
                    ):
                        add_ids(_extract_identifiers_from_text(sent), f"sentence identifier for {clean!r}")

    return {
        "dois": sorted(dois),
        "github_repos": sorted(github_repos),
        "huggingface_ids": sorted(hf_ids),
        "urls": sorted(urls),
        "citations": citations,
        "footnote_texts": footnote_texts,
        "notes": sorted(set(ev_notes)),
    }


def _match_rule_3(
    reported_name: str,
    src_evidence: dict[str, Any],
    store: _StoreGroundIndex,
    prior_candidate_ids: set[str] | None = None,
) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
    """Match paper-tied DOI, GitHub repo, or Hugging Face ID to canonical public models.

    Returns `(verified_matches, failed_name_check_candidates)`.
    """
    matched_ids: dict[str, list[str]] = {}

    for d in src_evidence.get("dois") or []:
        hits = store.models_by_doi.get(d, [])
        if prior_candidate_ids:
            hits = [h for h in hits if h in prior_candidate_ids] or hits
        if len(hits) == 1:
            matched_ids.setdefault(hits[0], []).append(f"doi:{d}")

    for g in src_evidence.get("github_repos") or []:
        hits = store.models_by_github.get(g, [])
        if prior_candidate_ids:
            hits = [h for h in hits if h in prior_candidate_ids] or hits
        if len(hits) == 1:
            matched_ids.setdefault(hits[0], []).append(f"github:{g}")

    for h in src_evidence.get("huggingface_ids") or []:
        hits = store.models_by_hf.get(h, [])
        if prior_candidate_ids:
            hits = [h_id for h_id in hits if h_id in prior_candidate_ids] or hits
        if len(hits) == 1:
            matched_ids.setdefault(hits[0], []).append(f"huggingface:{h}")

    if not matched_ids:
        return [], []

    verified: list[tuple[str, str]] = []
    mismatched: list[dict[str, Any]] = []
    for mid, reasons in sorted(matched_ids.items()):
        info = store.models_by_id[mid]
        if _gr._reported_name_matches_parent(reported_name, info.verify_aliases, strict=True):
            verified.append((mid, ", ".join(reasons)))
        else:
            mismatched.append({
                "id": mid,
                "kind": info.kind,
                "name": str(info.record.get("name") or ""),
                "aliases": list(info.verify_aliases),
                "matched_by": "source_identifier",
                "reason": (
                    f"source identifier ({', '.join(reasons)}) points to {mid}, "
                    f"but reported name {reported_name!r} does not pass verifier name/variant rule against its aliases"
                ),
            })
    return verified, mismatched


def _classify_control_role(reported_name: str) -> str | None:
    """Return `'oracle_control'`, `'null_control'`, or None for a system label."""
    if _is_submission_or_prefixed_label(reported_name):
        return None
    clean = _gr._strip_role_and_footnotes_raw(reported_name)
    if not clean:
        return None
    if not NOT_ORACLE_MODEL_RE.search(clean) and ORACLE_CONTROL_RE.search(clean):
        return "oracle_control"
    if "+" in clean or " / " in clean:
        return None
    if re.search(r"\brandom[\s-]+forest\b|\brandom[-_\s]+init\b|\brandom[-_\s]+emb", clean, re.IGNORECASE):
        return None
    if STANDALONE_NULL_CONTROL_RE.match(clean) or PHRASE_NULL_CONTROL_RE.search(clean):
        return "null_control"
    return None


def _has_reimplementation_marker(
    cfg_rec: dict[str, Any],
    reported_name: str,
    src_ev: dict[str, Any],
) -> tuple[bool, str]:
    """Return `(is_reimpl, detail)` when a trailing marker indicates re-implementation or retraining."""
    raw = _gr._norm_ws(reported_name)
    if not raw or not REIMPL_MARKER_RE.search(raw):
        return False, ""
    attrs = cfg_rec.get("attributes") or {}
    texts = [
        str(cfg_rec.get("description") or ""),
        str(attrs.get("provenance_note") or ""),
        str(attrs.get("method_notes") or ""),
        *(str(x) for x in (src_ev.get("footnote_texts") or [])),
    ]
    for txt in texts:
        m = REIMPL_TEXT_RE.search(txt)
        if m:
            return True, m.group(0)
    return False, ""


def _classify_baseline_or_method(
    reported_name: str,
    *,
    fallback_stage: bool = False,
) -> tuple[bool, str, str | None]:
    """Return `(is_baseline_or_method, reason, method_role)` for non-model baselines and controls."""
    clean = _gr._strip_role_and_footnotes_raw(reported_name)
    if not clean or _is_submission_or_prefixed_label(reported_name):
        return False, "", None
    raw_r = _gr._norm_model_raw_tokens(clean)
    r_tok = tuple(t.lower() for t in raw_r)
    if not r_tok:
        return False, "", None

    role = _classify_control_role(reported_name)
    if fallback_stage:
        if role == "oracle_control" or re.search(
            r"\b(?:training-mean\s+control|random\s+mutation\s+floor|random\s+homolog\s+pairing\s+ceiling)\b",
            clean,
            re.IGNORECASE,
        ):
            return True, f"control or reference line ({clean!r})", role
        return False, "", None

    # 1. Ablation marker in the name (e.g. 2OMe-LM-exclude-LM, Model w/o X, Random-Init)
    if ABLATION_RE.search(clean):
        return True, f"ablation variant indicated by name ({clean!r})", role if role == "null_control" else None

    # 2. Standalone or unambiguous control role
    if role == "null_control":
        return True, f"null control baseline ({clean!r})", "null_control"
    if role == "oracle_control" and "+" not in clean:
        return True, f"oracle or ground-truth ceiling control ({clean!r})", "oracle_control"

    # 3. Classical ML / simple feature+head / reference line
    norm_joined = " ".join(r_tok)
    if norm_joined in CLASSICAL_EXACT_NAMES:
        return True, f"classical baseline or reference line ({clean!r})", role

    if "+" in clean:
        parts = [p.strip() for p in clean.split("+") if p.strip()]
        if len(parts) >= 2 and all(CLASSICAL_PART_RE.search(p) for p in parts):
            return True, f"classical feature and baseline architecture combination ({clean!r})", role

    return False, "", None


def _detect_new_model_proposal(
    reported_name: str,
    source_docs: dict[str, _SourceDocInfo],
    src_evidence: dict[str, Any],
) -> dict[str, Any] | None:
    """Detect if the primary paper introduces `reported_name` as a new system and build a proposal."""
    clean = _gr._strip_role_and_footnotes_raw(reported_name)
    if not clean or len(clean) < 3 or _is_submission_or_prefixed_label(reported_name):
        return None
    name_pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(clean)}(?![A-Za-z0-9])")

    for sid, doc in sorted(source_docs.items()):
        if doc is None:
            continue
        introduced = False
        intro_reasons: list[str] = []
        desc_candidates: list[str] = []
        prop_urls: list[str] = list(src_evidence.get("urls") or [])
        prop_githubs: list[str] = list(src_evidence.get("github_repos") or [])
        prop_hfs: list[str] = list(src_evidence.get("huggingface_ids") or [])

        if doc.paper_title and name_pat.search(doc.paper_title):
            introduced = True
            intro_reasons.append("named in paper title")

        # Scan paragraphs & abstract sentences for explicit first-person introduction of `clean`
        texts_to_scan = ([doc.abstract_text] if doc.abstract_text else []) + [p[0] for p in doc.paragraphs]
        for block in texts_to_scan:
            if not block or not name_pat.search(block):
                continue
            sents = re.split(r"(?<=[.!?])\s+", block)
            for s_idx, sent in enumerate(sents):
                if not name_pat.search(sent):
                    continue
                if CITATION_AUTHOR_INTRO_RE.search(sent):
                    continue
                has_intro = bool(INTRO_VERB_RE.search(sent))
                has_own_avail = bool(
                    AVAIL_SECTION_RE.search(sent)
                    and "existing computational methods" not in sent.lower()
                    and "compared" not in sent.lower()
                )
                # Guard: "we propose CLAPE-SMB" or "we propose a novel framework, 2OMe-LM" (avoid "to train X using Y")
                if has_intro:
                    m_iv = INTRO_VERB_RE.search(sent)
                    m_nm = name_pat.search(sent)
                    if m_iv and m_nm and m_nm.start() >= m_iv.start():
                        between = sent[m_iv.end():m_nm.start()]
                        if re.search(r"\b(?:with|than|against|versus|existing)\b", between, re.IGNORECASE):
                            has_intro = False
                if has_intro or has_own_avail:
                    introduced = True
                    intro_reasons.append(
                        "explicit paper introduction phrasing" if has_intro else "paper availability statement names system"
                    )
                    if len(sent) >= 25 and not desc_candidates:
                        desc_candidates.append(sent.strip())
                    ext = _extract_identifiers_from_text(sent)
                    # Check the immediately following availability sentence in the same paragraph if it omits the system name.
                    if s_idx + 1 < len(sents):
                        nxt = sents[s_idx + 1]
                        if AVAIL_SECTION_RE.search(nxt) or any(
                            k in nxt.lower() for k in ("code is available", "source code", "weights are available")
                        ):
                            nxt_ext = _extract_identifiers_from_text(nxt)
                            for k in ("github_repos", "huggingface_ids", "urls"):
                                ext[k].extend(nxt_ext[k])
                    for g in ext["github_repos"]:
                        if g not in prop_githubs:
                            prop_githubs.append(g)
                    for h in ext["huggingface_ids"]:
                        if h not in prop_hfs:
                            prop_hfs.append(h)
                    for u in ext["urls"]:
                        if u not in prop_urls:
                            prop_urls.append(u)
                elif not desc_candidates and re.match(rf"^(?:Here,\s*)?(?:we\s+\w+\s+)?{re.escape(clean)}\b", sent):
                    if not re.search(r"\b(?:et al\.|\(\d{4}\))", sent[:60]):
                        desc_candidates.append(sent.strip())

        if introduced:
            description = desc_candidates[0] if desc_candidates else (
                doc.abstract_text.split(". ")[0].strip() if doc.abstract_text else doc.paper_title
            )
            return {
                "name": clean,
                "description": _gr._norm_ws(description)[:600],
                "citation": {
                    "source_id": sid,
                    "doi": doc.paper_doi,
                    "title": doc.paper_title,
                    "artifact_sha256": doc.artifact_sha256,
                },
                "identifiers": {
                    "dois": sorted(set([doc.paper_doi] if doc.paper_doi else []) | set(src_evidence.get("dois") or [])),
                    "github_repos": sorted(set(prop_githubs)),
                    "huggingface_ids": sorted(set(prop_hfs)),
                    "urls": sorted(set(prop_urls)),
                },
                "signals": sorted(set(intro_reasons)),
            }
    return None


def _call_anthropic_tiebreak(
    *,
    reported_name: str,
    candidates: list[dict[str, Any]],
    source_evidence: dict[str, Any],
    model_id: str,
) -> dict[str, Any]:
    """Call Anthropic Messages API only to recommend among >=2 listed candidates."""
    api_key = os.environ.get("ANTHROPIC_API_KEY") or ""
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is required when calling live model tiebreak.")
    prompt = {
        "task": "Recommend at most one candidate model ID from the provided candidate list. Never invent an ID.",
        "reported_name": reported_name,
        "source_evidence": source_evidence,
        "candidates": [
            {"id": c["id"], "name": c["name"], "aliases": c.get("aliases", [])[:12], "matched_by": c.get("matched_by")}
            for c in candidates
        ],
        "output_schema": {"recommended_candidate_id": "string or null", "rationale": "short string"},
    }
    payload = {
        "model": model_id,
        "max_tokens": 300,
        "temperature": 0,
        "messages": [{"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}],
    }
    req = urllib.request.Request(
        ANTHROPIC_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw_resp = json.loads(resp.read().decode("utf-8"))
    txt = "".join(
        blk.get("text", "") for blk in (raw_resp.get("content") or []) if blk.get("type") == "text"
    ).strip()
    m = re.search(r"\{.*\}", txt, re.DOTALL)
    parsed = json.loads(m.group(0)) if m else {}
    return {
        "recommended_candidate_id": parsed.get("recommended_candidate_id"),
        "rationale": str(parsed.get("rationale") or ""),
        "model": model_id,
        "request_id": str(raw_resp.get("id") or ""),
    }


def _candidate_entry(info: _ModelCandidateInfo, matched_by: str, reason: str) -> dict[str, Any]:
    return {
        "id": str(info.record.get("id") or ""),
        "kind": str(info.record.get("kind") or "model"),
        "name": str(info.record.get("name") or ""),
        "aliases": list(info.verify_aliases),
        "matched_by": matched_by,
        "reason": reason,
    }


def decide_configuration(
    cfg_rec: dict[str, Any],
    store: _StoreGroundIndex,
    *,
    row_locations: list[tuple[str, int, str]] | None = None,
    source_docs: dict[str, _SourceDocInfo] | None = None,
    raw_xml_roots: dict[str, ET.Element] | None = None,
    doc_sentence_cache: dict[str, list[tuple[str, str, bool]]] | None = None,
    allow_model_tiebreak: bool = False,
    model_id: str | None = None,
    model_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute a single deterministic grounding decision for `cfg_rec`."""
    cfg_id = str(cfg_rec.get("id") or "")
    attrs = cfg_rec.get("attributes") or {}
    raw_reported = str(attrs.get("reported_name") or "").strip()
    raw_name = str(cfg_rec.get("name") or "").strip()
    reported_name = raw_reported or raw_name
    cfg_version = str(attrs.get("version") or "").strip() or None

    src_ev = _extract_source_evidence_for_row(
        reported_name,
        row_locations or [],
        source_docs or {},
        raw_xml_roots or {},
        doc_sentence_cache=doc_sentence_cache,
    )

    candidate_map: dict[str, dict[str, Any]] = {}
    evidence_items: list[str] = []

    def add_candidate(entry: dict[str, Any]) -> None:
        cid = entry["id"]
        if cid not in candidate_map:
            candidate_map[cid] = entry

    is_reimpl, reimpl_word = _has_reimplementation_marker(cfg_rec, reported_name, src_ev)
    if is_reimpl:
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="undecided",
            rule="reimplementation_marker_undecided",
            parent_id=None,
            relation=None,
            checkpoint=None,
            version=None,
            candidates=[],
            reason=(
                f"trailing marker on {reported_name!r} denotes a reimplementation/retraining "
                f"({reimpl_word}); refusing to strip marker to ground"
            ),
            evidence=[f"reimplementation_marker: {reimpl_word}"] + src_ev.get("notes", []),
        )

    # Non-model control / ablation / classical baseline classification before name lookup.
    is_bm, bm_reason, bm_role = _classify_baseline_or_method(reported_name, fallback_stage=False)
    if is_bm:
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="baseline_or_method",
            rule="non_model_baseline_or_method",
            parent_id=None,
            relation=None,
            checkpoint=None,
            version=None,
            method_role=bm_role,
            candidates=[],
            reason=bm_reason,
            evidence=[f"baseline_or_method: {bm_reason}"] + evidence_items,
        )

    # Rule 1: reported name equals name or recorded alias of exactly one public model, method, service, or same-study pipeline.
    r1_hits, r1_notes = _match_rule_1(reported_name, store, cfg_rec=cfg_rec)
    evidence_items.extend(r1_notes)
    for mid, alias in r1_hits:
        add_candidate(_candidate_entry(store.models_by_id[mid], "rule_1_exact_name_or_alias", f"exact match to alias {alias!r}"))

    if len(r1_hits) == 1:
        mid, alias = r1_hits[0]
        info = store.models_by_id[mid]
        if _gr._reported_name_matches_parent(reported_name, info.verify_aliases, strict=True):
            # Record checkpoint in Rule 1 only when the reported name itself explicitly matches a checkpoint name.
            r_low = _gr._norm_model_tokens(reported_name)
            matched_cp = None
            for cp_name, _, _, _ in info.checkpoint_entries:
                if r_low == _gr._norm_model_tokens(cp_name):
                    matched_cp = cp_name
                    break
            return _finalize_decision_payload(
                cfg_rec=cfg_rec,
                reported_name=reported_name,
                decision="grounded",
                rule="rule_1_exact_name_or_alias",
                parent_id=mid,
                relation="configuration_of",
                checkpoint=matched_cp,
                version=cfg_version,
                candidates=[],
                reason=f"reported name {reported_name!r} equals public {info.kind} {mid} ({alias!r})",
                evidence=[f"rule_1: {reported_name!r} == {alias!r} on {mid}"] + evidence_items,
            )

    # Rule 2: reported name extends a unique public system name/alias with size or checkpoint tokens matching recorded checkpoints.
    r2_hits, r2_prefix_models = _match_rule_2(reported_name, store, cfg_rec=cfg_rec)
    r2_hit_map = {mid: (alias, cp_name) for mid, alias, cp_name in r2_hits}
    for mid, alias in sorted(r2_prefix_models.items()):
        if mid in r2_hit_map:
            _, cp_name = r2_hit_map[mid]
            add_candidate(
                _candidate_entry(
                    store.models_by_id[mid],
                    "rule_2_name_plus_size_or_checkpoint",
                    f"extends {alias!r} matching recorded checkpoint {cp_name!r}",
                )
            )
        elif r2_hits:
            # Another public system shares the same base name without recorded checkpoints: surface it for ambiguity
            add_candidate(
                _candidate_entry(
                    store.models_by_id[mid],
                    "rule_2_shared_base_model",
                    f"shares base name {alias!r} with checkpoint-matched candidate (checkpoints not recorded)",
                )
            )
    if not r1_hits and len(r2_hits) == 1 and len(r2_prefix_models) == 1:
        mid, alias, cp_name = r2_hits[0]
        info = store.models_by_id[mid]
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="grounded",
            rule="rule_2_name_plus_size_or_checkpoint",
            parent_id=mid,
            relation="configuration_of",
            checkpoint=cp_name,
            version=cfg_version,
            candidates=[],
            reason=f"reported name {reported_name!r} extends {alias!r} with recorded checkpoint {cp_name!r}",
            evidence=[f"rule_2: {reported_name!r} extends {alias!r} -> checkpoint {cp_name!r} on {mid}"] + evidence_items,
        )

    # Rule 3: source layer / citations tie the row to an identifier recorded on exactly one public system.
    prior_ids = {m[0] for m in r1_hits} | set(r2_prefix_models.keys())
    r3_hits, r3_mismatch = _match_rule_3(
        reported_name,
        src_ev,
        store,
        prior_candidate_ids=prior_ids if prior_ids else None,
    )
    for entry in r3_mismatch:
        add_candidate(entry)
    for mid, why in r3_hits:
        add_candidate(_candidate_entry(store.models_by_id[mid], "rule_3_source_identifier", f"source identifier match ({why})"))
    if len(r3_hits) == 1 and not r3_mismatch:
        mid, why = r3_hits[0]
        info = store.models_by_id[mid]
        # Disambiguate prior Rule 1/2 collisions or ground identifier-backed match when verifier check passes
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="grounded",
            rule="rule_3_source_identifier",
            parent_id=mid,
            relation="configuration_of",
            checkpoint=None,
            version=cfg_version,
            candidates=[],
            reason=f"paper text/reference identifier ({why}) uniquely identifies public {info.kind} {mid}",
            evidence=[f"rule_3: {why} -> {mid}"] + src_ev.get("notes", []) + evidence_items,
        )

    if _is_generic_architecture_label(reported_name) and not candidate_map:
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="undecided",
            rule="generic_architecture_undecided",
            parent_id=None,
            relation=None,
            checkpoint=None,
            version=None,
            candidates=[],
            reason=f"generic architecture name {reported_name!r} requires a same-study parent or source identifier",
            evidence=evidence_items + src_ev.get("notes", []),
        )

    # Check version/variant/modifier tail conflicts across public systems when Rules 1-3 found no candidates.
    if not candidate_map:
        variant_conflicts = _find_version_variant_conflicts(reported_name, store, cfg_rec=cfg_rec)
        for entry in variant_conflicts:
            add_candidate(entry)

    # Rule 4: multiple candidates or version/variant conflict stays undecided, listing all candidates.
    candidates = sorted(candidate_map.values(), key=lambda c: c["id"])
    if candidates:
        if len(candidates) >= 2:
            why_un = f"{len(candidates)} candidate public systems match {reported_name!r}; refusing to guess"
        else:
            why_un = candidates[0]["reason"]
        recommendation: dict[str, Any] | None = None
        if allow_model_tiebreak and len(candidates) >= 2:
            fn = model_fn or (
                lambda **kw: _call_anthropic_tiebreak(**kw)
            )
            tiebreak_res = fn(
                reported_name=reported_name,
                candidates=candidates,
                source_evidence=src_ev,
                model_id=model_id or DEFAULT_TIEBREAK_MODEL,
            )
            rec_id = tiebreak_res.get("recommended_candidate_id")
            if rec_id in {c["id"] for c in candidates}:
                recommendation = {
                    "candidate_id": rec_id,
                    "rationale": str(tiebreak_res.get("rationale") or ""),
                    "model": str(tiebreak_res.get("model") or model_id or DEFAULT_TIEBREAK_MODEL),
                    "request_id": str(tiebreak_res.get("request_id") or ""),
                }
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="undecided",
            rule="rule_4_ambiguous_or_variant_conflict",
            parent_id=None,
            relation=None,
            checkpoint=None,
            version=None,
            candidates=candidates,
            reason=why_un,
            evidence=evidence_items + src_ev.get("notes", []),
            recommendation=recommendation,
        )

    # Residual leaked/ceiling reference-line baselines that failed Rules 1-4.
    is_bm_fb, bm_fb_reason, bm_fb_role = _classify_baseline_or_method(reported_name, fallback_stage=True)
    if is_bm_fb:
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="baseline_or_method",
            rule="non_model_baseline_or_method",
            parent_id=None,
            relation=None,
            checkpoint=None,
            version=None,
            method_role=bm_fb_role,
            candidates=[],
            reason=bm_fb_reason,
            evidence=[f"baseline_or_method: {bm_fb_reason}"] + evidence_items,
        )

    # Proposal for novel system introduced by the paper itself.
    proposal = _detect_new_model_proposal(reported_name, source_docs or {}, src_ev)
    if proposal is not None:
        return _finalize_decision_payload(
            cfg_rec=cfg_rec,
            reported_name=reported_name,
            decision="new_model",
            rule="paper_introduces_new_model",
            parent_id=None,
            relation=None,
            checkpoint=None,
            version=None,
            candidates=[],
            reason=f"paper introduces {reported_name!r}, which has no public model record in store",
            evidence=[f"new_model: {', '.join(proposal.get('signals') or [])}"] + src_ev.get("notes", []),
            proposal=proposal,
        )

    # Default: undecided.
    default_reason = (
        f"competition or submission label {reported_name!r} without unambiguous public model"
        if _is_submission_or_prefixed_label(reported_name)
        else f"no matching public model record in store for {reported_name!r}"
    )
    return _finalize_decision_payload(
        cfg_rec=cfg_rec,
        reported_name=reported_name,
        decision="undecided",
        rule="default_undecided",
        parent_id=None,
        relation=None,
        checkpoint=None,
        version=None,
        candidates=[],
        reason=default_reason,
        evidence=evidence_items + src_ev.get("notes", []),
    source_identifiers={k: v for k, v in src_ev.items() if k not in {"notes", "footnote_texts"} and v},
    )


def _finalize_decision_payload(
    *,
    cfg_rec: dict[str, Any],
    reported_name: str,
    decision: str,
    rule: str,
    parent_id: str | None,
    relation: str | None,
    checkpoint: str | None,
    version: str | None,
    candidates: list[dict[str, Any]],
    reason: str,
    evidence: list[str],
    method_role: str | None = None,
    proposal: dict[str, Any] | None = None,
    recommendation: dict[str, Any] | None = None,
    source_identifiers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble deterministic content-hashed decision record."""
    cfg_id = str(cfg_rec.get("id") or "")
    attrs = cfg_rec.get("attributes") or {}
    core = {
        "schema_version": "1",
        "grounder_version": GROUNDER_VERSION,
        "configuration_id": cfg_id,
        "configuration_name": str(cfg_rec.get("name") or ""),
        "reported_name": reported_name,
        "source_ids": sorted(str(s) for s in (cfg_rec.get("source_ids") or [])),
        "decision": decision,
        "rule": rule,
        "parent_id": parent_id,
        "relation": relation,
        "checkpoint": checkpoint,
        "version": version or (str(attrs.get("version") or "").strip() or None),
        "method_role": method_role,
        "reason": reason,
        "candidates": sorted(candidates, key=lambda c: c["id"]),
        "proposal": proposal,
        "recommendation": recommendation,
        "evidence": sorted(set(str(e) for e in evidence if e)),
    }
    if source_identifiers:
        core["source_identifiers"] = source_identifiers
    decision_hash = _sha256_text(_canonical_json(core))
    return {"decision_id": decision_hash, **core}


def _write_idempotent_decision(
    decision_payload: dict[str, Any],
    resolved_decision_dir: Path,
    root: Path,
    *,
    date_str: str,
    decided_at: str,
) -> tuple[dict[str, Any], str]:
    """Persist content-addressed decision file only when semantic content changed."""
    d_hash = decision_payload["decision_id"]
    d_path = resolved_decision_dir / DECISION_VERSION_DIR / f"{d_hash}.json"
    d_path.parent.mkdir(parents=True, exist_ok=True)
    to_write = {**decision_payload, "date": date_str, "decided_at": decided_at}
    if d_path.is_file():
        try:
            existing = json.loads(d_path.read_text(encoding="utf-8"))
            existing_core = {k: v for k, v in existing.items() if k not in {"date", "decided_at"}}
            if existing_core == decision_payload:
                rel = _decision_rel_str(d_path, root)
                return existing, rel
        except (OSError, json.JSONDecodeError):
            pass
    d_path.write_text(json.dumps(to_write, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return to_write, _decision_rel_str(d_path, root)


def _decision_rel_str(d_path: Path, root: Path) -> str:
    try:
        return d_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return d_path.as_posix()


def apply_grounding_decisions(
    decisions: list[dict[str, Any]],
    *,
    root: Path,
    batch_name: str,
    promoted_batch_file: Path | None = None,
    check_shapes: bool = False,
    records_cmd: list[str] | None = None,
    date_str: str | None = None,
) -> list[str]:
    """Apply `grounded` decisions to configurations in `<root>` via `npm run records -- change`."""
    configs_path = root / "data/entities/configurations.jsonl"
    if not configs_path.is_file():
        raise FileNotFoundError(f"Store configurations file not found: {configs_path}")

    raw_by_id: dict[str, tuple[str, dict[str, Any]]] = {}
    for line in configs_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        raw_by_id[str(rec["id"])] = (line, rec)

    applied_ids: list[str] = []
    batch_updates: dict[str, dict[str, Any]] = {}
    today = date_str or dt.datetime.now(dt.timezone.utc).date().isoformat()

    for dec in decisions:
        if dec.get("decision") != "grounded":
            continue
        cid = str(dec.get("configuration_id") or "")
        parent_id = str(dec.get("parent_id") or "")
        relation = str(dec.get("relation") or "configuration_of")
        decision_rel = str(dec.get("decision_file") or "")
        if not cid or not parent_id or not decision_rel:
            continue
        if cid not in raw_by_id:
            raise KeyError(
                f"Grounded configuration {cid} is not in {configs_path}; run 'records add' before 'kb/ground.py --apply'"
            )
        raw_line, stored = raw_by_id[cid]
        existing_links = stored.get("links") or []
        target_link = {"relation": relation, "target_id": parent_id}
        existing_parents = [lnk for lnk in existing_links if lnk.get("relation") in _gr.PARENT_RELATIONS]
        if existing_parents:
            if existing_parents[0] == target_link:
                batch_updates[cid] = stored
                continue
            raise ValueError(
                f"Refusing to overwrite existing parent link on {cid}: {existing_parents[0]} != {target_link}"
            )

        next_rec = json.loads(raw_line)
        next_rec["links"] = [*next_rec.get("links", []), target_link]
        next_attrs = next_rec.setdefault("attributes", {})
        if dec.get("checkpoint") and not next_attrs.get("checkpoint"):
            next_attrs["checkpoint"] = str(dec["checkpoint"])
        if dec.get("version") and not next_attrs.get("version"):
            next_attrs["version"] = str(dec["version"])
        next_attrs["parent_identity_review"] = {
            "rule": dec.get("rule"),
            "decision_id": dec.get("decision_id"),
            "receipt": decision_rel,
            "parent_id": parent_id,
        }
        if not next_attrs.get("review"):
            dec_at = str(dec.get("decided_at") or f"{today}T00:00:00Z")
            review_obj: dict[str, Any] = {
                "method": [GROUND_REVIEW_METHOD],
                "reviewer": [GROUND_REVIEW_AGENT],
                "reviewed_at": dec_at,
                "receipt": decision_rel,
                "method_note": f"{GROUNDER_VERSION}; {dec.get('rule')}",
            }
            next_attrs["review"] = review_obj

        next_line = json.dumps(next_rec, ensure_ascii=False, separators=(",", ":"))
        change_row = {
            "id": cid,
            "base_sha256": _sha256_text(raw_line),
            "sha256": _sha256_text(next_line),
            "record": next_rec,
        }
        d_path = Path(decision_rel) if Path(decision_rel).is_absolute() else (root / decision_rel)
        changes_file = d_path.with_suffix(".changes.jsonl")
        changes_file.write_text(json.dumps(change_row, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            cmd = list(records_cmd) if records_cmd is not None else ["npm", "run", "-s", "records", "--"]
            cmd.extend(["change", decision_rel, batch_name, "--changes", str(changes_file)])
            if root != Path("."):
                cmd.extend(["--root", str(root)])
            if check_shapes:
                cmd.append("--shapes")
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.stdout:
                sys.stderr.write(proc.stdout)
            if proc.stderr:
                sys.stderr.write(proc.stderr)
            if proc.returncode != 0:
                raise subprocess.CalledProcessError(
                    proc.returncode, cmd, output=proc.stdout, stderr=proc.stderr
                )
            applied_ids.append(cid)
            batch_updates[cid] = next_rec
            # Update cached line for subsequent decisions in the same file
            raw_by_id[cid] = (next_line, next_rec)
        finally:
            changes_file.unlink(missing_ok=True)

    # Keep promoted batch.jsonl aligned with store edits so kb/verify.py sees updated parent links.
    if promoted_batch_file is not None and promoted_batch_file.is_file() and batch_updates:
        orig_lines = promoted_batch_file.read_text(encoding="utf-8").splitlines()
        new_lines: list[str] = []
        changed_batch = False
        for line in orig_lines:
            if not line.strip():
                continue
            rec = json.loads(line)
            rid = str(rec.get("id") or "")
            if rid in batch_updates:
                updated_str = json.dumps(batch_updates[rid], ensure_ascii=False, separators=(",", ":"))
                if updated_str != line:
                    changed_batch = True
                new_lines.append(updated_str)
            else:
                new_lines.append(line)
        if changed_batch:
            promoted_batch_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    return applied_ids


def _collect_batch_configurations(
    batch_records: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
    cand_by_id: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[tuple[str, int, str]]]]:
    """Collect every promoted configuration record and its table row locations."""
    batch_by_id = {str(r["id"]): r for r in batch_records if r.get("id")}
    merged = {**records_by_id, **batch_by_id}

    cfg_ids: list[str] = []
    seen_cfg: set[str] = set()
    for r in batch_records:
        if r.get("kind") == "configuration":
            cid = str(r["id"])
            if cid not in seen_cfg:
                seen_cfg.add(cid)
                cfg_ids.append(cid)
        elif r.get("kind") == "evaluation":
            for lnk in r.get("links") or []:
                if lnk.get("relation") == "system":
                    tid = str(lnk.get("target_id") or "")
                    trec = merged.get(tid)
                    if trec and trec.get("kind") == "configuration" and tid not in seen_cfg:
                        seen_cfg.add(tid)
                        cfg_ids.append(tid)

    # Map each configuration ID to `(source_id, table_index, source_locator)` from results through evaluations.
    eval_sys: dict[str, str] = {}
    for rid, rec in merged.items():
        if rec.get("kind") == "evaluation":
            for lnk in rec.get("links") or []:
                if lnk.get("relation") == "system":
                    eval_sys[rid] = str(lnk.get("target_id") or "")

    row_locs: dict[str, list[tuple[str, int, str]]] = {}
    for res in batch_records:
        if res.get("kind") != "result":
            continue
        rattrs = res.get("attributes") or {}
        ev_id = next(
            (str(lnk.get("target_id") or "") for lnk in (res.get("links") or []) if lnk.get("relation") == "evaluation"),
            "",
        )
        cid = eval_sys.get(ev_id, "")
        if not cid:
            continue
        cand = cand_by_id.get(str(rattrs.get("candidate_id") or "")) or {}
        sid = str(cand.get("source_id") or ((res.get("source_ids") or [""])[0]))
        tidx = int(cand.get("table_index", 0))
        loc = str(rattrs.get("source_locator") or cand.get("source_locator") or "")
        entry = (sid, tidx, loc)
        row_locs.setdefault(cid, [])
        if entry not in row_locs[cid]:
            row_locs[cid].append(entry)

    configs = [merged[cid] for cid in sorted(cfg_ids) if cid in merged]
    return configs, row_locs


def load_batch_source_context(
    ingest_dir: Path,
    batch_records: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
    root: Path,
    *,
    ingest_receipt: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[tuple[str, int, str]]], dict[str, _SourceDocInfo], dict[str, ET.Element]]:
    """Load source documents, parsed XML trees, and per-configuration table row locations."""
    receipt = (
        ingest_receipt
        if ingest_receipt is not None
        else json.loads((ingest_dir / "ingest.json").read_text(encoding="utf-8"))
    )
    cand_rows = [
        json.loads(line)
        for line in (ingest_dir / "candidates.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cand_by_id = {str(c.get("candidate_id") or ""): c for c in cand_rows if c.get("candidate_id")}

    source_docs: dict[str, _SourceDocInfo] = {}
    raw_xml_roots: dict[str, ET.Element] = {}
    for sinfo in receipt.get("sources") or []:
        sid = str(sinfo.get("source_id") or "")
        if not sid:
            continue
        srec = records_by_id.get(sid) or {
            "id": sid,
            "kind": "source",
            "attributes": {
                "artifact_sha256": sinfo.get("artifact_sha256"),
                "media_type": sinfo.get("media_type"),
                "doi": sinfo.get("doi"),
            },
        }
        doc = _load_source_doc_info(srec, sid, root)
        if doc is not None:
            source_docs[sid] = doc
            raw_b = verify.resolve_archive_object(root, doc.artifact_sha256)
            if raw_b is not None and (
                "xml" in doc.media_type.lower() or raw_b.lstrip().startswith((b"<article", b"<?xml"))
            ):
                try:
                    raw_xml_roots[sid] = ET.fromstring(raw_b.decode("utf-8", errors="replace"))
                except ET.ParseError:
                    pass

    configs, row_locs = _collect_batch_configurations(batch_records, records_by_id, cand_by_id)
    return configs, row_locs, source_docs, raw_xml_roots


def ground_batch(
    ingest_dir: Path,
    promoted: Path,
    *,
    root: Path = Path("."),
    decision_dir: Path | None = None,
    out_dir: Path | None = None,
    apply: bool = False,
    check_shapes: bool = False,
    batch_name: str | None = None,
    date_str: str | None = None,
    model_id: str | None = None,
    allow_model_tiebreak: bool = False,
    model_fn: Callable[..., dict[str, Any]] | None = None,
    records_cmd: list[str] | None = None,
) -> dict[str, Any]:
    """Run rule-based grounding across promoted configurations for one ingested batch."""
    ingest_receipt = json.loads((ingest_dir / "ingest.json").read_text(encoding="utf-8"))
    batch_file = promoted if promoted.is_file() else (promoted / "batch.jsonl")
    batch_dir = batch_file.parent
    batch_records = [
        json.loads(line)
        for line in batch_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    records_by_id = verify.load_store_records(root)
    for rec in batch_records:
        # Never hide pre-existing store sources/models; overlay only non-model promoted records or missing IDs
        records_by_id.setdefault(str(rec["id"]), rec)
    store = build_store_index(records_by_id)

    configs, row_locs, source_docs, raw_xml_roots = load_batch_source_context(
        ingest_dir,
        batch_records,
        records_by_id,
        root,
        ingest_receipt=ingest_receipt,
    )
    resolved_decision_dir = decision_dir if decision_dir is not None else (root / DECISION_STORE_REL)
    resolved_decision_dir.mkdir(parents=True, exist_ok=True)
    today = date_str or dt.datetime.now(dt.timezone.utc).date().isoformat()
    decided_at = f"{today}T00:00:00Z" if date_str else dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    decisions_out: list[dict[str, Any]] = []
    counts_by_decision = {"grounded": 0, "new_model": 0, "baseline_or_method": 0, "undecided": 0}
    counts_by_rule: dict[str, int] = {}

    doc_sentence_cache: dict[str, list[tuple[str, str, bool]]] = {}
    for cfg in configs:
        cid = str(cfg["id"])
        raw_dec = decide_configuration(
            cfg,
            store,
            row_locations=row_locs.get(cid, []),
            source_docs=source_docs,
            raw_xml_roots=raw_xml_roots,
            doc_sentence_cache=doc_sentence_cache,
            allow_model_tiebreak=allow_model_tiebreak,
            model_id=model_id,
            model_fn=model_fn,
        )
        stored_dec, rel_path = _write_idempotent_decision(
            raw_dec,
            resolved_decision_dir,
            root,
            date_str=today,
            decided_at=decided_at,
        )
        entry = {**stored_dec, "decision_file": rel_path}
        decisions_out.append(entry)
        d_kind = str(entry["decision"])
        counts_by_decision[d_kind] = counts_by_decision.get(d_kind, 0) + 1
        r_kind = str(entry["rule"])
        counts_by_rule[r_kind] = counts_by_rule.get(r_kind, 0) + 1

    applied_ids: list[str] = []
    if apply:
        b_name = batch_name or batch_dir.name or "grounding-apply"
        applied_ids = apply_grounding_decisions(
            decisions_out,
            root=root,
            batch_name=b_name,
            promoted_batch_file=batch_file,
            check_shapes=check_shapes,
            records_cmd=records_cmd,
            date_str=today,
        )

    summary = {
        "schema_version": "1",
        "grounder_version": GROUNDER_VERSION,
        "study_key": ingest_receipt.get("study_key") or "",
        "ingest_output_sha256": ingest_receipt.get("output_sha256") or "",
        "batch_sha256": _sha256_text(batch_file.read_text(encoding="utf-8")),
        "date": today,
        "counts": counts_by_decision,
        "counts_by_rule": counts_by_rule,
        "applied_ids": applied_ids,
        "decisions": decisions_out,
    }
    target_out = out_dir if out_dir is not None else batch_dir
    target_out.mkdir(parents=True, exist_ok=True)
    summary_path = target_out / "ground.json"
    summary_core = {k: v for k, v in summary.items() if k != "date"}
    if summary_path.is_file():
        try:
            old = json.loads(summary_path.read_text(encoding="utf-8"))
            if {k: v for k, v in old.items() if k != "date"} == summary_core:
                return old
        except (OSError, json.JSONDecodeError):
            pass
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def find_store_unparented_configurations(records_by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Return all active store configurations matching the unparented-configurations audit criteria."""
    active_evals_with_obs = {
        str(lnk.get("target_id") or "")
        for rec in records_by_id.values()
        if rec.get("kind") == "result" and rec.get("status") not in {"excluded", "superseded", "disputed"}
        for lnk in (rec.get("links") or [])
        if lnk.get("relation") == "evaluation"
    }
    cfg_with_obs = {
        str(lnk.get("target_id") or "")
        for rec in records_by_id.values()
        if rec.get("kind") == "evaluation"
        and rec.get("id") in active_evals_with_obs
        and rec.get("status") not in {"excluded", "superseded"}
        for lnk in (rec.get("links") or [])
        if str(lnk.get("target_id") or "") in records_by_id
        and records_by_id[str(lnk.get("target_id") or "")].get("kind") == "configuration"
    }
    out: list[dict[str, Any]] = []
    for cid in sorted(cfg_with_obs):
        rec = records_by_id[cid]
        if rec.get("status") in {"excluded", "superseded"}:
            continue
        rels = {lnk.get("relation") for lnk in (rec.get("links") or []) if isinstance(lnk, dict)}
        if rels & {"configuration_of", "variant_of", "family"}:
            continue
        if (rec.get("attributes") or {}).get("combination_rule"):
            continue
        out.append(rec)
    return out


def ground_store_unparented(
    *,
    root: Path = Path("."),
    decision_dir: Path | None = None,
    out_path: Path | None = None,
    date_str: str | None = None,
    write_decisions: bool = False,
) -> dict[str, Any]:
    """Compute decisions (without applying anything) across active unparented store configurations."""
    records_by_id = verify.load_store_records(root)
    store = build_store_index(records_by_id)
    unparented = find_store_unparented_configurations(records_by_id)

    # Load source docs lazily for configurations whose sources are present in local archive
    doc_cache: dict[str, _SourceDocInfo | None] = {}
    xml_cache: dict[str, ET.Element] = {}
    doc_sentence_cache: dict[str, list[tuple[str, str, bool]]] = {}
    resolved_dir = decision_dir if decision_dir is not None else (root / DECISION_STORE_REL)
    today = date_str or dt.datetime.now(dt.timezone.utc).date().isoformat()
    decided_at = f"{today}T00:00:00Z" if date_str else dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    decisions_out: list[dict[str, Any]] = []
    counts_by_decision = {"grounded": 0, "new_model": 0, "baseline_or_method": 0, "undecided": 0}
    counts_by_rule: dict[str, int] = {}

    for cfg in unparented:
        sids = [str(s) for s in (cfg.get("source_ids") or [])]
        local_docs: dict[str, _SourceDocInfo] = {}
        local_xmls: dict[str, ET.Element] = {}
        locs: list[tuple[str, int, str]] = []
        loc_str = str((cfg.get("attributes") or {}).get("source_locator") or "")
        for sid in sids:
            if sid not in doc_cache:
                doc_cache[sid] = _load_source_doc_info(records_by_id.get(sid), sid, root)
                d_obj = doc_cache[sid]
                if d_obj is not None:
                    raw_b = verify.resolve_archive_object(root, d_obj.artifact_sha256)
                    if raw_b is not None and (
                        "xml" in d_obj.media_type.lower() or raw_b.lstrip().startswith((b"<article", b"<?xml"))
                    ):
                        try:
                            xml_cache[sid] = ET.fromstring(raw_b.decode("utf-8", errors="replace"))
                        except ET.ParseError:
                            pass
            if doc_cache.get(sid) is not None:
                local_docs[sid] = doc_cache[sid]  # type: ignore[assignment]
            if sid in xml_cache:
                local_xmls[sid] = xml_cache[sid]
            m_t = re.search(r"Table\s+(\d+)", loc_str, re.IGNORECASE)
            tidx = int(m_t.group(1)) - 1 if m_t else 0
            locs.append((sid, tidx, loc_str))

        raw_dec = decide_configuration(
            cfg,
            store,
            row_locations=locs,
            source_docs=local_docs,
            raw_xml_roots=local_xmls,
            doc_sentence_cache=doc_sentence_cache,
        )
        if write_decisions:
            stored_dec, rel_path = _write_idempotent_decision(
                raw_dec, resolved_dir, root, date_str=today, decided_at=decided_at
            )
            entry = {**stored_dec, "decision_file": rel_path}
        else:
            entry = raw_dec
        decisions_out.append(entry)
        d_kind = str(entry["decision"])
        counts_by_decision[d_kind] = counts_by_decision.get(d_kind, 0) + 1
        r_kind = str(entry["rule"])
        counts_by_rule[r_kind] = counts_by_rule.get(r_kind, 0) + 1

    summary = {
        "schema_version": "1",
        "grounder_version": GROUNDER_VERSION,
        "mode": "store-unparented",
        "total_unparented": len(unparented),
        "date": today,
        "counts": counts_by_decision,
        "counts_by_rule": counts_by_rule,
        "decisions": decisions_out,
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Rule-based grounding for promoted or unparented configurations.")
    p.add_argument("ingest_dir", type=Path, nargs="?", help="Directory holding ingest.json and candidates.jsonl")
    p.add_argument("promoted", type=Path, nargs="?", help="Promoted batch directory (holding batch.jsonl) or path to batch.jsonl")
    p.add_argument("--store-unparented", action="store_true", help="Evaluate decisions (without applying) across active unparented store configurations")
    p.add_argument("--write-decisions", action="store_true", help="Write decision JSON files when running with --store-unparented")
    p.add_argument("--root", type=Path, default=Path("."), help="Store root directory (default: .)")
    p.add_argument("--decision-dir", type=Path, default=None, help="Directory for decision JSON files (default: <root>/data/omics/reviews/grounding-decisions)")
    p.add_argument("--out", type=Path, default=None, help="Output directory for ground.json summary (or file path for --store-unparented)")
    p.add_argument("--apply", action="store_true", help="Apply grounded parent links via npm run records -- change")
    p.add_argument("--shapes", action="store_true", help="Pass --shapes to npm run records -- change during --apply")
    p.add_argument("--batch-name", default=None, help="Batch name recorded in provenance when applying changes")
    p.add_argument("--date", default=None, help="Fixed YYYY-MM-DD date stamped on decision receipts")
    p.add_argument("--model", default=None, help="Optional model ID when --allow-model-tiebreak is enabled")
    p.add_argument("--allow-model-tiebreak", action="store_true", help="Consult model reader only to recommend among >=2 rule-listed candidates")
    p.add_argument("--no-model", action="store_true", help="Disable any model reader call (default)")
    p.add_argument("--json", action="store_true", help="Print full summary JSON to stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    use_tiebreak = bool(args.allow_model_tiebreak and not args.no_model)

    if args.store_unparented:
        if args.apply:
            parser.error("--apply cannot be combined with --store-unparented")
        summary = ground_store_unparented(
            root=args.root,
            decision_dir=args.decision_dir,
            out_path=args.out,
            date_str=args.date,
            write_decisions=args.write_decisions,
        )
    else:
        if args.ingest_dir is None or args.promoted is None:
            parser.error("ingest_dir and promoted are required unless --store-unparented is set")
        summary = ground_batch(
            args.ingest_dir,
            args.promoted,
            root=args.root,
            decision_dir=args.decision_dir,
            out_dir=args.out,
            apply=args.apply,
            check_shapes=args.shapes,
            batch_name=args.batch_name,
            date_str=args.date,
            model_id=args.model,
            allow_model_tiebreak=use_tiebreak,
        )

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        c = summary["counts"]
        print(
            f"ground: grounded={c.get('grounded', 0)} new_model={c.get('new_model', 0)} "
            f"baseline_or_method={c.get('baseline_or_method', 0)} undecided={c.get('undecided', 0)} "
            f"applied={len(summary.get('applied_ids', []))}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
