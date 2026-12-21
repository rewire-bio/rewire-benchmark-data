"""Every copy of a paper the open services know about, for the agent to try in the order it chooses.

The old agent's sources (kb/archive_agent/sources.py: PMC open-access bucket, Europe PMC, bioRxiv and
medRxiv, arXiv, Unpaywall, OpenAlex PDFs, Zenodo) plus routes it never used:

- PMC article pages for papers that are free in PMC but outside the open-access subset (the bucket
  holds only that subset). The page's `citation_pdf_url` leads to the PDF.
- Crossref `link` entries: the publisher's own full-text URLs (version of record or accepted manuscript).
- Every open OpenAlex location, landing pages included, not only those with a PDF URL.
- Semantic Scholar's open-access PDF.
- The DOI's landing page, for the agent to read.

A copy is a `file` (fetch it) or a `page` (open it and look for the file).
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kb.pipeline.agent.archival.web import Web

Q = urllib.parse.quote
# Data and software deposits (Zenodo, figshare, Dryad, Dataverse, OSF): not papers.
DEPOSIT_HINT = re.compile(r"^10\.(5281/zenodo|6084/m9\.figshare|5061/dryad|7910/dvn|17605/osf|57967/hf)", re.I)
# DataCite resource types of deposits (Hugging Face registers models as "model").
DEPOSIT_TYPES = ("dataset", "software", "model")
# Junk that ids pick up when copied from figure files and web pages: /full tails, file extensions,
# doubled dashes, a trailing colour code.
REPAIRS: tuple[tuple[str, str], ...] = (
    (r"-{2,}", "-"),
    (r"/(full|abstract|pdf|epdf|html)$", ""),
    (r"\.(svg|png|jpe?g|gif|spr|pdf|html?|xml|txt|zip)$", ""),
    (r"-[0-9a-f]{6}$", ""),
)
IDCONV = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
PMC_PAGE = "https://pmc.ncbi.nlm.nih.gov/articles/{}/"


@dataclass
class Copy:
    url: str
    kind: str  # file | page
    role: str  # article-pdf, article-xml, article-html, preprint, supplement, page
    via: str
    note: str = ""
    licence: str | None = None

    def line(self, n: int) -> str:
        extra = f" ({self.note})" if self.note else ""
        return f"[c{n}] {self.kind} {self.role} via {self.via}: {self.url}{extra}"


def legacy_copies(rec: dict, web: Web) -> list[Copy]:
    from kb.archive_agent import sources

    out = []
    for c in sources.candidates(rec, get_json=web.get_json):
        kind = "file"
        out.append(Copy(c["url"], kind, c["role_hint"], c["via"], c.get("licence_evidence") or "", c.get("licence")))
    return out


def pmcid_for(rec: dict, web: Web) -> str | None:
    if rec.get("pmcid"):
        return rec["pmcid"]
    if not rec.get("doi"):
        return None
    data = web.get_json(f"{IDCONV}?ids={Q(rec['doi'], safe='')}&format=json") or {}
    for r in data.get("records") or []:
        if r.get("pmcid"):
            return r["pmcid"]
    return None


def pmc_page(rec: dict, web: Web) -> list[Copy]:
    pmcid = pmcid_for(rec, web)
    if not pmcid:
        return []
    rec["pmcid"] = pmcid
    return [
        Copy(PMC_PAGE.format(pmcid), "page", "page", "pmc", "PMC article page; free to read, PDF in citation_pdf_url")
    ]


def crossref_links(rec: dict, web: Web) -> list[Copy]:
    if not rec.get("doi"):
        return []
    data = web.get_json(f"https://api.crossref.org/works/{Q(rec['doi'], safe='/')}") or {}
    out = []
    for ln in (data.get("message") or {}).get("link") or []:
        if ln.get("intended-application") == "similarity-checking" or not ln.get("URL"):
            continue
        ctype = ln.get("content-type") or ""
        role = "article-xml" if "xml" in ctype else "article-pdf" if "pdf" in ctype else "article-html"
        version = {"vor": "version of record", "am": "accepted manuscript"}.get(ln.get("content-version"), "")
        out.append(Copy(ln["URL"], "file", role, "crossref", f"publisher link, {version}".rstrip(", ")))
    return out


def openalex_locations(rec: dict, web: Web) -> list[Copy]:
    if not rec.get("doi"):
        return []
    data = web.get_json(f"https://api.openalex.org/works/doi:{Q(rec['doi'], safe='/')}") or {}
    out = []
    for loc in data.get("locations") or []:
        if not loc.get("is_oa"):
            continue
        source = (loc.get("source") or {}).get("display_name") or "unknown source"
        note = f"{source}, {loc.get('version') or 'version unknown'}"
        if loc.get("pdf_url"):
            out.append(Copy(loc["pdf_url"], "file", "article-pdf", "openalex", note, loc.get("license")))
        if loc.get("landing_page_url"):
            out.append(Copy(loc["landing_page_url"], "page", "page", "openalex", note, loc.get("license")))
    return out


def semantic_scholar(rec: dict, web: Web) -> list[Copy]:
    if not rec.get("doi"):
        return []
    data = web.get_json(
        f"https://api.semanticscholar.org/graph/v1/paper/DOI:{Q(rec['doi'], safe='/')}?fields=openAccessPdf"
    )
    pdf = ((data or {}).get("openAccessPdf") or {}).get("url")
    return [Copy(pdf, "file", "article-pdf", "semantic-scholar", "open-access PDF")] if pdf else []


def doi_page(rec: dict, web: Web) -> list[Copy]:
    doi = rec.get("doi")
    if not doi or doi.startswith("10.48550/"):
        return []
    return [Copy(f"https://doi.org/{doi}", "page", "page", "doi", "the publisher's landing page")]


SOURCES: tuple[Callable[[dict, Web], list[Copy]], ...] = (
    legacy_copies,
    pmc_page,
    crossref_links,
    openalex_locations,
    semantic_scholar,
    doi_page,
)


def find(
    rec: dict, web: Web, sources: tuple[Callable[[dict, Web], list[Copy]], ...] = SOURCES
) -> tuple[list[Copy], list[str]]:
    """(copies, notes). One failing service never stops the others; each failure becomes a note."""
    out: list[Copy] = []
    seen: set[str] = set()
    notes: list[str] = []
    for fn in sources:
        try:
            found = fn(rec, web)
        except Exception as exc:
            notes.append(f"{fn.__name__} failed: {type(exc).__name__}: {exc}"[:200])
            continue
        for c in found:
            if c.url not in seen:
                seen.add(c.url)
                out.append(c)
    return out, notes


# Records that are parts of a work or about it, never the paper: tables, figures, supplements, peer
# review reports, eLife assessments.
PART_TYPES = {"component", "peer-review"}
PART_DOI = re.compile(r"/(table|fig|figure)-\d+$|\.sm\d+$|-rc\d+$|\.sa\d+$", re.I)
NAME = r"([A-Z][A-Za-z'\u00C0-\u017F-]{2,})"
# First author, most explicit form first: "Pacesa et al.", "Chen and Zou", "(Roohani, Huang, Leskovec)".
AUTHORS = [re.compile(NAME + p) for p in (r"\s+et\s+al\b", r"\s+(?:and|&)\s+[A-Z]", r",\s+[A-Z][a-z]+(?:,|\s+and\b)")]
YEAR = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
NOISE = re.compile(
    r"\b(et al|and|the|in|of|paper|preprint|nature|science|cell|biorxiv|medrxiv|arxiv|neurips|icml|iclr|"
    r"nat|methods|genet|genetics|biotechnology|communications|bmc|bioinformatics|elife|journal|pnas)\b\.?",
    re.I,
)


def cited(request: str) -> tuple[str, int, str]:
    """A citation-style request's first author, year and remaining keywords ("BindCraft, Pacesa et al.
    2025" -> Pacesa, 2025, "BindCraft"); empty when the request names none."""
    a, y = next((m for p in AUTHORS if (m := p.search(request))), None), YEAR.search(request)
    author, year = (a.group(1) if a else ""), (int(y.group(1)) if y else 0)
    words = NOISE.sub(" ", YEAR.sub(" ", request.replace(author, " ") if author else YEAR.sub(" ", request)))
    return author, year, " ".join(re.sub(r"[^\w\s+-]", " ", words).split())


def is_part(rec: dict[str, Any]) -> bool:
    types = {t.strip() for t in (rec.get("type") or "").split(",") if t.strip()}
    return bool(PART_DOI.search(rec.get("doi") or "")) or (bool(types) and types <= PART_TYPES)


def records_for(title: str, web: Web, author: str = "", year: int = 0) -> list[dict[str, Any]]:
    """Merged metadata records for a title, from the old agent's resolver (Crossref, OpenAlex, Europe
    PMC, arXiv), best title match first. With an `author` surname or a `year`, an OpenAlex search
    narrowed to them (keywords, then the request's most name-like word, then the filters alone): how
    short names and citations find their paper. Parts of works (tables, figures, reviews) are dropped."""
    from kb.archive_agent import resolve

    if resolve.parse_request(title)["kind"] != "title":
        rec = record_for_id(title, web)
        return [rec] if rec else []
    if author or year:
        filters = ",".join(
            f
            for f in (f"raw_author_name.search:{author}" if author else "", f"publication_year:{year}" if year else "")
            if f
        )
        names = [w for w in title.split() if re.search(r"[A-Z].*[A-Z0-9]|\d", w[1:]) and len(w) > 2]
        hits: list[dict[str, Any]] = []
        for words in dict.fromkeys([title, *names[:1], ""]):
            hits = resolve.openalex_search(words, web.get_json, filters=filters)
            if hits:
                break
    else:
        hits = resolve.crossref_search(title, web.get_json) + resolve.openalex_search(title, web.get_json)
        hits += resolve.europepmc_search(f'TITLE:"{title}"', web.get_json)
        hits += resolve.arxiv_search(f'ti:"{title}"', web.legacy_get)
    recs = [r for r in resolve.merge(hits) if not is_part(r)]
    return sorted(recs, key=lambda r: -max(resolve.title_similarity(title, t) for t in r.get("titles") or [r["title"]]))


def same_title(a: str, b: str) -> bool:
    from kb.archive_agent import resolve

    return bool(a and b) and resolve.title_similarity(a, b) >= 0.9


def request_id(request: str) -> str | None:
    """The work id a request names (doi:…, arxiv:…, pmc:…), lower case, or None for a title."""
    from kb.archive_agent import resolve

    wid = resolve.parse_request(request).get("work_id")
    return wid.lower() if wid else None


def is_id(request: str) -> bool:
    from kb.archive_agent import resolve

    return resolve.parse_request(request)["kind"] != "title"


def is_deposit(rec: dict[str, Any]) -> bool:
    return bool(DEPOSIT_HINT.search(rec.get("doi") or "")) or (rec.get("type") or "").lower() in DEPOSIT_TYPES


def repaired_ids(request: str) -> list[str]:
    """Cleaner forms of a DOI request, each repair applied on top of the last, original left out."""
    from kb.archive_agent import resolve

    req = resolve.parse_request(request)
    if req["kind"] != "doi":
        return []
    doi, out = req["value"], []
    for pattern, repl in REPAIRS:
        doi = re.sub(pattern, repl, doi)
        if doi != req["value"] and f"doi:{doi}" not in out:
            out.append(f"doi:{doi}")
    return out


def record_for_id(request: str, web: Web) -> dict[str, Any] | None:
    """The record an id names; when no service knows it, the first repaired form one does."""
    rec = _lookup(request, web)
    for repaired in [] if rec or not is_id(request) else repaired_ids(request):
        if rec := _lookup(repaired, web):
            rec["repaired_from"] = request
            break
    return rec  # None: an id no service knows, even repaired; the agent must search or give up


def _lookup(request: str, web: Web) -> dict[str, Any] | None:
    from kb.archive_agent import resolve

    req = resolve.parse_request(request)
    if req["kind"] == "title":
        return None
    rec = resolve.lookup_ids(req, web.get_json, web.legacy_get)
    if not rec.get("title") and rec.get("doi"):
        datacite(rec, web)
    if not rec.get("title") and (m := re.match(r"10\.5281/zenodo\.(\d+)$", rec.get("doi") or "")):
        zenodo(rec, m.group(1), web)
    return rec if rec.get("title") else None


def zenodo(rec: dict[str, Any], record: str, web: Web) -> None:
    """A Zenodo record whose DOI DataCite has lost: Zenodo's own API still describes it."""
    data = web.get_json(f"https://zenodo.org/api/records/{record}") or {}
    meta = data.get("metadata") or {}
    if meta.get("title"):
        rec["title"] = meta["title"]
        rec["type"] = ((meta.get("resource_type") or {}).get("type") or "").lower() or None
        rec["year"] = (meta.get("publication_date") or "")[:4] or None


def datacite(rec: dict[str, Any], web: Web) -> None:
    """Data and software DOIs (Zenodo, figshare, Dataverse) are registered with DataCite, not Crossref."""
    data = web.get_json(f"https://api.datacite.org/dois/{Q(rec['doi'], safe='/')}") or {}
    attrs = (data.get("data") or {}).get("attributes") or {}
    titles = [t.get("title") for t in attrs.get("titles") or [] if t.get("title")]
    if titles:
        rec["title"] = titles[0]
        rec["type"] = ((attrs.get("types") or {}).get("resourceTypeGeneral") or "").lower() or None
        rec["year"] = attrs.get("publicationYear")
