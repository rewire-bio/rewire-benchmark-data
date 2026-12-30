"""Find which paper a request names, by code, with a model only to break ties.

A DOI, arXiv id or PMC id is looked up for its metadata. A title is searched in Crossref, OpenAlex,
Europe PMC and arXiv. Hits with the same normalised title are one paper (a preprint and its journal
version often are) and are merged. The best hit is taken when it clearly wins; otherwise the model is
shown the close candidates and picks one or none.
"""
from __future__ import annotations

import html
import re
import urllib.parse
import xml.etree.ElementTree as ET

from . import net, sources
from .llm import ModelUnavailable, SpendCapReached
from .ids import clean_doi, norm_title, parse_request, title_similarity, work_id_for_doi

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
                        "date": "-".join(f"{x:02d}" for x in date[0] if isinstance(x, int)) or None,
                        "authors": [a.get("family", "") for a in it.get("author", [])][:5],
                        "venue": " ".join(it.get("container-title") or []) or it.get("publisher"),
                        "type": it.get("subtype") or it.get("type"), "via": "crossref"})
    return out


def openalex_search(title: str, get_json=net.get_json, filters: str = "") -> list[dict]:
    """OpenAlex works for a title; `filters` (e.g. raw_author_name.search:Pratapa,publication_year:2020)
    narrows the search, and with no title lists the works the filters match."""
    params = [f"search={Q(title)}"] if title else []
    params += [f"filter={Q(filters, safe=':,')}"] if filters else []
    data = get_json(f"https://api.openalex.org/works?per-page={8 if filters else 5}&" + "&".join(params)) or {}
    out = []
    for it in data.get("results", []):
        doi = (it.get("doi") or "").removeprefix("https://doi.org/").lower() or None
        ids = it.get("ids") or {}
        pmcid = pmc_id(ids.get("pmcid"))
        out.append({"title": it.get("title") or "", "doi": doi, "pmcid": pmcid, "year": it.get("publication_year"),
                    "authors": [_surname((a.get("author") or {}).get("display_name")) for a in it.get("authorships", [])][:5],
                    "venue": ((it.get("primary_location") or {}).get("source") or {}).get("display_name"),
                    "type": it.get("type"), "via": "openalex"})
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
                    "venue": "arXiv", "type": "preprint", "via": "arxiv"})
    return out


def work_id(rec: dict) -> str | None:
    for kind in ("acl", "pmlr"):  # proceedings ids are their own works: not every such paper has a DOI
        if rec.get(kind) and not rec.get("doi"):
            return f"{kind}:{rec[kind]}"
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
COMPONENT_DOI = re.compile(r"\.s\d{3}$|/supp|\.sup-?\d|/fig-\d", re.I)
# DOIs that name something other than the article: talks, data deposits, reviews of it.
NOT_ARTICLE_DOI = re.compile(r"^10\.(52843|5281|6084|3410|17605|7287)/")
NOT_ARTICLE_TYPE = {"other", "dataset", "peer-review", "component", "paratext", "erratum", "retraction", "editorial",
                    "letter", "grant", "standard", "report-component", "supplementary-materials"}
PREPRINT_TYPE = {"preprint", "posted-content"}


def doi_rank(doi: str, types: set[str] | None = None) -> int:
    """Lower is better: 0 a journal or proceedings article, 1 a preprint, 2 not the article itself."""
    types = types or set()
    if NOT_ARTICLE_DOI.match(doi) or (types & NOT_ARTICLE_TYPE and not types - NOT_ARTICLE_TYPE - PREPRINT_TYPE):
        return 2
    return 1 if PREPRINT_DOI.match(doi) or types & PREPRINT_TYPE else 0


def _records(hits: list[dict]) -> list[dict]:
    """One record per DOI (or per arXiv or PMC id for hits without one). A hit's ids stay together, so a
    PMC id is never put on another paper's DOI."""
    recs: dict[str, dict] = {}
    for h in hits:
        d = h.get("doi")
        if d and COMPONENT_DOI.search(d):
            d = None  # a supplement's DOI; the hit's other ids still name the paper
        arx = h.get("arxiv") or (d.split("arxiv.", 1)[1] if d and d.startswith("10.48550/arxiv.") else None)
        key = (f"doi:{d}" if d and not d.startswith("10.48550/") else f"arxiv:{arx}" if arx
               else f"pmc:{h['pmcid']}" if h.get("pmcid") else f"title:{norm_title(h.get('title', ''))}")
        r = recs.setdefault(key, {"titles": [], "via": [], "types": set(), "authors": h.get("authors") or [],
                                  "year": h.get("year"), "venue": h.get("venue")})
        if h.get("title") and h["title"] not in r["titles"]:
            r["titles"].append(h["title"])
        r["via"].append(h["via"])
        if h.get("type"):
            r["types"].add(h["type"])
        if d and not d.startswith("10.48550/"):
            r["doi"] = d
        for k, v in (("pmcid", h.get("pmcid")), ("arxiv", arx)):
            if v and not r.get(k):
                r[k] = v
        if h.get("year") and (not r.get("year") or h["year"] < r["year"]):
            r["year"] = h["year"]
        if h.get("date") and (not r.get("date") or h["date"] < r["date"]):
            r["date"] = h["date"]
        r["venue"] = r.get("venue") or h.get("venue")
    out = [r for r in recs.values() if r["titles"]]
    for r in out:
        r["rank"] = doi_rank(r["doi"], r["types"]) if r.get("doi") else 1
    return out


def merge(hits: list[dict]) -> list[dict]:
    """Records with the same normalised title are one paper (a preprint and its journal version often are)
    and are joined under the best DOI: a journal article, then a preprint, never a talk or data deposit.
    Two journal articles with one title stay apart: they are two works. Every id of a joined paper is
    kept in aliases."""
    recs = _records(hits)
    groups: list[list[dict]] = []
    for r in recs:
        keys = {norm_title(t) for t in r["titles"]} - {""}
        hit = [g for g in groups if keys & {norm_title(t) for m in g for t in m["titles"]}]
        if hit:
            hit[0].append(r)
            for g in hit[1:]:
                hit[0].extend(g)
                groups.remove(g)
        else:
            groups.append([r])
    out = []
    for g in groups:
        # The earliest of two journal articles with one title is the original; a later one is usually a
        # correction or notice that repeats the title.
        heads = sorted(g, key=lambda r: (r["rank"], not r.get("doi"), r.get("date") or str(r.get("year") or 9999)))
        journals = [r for r in heads if r["rank"] == 0 and r.get("doi")]
        lead = journals[0] if journals else heads[0]
        out.append(_joined(lead, [r for r in g if r not in journals[1:]]))
        out += [_joined(head, [head]) for head in journals[1:]]
    return [r for r in out if r["work_id"]]


def _joined(lead: dict, members: list[dict]) -> dict:
    rec = {"title": lead["titles"][0], "titles": [t for m in members for t in m["titles"]],
           "via": [v for m in members for v in m["via"]], "authors": lead["authors"], "year": lead.get("year"),
           "venue": lead.get("venue"), "type": ", ".join(sorted(lead["types"])) or None}
    if lead.get("doi"):
        rec["doi"] = lead["doi"]
    # A PMC id only from the lead's own hits or from hits that carry no DOI at all.
    rec["pmcid"] = lead.get("pmcid") or next((m["pmcid"] for m in members if m.get("pmcid") and not m.get("doi")), None)
    rec["arxiv"] = lead.get("arxiv") or next((m["arxiv"] for m in members if m.get("arxiv")), None)
    rec = {k: v for k, v in rec.items() if v is not None}
    rec["work_id"] = work_id(rec)
    aliases = {work_id({k: m[k] for k in ("doi", "arxiv", "pmcid") if m.get(k)}) for m in members}
    aliases |= {f"pmc:{m['pmcid']}" for m in members if m.get("pmcid")} | {f"arxiv:{m['arxiv']}" for m in members if m.get("arxiv")}
    rec["aliases"] = sorted(a for a in aliases if a and a != rec["work_id"])
    return rec


TIE_SYSTEM = ("You match a requested paper title to bibliographic records. Reply with one JSON object: "
              '{"choice": <index of the matching record, or null if none is the same paper>, "why": "<short>"}. '
              "A preprint and its journal version of the same paper count as the same paper; a different paper "
              "with a similar title does not. When two records are the same title in the same journal, choose the "
              "original research article, not a correction, erratum or later notice (usually the earlier one).")


def choose(request: str, recs: list[dict], llm=None) -> tuple[dict | None, str]:
    """(record, how it was chosen). how: exact, best, model, none."""
    sim = lambda r: max(title_similarity(request, t) for t in r.get("titles") or [r["title"]])
    scored = sorted(((sim(r), i, r) for i, r in enumerate(recs)), key=lambda t: (-t[0], t[1]))
    if not scored or scored[0][0] < FLOOR:
        return None, "none: no hit close to the title"
    best = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0.0
    if best[0] >= ACCEPT and best[0] - runner >= MARGIN:
        return best[2], f"title match {best[0]:.2f}"
    close = [s[2] for s in scored if s[0] >= FLOOR][:5]
    if llm is not None and llm.available:
        lines = [f"[{i}] {r['title']} | {', '.join(a for a in r.get('authors') or [] if a)} | {r.get('year')} | {r.get('venue')} | {r.get('type')} | {r['work_id']}"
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
        if best[0] >= 0.99:  # the exact title is there; the model only doubted which of two to take
            return best[2], f"title match {best[0]:.2f}, model declined ({answer.get('why', '')})"[:300]
        return None, f"none: model found no match ({answer.get('why', '')})"[:300]
    if best[0] >= ACCEPT:
        return best[2], f"title match {best[0]:.2f}, runner-up {runner:.2f}, no model"
    return None, f"none: best title match {best[0]:.2f} and no model to decide"


META = re.compile(r"<meta\b[^>]*>", re.I)
META_PART = re.compile(r"""\b(name|property|content)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)


def page_meta(url: str, get=net.get) -> dict[str, str]:
    """The citation_* tags of a proceedings page ({"title", "pdf_url", ...}), which every such page carries."""
    status, _, body, _ = get(url)
    out: dict[str, str] = {}
    for tag in META.findall(body.decode("utf-8", "replace")) if status == 200 else []:
        parts = {m.group(1).lower(): next(g for g in m.groups()[1:] if g is not None) for m in META_PART.finditer(tag)}
        name = parts.get("name") or parts.get("property") or ""
        if name.startswith("citation_") and parts.get("content"):
            out.setdefault(name.removeprefix("citation_"), " ".join(html.unescape(parts["content"]).split()))
    return out


def lookup_ids(req: dict, get_json=net.get_json, get=net.get) -> dict:
    """Metadata for a request that names an id. Always returns a record with the work_id."""
    rec = {"title": "", "work_id": req["work_id"], "via": ["request"]}
    if req["kind"] == "doi":
        rec["doi"] = req["value"]
        hits = europepmc_search(f'DOI:"{req["value"]}"', get_json)
    elif req["kind"] == "pmc":
        rec["pmcid"] = req["value"]
        hits = europepmc_search(f"PMCID:{req['value']}", get_json)
    elif req["kind"] in ("acl", "pmlr"):
        rec[req["kind"]] = req["value"]
        meta, hits = page_meta(sources.page_of(rec), get), []
        rec["title"] = meta.get("title", "")
        if meta.get("pdf_url"):
            rec["pdf_url"] = meta["pdf_url"].replace("http://", "https://", 1)
        if meta.get("doi"):  # promote to canonical doi: work and record the proceedings id as an alias
            rec["doi"] = clean_doi(meta["doi"])
            orig = rec["work_id"]
            rec["work_id"] = work_id_for_doi(meta["doi"])
            if rec["work_id"] != orig:
                rec["aliases"] = [orig]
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
        # Research Square registers only the versioned DOI (10.21203/rs.3.rs-N/v1), which the work id drops.
        tries = [rec["doi"]] + ([rec["doi"] + "/v1"] if PREPRINT_DOI.match(rec["doi"]) else [])
        for doi in tries:
            msg = (get_json(f"https://api.crossref.org/works/{Q(doi, safe='/')}") or {}).get("message") or {}
            rec["title"] = " ".join(msg.get("title") or [])
            if rec["title"]:
                break
    if not rec["title"] and rec.get("arxiv"):
        hits = arxiv_search("", get, id_list=rec["arxiv"])
        rec["title"] = hits[0]["title"] if hits else ""
    return rec


IDCONV = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/?format=json&ids="


def add_pmcid(rec: dict | None, get_json=net.get_json) -> dict | None:
    """NCBI's id converter gives a DOI's PMC id when the searches did not (Europe PMC is often down)."""
    if rec and rec.get("doi") and not rec.get("pmcid") and not PREPRINT_DOI.match(rec["doi"]):
        data = get_json(IDCONV + Q(rec["doi"], safe="/")) or {}
        for r in data.get("records") or []:
            if pmc_id(r.get("pmcid")) and (r.get("doi") or "").lower() == rec["doi"]:
                rec["pmcid"] = pmc_id(r["pmcid"])
                rec.setdefault("aliases", [])
                if f"pmc:{rec['pmcid']}" not in rec["aliases"]:
                    rec["aliases"].append(f"pmc:{rec['pmcid']}")
                break
    return rec


def resolve(line: str, llm=None, get_json=net.get_json, get=net.get) -> tuple[dict | None, str]:
    req = parse_request(line)
    if req["kind"] != "title":
        return add_pmcid(lookup_ids(req, get_json, get), get_json), f"id given ({req['kind']})"
    title = req["value"]
    hits = crossref_search(title, get_json) + openalex_search(title, get_json)
    hits += europepmc_search(f'TITLE:"{title}"', get_json)
    hits += arxiv_search(f'ti:"{title}"', get)
    rec, how = choose(title, merge(hits), llm)
    return add_pmcid(rec, get_json), how
