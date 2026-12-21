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
DEPOSIT_HINT = re.compile(r"^10\.(5281/zenodo|6084/m9\.figshare|5061/dryad|7910/dvn|17605/osf)", re.I)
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


def records_for(title: str, web: Web) -> list[dict[str, Any]]:
    """Merged metadata records for a title, from the old agent's resolver (Crossref, OpenAlex, Europe
    PMC, arXiv), best title match first."""
    from kb.archive_agent import resolve

    if resolve.parse_request(title)["kind"] != "title":
        rec = record_for_id(title, web)
        return [rec] if rec else []
    hits = resolve.crossref_search(title, web.get_json) + resolve.openalex_search(title, web.get_json)
    hits += resolve.europepmc_search(f'TITLE:"{title}"', web.get_json)
    hits += resolve.arxiv_search(f'ti:"{title}"', web.legacy_get)
    recs = resolve.merge(hits)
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


def record_for_id(request: str, web: Web) -> dict[str, Any] | None:
    from kb.archive_agent import resolve

    req = resolve.parse_request(request)
    if req["kind"] == "title":
        return None
    rec = resolve.lookup_ids(req, web.get_json, web.legacy_get)
    if not rec.get("title") and rec.get("doi"):
        datacite(rec, web)
    return rec if rec.get("title") else None  # an id no service knows: the agent must repair or search


def datacite(rec: dict[str, Any], web: Web) -> None:
    """Data and software DOIs (Zenodo, figshare, Dataverse) are registered with DataCite, not Crossref."""
    data = web.get_json(f"https://api.datacite.org/dois/{Q(rec['doi'], safe='/')}") or {}
    attrs = (data.get("data") or {}).get("attributes") or {}
    titles = [t.get("title") for t in attrs.get("titles") or [] if t.get("title")]
    if titles:
        rec["title"] = titles[0]
        rec["type"] = ((attrs.get("types") or {}).get("resourceTypeGeneral") or "").lower() or None
        rec["year"] = attrs.get("publicationYear")
