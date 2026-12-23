#!/usr/bin/env python3
"""Build a verified supplement reference for the eval set, and compare it with what the archive holds.

For each paper this lists every supplementary file and data link that the publisher, PMC or the
preprint server offers, downloads each file to hash it, and matches it against the archive's supplement
objects (by sha256, or as a member of an archived Europe PMC supplement bundle). The output is the truth
the eval scores supplements against, plus the gaps the archive should fill.

    python kb/archive_agent/supplement_truth.py harvest --out <dir> [--limit N] [--papers kb/archive_agent/eval-set/papers.jsonl]
    python kb/archive_agent/supplement_truth.py report --truth kb/archive_agent/eval-set/supplements.jsonl

Sources, in order: the NCBI PMC open-access bucket (JATS XML supplementary-material elements and the
files beside it), the Europe PMC supplementary bundle, the publisher's article page (links to its
supplement store), the bioRxiv/medRxiv supplementary-material page, and arXiv ancillary files. A source
that answers 403 or a bot check is recorded as blocked, never worked around.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

if __package__ in (None, ""):  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "kb.archive_agent"

from . import net  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OBJECTS = ROOT / "data" / "archive" / "objects"
XLINK = "{http://www.w3.org/1999/xlink}href"
OA = "https://pmc-oa-opendata.s3.amazonaws.com"

# Supplement stores on publisher pages. Each pattern matches an absolute or site-relative link.
SUPP_LINK = [
    r"https?://static-content\.springer\.com/esm/[^\"'\s<>]+",                 # Springer, Nature, BMC
    r"https?://(?:www\.)?mdpi\.com/[^\"'\s<>]+/s\d+(?:\?[^\"'\s<>]*)?",         # MDPI
    r"https?://www\.frontiersin\.org/api/v\d/articles/\d+/file/[^\"'\s<>]+",    # Frontiers
    r"https?://journals\.plos\.org/[^\"'\s<>]+type=supplementary[^\"'\s<>]*",   # PLOS
    r"https?://(?:www\.)?(?:bio|med)rxiv\.org/content/biorxiv/early/[^\"'\s<>]+/media-\d+[^\"'\s<>]*",
    r"https?://(?:www\.)?(?:bio|med)rxiv\.org/content/medrxiv/early/[^\"'\s<>]+/media-\d+[^\"'\s<>]*",
    r"/content/(?:bio|med)rxiv/early/[^\"'\s<>]+/media-\d+[^\"'\s<>]*",
    r"https?://cdn\.elifesciences\.org/articles/[^\"'\s<>]+/elife-[^\"'\s<>]+-(?:supp|data|fig\d+-data)\d*[^\"'\s<>]*",
    r"https?://[^\"'\s<>]*/doi/suppl/[^\"'\s<>]+",                              # Atypon (PNAS, ASM, Science)
    r"https?://oup\.silverchair-cdn\.com/[^\"'\s<>]+",                           # Oxford Academic
    r"https?://ars\.els-cdn\.com/content/image/[^\"'\s<>]+mmc\d+[^\"'\s<>]*",  # Elsevier
]
# Hosts a data availability statement points at. Links to these are data links, not supplements.
DATA_HOSTS = ("zenodo.org", "figshare.com", "github.com", "gitlab.com", "huggingface.co", "datadryad.org",
              "osf.io", "ncbi.nlm.nih.gov/geo", "ncbi.nlm.nih.gov/sra", "ncbi.nlm.nih.gov/bioproject",
              "ebi.ac.uk/ena", "ebi.ac.uk/biostudies", "ebi.ac.uk/arrayexpress", "ebi.ac.uk/pride",
              "synapse.org", "data.mendeley.com", "codeocean.com", "bitbucket.org", "kaggle.com",
              "proteomexchange.org", "massive.ucsd.edu", "rcsb.org", "cellxgene", "figshare", "dataverse",
              "drive.google.com", "doi.org/10.5281", "doi.org/10.6084", "doi.org/10.5061", "pypi.org")
AVAIL = re.compile(r"availab|accession|data-availability", re.I)
URL = re.compile(r"https?://[^\\s\"'<>]+")
# Members of a Europe PMC bundle that are the article's own figures and inline graphics, not supplements.
FIGURE = re.compile(r"(?:_HTML\.|_Article_(?:Equ|IEq)|_Fig\d|_Tab\d|-g\d+\.|-i\d+\.|\.(?:gif|jpe?g|png|tiff?)$)", re.I)
BLOCK_MARKS = (b"recaptcha", b"cf-chl", b"challenge-platform", b"Just a moment", b"captcha")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def norm_name(url_or_name: str) -> str:
    """A file's name without query, path or case, for matching the same file across sources."""
    path = urllib.parse.urlsplit(url_or_name).path or url_or_name
    return urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1]).lower()


def page_status(status: int | None, body: bytes) -> str:
    if status == 200 and not any(m in body[:20000] for m in BLOCK_MARKS):
        return "ok"
    if status in (401, 403) or any(m in body[:20000] for m in BLOCK_MARKS):
        return "blocked"
    return f"http {status}" if status else "no answer"


# --- identifiers --------------------------------------------------------------------------------

def ids_for(work_id: str, get_json=net.get_json) -> dict:
    kind, value = work_id.split(":", 1)
    ids = {"doi": None, "pmcid": None, "arxiv": None}
    if kind == "arxiv":
        ids["arxiv"] = value
        return ids
    ids["doi" if kind == "doi" else "pmcid"] = value
    rec = (get_json("https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/?format=json&ids="
                    + urllib.parse.quote(value, safe="")) or {}).get("records") or [{}]
    ids["doi"] = ids["doi"] or rec[0].get("doi")
    ids["pmcid"] = ids["pmcid"] or rec[0].get("pmcid")
    return ids


# --- sources ------------------------------------------------------------------------------------

def pmc_oa(pmcid: str, get=net.get) -> dict:
    """Supplements named in the PMC open-access JATS XML, each with its file in the OA bucket."""
    status, _, body, _ = get(f"{OA}/?list-type=2&prefix={pmcid}.", delay=0.2)
    keys = re.findall(rb"<Key>([^<]+\.json)</Key>", body)
    if status != 200 or not keys:
        return {"status": "not in OA bucket", "files": [], "data_links": [], "xml": None}
    key = max(keys, key=lambda k: int(k.split(b".")[1].split(b"/")[0])).decode()
    meta = json.loads(get(f"{OA}/{key}", delay=0.2)[2] or b"{}")
    media = {norm_name(u.split("?")[0]): "https://pmc-oa-opendata.s3.amazonaws.com/" + u[len("s3://pmc-oa-opendata/"):].split("?")[0]
             for u in meta.get("media_urls") or []}
    xml = b""
    if meta.get("xml_url"):
        xml = get("https://pmc-oa-opendata.s3.amazonaws.com/" + meta["xml_url"][len("s3://pmc-oa-opendata/"):].split("?")[0],
                  delay=0.2)[2]
    files = []
    for name, label in jats_supplements(xml):
        files.append({"name": name, "label": label, "url": media.get(norm_name(name)), "via": "pmc-oa"})
    return {"status": "ok", "files": files, "data_links": jats_data_links(xml), "xml": xml,
            "licence": meta.get("license_code")}


def jats_supplements(xml: bytes) -> list[tuple[str, str]]:
    """(file name, label) for every supplementary-material element in a JATS article."""
    if not xml:
        return []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    out = []
    for sm in root.iter("supplementary-material"):
        hrefs = [sm.get(XLINK)] + [m.get(XLINK) for m in sm.iter() if m.tag in ("media", "inline-supplementary-material")]
        label = " ".join("".join(e.itertext()).strip() for e in sm if e.tag in ("label", "caption"))[:200]
        for h in dict.fromkeys(h for h in hrefs if h):
            if not h.startswith("http"):
                out.append((h, re.sub(r"\s+", " ", label)))
    return out


def jats_data_links(xml: bytes) -> list[str]:
    """Data and code links in a JATS article: every link in an availability statement, and links to
    data hosts anywhere outside the reference list."""
    if not xml:
        return []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    found = []
    for el in root.iter():
        if el.tag in ("sec", "notes"):
            title = " ".join("".join(t.itertext()) for t in el if t.tag in ("title", "label"))
            if AVAIL.search(title) or AVAIL.search(el.get("sec-type") or "") or AVAIL.search(el.get("notes-type") or ""):
                found += [e.get(XLINK) for e in el.iter() if e.get(XLINK)] + URL.findall("".join(el.itertext()))
    refs = {id(e) for r in root.iter("ref-list") for e in r.iter()}
    found += [e.get(XLINK) for e in root.iter() if e.get(XLINK) and id(e) not in refs and is_data_host(e.get(XLINK))]
    return [u for u in clean_links(found) if not re.match(r"https?://(?:dx\.)?doi\.org/10\.", u) or is_data_host(u)]


def is_data_host(url: str) -> bool:
    return any(h in url for h in DATA_HOSTS)


def clean_links(urls) -> list[str]:
    out = set()
    for u in urls:
        u = (u or "").replace("\\", "").strip().rstrip(".,;)]")
        if u.startswith("http") and len(u) > 12:
            out.add(u)
    return sorted(out)


def europepmc_bundle(pmcid: str, get=net.get, store: Path | None = None) -> dict:
    """Europe PMC's zip of a PMC article's supplements: its hash (archived bundles match on it) and members."""
    status, _, body, _ = get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/supplementaryFiles",
                             timeout=120, delay=1.0)
    if status != 200 or not body.startswith(b"PK"):
        return {"status": page_status(status, body) if status != 404 else "none", "sha256": None, "members": []}
    members = []
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            data = z.read(info)
            members.append({"name": info.filename.rsplit("/", 1)[-1], "bytes": len(data), "sha256": sha256(data)})
            if store is not None and not FIGURE.search(members[-1]["name"]):
                (store / members[-1]["sha256"]).write_bytes(data)
    return {"status": "ok", "sha256": sha256(body), "bytes": len(body), "members": members}


def publisher_page(doi: str, get=net.get) -> dict:
    status, ctype, body, final = get(f"https://doi.org/{doi}", accept="text/html", delay=3.0)
    st = page_status(status, body)
    links, data = [], []
    if st == "ok":
        links, data = page_links(body.decode("utf-8", "replace"), final)
    out = {"status": st, "url": final, "files": [{"name": norm_name(u), "label": "", "url": u, "via": "publisher"}
                                                  for u in links], "data_links": data}
    host = urllib.parse.urlsplit(final).netloc
    if "biorxiv.org" in host or "medrxiv.org" in host or doi.startswith(("10.1101/", "10.64898/")):
        # medRxiv DOIs end in eight digits, bioRxiv's in six.
        server = "medrxiv" if re.search(r"\.\d{8}$", doi) else "biorxiv"
        start = final if st == "ok" and "/content/" in final else f"https://www.{server}.org/content/{doi}"
        out["preprint_page"] = rxiv_supplements(start, get, doi)
        out["files"] += out["preprint_page"]["files"]
        out["data_links"] = sorted(set(out["data_links"]) | set(out["preprint_page"].get("data_links") or []))
    return out


def page_links(text: str, base: str) -> tuple[list[str], list[str]]:
    text = html.unescape(text)
    found = []
    for pat in SUPP_LINK:
        for u in re.findall(pat, text):
            found.append(urllib.parse.urljoin(base, u))
    # Atypon/OUP/Elsevier links to images in the supplement store are figure thumbnails, not files.
    files = [u for u in dict.fromkeys(found) if not re.search(r"\.(?:gif|png|jpe?g|svg)(?:\?|$)", u, re.I)
             or "/esm/" in u or "/suppl/" in u]
    # Data links: links to data hosts within a data or code availability statement on the page.
    data = []
    for m in re.finditer(r"(?:Data|Code|Software)(?: and code| and software| and materials)? [Aa]vailability", text):
        window = text[m.start(): m.start() + 6000]
        data += re.findall(r'href="(https?://[^"]+)"', window) + URL.findall(re.sub(r"<[^>]+>", " ", window))
    data = [u for u in clean_links(data) if is_data_host(u)]
    return files, data


# bioRxiv and medRxiv answer 429 to cloud hosts. Their supplement pages can be read in a browser instead
# (supplementary-material page, each file fetched and hashed there) and given to harvest with
# --preprint-pages: one JSON line per paper, {work_id, base, supp_tab, files: [[url, status, bytes, sha256]], data}.
PREPRINT_PAGES: dict[str, dict] = {}


def rxiv_supplements(article_url: str, get=net.get, doi: str | None = None) -> dict:
    """bioRxiv and medRxiv list supplements on the article's .supplementary-material page."""
    seen = PREPRINT_PAGES.get(f"doi:{doi}") if doi else None
    if seen:
        files = [{"name": norm_name(f[0]), "label": "", "url": f[0], "via": "rxiv (browser)", "sha256": f[3],
                  "bytes": f[2], "fetch": "ok (hashed in browser)"} for f in seen["files"] if len(f) == 4 and f[1] == 200]
        return {"status": "ok (browser)", "url": seen["base"] + ".supplementary-material", "files": files,
                "data_links": [u for u in seen.get("data") or [] if is_data_host(u)]}
    base = article_url.split("?")[0].rstrip("/")
    base = re.sub(r"\.(?:full|abstract|article-info|supplementary-material)$", "", base)
    url = base + ".supplementary-material"
    status, _, body, final = get(url, accept="text/html", delay=6.0)
    st = page_status(status, body)
    files = []
    if st == "ok":
        links, _ = page_links(body.decode("utf-8", "replace"), final)
        files = [{"name": norm_name(u), "label": "", "url": u, "via": "rxiv"} for u in links]
    return {"status": st, "url": url, "files": files}


def arxiv_anc(arxiv_id: str, get=net.get) -> dict:
    status, _, body, final = get(f"https://arxiv.org/abs/{arxiv_id}", accept="text/html", delay=3.0)
    st = page_status(status, body)
    files = []
    if st == "ok":
        for u in re.findall(r'href="(/src/[^"]+/anc/[^"]+)"', body.decode("utf-8", "replace")):
            files.append({"name": norm_name(u), "label": "", "url": urllib.parse.urljoin(final, u), "via": "arxiv-anc"})
    return {"status": st, "files": files, "data_links": []}


# --- scoring the agent against the reference ------------------------------------------------------

REFERENCE = Path(__file__).resolve().parent / "eval-set" / "supplements.jsonl"


def load_reference(path: Path = REFERENCE) -> dict[str, dict]:
    if not path.exists():
        return {}
    return {r["work_id"]: r for r in map(json.loads, path.read_text().splitlines()) if r}


def score(ref: dict | None, agent_files: list[dict]) -> dict:
    """How many of the paper's verified supplements the agent got: by sha256, by file name, or through
    the Europe PMC bundle (which holds every PMC supplement). Agent files that match none are extra."""
    if not ref:
        return {}
    offered = ref["supplements"]
    bundle = {norm_name(m["name"]) for m in (ref.get("europepmc_bundle") or {}).get("members") or []}
    got_sha = {f.get("sha256") for f in agent_files if f.get("sha256")}
    got_names = {norm_name(f.get("url") or f.get("name") or "") for f in agent_files}
    got_bundle = any((f.get("url") or "").split("?")[0].rstrip("/").endswith("/supplementaryFiles") for f in agent_files)
    matched, used = 0, set()
    for s in offered:
        names = {norm_name(s["name"])} | {norm_name(u) for u in s.get("urls") or []}
        if s.get("sha256") in got_sha:
            matched += 1
            used.add(s["sha256"])
        elif names & got_names:
            matched += 1
            used |= names & got_names
        elif got_bundle and names & bundle:
            matched += 1
    extra = sum(1 for f in agent_files if f.get("sha256") not in used
                and norm_name(f.get("url") or f.get("name") or "") not in used
                and not (f.get("url") or "").split("?")[0].rstrip("/").endswith("/supplementaryFiles"))
    return {"verified_supplements": len(offered), "verified_matched": matched, "verified_extra": extra}


# --- archive side -------------------------------------------------------------------------------

def archive_objects() -> dict[str, dict]:
    objs = {}
    for f in sorted(OBJECTS.glob("*.jsonl")):
        for line in f.open():
            o = json.loads(line)
            objs[o["sha256"]] = o
    return objs


# --- harvest ------------------------------------------------------------------------------------

def fetch_file(url: str, store: Path | None, get=net.get) -> dict:
    status, ctype, body, final = get(url, delay=1.0, timeout=180)
    if status != 200 or not body or page_status(status, body) != "ok" and (ctype or "").startswith("text/html"):
        return {"fetch": page_status(status, body)}
    if (ctype or "").startswith("text/html") and b"<html" in body[:2000].lower():
        return {"fetch": "html page, not a file"}
    digest = sha256(body)
    if store:
        (store / digest).write_bytes(body)
    return {"fetch": "ok", "sha256": digest, "bytes": len(body), "media_type": (ctype or "").split(";")[0],
            "truncated": len(body) >= net.MAX_BYTES}


def harvest_one(paper: dict, objs: dict, store: Path | None, get=net.get, get_json=net.get_json) -> dict:
    ids = ids_for(paper["work_id"], get_json)
    sources, offered, data_links, licence = {}, [], set(), None
    if ids["pmcid"]:
        oa = pmc_oa(ids["pmcid"], get)
        sources["pmc-oa"] = oa["status"]
        licence = oa.get("licence")
        offered += oa["files"]
        data_links.update(oa["data_links"])
        epmc = europepmc_bundle(ids["pmcid"], get, store)
        sources["europepmc-bundle"] = epmc["status"]
        if oa["status"] != "ok":
            # Without the OA XML, the bundle's non-figure members are the best list PMC gives.
            offered += [{"name": m["name"], "label": "", "url": None, "via": "europepmc-bundle", "sha256": m["sha256"],
                         "bytes": m["bytes"], "fetch": "ok (from bundle)"} for m in epmc["members"] if not FIGURE.search(m["name"])]
    else:
        epmc = {"status": "no pmcid", "sha256": None, "members": []}
    if ids["doi"]:
        pub = publisher_page(ids["doi"], get)
        sources["publisher"] = pub["status"]
        sources["publisher_url"] = pub["url"]
        if "preprint_page" in pub:
            sources["preprint-supplement-page"] = pub["preprint_page"]["status"]
        offered += pub["files"]
        data_links.update(pub["data_links"])
    if ids["arxiv"]:
        ax = arxiv_anc(ids["arxiv"], get)
        sources["arxiv"] = ax["status"]
        offered += ax["files"]
        data_links.update(ax["data_links"])

    for f in offered:
        if f.get("url") and not f.get("sha256"):
            f.update(fetch_file(f["url"], store, get))
    # The same file often comes from PMC and from the publisher: keep one entry per content (or name).
    merged: dict[str, dict] = {}
    for f in offered:
        key = f.get("sha256") or norm_name(f["name"])
        by_name = next((k for k, v in merged.items() if norm_name(v["name"]) == norm_name(f["name"])), None)
        key = key if key in merged else (by_name or key)
        if key in merged:
            m = merged[key]
            m["urls"] = sorted(set(m["urls"]) | ({f["url"]} if f.get("url") else set()))
            m["via"] = sorted(set(m["via"]) | {f["via"]})
            for k in ("sha256", "bytes", "media_type", "label"):
                m[k] = m.get(k) or f.get(k)
        else:
            merged[key] = {"name": f["name"], "label": f.get("label", ""), "urls": [f["url"]] if f.get("url") else [],
                           "via": [f["via"]], "sha256": f.get("sha256"), "bytes": f.get("bytes"),
                           "media_type": f.get("media_type"), "fetch": f.get("fetch", "no url")}
        if f.get("fetch", "").startswith("ok") and not merged[key]["fetch"].startswith("ok"):
            merged[key]["fetch"] = f["fetch"]
    supplements = list(merged.values())

    archived = []
    for fr in paper["files"]:
        if fr["role"] != "supplement":
            continue
        o = objs.get(fr["sha256"], {})
        archived.append({"sha256": fr["sha256"], "origin": o.get("origin"), "bytes": o.get("bytes"),
                         "media_type": o.get("media_type")})
    match_archive(supplements, archived, ids["pmcid"], epmc)
    return {"work_id": paper["work_id"], "split": paper["split"], "title": paper["title"], "ids": ids,
            "sources": sources, "licence": licence, "supplements": supplements, "data_links": sorted(data_links),
            "europepmc_bundle": {k: epmc.get(k) for k in ("sha256", "bytes", "members")} if epmc.get("sha256") else None,
            "archive_supplements": archived,
            "missing": [s["name"] for s in supplements if not s["archived"]]}


def match_archive(supplements: list[dict], archived: list[dict], pmcid: str | None, epmc: dict) -> None:
    """Mark each offered supplement with how the archive holds it (exact bytes, inside an archived Europe
    PMC bundle, same name with other bytes) or None."""
    arch_sha = {a["sha256"] for a in archived}
    # Europe PMC rebuilds its zip on each request, so an archived bundle never has today's hash. It is
    # taken as holding today's members when it came from this article's bundle URL and has the same size.
    bundle = next((a for a in archived if pmcid and (a["origin"] or "").split("?")[0].endswith(f"/{pmcid}/supplementaryFiles")), None)
    same_bundle = bool(bundle and epmc.get("sha256") and bundle["bytes"] == epmc.get("bytes"))
    if bundle:
        bundle["bundle_matches_today"] = same_bundle
    bundle_members = {m["sha256"] for m in epmc["members"]} if same_bundle else set()
    bundle_names = {norm_name(m["name"]) for m in epmc["members"]} if same_bundle else set()
    arch_names = {norm_name(a["origin"] or "") for a in archived}
    for s in supplements:
        if s.get("sha256") and s["sha256"] in arch_sha:
            s["archived"] = "exact"
        elif s.get("sha256") and s["sha256"] in bundle_members or norm_name(s["name"]) in bundle_names:
            s["archived"] = "in archived Europe PMC bundle"
        elif norm_name(s["name"]) in arch_names:
            s["archived"] = "same name, other bytes"
        else:
            s["archived"] = None


def recheck_bundles(rows: list[dict], get=net.get) -> int:
    """Fetch the Europe PMC bundle again for rows where the archive holds one but the fetch failed (the
    service often answers 500), and redo the matching. Returns how many rows changed."""
    changed = 0
    for r in rows:
        pmcid = r["ids"].get("pmcid")
        has = any((a["origin"] or "").split("?")[0].endswith(f"/{pmcid}/supplementaryFiles") for a in r["archive_supplements"])
        if not pmcid or not has or r["sources"].get("europepmc-bundle") == "ok":
            continue
        epmc = europepmc_bundle(pmcid, get)
        if epmc["status"] != "ok":
            continue
        r["sources"]["europepmc-bundle"] = "ok"
        r["europepmc_bundle"] = {k: epmc.get(k) for k in ("sha256", "bytes", "members")}
        match_archive(r["supplements"], r["archive_supplements"], pmcid, epmc)
        r["missing"] = [s["name"] for s in r["supplements"] if not s["archived"]]
        changed += 1
    return changed


def cmd_harvest(args) -> None:
    papers = [json.loads(line) for line in open(args.papers)]
    if args.only:
        papers = [p for p in papers if p["work_id"] in set(args.only)]
    papers = papers[: args.limit] if args.limit else papers
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    store = out / "files"
    store.mkdir(exist_ok=True)
    done = {}
    res = out / "harvest.jsonl"
    if res.exists():
        done = {json.loads(line)["work_id"]: line for line in res.open()}
    if args.preprint_pages:
        PREPRINT_PAGES.update({r["work_id"]: r for r in map(json.loads, open(args.preprint_pages)) if r})
    objs = archive_objects()
    with res.open("a") as fh:
        for p in papers:
            if p["work_id"] in done:
                continue
            row = harvest_one(p, objs, store)
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            print(f"{p['work_id']}: offered {len(row['supplements'])}, archived {len(row['archive_supplements'])}, "
                  f"missing {len(row['missing'])}, data links {len(row['data_links'])} {row['sources']}", flush=True)


def fill(rows: list[dict], out: Path, day: str, run_id: str, get=net.get, limit: int | None = None) -> list[dict]:
    """Inbox uploads (kb/archive_agent/README.md, "The inbox contract") of the verified supplements the
    archive lacks. Each file is fetched again and kept only if its sha256 is the reference's."""
    done = []
    for n, r in enumerate(x for x in rows if x["missing"]):
        if limit is not None and len(done) >= limit:
            break
        d = out / "inbox" / day / f"supp-{run_id}-{n}"
        entries, log = [], []
        for s in r["supplements"]:
            if s["archived"] or not s.get("sha256"):
                continue
            for url in s["urls"]:
                status, ctype, body, final = get(url, delay=1.0, timeout=180)
                if status == 200 and sha256(body) == s["sha256"]:
                    d.mkdir(parents=True, exist_ok=True)
                    name = f"{len(entries) + 1:02d}-{re.sub(r'[^A-Za-z0-9._-]+', '_', norm_name(s['name']))[:120]}"
                    (d / name).write_bytes(body)
                    entries.append({"name": name, "url": url, "retrieved_at": now(), "role_hint": "supplement",
                                    "licence": r.get("licence"), "licence_evidence": r.get("licence") and "PMC OA licence_code"})
                    break
                log.append({"name": s["name"], "url": url, "status": status,
                            "reason": "bytes differ from the reference" if status == 200 else "fetch failed"})
        if entries:
            (d / "upload.json").write_text(json.dumps({
                "work_id": r["work_id"], "title": r["title"], "requested_by": "supplement_truth fill",
                "notify_url": None, "files": entries}, indent=1) + "\n")
        done.append({"work_id": r["work_id"], "uploaded": len(entries), "missing": len(r["missing"]), "failed": log})
    return done


def now() -> str:
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_fill(args) -> None:
    import datetime as dt
    rows = [json.loads(line) for line in open(args.truth) if line.strip()]
    day = dt.date.today().isoformat()
    res = fill(rows, Path(args.out), day, args.run_id, limit=args.limit)
    Path(args.out, "fill.jsonl").write_text("".join(json.dumps(x) + "\n" for x in res))
    print(f"{sum(x['uploaded'] > 0 for x in res)} uploads, {sum(x['uploaded'] for x in res)} files; "
          f"{sum(len(x['failed']) for x in res)} fetches failed")


def cmd_report(args) -> None:
    rows = [json.loads(line) for line in open(args.truth) if line.strip()]
    for split in ("dev", "test", "all"):
        rs = [r for r in rows if split == "all" or r["split"] == split]
        offered = [r for r in rs if r["supplements"]]
        files = sum(len(r["supplements"]) for r in rs)
        held = sum(len(r["supplements"]) - len(r["missing"]) for r in rs)
        print(f"{split}: {len(rs)} papers, {len(offered)} offer supplements ({files} files); the archive holds "
              f"{held} of them, complete for {sum(1 for r in offered if not r['missing'])} papers; "
              f"{files - held} files missing ({sum(len(r['missing']) for r in rs if r.get('bundle_unverified'))} "
              f"of them may be inside an archived Europe PMC bundle that could not be fetched to check)")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("harvest")
    h.add_argument("--papers", default=str(ROOT / "kb/archive_agent/eval-set/papers.jsonl"))
    h.add_argument("--out", required=True)
    h.add_argument("--limit", type=int)
    h.add_argument("--only", nargs="*")
    h.add_argument("--preprint-pages", help="bioRxiv/medRxiv supplement lists read in a browser (see PREPRINT_PAGES)")
    h.set_defaults(func=cmd_harvest)
    fl = sub.add_parser("fill", help="inbox uploads of the verified supplements the archive lacks")
    fl.add_argument("--truth", default=str(REFERENCE))
    fl.add_argument("--out", required=True)
    fl.add_argument("--run-id", default="local")
    fl.add_argument("--limit", type=int)
    fl.set_defaults(func=cmd_fill)
    r = sub.add_parser("report")
    r.add_argument("--truth", default=str(REFERENCE))
    r.set_defaults(func=cmd_report)
    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
