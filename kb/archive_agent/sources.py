"""Where a paper's files can be had without a browser: open APIs, in order of how reliable they are.

Each function returns candidate downloads, not bytes: {url, role_hint, licence, licence_evidence, via}.
The agent fetches them in order and keeps what passes the byte check.
"""
from __future__ import annotations

import os
import re
import urllib.parse

from . import net

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
# NCBI's PMC Open Access bucket: article PDF, JATS XML and every supplement of each open-access PMC article,
# with a JSON record per version. Europe PMC's own fullTextXML and PDF render often fail (500, 403).
PMC_OA = "https://pmc-oa-opendata.s3.amazonaws.com"
# The bucket lists the article's own figures with its media. An image is kept only when its name marks it
# as a supplement file. Extended Data figures and eLife figure supplements are figures of the article.
FIGURE = re.compile(r"\.(jpe?g|gif|png|tiff?|webp)$", re.I)
SUPP_IMAGE = re.compile(r"supplement|figs\d|\.s\d{3}\.|media-\d", re.I)
Q = urllib.parse.quote


def cand(url, role, via, licence=None, evidence=None) -> dict:
    return {"url": url, "role_hint": role, "via": via, "licence": licence, "licence_evidence": evidence}


def europepmc(rec: dict, get_json=net.get_json) -> list[dict]:
    pmcid, licence = rec.get("pmcid"), None
    if rec.get("doi"):
        data = get_json(f"{EPMC}/search?format=json&resultType=core&pageSize=1&query=" + Q(f'DOI:"{rec["doi"]}"')) or {}
        hits = (data.get("resultList") or {}).get("result", [])
        if hits:
            pmcid = pmcid or hits[0].get("pmcid")
            licence = hits[0].get("license")
    if not pmcid:
        return []
    out = pmc_oa(pmcid, get_json)
    ev = f"Europe PMC record {pmcid}" + (f" licence {licence}" if licence else "")
    return out + [cand(f"{EPMC}/{pmcid}/fullTextXML", "article-xml", "europepmc", licence, ev),
            cand(f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmcid}&blobtype=pdf", "article-pdf",
                 "europepmc", licence, ev),
            cand(f"{EPMC}/{pmcid}/supplementaryFiles", "supplement", "europepmc", licence, ev)]


def _s3(url: str) -> str:
    return PMC_OA + "/" + url.removeprefix("s3://pmc-oa-opendata/").split("?", 1)[0]


def pmc_oa(pmcid: str, get_json=net.get_json) -> list[dict]:
    """The latest version's PDF, XML and supplements (figure images left out) from the PMC OA bucket."""
    meta = None
    for v in range(1, 10):
        m = get_json(f"{PMC_OA}/{pmcid}.{v}/{pmcid}.{v}.json")
        if not m:
            break
        meta = m
    if not meta:
        return []
    lic = meta.get("license_code")
    ev = f"PMC Open Access record {pmcid}.{meta.get('version')}" + (f" licence {lic}" if lic else "")
    out = [cand(_s3(meta[k]), role, "pmc-oa", lic, ev)
           for k, role in (("xml_url", "article-xml"), ("pdf_url", "article-pdf")) if meta.get(k)]
    out += [cand(_s3(u), "supplement", "pmc-oa", lic, ev) for u in meta.get("media_urls") or []
            if not FIGURE.search(u.split("?", 1)[0]) or SUPP_IMAGE.search(u.split("?", 1)[0].rsplit("/", 1)[-1])]
    return out


def arxiv(rec: dict, **_) -> list[dict]:
    if not rec.get("arxiv"):
        return []
    role = "article-pdf" if (rec.get("work_id") or "").startswith("arxiv:") else "preprint"
    return [cand(f"https://arxiv.org/pdf/{rec['arxiv']}", role, "arxiv", None,
                 f"arXiv {rec['arxiv']}; licence on https://arxiv.org/abs/{rec['arxiv']}")]


def biorxiv(rec: dict, get_json=net.get_json) -> list[dict]:
    doi = rec.get("doi") or ""
    if not doi.startswith(("10.1101/", "10.64898/")):
        return []
    for server, host in (("biorxiv", "www.biorxiv.org"), ("medrxiv", "www.medrxiv.org")):
        data = get_json(f"https://api.biorxiv.org/details/{server}/{doi}") or {}
        coll = data.get("collection") or []
        if not coll:
            continue
        last = coll[-1]
        v, lic = last.get("version", "1"), last.get("license")
        ev = f"{server} API, version {v}" + (f", licence {lic}" if lic else "")
        out = [cand(f"https://{host}/content/{doi}v{v}.full.pdf", "article-pdf", server, lic, ev)]
        if last.get("jatsxml"):
            out.insert(0, cand(last["jatsxml"], "article-xml", server, lic, ev))
        return out
    return []


JATS_EARLY = re.compile(r"^https://(www\.(?:bio|med)rxiv\.org)/content/early/(\d{4}/\d\d/\d\d)/([^/]+?)\.source\.xml$")
SUPP_MEDIA = re.compile(r'<supplementary-material[^>]*hwp:id="(DC\d+)".*?<media[^>]*xlink:href="[^"]*?\.(\w+)"[^>]*hwp:id="(media-\d+)"', re.S)


def preprint_supplements(xml: bytes, jats_url: str, licence=None) -> list[dict]:
    """bioRxiv and medRxiv list each supplement in the paper's JATS XML; the file sits at a fixed path."""
    m = JATS_EARLY.match(jats_url or "")
    if not m:
        return []
    host, day, key = m.groups()
    site = host.split(".")[1]
    ev = f"{site} JATS XML supplementary-material"
    return [cand(f"https://{host}/content/{site}/early/{day}/{key}/{dc}/embed/{media}.{ext}?download=true",
                 "supplement", site, licence, ev)
            for dc, ext, media in SUPP_MEDIA.findall(xml.decode("utf-8", "ignore"))]


def unpaywall(rec: dict, get_json=net.get_json) -> list[dict]:
    email = os.environ.get("UNPAYWALL_EMAIL")
    if not rec.get("doi") or not email:
        return []
    data = get_json(f"https://api.unpaywall.org/v2/{Q(rec['doi'], safe='/')}?email={Q(email)}") or {}
    out = []
    for loc in data.get("oa_locations") or []:
        ev = f"Unpaywall {loc.get('host_type')} location, version {loc.get('version')}"
        if loc.get("url_for_pdf"):
            out.append(cand(loc["url_for_pdf"], "article-pdf", "unpaywall", loc.get("license"), ev))
    return out


def openalex(rec: dict, get_json=net.get_json) -> list[dict]:
    if not rec.get("doi"):
        return []
    data = get_json(f"https://api.openalex.org/works/doi:{Q(rec['doi'], safe='/')}") or {}
    out = []
    for loc in data.get("locations") or []:
        if loc.get("pdf_url"):
            out.append(cand(loc["pdf_url"], "article-pdf", "openalex", loc.get("license"),
                            f"OpenAlex location {((loc.get('source') or {}).get('display_name'))}"))
    return out


# Data deposits run to tens of GB; only a PDF of paper size is worth fetching.
ZENODO_MAX_BYTES = 100_000_000


def zenodo(rec: dict, get_json=net.get_json) -> list[dict]:
    m = re.match(r"10\.5281/zenodo\.(\d+)$", rec.get("doi") or "")
    if not m:
        return []
    data = get_json(f"https://zenodo.org/api/records/{m.group(1)}") or {}
    lic = ((data.get("metadata") or {}).get("license") or {}).get("id")
    out = []
    for f in data.get("files") or []:
        url = (f.get("links") or {}).get("self")
        if (url and f.get("key", "").lower().endswith(".pdf")
                and (f.get("size") or 0) <= ZENODO_MAX_BYTES):
            out.append(cand(url, "article-pdf", "zenodo", lic, f"Zenodo record {m.group(1)}"))
    return out


def page_of(rec: dict) -> str:
    """The proceedings page of a paper asked for by its ACL Anthology or PMLR id."""
    if rec.get("acl"):
        return f"https://aclanthology.org/{rec['acl']}/"
    return f"https://proceedings.mlr.press/{rec['pmlr']}.html"


def proceedings(rec: dict, **_) -> list[dict]:
    """The paper's PDF from the proceedings that publish it openly: the file its page names, or the usual place."""
    for kind, via, usual in (("acl", "acl-anthology", "https://aclanthology.org/{0}.pdf"),
                             ("pmlr", "pmlr", "https://proceedings.mlr.press/{0}/{1}.pdf")):  # fmt: skip
        if rec.get(kind):
            url = rec.get("pdf_url") or usual.format(rec[kind], rec[kind].rsplit("/", 1)[-1])
            return [cand(url, "article-pdf", via, None, f"{via} {rec[kind]}; licence on {page_of(rec)}")]
    return []


ORDER = (europepmc, biorxiv, arxiv, proceedings, unpaywall, openalex, zenodo)


def candidates(rec: dict, get_json=net.get_json) -> list[dict]:
    seen, out = set(), []
    for fn in ORDER:
        try:
            found = fn(rec, get_json=get_json)
        except Exception as exc:  # one dead API must not stop the others
            found = []
            print(f"  {fn.__name__}: {type(exc).__name__}: {exc}")
        for c in found:
            if c["url"] not in seen:
                seen.add(c["url"])
                out.append(c)
    return out
