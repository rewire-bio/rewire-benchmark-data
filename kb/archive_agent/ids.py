"""Turn a request line into what it names: a DOI, an arXiv id, a PMC id, an ACL Anthology id, a PMLR id, or a title.

work_id follows kb/works/build.py work_key, so an upload lands on the same work the archive
already uses: DOI lower-cased, a bioRxiv or medRxiv version suffix dropped, the arXiv DOI prefix
10.48550 turned into arxiv:<id>.
"""
from __future__ import annotations

import re
import unicodedata

PREPRINT_PREFIXES = ("10.1101/", "10.64898/", "10.21203/")

DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
ARXIV = re.compile(r"(?:arxiv[:\s/]*|arxiv\.org/(?:abs|pdf|html)/)(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
BARE_ARXIV = re.compile(r"^(\d{4}\.\d{4,5})(?:v\d+)?$")
ELIFE_VERSION = re.compile(r"^(10\.7554/elife\.\d+)\.\d+$")  # eLife's versions of one article
PMC = re.compile(r"\b(PMC\d{4,})\b", re.I)
# ACL Anthology: 2020.emnlp-main.523, or the older D18-1523; alone on the line or in an anthology address
ACL_ID = r"(\d{4}\.[a-z0-9]+-[a-z0-9]+\.\d+|[A-Z]\d{2}-\d{4})"
ACL = re.compile(rf"^(?:acl:\s*|(?:https?://)?(?:www\.)?aclanthology\.org/){ACL_ID}(?:\.pdf|/)?$|^{ACL_ID}$", re.I)
# PMLR: v119/chen20j, alone on the line, after "pmlr:" or in a proceedings address
PMLR_ID = r"(v\d+)/([a-z][a-z0-9-]*\d\d[a-z]{0,2})"
PMLR = re.compile(rf"^(?:pmlr:\s*|(?:https?://)?proceedings\.mlr\.press/)?{PMLR_ID}(?:\.html|\.pdf|/\2\.pdf|/)?$", re.I)


def clean_doi(doi: str) -> str:
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", doi.strip(), flags=re.I)
    doi = doi.rstrip(".,;:)]}'\"").lower()
    doi = re.sub(r"\.full(\.pdf)?$", "", doi)
    return doi


def work_id_for_doi(doi: str) -> str:
    doi = clean_doi(doi)
    m = re.match(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", doi)
    if m:
        return f"arxiv:{m.group(1)}"
    if doi.startswith(PREPRINT_PREFIXES):
        doi = re.sub(r"/?v\d+$", "", doi)
    return "doi:" + ELIFE_VERSION.sub(r"\1", doi)


def parse_request(line: str) -> dict:
    """{'kind': 'doi'|'arxiv'|'pmc'|'acl'|'pmlr'|'title', 'value': ..., 'work_id': ...|None}."""
    text = line.strip()
    m = ACL.match(text)
    if m:
        found = m.group(1) or m.group(2)
        found = found.upper() if "-" in found and "." not in found else found.lower()
        return {"kind": "acl", "value": found, "work_id": f"acl:{found}"}
    m = PMLR.match(text)
    if m:
        found = f"{m.group(1)}/{m.group(2)}".lower()
        return {"kind": "pmlr", "value": found, "work_id": f"pmlr:{found}"}
    m = ARXIV.search(text) or BARE_ARXIV.match(text)
    if m:
        return {"kind": "arxiv", "value": m.group(1), "work_id": f"arxiv:{m.group(1)}"}
    m = DOI.search(text)
    if m:
        wid = work_id_for_doi(m.group(1))
        if wid.startswith("arxiv:"):
            return {"kind": "arxiv", "value": wid[6:], "work_id": wid}
        return {"kind": "doi", "value": wid[4:], "work_id": wid}
    m = PMC.search(text)
    if m:
        pmc = m.group(1).upper()
        return {"kind": "pmc", "value": pmc, "work_id": f"pmc:{pmc}"}
    return {"kind": "title", "value": text, "work_id": None}


def norm_title(title: str) -> str:
    t = re.sub(r"[\u2010-\u2015\u2212\u00a0]", " ", title or "")  # dashes would vanish in the ASCII fold
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"<[^>]+>", " ", t)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def spelling(token: str) -> str:
    """One spelling for British and American variants: modelling/modeling, optimise/optimize, tumour/tumor."""
    token = re.sub(r"([bcdfgklmnprstvz])\1(ing|ed|er)$", r"\1\2", token)
    token = re.sub(r"isation(s?)$", r"ization\1", token)
    token = re.sub(r"is(e|es|ed|ing)$", r"iz\1", token) if len(token) > 5 else token
    return re.sub(r"our(s?)$", r"or\1", token) if len(token) > 4 else token


def title_similarity(a: str, b: str) -> float:
    """Token Jaccard on normalised titles, 0 to 1."""
    x, y = {spelling(t) for t in norm_title(a).split()}, {spelling(t) for t in norm_title(b).split()}
    if not x or not y:
        return 0.0
    return len(x & y) / len(x | y)
