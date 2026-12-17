"""Find which paper a request names, by code, with a model only to break ties.

A DOI, arXiv id or PMC id is looked up for its metadata. A title is searched in Crossref, OpenAlex,
Europe PMC and arXiv. Hits with the same normalised title are one paper (a preprint and its journal
version often are) and are merged. The best hit is taken when it clearly wins; otherwise the model is
shown the close candidates and picks one or none.
"""
from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET

from . import net
from .llm import ModelUnavailable, SpendCapReached
from .ids import norm_title, parse_request, title_similarity, work_id_for_doi

ACCEPT, MARGIN, FLOOR = 0.90, 0.10, 0.60
Q = urllib.parse.quote


def _year(v) -> int | None:
    m = re.search(r"(19|20)\d\d", str(v or ""))
    return int(m.group(0)) if m else None


def pmc_id(value) -> str | None:
    """'PMC123' from 'PMC123', '123' or 'https://www.ncbi.nlm.nih.gov/pmc/articles/123'."""
    m = re.search(r"(?:PMC)?(\d+)/?$", str(value or "").strip(), re.I)
    return f"PMC{m.group(1)}" if m else None


def _surname(name: str | None) -> str:
    parts = (name or "").split()
    return parts[-1] if parts else ""


def crossref_search(title: str, get_json=net.get_json) -> list[dict]:
    data = get_json(f"https://api.crossref.org/works?rows=5&query.bibliographic={Q(title)}") or {}
    out = []
    for it in (data.get("message") or {}).get("items", []):
        t = " ".join(it.get("title") or [])
        if t and it.get("DOI"):
            date = (it.get("issued") or {}).get("date-parts") or [[None]]
            out.append({"title": t, "doi": it["DOI"].lower(), "year": date[0][0],
                        "authors": [a.get("family", "") for a in it.get("author", [])][:5],
                        "venue": " ".join(it.get("container-title") or []) or it.get("publisher"), "via": "crossref"})
    return out


def openalex_search(title: str, get_json=net.get_json) -> list[dict]:
    data = get_json(f"https://api.openalex.org/works?per-page=5&search={Q(title)}") or {}
    out = []
    for it in data.get("results", []):
        doi = (it.get("doi") or "").removeprefix("https://doi.org/").lower() or None
        ids = it.get("ids") or {}
        pmcid = pmc_id(ids.get("pmcid"))
        out.append({"title": it.get("title") or "", "doi": doi, "pmcid": pmcid, "year": it.get("publication_year"),
                    "authors": [_surname((a.get("author") or {}).get("display_name")) for a in it.get("authorships", [])][:5],
                    "venue": ((it.get("primary_location") or {}).get("source") or {}).get("display_name"), "via": "openalex"})
    return out


def europepmc_search(query: str, get_json=net.get_json) -> list[dict]:
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?format=json&pageSize=5&resultType=lite&query="
           + Q(query))
    data = get_json(url) or {}
    out = []
    for it in (data.get("resultList") or {}).get("result", []):
        out.append({"title": it.get("title") or "", "doi": (it.get("doi") or "").lower() or None,
                    "pmcid": pmc_id(it.get("pmcid")), "year": _year(it.get("pubYear")),
                    "authors": [a.strip().split(" ")[0] for a in (it.get("authorString") or "").split(",")][:5],
                    "venue": it.get("journalTitle") or it.get("bookOrReportDetails", {}).get("publisher"),
                    "via": "europepmc"})
    return out


ATOM = "{http://www.w3.org/2005/Atom}"


def arxiv_search(query: str, get=net.get, id_list: str | None = None) -> list[dict]:
    q = f"id_list={Q(id_list)}" if id_list else f"max_results=5&search_query={Q(query)}"
    status, _, body, _ = get(f"https://export.arxiv.org/api/query?{q}",
                             accept="application/atom+xml", delay=3.0)
    if status != 200 or not body:
        return []
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    out = []
    for e in root.findall(f"{ATOM}entry"):
        m = re.search(r"abs/(\d{4}\.\d{4,5})", e.findtext(f"{ATOM}id") or "")
        if not m:
            continue
        doi = e.findtext("{http://arxiv.org/schemas/atom}doi")
        out.append({"title": " ".join((e.findtext(f"{ATOM}title") or "").split()), "arxiv": m.group(1),
                    "doi": doi.lower() if doi else None, "year": _year(e.findtext(f"{ATOM}published")),
                    "authors": [(a.findtext(f"{ATOM}name") or "").split()[-1] for a in e.findall(f"{ATOM}author")][:5],
                    "venue": "arXiv", "via": "arxiv"})
    return out


def work_id(rec: dict) -> str | None:
    if rec.get("doi"):
        wid = work_id_for_doi(rec["doi"])
        if not wid.startswith("arxiv:") or not rec.get("arxiv"):
            return wid
    if rec.get("arxiv"):
        return f"arxiv:{rec['arxiv']}"
    if rec.get("pmcid"):
        return f"pmc:{rec['pmcid']}"
    return None


PREPRINT_DOI = re.compile(r"^10\.(1101|64898|48550|21203|26434|20944|31219|22541)/")
COMPONENT_DOI = re.compile(r"\.s\d{3}$|/supp|\.sup-?\d", re.I)


def doi_rank(doi: str) -> int:
    """Lower is better: a journal DOI, then a preprint DOI. Supplement DOIs are never used."""
    return 1 if PREPRINT_DOI.match(doi) else 0


def merge(hits: list[dict]) -> list[dict]:
    """One record per normalised title, ids and sources pooled. A journal DOI beats a preprint DOI."""
    by_title: dict[str, dict] = {}
    for h in hits:
        key = norm_title(h.get("title", ""))
        if not key:
            continue
        rec = by_title.setdefault(key, {"title": h["title"], "via": [], "authors": h.get("authors") or [],
                                        "year": h.get("year"), "venue": h.get("venue")})
        rec["via"].append(h["via"])
        for k in ("pmcid", "arxiv"):
            if h.get(k) and not rec.get(k):
                rec[k] = h[k]
        d = h.get("doi")
        if d and COMPONENT_DOI.search(d):
            d = None
        if d and (not rec.get("doi") or doi_rank(d) < doi_rank(rec["doi"])):
            rec["doi"] = d
        if d and d.startswith("10.48550/arxiv.") and not rec.get("arxiv"):
            rec["arxiv"] = d.split("arxiv.", 1)[1]
    for rec in by_title.values():
        rec["work_id"] = work_id(rec)
    return [r for r in by_title.values() if r["work_id"]]


TIE_SYSTEM = ("You match a requested paper title to bibliographic records. Reply with one JSON object: "
              '{"choice": <index of the matching record, or null if none is the same paper>, "why": "<short>"}. '
              "A preprint and its journal version of the same paper count as the same paper; a different paper "
              "with a similar title does not.")


def choose(request: str, recs: list[dict], llm=None) -> tuple[dict | None, str]:
    """(record, how it was chosen). how: exact, best, model, none."""
    scored = sorted(((title_similarity(request, r["title"]), i, r) for i, r in enumerate(recs)), key=lambda t: (-t[0], t[1]))
    if not scored or scored[0][0] < FLOOR:
        return None, "none: no hit close to the title"
    best = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0.0
    if best[0] >= ACCEPT and best[0] - runner >= MARGIN:
        return best[2], f"title match {best[0]:.2f}"
    close = [s[2] for s in scored if s[0] >= FLOOR][:5]
    if llm is not None and llm.available:
        lines = [f"[{i}] {r['title']} | {', '.join(a for a in r.get('authors') or [] if a)} | {r.get('year')} | {r.get('venue')} | {r['work_id']}"
                 for i, r in enumerate(close)]
        try:
            answer = llm.ask_json(TIE_SYSTEM, f"Requested: {request}\n\nRecords:\n" + "\n".join(lines))
        except (ModelUnavailable, SpendCapReached) as exc:
            answer = None
            why = str(exc)
        if answer is None:
            if best[0] >= ACCEPT:
                return best[2], f"title match {best[0]:.2f}, runner-up {runner:.2f}, model not used ({why})"[:300]
            return None, f"none: best title match {best[0]:.2f}, model not used ({why})"[:300]
        c = answer.get("choice")
        if isinstance(c, int) and 0 <= c < len(close):
            return close[c], f"model: {answer.get('why', '')}"[:300]
        return None, f"none: model found no match ({answer.get('why', '')})"[:300]
    if best[0] >= ACCEPT:
        return best[2], f"title match {best[0]:.2f}, runner-up {runner:.2f}, no model"
    return None, f"none: best title match {best[0]:.2f} and no model to decide"


def lookup_ids(req: dict, get_json=net.get_json, get=net.get) -> dict:
    """Metadata for a request that names an id. Always returns a record with the work_id."""
    rec = {"title": "", "work_id": req["work_id"], "via": ["request"]}
    if req["kind"] == "doi":
        rec["doi"] = req["value"]
        hits = europepmc_search(f'DOI:"{req["value"]}"', get_json)
    elif req["kind"] == "pmc":
        rec["pmcid"] = req["value"]
        hits = europepmc_search(f"PMCID:{req['value']}", get_json)
    else:
        rec["arxiv"] = req["value"]
        hits = europepmc_search(f'DOI:"10.48550/arxiv.{req["value"]}"', get_json)
    for h in [h for h in hits if not COMPONENT_DOI.search(h.get("doi") or "")][:1]:
        rec["title"] = h.get("title") or rec["title"]
        rec["year"] = h.get("year")
        for k in ("doi", "pmcid"):
            if h.get(k) and not rec.get(k):
                rec[k] = pmc_id(h[k]) if k == "pmcid" else h[k]
    if not rec["title"] and rec.get("doi"):
        data = get_json(f"https://api.crossref.org/works/{Q(rec['doi'], safe='/')}") or {}
        msg = data.get("message") or {}
        rec["title"] = " ".join(msg.get("title") or [])
    if not rec["title"] and rec.get("arxiv"):
        hits = arxiv_search("", get, id_list=rec["arxiv"])
        rec["title"] = hits[0]["title"] if hits else ""
    return rec


def resolve(line: str, llm=None, get_json=net.get_json, get=net.get) -> tuple[dict | None, str]:
    req = parse_request(line)
    if req["kind"] != "title":
        return lookup_ids(req, get_json, get), f"id given ({req['kind']})"
    title = req["value"]
    hits = crossref_search(title, get_json) + openalex_search(title, get_json)
    hits += europepmc_search(f'TITLE:"{title}"', get_json)
    hits += arxiv_search(f'ti:"{title}"', get)
    return choose(title, merge(hits), llm)
