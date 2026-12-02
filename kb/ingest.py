"""Ingest one paper into the archive, source store, text layers, and candidate rows.

Usage:
    python3 kb/ingest.py <address-or-DOI-or-file> [--out <dir>] [--root <dir>] [--date <YYYY-MM-DD>] [--json]

Preference order for structured copies:
1. Europe PMC full-text XML (by DOI or PMCID)
2. Publisher or preprint server HTML
3. Linked supplementary spreadsheets and CSV/TSV files
4. PDF last

When Node dependencies (node_modules/.bin/tsx) are installed, network fetching,
archiving, licence classification, record writes, layer building, and table
reading all delegate to the repository TypeScript CLIs. When running in the
Python-only environment (such as the kb CI job on local fixtures), local files
and directories are processed deterministically without network access.
"""
from __future__ import annotations

import argparse
import dataclasses
import gzip
import hashlib
import html
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

KB_DIR = Path(__file__).resolve().parent
REPO_ROOT = KB_DIR.parent
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))

import identity  # noqa: E402

SCHEMA_VERSION = "1"
KB_INGEST_VERSION = "1"

DOI_PATTERN = re.compile(r"(10\.\d{4,9}/[^\s<>\"'`\]\)]+)", re.IGNORECASE)
PMCID_PATTERN = re.compile(r"\b(PMC\d{4,10})\b", re.IGNORECASE)
ARXIV_URL_PATTERN = re.compile(
    r"arxiv\.org/(?:abs|pdf|html|src)/(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7})(v\d+)?(?:\.pdf)?",
    re.IGNORECASE,
)
RXIV_URL_PATTERN = re.compile(
    r"(?:bio|med)rxiv\.org/content/(?:(?:bio|med)rxiv/)?(?:early/\d{4}/\d{2}/\d{2}/)?(10\.\d{4,9}/[^/?#\s]+?)(v\d+)?(?:\.(?:full(?:\.pdf)?(?:\+html)?|abstract))?(?:[?#].*)?$",
    re.IGNORECASE,
)
SUPPLEMENT_EXTS = (".xlsx", ".xlsm", ".xls", ".csv", ".tsv")
DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
HEAD_AND_TAIL_RE = re.compile(r"^([^(\[±]+?)\s*(?:±\s*(.+)|\((.+)\))$")
NOT_REPORTED_TOKENS = frozenset({"", "-", "--", "---", "\u2014", "\u2013", "na", "n/a", "nd", "n/d", "nr", "n/r", "none", "null", "nan"})
NOT_RETRIEVABLE_REASONS = frozenset({
    "http_error",
    "network_error",
    "timeout",
    "rate_limited",
    "host_stopped",
    "paywalled_not_held",
    "interstitial_body",
    "text_below_threshold",
})


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            h.update(chunk)
    return h.hexdigest()


def tsx_bin() -> Path | None:
    candidate = REPO_ROOT / "node_modules" / ".bin" / "tsx"
    return candidate if candidate.is_file() else None


def clean_doi(raw: str) -> str:
    text = re.sub(r"^(?:https?://)?(?:dx\.)?doi\.org/", "", raw.strip(), flags=re.IGNORECASE)
    text = re.sub(r"^doi:\s*", "", text, flags=re.IGNORECASE)
    return urllib.parse.unquote(text).strip().rstrip(".,;:/").lower()


def is_valid_doi(value: str) -> bool:
    return bool(re.match(r"^10\.\d{4,9}/\S+$", value))


def default_retrieved_at(date_str: str | None) -> str:
    if date_str:
        return f"{date_str}T00:00:00Z"
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:64] or "paper"


def display_target(path: Path, root: Path) -> str:
    resolved = path.resolve()
    for base in (root.resolve(), REPO_ROOT.resolve()):
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue
    return str(path)
def local_url_for_path(path: Path, root: Path) -> str:
    """Return a deterministic public-shaped URL for a local file when no remote URL exists."""
    rel = display_target(path, root)
    encoded = "/".join(urllib.parse.quote(part) for part in rel.split("/"))
    return f"https://inbox.rewire.it/local/{encoded}"


def classify_local_bytes(path: Path, data: bytes) -> str:
    suffix = path.suffix.lower()
    if data.startswith(b"%PDF-") or suffix == ".pdf":
        return "pdf"
    if suffix in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv"):
        return "supplement"
    if data.startswith(b"PK\x03\x04"):
        return "supplement"
    head = data[:4096].lstrip()
    if suffix in (".xml", ".nxml") or head.startswith(b"<?xml") or head.startswith(b"<article"):
        return "jats_xml"
    if suffix in (".html", ".htm") or head.lower().startswith((b"<!doctype html", b"<html")):
        return "html"
    return "unknown"


def extract_xml_metadata(data: bytes) -> dict[str, str]:
    meta: dict[str, str] = {}
    text = data.decode("utf-8", errors="replace")
    doi_m = re.search(r'<article-id[^>]*pub-id-type=["\']doi["\'][^>]*>\s*([^<\s]+)\s*</article-id>', text, re.IGNORECASE)
    if doi_m:
        doi = clean_doi(doi_m.group(1))
        if is_valid_doi(doi):
            meta["doi"] = doi
    pmc_m = re.search(r'<article-id[^>]*pub-id-type=["\']pmc(?:id)?["\'][^>]*>\s*(?:PMC)?(\d+)\s*</article-id>', text, re.IGNORECASE)
    if pmc_m:
        meta["pmcid"] = f"PMC{pmc_m.group(1)}"
    title_m = re.search(r"<article-title[^>]*>([\s\S]*?)</article-title>", text, re.IGNORECASE)
    if title_m:
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(title_m.group(1)))).strip()
        if title:
            meta["title"] = title[:500]
    return meta


class _HtmlMetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, str] = {}
        self.links: list[str] = []
        self._in_title = False
        self._title_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "meta":
            name = (attr_map.get("name") or attr_map.get("property") or "").lower()
            content = attr_map.get("content", "").strip()
            if not content:
                return
            if name in ("citation_doi", "dc.identifier", "prism.doi") and "doi" not in self.meta:
                doi = clean_doi(content)
                if is_valid_doi(doi):
                    self.meta["doi"] = doi
            elif name in ("citation_title", "dc.title", "og:title") and "title" not in self.meta:
                self.meta["title"] = re.sub(r"\s+", " ", content).strip()[:500]
            elif name == "citation_pdf_url" and "pdf_url" not in self.meta:
                self.meta["pdf_url"] = content
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href:
                self.links.append(href)
        elif t == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)

    def title_text(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._title_parts)).strip()[:500]


def extract_html_metadata(data: bytes, base_url: str | None = None) -> tuple[dict[str, str], list[str]]:
    parser = _HtmlMetaParser()
    try:
        parser.feed(data.decode("utf-8", errors="replace"))
    except Exception:
        pass
    meta = dict(parser.meta)
    if "title" not in meta:
        title = parser.title_text()
        if title:
            meta["title"] = title
    if "pdf_url" in meta and base_url:
        meta["pdf_url"] = urllib.parse.urljoin(base_url, meta["pdf_url"])
    supplements: list[str] = []
    seen: set[str] = set()
    for href in parser.links:
        resolved = urllib.parse.urljoin(base_url, href) if base_url else href
        parsed = urllib.parse.urlparse(resolved)
        if parsed.scheme in ("http", "https") and parsed.path.lower().endswith(SUPPLEMENT_EXTS):
            if resolved not in seen:
                seen.add(resolved)
                supplements.append(resolved)
    return meta, supplements


def extract_xml_supplements(data: bytes, base_url: str | None = None) -> list[str]:
    text = data.decode("utf-8", errors="replace")
    supplements: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r'(?:xlink:)?href\s*=\s*["\']([^"\']+)["\']', text, re.IGNORECASE):
        href = html.unescape(match.group(1)).strip()
        if not href:
            continue
        resolved = urllib.parse.urljoin(base_url, href) if (base_url and not href.startswith(("http://", "https://"))) else href
        parsed = urllib.parse.urlparse(resolved)
        if parsed.scheme in ("http", "https") and parsed.path.lower().endswith(SUPPLEMENT_EXTS):
            if resolved not in seen:
                seen.add(resolved)
                supplements.append(resolved)
    return supplements


def load_sources(root: Path) -> list[dict[str, Any]]:
    path = root / "data" / "entities" / "sources.jsonl"
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                out.append(json.loads(line))
    return out


def index_sources_by_key(sources: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for rec in sources:
        skey = identity.source_key(rec)
        if skey not in by_key:
            by_key[skey] = rec
    return by_key


def read_manifest_map(root: Path) -> dict[str, dict[str, Any]]:
    manifest_dir = root / "data" / "archive" / "objects"
    rows: dict[str, dict[str, Any]] = {}
    if not manifest_dir.is_dir():
        return rows
    for shard in sorted(manifest_dir.glob("*.jsonl")):
        with shard.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    row = json.loads(line)
                    rows[row["sha256"]] = row
    return rows


def find_archived_for_source(source_id: str, source_rec: dict[str, Any] | None, manifest: dict[str, dict[str, Any]]) -> str | None:
    """Return the archived exact-bytes sha256 for a source ID if present in the manifest."""
    pinned = (source_rec or {}).get("attributes", {}).get("artifact_sha256")
    if isinstance(pinned, str) and pinned in manifest:
        row = manifest[pinned]
        if row.get("layer") == "exact-bytes" and source_id in (row.get("source_ids") or []):
            return pinned
    candidates = [
        row["sha256"]
        for row in manifest.values()
        if row.get("layer") == "exact-bytes" and source_id in (row.get("source_ids") or [])
    ]
    return sorted(candidates)[0] if candidates else None


def cache_path(sha256: str, root: Path) -> Path:
    cache_env = os.environ.get("ARCHIVE_CACHE")
    base = Path(cache_env) if cache_env else (root / "data" / "archive" / "cache")
    return base / sha256[:2] / f"{sha256}.gz"


def has_cached_object(sha256: str, root: Path) -> bool:
    p = cache_path(sha256, root)
    if not p.is_file():
        return False
    try:
        expanded = gzip.decompress(p.read_bytes())
        return sha256_bytes(expanded) == sha256
    except Exception:
        return False


def run_tsx(args: list[str], cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    tsx = tsx_bin()
    if tsx is None:
        raise RuntimeError("node_modules/.bin/tsx is not installed")
    return subprocess.run(
        [str(tsx), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def try_hydrate_object(sha256: str, root: Path) -> bool:
    if has_cached_object(sha256, root):
        return True
    if tsx_bin() is None:
        return False
    res = run_tsx(["scripts/archive/cli.ts", "pull", "--from", "release", "--key", sha256, "--root", str(root), "--quiet"])
    if res.returncode == 0 and has_cached_object(sha256, root):
        return True
    if all(os.environ.get(k) for k in ("R2_ACCOUNT_ID", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")):
        res_r2 = run_tsx(["scripts/archive/cli.ts", "pull", "--from", "r2", "--key", sha256, "--root", str(root), "--quiet"])
        if res_r2.returncode == 0 and has_cached_object(sha256, root):
            return True
    return False


def parse_input_target(target: str, existing_sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Identify whether target is a DOI, PMCID, or URL, plus pre-known metadata."""
    cleaned = target.strip()
    doi: str | None = None
    pmcid: str | None = None
    url: str | None = None
    preprint_url: str | None = None

    if re.match(r"^PMC\d+$", cleaned, re.IGNORECASE):
        pmcid = cleaned.upper()
        url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
    elif re.match(r"^(?:doi:\s*)?10\.\d{4,9}/\S+$", cleaned, re.IGNORECASE):
        doi = clean_doi(cleaned)
        url = f"https://doi.org/{doi}"
    elif re.match(r"^https?://", cleaned, re.IGNORECASE):
        url = cleaned
        doi_m = re.match(r"^https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/\S+)$", cleaned, re.IGNORECASE)
        if doi_m:
            doi = clean_doi(doi_m.group(1))
        pmc_m = re.search(r"(?:pmc\.ncbi\.nlm\.nih\.gov/articles|europepmc\.org/(?:article/PMC|webservices/rest))/(PMC\d+)", cleaned, re.IGNORECASE)
        if pmc_m:
            pmcid = pmc_m.group(1).upper()
        rxiv_m = RXIV_URL_PATTERN.search(cleaned)
        if rxiv_m:
            doi = clean_doi(rxiv_m.group(1))
            preprint_url = cleaned
        ax_m = ARXIV_URL_PATTERN.search(cleaned)
        if ax_m:
            ax_id = ax_m.group(1).lower()
            doi = f"10.48550/arxiv.{ax_id}"
            preprint_url = cleaned
    else:
        raise ValueError(f"Input is neither an existing path, a DOI, a PMCID, nor an HTTP(S) URL: {target}")

    # Enrich DOI / PMCID from existing store sources matching this URL or DOI.
    norm_target = identity.normalise_address(url) if url else ""
    for rec in existing_sources:
        attrs = rec.get("attributes") or {}
        rec_doi = clean_doi(str(attrs.get("doi") or ""))
        urls = [attrs.get("url"), attrs.get("artifact_url"), attrs.get("original_url")]
        if doi and rec_doi == doi and not pmcid:
            for u in urls:
                if isinstance(u, str):
                    m = PMCID_PATTERN.search(u)
                    if m:
                        pmcid = m.group(1).upper()
                        break
        elif url and not doi:
            if any(isinstance(u, str) and identity.normalise_address(u) == norm_target for u in urls):
                if is_valid_doi(rec_doi):
                    doi = rec_doi
                for u in urls:
                    if isinstance(u, str):
                        m = PMCID_PATTERN.search(u)
                        if m and not pmcid:
                            pmcid = m.group(1).upper()

    return {"doi": doi, "pmcid": pmcid, "url": url, "preprint_url": preprint_url}


def make_source_descriptor(
    *,
    url: str,
    artifact_url: str,
    sha256: str,
    media_type: str,
    title: str,
    version: str,
    doi: str | None = None,
    publication_status: str | None = None,
    source_type: str | None = None,
    retrieved_at: str | None = None,
) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "url": url,
        "artifact_url": artifact_url,
        "artifact_sha256": sha256,
        "media_type": media_type,
        "retrieved_at": retrieved_at or default_retrieved_at(None),
        "version": version,
        "missing_metadata": {"licence": {"reason": "unextracted"}},
    }
    if doi and is_valid_doi(doi):
        attrs["doi"] = doi
    if publication_status:
        attrs["publication_status"] = publication_status
    if source_type:
        attrs["source_type"] = source_type
    return {
        "kind": "source",
        "name": title[:500] or artifact_url[:500],
        "description": "Primary source archived by kb/ingest.py.",
        "status": "discovered",
        "facets": {},
        "source_ids": [],
        "links": [],
        "attributes": attrs,
    }


def infer_publication_status(url: str) -> str | None:
    host = urllib.parse.urlparse(url).hostname or ""
    host = host.lower()
    if any(host == h or host.endswith(f".{h}") for h in ("biorxiv.org", "medrxiv.org", "arxiv.org", "chemrxiv.org")):
        return "preprint"
    if any(host == h or host.endswith(f".{h}") for h in ("ebi.ac.uk", "ncbi.nlm.nih.gov", "nature.com", "oup.com", "science.org", "plos.org", "pnas.org", "mdpi.com", "elifesciences.org")):
        return "peer_reviewed"
    return None


def infer_version(url: str, kind: str) -> str:
    rxiv = re.search(r"(?:bio|med)rxiv\.org/content/(?:[^/]+/)?(10\.\d+/[\d.]+)(v\d+)", url, re.IGNORECASE)
    if rxiv:
        return f"preprint {rxiv.group(2).lower()}"
    ax = ARXIV_URL_PATTERN.search(url)
    if ax and ax.group(2):
        return f"arXiv {ax.group(1)}{ax.group(2).lower()}"
    if kind == "europepmc_xml":
        return "Europe PMC fullTextXML"
    if kind == "jats_xml":
        return "JATS XML"
    if kind == "html":
        return "HTML copy"
    if kind == "supplement":
        return f"Supplementary file ({Path(urllib.parse.urlparse(url).path).name or 'table'})"
    if kind == "pdf":
        return "PDF full text"
    return "Primary artifact"


# ---- Python-only offline archiving & table extraction fallback (used when node_modules is absent) ----

def py_put_object(raw_bytes: bytes, root: Path) -> tuple[str, bool]:
    digest = sha256_bytes(raw_bytes)
    dest = cache_path(digest, root)
    if has_cached_object(digest, root):
        return digest, False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{digest}.{os.getpid()}.tmp")
    tmp.write_bytes(gzip.compress(raw_bytes, compresslevel=9))
    tmp.replace(dest)
    return digest, True


def py_upsert_manifest(
    *,
    sha256: str,
    raw_bytes: bytes,
    media_type: str,
    origin: str,
    requested_url: str | None,
    source_id: str,
    retrieved_at: str,
    root: Path,
) -> None:
    shard_dir = root / "data" / "archive" / "objects"
    shard_dir.mkdir(parents=True, exist_ok=True)
    shard_file = shard_dir / f"{sha256[0]}.jsonl"
    rows: list[dict[str, Any]] = []
    if shard_file.is_file():
        for line in shard_file.read_text("utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    for i, existing in enumerate(rows):
        if existing["sha256"] == sha256:
            merged = sorted(set(existing.get("source_ids") or []) | {source_id})
            if merged == sorted(existing.get("source_ids") or []):
                return
            rows[i] = {**existing, "source_ids": merged}
            break
    else:
        rows.append({
            "archive_tier": "t4-private",
            "bytes": len(raw_bytes),
            "derivation": None,
            "derived_from": None,
            "exposure": "policy",
            "first_seen_at": retrieved_at,
            "layer": "exact-bytes",
            "media_type": media_type,
            "mirrors": [],
            "observed_licence": None,
            "origin": origin,
            "previous_path": None,
            "requested_url": requested_url if requested_url and requested_url != origin else None,
            "sha256": sha256,
            "source_ids": [source_id],
            "store": "local-cache",
            "visibility": "restricted",
        })
    rows.sort(key=lambda r: r["sha256"])
    text = "".join(canonical_json(r) + "\n" for r in rows)
    shard_file.write_text(text, encoding="utf-8")


def py_add_source_record(record: dict[str, Any], batch_dir: str, root: Path) -> bool:
    sources_path = root / "data" / "entities" / "sources.jsonl"
    sources_path.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict[str, Any]] = load_sources(root)
    for rec in existing:
        if rec["id"] == record["id"]:
            return False
    existing.append(record)
    existing.sort(key=lambda r: r["id"])
    sources_path.write_text("".join(compact_json(r) + "\n" for r in existing), encoding="utf-8")

    rec_line = compact_json(record)
    rec_sha = hashlib.sha256(rec_line.encode("utf-8")).hexdigest()
    shard = hashlib.sha256(record["id"].encode("utf-8")).hexdigest()[0]
    prov_dir = root / "data" / "provenance" / "records"
    prov_dir.mkdir(parents=True, exist_ok=True)
    prov_file = prov_dir / f"{shard}.jsonl"
    prov_rows: list[dict[str, Any]] = []
    if prov_file.is_file():
        for line in prov_file.read_text("utf-8").splitlines():
            if line.strip():
                prov_rows.append(json.loads(line))
    prov_rows = [r for r in prov_rows if r["id"] != record["id"]]
    prov_rows.append({
        "id": record["id"],
        "sha256": rec_sha,
        "added_in": batch_dir,
        "added_by": "records:add",
        "changed_by": [],
    })
    prov_rows.sort(key=lambda r: r["id"])
    prov_file.write_text("".join(compact_json(r) + "\n" for r in prov_rows), encoding="utf-8")
    return True


def _py_read_cell_value(printed: str) -> tuple[str, str | None] | None:
    s = re.sub(r"\s+", " ", printed).strip()
    if s.lower() in NOT_REPORTED_TOKENS:
        return None
    if DECIMAL_RE.match(s):
        return s, None
    if s.endswith("%") and DECIMAL_RE.match(s[:-1].strip()):
        return s[:-1].strip(), None
    m = HEAD_AND_TAIL_RE.match(s)
    if m:
        head = m.group(1).strip()
        tail = (m.group(2) or m.group(3) or "").strip()
        if DECIMAL_RE.match(head):
            return head, tail or None
        if head.endswith("%") and DECIMAL_RE.match(head[:-1].strip()):
            return head[:-1].strip(), tail or None
    return None


@dataclasses.dataclass
class _PyTable:
    index: int
    label: str
    caption: str
    headers: list[list[str]]
    rows: list[list[str]]


class _MarkupTableParser(HTMLParser):
    def __init__(self, xml_mode: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.xml_mode = xml_mode
        self.tables: list[_PyTable] = []
        self._text_parts: list[str] = []
        self._skip_depth = 0
        self._skip_tags = {"processing-meta", "inline-graphic"} if xml_mode else {
            "script", "style", "noscript", "template", "svg", "canvas", "iframe", "nav", "header", "footer", "aside", "dialog"
        }
        self._in_wrap = False
        self._wrap_label = ""
        self._wrap_caption = ""
        self._capture: str | None = None
        self._capture_buf: list[str] = []
        self._cur_table: dict[str, Any] | None = None
        self._in_thead = False
        self._cur_row: dict[str, Any] | None = None
        self._cur_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._skip_tags:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "table-wrap":
            self._in_wrap = True
            self._wrap_label = ""
            self._wrap_caption = ""
        elif t == "table":
            self._cur_table = {
                "index": len(self.tables),
                "label": self._wrap_label,
                "caption": self._wrap_caption,
                "header_rows": [],
                "body_rows": [],
            }
        elif t in ("label", "caption") and (self._cur_table is not None or self._in_wrap):
            self._capture = t
            self._capture_buf = []
        elif self._cur_table is not None:
            if t == "thead":
                self._in_thead = True
            elif t == "tr":
                self._cur_row = {"cells": [], "is_thead": self._in_thead, "all_th": True}
            elif t in ("td", "th") and self._cur_row is not None:
                if t == "td":
                    self._cur_row["all_th"] = False
                self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._skip_tags and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t in ("label", "caption") and self._capture == t:
            val = re.sub(r"\s+", " ", "".join(self._capture_buf)).strip()
            if self._cur_table is not None:
                if not self._cur_table[t]:
                    self._cur_table[t] = val
            elif self._in_wrap:
                if t == "label" and not self._wrap_label:
                    self._wrap_label = val
                elif t == "caption" and not self._wrap_caption:
                    self._wrap_caption = val
            self._capture = None
            self._capture_buf = []
        elif self._cur_table is not None:
            if t in ("td", "th") and self._cur_cell is not None and self._cur_row is not None:
                self._cur_row["cells"].append(re.sub(r"\s+", " ", "".join(self._cur_cell)).strip())
                self._cur_cell = None
            elif t == "tr" and self._cur_row is not None:
                cells = self._cur_row["cells"]
                if cells:
                    if (self._cur_row["is_thead"] or self._cur_row["all_th"]) and not self._cur_table["body_rows"]:
                        self._cur_table["header_rows"].append(cells)
                    else:
                        self._cur_table["body_rows"].append(cells)
                self._cur_row = None
            elif t == "thead":
                self._in_thead = False
            elif t == "table":
                self.tables.append(_PyTable(
                    index=self._cur_table["index"],
                    label=self._cur_table["label"],
                    caption=self._cur_table["caption"],
                    headers=self._cur_table["header_rows"],
                    rows=self._cur_table["body_rows"],
                ))
                self._cur_table = None
        elif t == "table-wrap":
            self._in_wrap = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        self._text_parts.append(data)
        if self._capture is not None:
            self._capture_buf.append(data)
        if self._cur_cell is not None:
            self._cur_cell.append(data)


def _py_extract_xlsx(raw_bytes: bytes, source_id: str, obj_sha: str) -> tuple[list[dict[str, Any]], int]:
    """Minimal pure-Python XLSX table reader when Node tools are absent."""
    import io

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root_el = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root_el:
                shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"))
        sheet_names: list[tuple[str, str]] = []
        if "xl/workbook.xml" in zf.namelist():
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            for i, sh in enumerate(wb.iter()):
                if sh.tag.endswith("}sheet") or sh.tag == "sheet":
                    name = sh.attrib.get("name", f"Sheet{i + 1}")
                    sheet_names.append((name, f"xl/worksheets/sheet{len(sheet_names) + 1}.xml"))
        if not sheet_names:
            for p in sorted(zf.namelist()):
                if p.startswith("xl/worksheets/sheet") and p.endswith(".xml"):
                    sheet_names.append((Path(p).stem, p))
        layer_sha = sha256_bytes(raw_bytes)
        candidates: list[dict[str, Any]] = []
        tables_count = 0
        for s_idx, (sheet_name, part_path) in enumerate(sheet_names, 1):
            if part_path not in zf.namelist():
                continue
            tables_count += 1
            ws = ET.fromstring(zf.read(part_path))
            grid_rows: list[list[str]] = []
            for row_el in ws.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                vals: list[str] = []
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ctype = c_el.attrib.get("t", "")
                    val_text = ""
                    for child in c_el:
                        if child.tag.endswith("}v") or child.tag == "v":
                            raw_v = child.text or ""
                            val_text = shared[int(raw_v)] if ctype == "s" and raw_v.isdigit() else raw_v
                        elif child.tag.endswith("}is") or child.tag == "is":
                            val_text = "".join(x.text or "" for x in child.iter() if x.tag.endswith("}t") or x.tag == "t")
                    vals.append(val_text.strip())
                if vals:
                    grid_rows.append(vals)
            if len(grid_rows) < 2:
                continue
            headers = grid_rows[0]
            for r_i, row_vals in enumerate(grid_rows[1:], 2):
                row_label = row_vals[0] if len(row_vals) > 1 else ""
                start_col = 1 if len(row_vals) > 1 else 0
                for c_i in range(start_col, len(row_vals)):
                    parsed = _py_read_cell_value(row_vals[c_i])
                    if parsed is None:
                        continue
                    num_val, spread = parsed
                    col_head = headers[c_i] if c_i < len(headers) else ""
                    cid = hashlib.sha256(
                        f"{source_id}\u0000{layer_sha}\u0000sheet_cell\u0000{s_idx}\u0000{r_i}\u0000{c_i + 1}".encode("utf-8")
                    ).hexdigest()[:16]
                    candidates.append({
                        "candidate_id": cid,
                        "source_id": source_id,
                        "layer_sha256": layer_sha,
                        "normaliser": "ooxml-sheet-tsv@1",
                        "route": "sheet_cell",
                        "anchor": {"kind": "sheet", "index": s_idx, "label": sheet_name, "caption": ""},
                        "position": {"row": r_i, "column": c_i + 1, "basis": "a1"},
                        "row_label": row_label,
                        "column_header": [col_head] if col_head else [],
                        "printed_value": row_vals[c_i],
                        "numeric_value": num_val,
                        "uncertainty_printed": spread,
                        "source_locator": f"sheet '{sheet_name}', row '{row_label}', column '{col_head}'",
                    })
        return candidates, tables_count


def py_extract_source(
    *,
    source_id: str,
    copy_kind: str,
    raw_bytes: bytes,
    obj_sha: str,
    root: Path,
) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]]]:
    """Deterministic Python-only layer and candidate extraction when Node tools are unavailable."""
    refusals: list[dict[str, Any]] = []
    if copy_kind == "pdf":
        refusals.append({
            "copy_kind": "pdf",
            "target": source_id,
            "reason": "no_grid_for_normaliser",
            "detail": "PDF text layer has no table column grid; zero candidates emitted.",
        })
        return [], 0, refusals
    if copy_kind == "supplement":
        if raw_bytes.startswith(b"PK\x03\x04"):
            cands, tcount = _py_extract_xlsx(raw_bytes, source_id, obj_sha)
            return cands, tcount, refusals
        refusals.append({
            "copy_kind": "supplement",
            "target": source_id,
            "reason": "no_grid_for_normaliser",
            "detail": "Delimited text file has no grid normaliser.",
        })
        return [], 0, refusals
    if copy_kind not in ("jats_xml", "europepmc_xml", "html"):
        refusals.append({
            "copy_kind": copy_kind,
            "target": source_id,
            "reason": "unsupported_format",
            "detail": f"No table extractor for {copy_kind}.",
        })
        return [], 0, refusals

    is_xml = copy_kind in ("jats_xml", "europepmc_xml")
    normaliser = "europepmc-fulltext-xml@1" if is_xml else "html-text@1"
    parser = _MarkupTableParser(xml_mode=is_xml)
    parser.feed(raw_bytes.decode("utf-8", errors="replace"))
    layer_text = re.sub(r"\s+", " ", " ".join(parser._text_parts)).strip()
    layer_sha = hashlib.sha256(layer_text.encode("utf-8")).hexdigest()

    # Record minimal deterministic layer registry entry for the object if not present.
    reg_path = root / "data" / "omics" / "layers" / "registry.jsonl"
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_rows: list[dict[str, Any]] = []
    if reg_path.is_file():
        for line in reg_path.read_text("utf-8").splitlines():
            if line.strip():
                reg_rows.append(json.loads(line))
    if not any(r.get("object_sha256") == obj_sha and r.get("normaliser") == normaliser for r in reg_rows):
        reg_rows.append({
            "bytes": len(layer_text.encode("utf-8")),
            "container_path": None,
            "derivation": normaliser,
            "derived_from": obj_sha,
            "encoding": "utf-8",
            "identity": False,
            "layer_sha256": layer_sha,
            "media_type": "application/xml" if is_xml else "text/html",
            "metrics": {"characters": len(layer_text)},
            "normaliser": normaliser,
            "object_sha256": obj_sha,
            "sanity": "pass",
            "sanity_reasons": [],
            "source_ids": [source_id],
            "store": "local-cache",
            "tool": normaliser,
            "tool_version": "1",
            "visibility": "restricted",
        })
        reg_rows.sort(key=lambda r: (r["layer_sha256"], r["object_sha256"], r.get("container_path") or ""))
        reg_path.write_text("".join(canonical_json(r) + "\n" for r in reg_rows), encoding="utf-8")

    candidates: list[dict[str, Any]] = []
    for table in parser.tables:
        header_rows = len(table.headers)
        col_headers = table.headers[-1] if table.headers else []
        for r_idx, row_vals in enumerate(table.rows):
            row_label = row_vals[0] if len(row_vals) > 1 else ""
            start_col = 1 if len(row_vals) > 1 else 0
            for c_idx in range(start_col, len(row_vals)):
                cell_text = row_vals[c_idx]
                parsed = _py_read_cell_value(cell_text)
                if parsed is None:
                    continue
                num_val, spread = parsed
                col_head = col_headers[c_idx] if c_idx < len(col_headers) else ""
                abs_row = header_rows + r_idx
                cid = hashlib.sha256(
                    f"{source_id}\u0000{layer_sha}\u0000grid_cell\u0000{table.index}\u0000{abs_row}\u0000{c_idx}".encode("utf-8")
                ).hexdigest()[:16]
                tab_ident = re.sub(r"^\s*(?:table|tab\.?)\s*", "", table.label, flags=re.IGNORECASE).strip()
                if not tab_ident:
                    m_cap = re.match(r"^\s*(?:table|tab\.?)\s*([A-Za-z]?\d+[A-Za-z]?(?:\.\d+)?)\b", table.caption, re.IGNORECASE)
                    tab_ident = m_cap.group(1) if m_cap else ""
                loc_parts = []
                if tab_ident:
                    loc_parts.append(f"Table {tab_ident}")
                if row_label:
                    loc_parts.append(f"row '{row_label}'")
                if col_head:
                    loc_parts.append(f"column '{col_head}'")
                loc_parts.append(f"layer {layer_sha[:12]}")
                candidates.append({
                    "anchor": {"caption": table.caption, "index": table.index, "kind": "table", "label": table.label},
                    "candidate_id": cid,
                    "column_header": [col_head] if col_head else [],
                    "grid_layer_sha256": None,
                    "header_rule": None,
                    "header_source": "markup" if header_rows > 0 else "none",
                    "layer_sha256": layer_sha,
                    "normaliser": normaliser,
                    "numeric_value": num_val,
                    "position": {"basis": "grid", "column": c_idx, "row": abs_row},
                    "printed_value": cell_text,
                    "route": "grid_cell",
                    "row_label": row_label,
                    "source_id": source_id,
                    "source_locator": ", ".join(loc_parts),
                    "uncertainty_printed": spread,
                })
    return candidates, len(parser.tables), refusals


# ---- End-to-end ingestion orchestration ----

def ts_fetch_url(
    *,
    root: Path,
    route: str,
    url: str | None = None,
    doi: str | None = None,
    has_doi: bool = False,
) -> dict[str, Any]:
    args = ["scripts/archive/cli.ts", "fetch-url", "--root", str(root), "--route", route, "--json"]
    if url:
        args.extend(["--url", url])
    if doi:
        args.extend(["--doi", doi])
    if has_doi or doi:
        args.append("--has-doi")
    proc = run_tsx(args)
    if proc.returncode != 0:
        raise RuntimeError(f"archive fetch-url failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout)


def ts_adopt_file(
    *,
    root: Path,
    file_path: Path,
    source_id: str,
    origin: str,
    requested_url: str | None,
    media_type: str,
    remove_source: bool,
    receipt_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    args = [
        "scripts/archive/cli.ts",
        "adopt",
        "--root", str(root),
        "--file", str(file_path),
        "--source-id", source_id,
        "--origin", origin,
        "--media-type", media_type,
        "--json",
    ]
    if requested_url:
        args.extend(["--requested-url", requested_url])
    if remove_source:
        args.append("--remove-source")
    if receipt_meta is not None:
        args.append("--receipt")
        args.extend(["--route", str(receipt_meta.get("route") or "direct")])
        args.extend(["--outcome", str(receipt_meta.get("outcome") or "stored")])
        if receipt_meta.get("http_status") is not None:
            args.extend(["--http-status", str(receipt_meta["http_status"])])
        if receipt_meta.get("content_type"):
            args.extend(["--content-type", str(receipt_meta["content_type"])])
        if receipt_meta.get("reason"):
            args.extend(["--reason", str(receipt_meta["reason"])])
    proc = run_tsx(args)
    if proc.returncode != 0:
        raise RuntimeError(f"archive adopt failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout)


def ts_add_source_record(record: dict[str, Any], batch_label: str, root: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="ingest-batch-") as tmp:
        batch_file = Path(tmp) / "batch.jsonl"
        batch_file.write_text(compact_json(record) + "\n", encoding="utf-8")
        proc = run_tsx(["scripts/omics/records.ts", "add", str(batch_file), batch_label, "--root", str(root)])
        if proc.returncode != 0:
            raise RuntimeError(f"records add failed: {proc.stderr.strip() or proc.stdout.strip()}")


def ts_update_layers(object_hashes: list[str], root: Path) -> None:
    if not object_hashes:
        return
    args = ["scripts/omics/layers/cli.ts", "update", "--root", str(root), "--json"]
    for h in sorted(set(object_hashes)):
        args.extend(["--object", h])
    proc = run_tsx(args)
    if proc.returncode != 0:
        raise RuntimeError(f"layers update failed: {proc.stderr.strip() or proc.stdout.strip()}")


def ts_extract_source(
    source_id: str,
    root: Path,
    date_str: str,
    *,
    obj_sha: str | None = None,
    copy_kind: str = "unknown",
) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]]]:
    with tempfile.TemporaryDirectory(prefix="ingest-extract-") as tmp:
        proc = run_tsx([
            "scripts/omics/extract/cli.ts",
            source_id,
            "--root", str(root),
            "--out", tmp,
            "--batch", "run",
            "--date", date_str,
            "--json",
        ])
        if proc.returncode != 0:
            raise RuntimeError(f"extract failed for {source_id}: {proc.stderr.strip() or proc.stdout.strip()}")
        extract_dir = Path(tmp) / "run" / "extract"
        cand_file = extract_dir / "candidates.jsonl"
        cov_file = extract_dir / "coverage.json"
        candidates = [
            json.loads(line)
            for line in cand_file.read_text("utf-8").splitlines()
            if line.strip()
        ]
        tally = json.loads(cov_file.read_text("utf-8"))
        tables_count = sum(int(layer.get("tables", 0)) for layer in tally.get("layers", []))
        refusals: list[dict[str, Any]] = []
        for sk in tally.get("skipped", []):
            refusals.append({
                "copy_kind": sk.get("normaliser", "unknown"),
                "target": source_id,
                "reason": sk.get("reason", "skipped"),
                "detail": f"normaliser={sk.get('normaliser')}",
            })
        if obj_sha and not tally.get("layers") and not refusals:
            unsup_path = root / "data" / "omics" / "layers" / "unsupported.jsonl"
            if unsup_path.is_file():
                for line in unsup_path.read_text("utf-8").splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if row.get("object_sha256") == obj_sha:
                        refusals.append({
                            "copy_kind": copy_kind,
                            "target": source_id,
                            "reason": row.get("reason", "unsupported"),
                            "detail": f"object={obj_sha[:12]}",
                        })
        return candidates, tables_count, refusals


def gather_local_candidates(target_path: Path, root: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Collect and rank files from a local file or directory."""
    files = [target_path] if target_path.is_file() else sorted(
        p for p in target_path.iterdir() if p.is_file() and not p.name.startswith(".")
    )
    items: list[dict[str, Any]] = []
    work_meta: dict[str, str] = {}
    for f in files:
        raw = f.read_bytes()
        kind = classify_local_bytes(f, raw)
        file_url = local_url_for_path(f, root)
        meta: dict[str, str] = {}
        supps: list[str] = []
        if kind == "jats_xml":
            meta = extract_xml_metadata(raw)
            supps = extract_xml_supplements(raw, file_url)
        elif kind == "html":
            meta, supps = extract_html_metadata(raw, file_url)
        for k in ("doi", "pmcid", "title"):
            if k in meta and k not in work_meta:
                work_meta[k] = meta[k]
        items.append({
            "path": f,
            "kind": kind,
            "bytes": raw,
            "sha256": sha256_bytes(raw),
            "url": file_url,
            "meta": meta,
            "supplements": supps,
        })
    return items, work_meta


def tool_versions(use_ts: bool, saw_pdf: bool) -> dict[str, str]:
    versions: dict[str, str] = {
        "kb_ingest": KB_INGEST_VERSION,
        "python": platform.python_version(),
        "pipeline": "ts-archive-layers-extract" if use_ts else "python-offline",
    }
    if use_ts:
        node_proc = subprocess.run(["node", "--version"], capture_output=True, text=True, check=False)
        if node_proc.returncode == 0 and node_proc.stdout.strip():
            versions["node"] = node_proc.stdout.strip()
    if saw_pdf:
        if shutil.which("pdftotext"):
            try:
                pdf_proc = subprocess.run(["pdftotext", "-v"], capture_output=True, text=True, check=False)
                raw_ver = (pdf_proc.stderr or pdf_proc.stdout or "").splitlines()
                if raw_ver:
                    versions["pdftotext"] = raw_ver[0].strip()
            except OSError:
                versions["pdftotext"] = "unavailable"
        else:
            versions["pdftotext"] = "unavailable"
    return versions


def ingest(
    target: str,
    *,
    out_dir: Path | None = None,
    root: Path = REPO_ROOT,
    date_str: str | None = None,
) -> dict[str, Any]:
    root = root.resolve()
    use_ts = tsx_bin() is not None
    existing_sources = load_sources(root)
    sources_by_key = index_sources_by_key(existing_sources)
    manifest = read_manifest_map(root)
    retrieved_at = default_retrieved_at(date_str)
    extract_date = date_str or retrieved_at[:10]

    copies_log: list[dict[str, Any]] = []
    refusals: list[dict[str, Any]] = []
    acquired: list[dict[str, Any]] = []  # artifacts to archive + extract
    temp_files: list[Path] = []
    study_key_value = ""
    saw_pdf = False

    def register_or_reuse(
        *,
        copy_kind: str,
        origin_url: str,
        requested_url: str | None,
        file_path: Path | None,
        raw_bytes: bytes | None,
        incoming_sha: str | None,
        media_type: str,
        title: str,
        version: str,
        doi: str | None,
        pub_status: str | None,
        remove_temp: bool,
        receipt_meta: dict[str, Any] | None,
    ) -> dict[str, Any]:
        nonlocal sources_by_key, manifest
        norm_origin = identity.normalise_address(origin_url)
        if not doi:
            for rec in existing_sources:
                attrs = rec.get("attributes") or {}
                if attrs.get("artifact_member") or attrs.get("archive_member"):
                    continue
                rec_aurl = attrs.get("artifact_url") or attrs.get("url") or ""
                if isinstance(rec_aurl, str) and identity.normalise_address(rec_aurl) == norm_origin:
                    if isinstance(attrs.get("doi"), str) and is_valid_doi(clean_doi(attrs["doi"])):
                        doi = clean_doi(attrs["doi"])
                    if isinstance(attrs.get("version"), str) and attrs["version"].strip():
                        version = attrs["version"].strip()
                    break
        work_url = f"https://doi.org/{doi}" if doi else origin_url
        probe = make_source_descriptor(
            url=work_url,
            artifact_url=origin_url,
            sha256=incoming_sha or ("0" * 64),
            media_type=media_type,
            title=title,
            version=version,
            doi=doi,
            publication_status=pub_status,
            source_type=copy_kind,
            retrieved_at=retrieved_at,
        )
        skey = identity.source_key(probe)
        existing = sources_by_key.get(skey)
        alt_hashes: list[str] = []

        if existing is not None:
            sid = existing["id"]
            archived_sha = find_archived_for_source(sid, existing, manifest)
            if archived_sha is not None:
                if use_ts:
                    try_hydrate_object(archived_sha, root)
                if incoming_sha and incoming_sha != archived_sha:
                    alt_hashes.append(incoming_sha)
                if remove_temp and file_path and file_path.is_file():
                    file_path.unlink(missing_ok=True)
                final_sha = archived_sha
            else:
                if file_path is None or incoming_sha is None:
                    raise RuntimeError(f"Existing source {sid} has no archived copy and no fetched bytes")
                if use_ts:
                    adopted = ts_adopt_file(
                        root=root,
                        file_path=file_path,
                        source_id=sid,
                        origin=origin_url,
                        requested_url=requested_url,
                        media_type=media_type,
                        remove_source=remove_temp,
                        receipt_meta=receipt_meta,
                    )
                    final_sha = adopted["sha256"]
                else:
                    assert raw_bytes is not None
                    final_sha, _ = py_put_object(raw_bytes, root)
                    py_upsert_manifest(
                        sha256=final_sha,
                        raw_bytes=raw_bytes,
                        media_type=media_type,
                        origin=origin_url,
                        requested_url=requested_url,
                        source_id=sid,
                        retrieved_at=retrieved_at,
                        root=root,
                    )
                manifest = read_manifest_map(root)
            source_action = "reused"
        else:
            if file_path is None or incoming_sha is None:
                raise RuntimeError(f"Cannot create new source for {skey} without bytes")
            sid = identity.source_id(skey)
            record = {**probe, "id": sid}
            if use_ts:
                adopted = ts_adopt_file(
                    root=root,
                    file_path=file_path,
                    source_id=sid,
                    origin=origin_url,
                    requested_url=requested_url,
                    media_type=media_type,
                    remove_source=remove_temp,
                    receipt_meta=receipt_meta,
                )
                final_sha = adopted["sha256"]
                ts_add_source_record(record, f"ingest/{sid}", root)
            else:
                assert raw_bytes is not None
                final_sha, _ = py_put_object(raw_bytes, root)
                py_upsert_manifest(
                    sha256=final_sha,
                    raw_bytes=raw_bytes,
                    media_type=media_type,
                    origin=origin_url,
                    requested_url=requested_url,
                    source_id=sid,
                    retrieved_at=retrieved_at,
                    root=root,
                )
                py_add_source_record(record, f"ingest/{sid}", root)
            sources_by_key[skey] = record
            manifest = read_manifest_map(root)
            source_action = "created"

        return {
            "source_id": sid,
            "source_key": skey,
            "study_key": identity.study_key(probe),
            "artifact_sha256": final_sha,
            "obtained_via": copy_kind,
            "origin_url": origin_url,
            "media_type": media_type,
            "alternate_hashes": alt_hashes,
            "action": source_action,
            "raw_bytes": raw_bytes,
        }

    try:
        local_candidate = Path(target)
        if not local_candidate.exists() and (root / target).exists():
            local_candidate = root / target

        if local_candidate.exists():
            # ---- Local file or directory path ----
            items, work_meta = gather_local_candidates(local_candidate, root)
            if not items:
                raise RuntimeError(f"No readable files found in {target}")
            doi = work_meta.get("doi")
            title_fallback = work_meta.get("title") or local_candidate.name

            by_kind: dict[str, list[dict[str, Any]]] = {"jats_xml": [], "html": [], "supplement": [], "pdf": [], "unknown": []}
            for item in items:
                by_kind.setdefault(item["kind"], []).append(item)

            chosen_main: dict[str, Any] | None = None
            for pref_kind in ("jats_xml", "html", "pdf"):
                if by_kind[pref_kind]:
                    if chosen_main is None:
                        chosen_main = by_kind[pref_kind][0]
                        copies_log.append({
                            "kind": pref_kind,
                            "tried": True,
                            "found": True,
                            "used_for_tables": pref_kind in ("jats_xml", "html"),
                            "target": display_target(chosen_main["path"], root),
                            "status": "stored",
                            "reason": None,
                        })
                        for extra in by_kind[pref_kind][1:]:
                            copies_log.append({
                                "kind": pref_kind,
                                "tried": False,
                                "found": True,
                                "used_for_tables": False,
                                "target": display_target(extra["path"], root),
                                "status": "skipped",
                                "reason": "duplicate_copy_kind",
                            })
                    else:
                        for skipped in by_kind[pref_kind]:
                            copies_log.append({
                                "kind": pref_kind,
                                "tried": False,
                                "found": True,
                                "used_for_tables": False,
                                "target": display_target(skipped["path"], root),
                                "status": "skipped",
                                "reason": "higher_priority_copy_found",
                            })
                else:
                    copies_log.append({
                        "kind": pref_kind,
                        "tried": chosen_main is None,
                        "found": False,
                        "used_for_tables": False,
                        "target": None,
                        "status": "not_found" if chosen_main is None else "skipped",
                        "reason": "absent" if chosen_main is None else "higher_priority_copy_found",
                    })

            to_ingest = ([chosen_main] if chosen_main else []) + by_kind["supplement"]
            for supp in by_kind["supplement"]:
                copies_log.append({
                    "kind": "supplement",
                    "tried": True,
                    "found": True,
                    "used_for_tables": True,
                    "target": display_target(supp["path"], root),
                    "status": "stored",
                    "reason": None,
                })
            for unk in by_kind["unknown"]:
                copies_log.append({
                    "kind": "unknown",
                    "tried": True,
                    "found": False,
                    "used_for_tables": False,
                    "target": display_target(unk["path"], root),
                    "status": "refused",
                    "reason": "unsupported_format",
                })
                refusals.append({
                    "copy_kind": "unknown",
                    "target": display_target(unk["path"], root),
                    "reason": "unsupported_format",
                    "detail": "File format is not XML, HTML, spreadsheet, CSV, or PDF.",
                })

            for item in to_ingest:
                k = item["kind"]
                if k == "pdf":
                    saw_pdf = True
                media = {
                    "jats_xml": "application/xml",
                    "html": "text/html",
                    "pdf": "application/pdf",
                    "supplement": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    if item["path"].suffix.lower() in (".xlsx", ".xlsm")
                    else "text/csv",
                }.get(k, "application/octet-stream")
                info = register_or_reuse(
                    copy_kind=k,
                    origin_url=item["url"],
                    requested_url=None,
                    file_path=item["path"],
                    raw_bytes=item["bytes"],
                    incoming_sha=item["sha256"],
                    media_type=media,
                    title=item["meta"].get("title") or title_fallback,
                    version=infer_version(item["url"], k),
                    doi=item["meta"].get("doi") or doi,
                    pub_status=None,
                    remove_temp=False,
                    receipt_meta=None,
                )
                if not study_key_value:
                    study_key_value = info["study_key"]
                acquired.append(info)
        else:
            # ---- Network input (DOI, PMCID, or URL) ----
            if not use_ts:
                raise RuntimeError("node_modules/.bin/tsx is required for network fetching; run npm ci first.")
            parsed_in = parse_input_target(target, existing_sources)
            doi = parsed_in["doi"]
            pmcid = parsed_in["pmcid"]
            in_url = parsed_in["url"]
            preprint_url = parsed_in["preprint_url"]
            supp_urls: list[str] = []
            pdf_candidates: list[str] = []
            main_found = False

            def handle_fetched_entry(res: dict[str, Any], copy_kind: str, fallback_url: str) -> dict[str, Any] | None:
                nonlocal doi, pmcid, main_found
                if res.get("temp_file"):
                    temp_files.append(Path(res["temp_file"]))
                outcome = res.get("outcome")
                reason = res.get("reason")
                if outcome == "failed":
                    msg = "not retrievable by program" if reason in NOT_RETRIEVABLE_REASONS else (reason or "fetch_failed")
                    copies_log.append({
                        "kind": copy_kind,
                        "tried": True,
                        "found": False,
                        "used_for_tables": False,
                        "target": res.get("requested_url") or fallback_url,
                        "status": "failed",
                        "reason": msg,
                    })
                    if reason in NOT_RETRIEVABLE_REASONS or copy_kind in ("html", "supplement", "pdf"):
                        refusals.append({
                            "copy_kind": copy_kind,
                            "target": res.get("requested_url") or fallback_url,
                            "reason": msg,
                            "detail": f"{reason} (http_status={res.get('http_status')})",
                        })
                    return None
                if reason in ("interstitial_body", "text_below_threshold"):
                    copies_log.append({
                        "kind": copy_kind,
                        "tried": True,
                        "found": False,
                        "used_for_tables": False,
                        "target": res.get("final_url") or res.get("requested_url"),
                        "status": "not_artifact",
                        "reason": "not retrievable by program",
                    })
                    refusals.append({
                        "copy_kind": copy_kind,
                        "target": res.get("final_url") or res.get("requested_url"),
                        "reason": "not retrievable by program",
                        "detail": f"{reason}: {', '.join(res.get('signals') or []) or 'body rejected by artifact check'}",
                    })
                    return None

                raw = Path(res["temp_file"]).read_bytes()
                final_url = res["final_url"] or res["requested_url"]
                layer_class = res.get("layer_class")
                meta: dict[str, str] = {}
                if layer_class == "xml":
                    meta = extract_xml_metadata(raw)
                    supp_urls.extend(extract_xml_supplements(raw, final_url))
                elif layer_class == "html":
                    meta, html_supps = extract_html_metadata(raw, final_url)
                    supp_urls.extend(html_supps)
                    if "pdf_url" in meta:
                        pdf_candidates.append(meta["pdf_url"])
                if not doi and meta.get("doi"):
                    doi = meta["doi"]
                if not pmcid and meta.get("pmcid"):
                    pmcid = meta["pmcid"]

                actual_kind = "pdf" if layer_class == "pdf" else copy_kind
                title = meta.get("title") or final_url
                info = register_or_reuse(
                    copy_kind=actual_kind,
                    origin_url=final_url,
                    requested_url=res.get("requested_url"),
                    file_path=Path(res["temp_file"]),
                    raw_bytes=raw,
                    incoming_sha=res["sha256"],
                    media_type=res["media_type"] or "application/octet-stream",
                    title=title,
                    version=infer_version(final_url, actual_kind),
                    doi=doi,
                    pub_status=infer_publication_status(final_url),
                    remove_temp=True,
                    receipt_meta={
                        "route": res.get("route") or "direct",
                        "outcome": outcome,
                        "reason": reason,
                        "http_status": res.get("http_status"),
                        "content_type": res.get("content_type"),
                    },
                )
                copies_log.append({
                    "kind": actual_kind,
                    "tried": True,
                    "found": True,
                    "used_for_tables": actual_kind in ("europepmc_xml", "html", "supplement"),
                    "target": final_url,
                    "status": outcome,
                    "reason": reason,
                })
                return info

            # Helper to check if an existing archived source already answers a candidate URL.
            def try_existing_by_url(cand_url: str, copy_kind: str) -> dict[str, Any] | None:
                probe = make_source_descriptor(
                    url=f"https://doi.org/{doi}" if doi else cand_url,
                    artifact_url=cand_url,
                    sha256="0" * 64,
                    media_type="application/octet-stream",
                    title=cand_url,
                    version=infer_version(cand_url, copy_kind),
                    doi=doi,
                    retrieved_at=retrieved_at,
                )
                skey = identity.source_key(probe)
                existing = sources_by_key.get(skey)
                if not existing:
                    return None
                archived_sha = find_archived_for_source(existing["id"], existing, manifest)
                if archived_sha and try_hydrate_object(archived_sha, root):
                    row = manifest[archived_sha]
                    info = register_or_reuse(
                        copy_kind=copy_kind,
                        origin_url=row.get("origin") or cand_url,
                        requested_url=row.get("requested_url"),
                        file_path=None,
                        raw_bytes=None,
                        incoming_sha=None,
                        media_type=row.get("media_type") or "application/octet-stream",
                        title=existing.get("name") or cand_url,
                        version=(existing.get("attributes") or {}).get("version") or infer_version(cand_url, copy_kind),
                        doi=doi or (existing.get("attributes") or {}).get("doi"),
                        pub_status=(existing.get("attributes") or {}).get("publication_status"),
                        remove_temp=False,
                        receipt_meta=None,
                    )
                    copies_log.append({
                        "kind": copy_kind,
                        "tried": True,
                        "found": True,
                        "used_for_tables": copy_kind in ("europepmc_xml", "html", "supplement"),
                        "target": row.get("origin") or cand_url,
                        "status": "stored",
                        "reason": None,
                    })
                    # Also check cached XML/HTML bytes for supplementary links!
                    cached_bytes = gzip.decompress(cache_path(archived_sha, root).read_bytes())
                    if copy_kind == "europepmc_xml":
                        supp_urls.extend(extract_xml_supplements(cached_bytes, row.get("origin") or cand_url))
                    elif copy_kind == "html":
                        _, html_supps = extract_html_metadata(cached_bytes, row.get("origin") or cand_url)
                        supp_urls.extend(html_supps)
                    return info
                return None

            # 1. Europe PMC full-text XML
            epmc_info: dict[str, Any] | None = None
            if pmcid:
                epmc_url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
                epmc_info = try_existing_by_url(epmc_url, "europepmc_xml")
                if epmc_info is None:
                    res = ts_fetch_url(root=root, route="direct", url=epmc_url, doi=doi, has_doi=bool(doi))
                    epmc_info = handle_fetched_entry(res, "europepmc_xml", epmc_url)
            elif doi:
                # Check if store already knows a Europe PMC source for this study key.
                cand_epmc_url: str | None = None
                st_probe = identity.study_key({"attributes": {"doi": doi, "url": in_url or f"https://doi.org/{doi}"}})
                for rec in existing_sources:
                    aurl = (rec.get("attributes") or {}).get("artifact_url") or ""
                    rec_sk = identity.study_key(rec)
                    if (rec_sk == st_probe or rec_sk.startswith(st_probe + "@")) and (
                        "europepmc.org" in aurl or "ebi.ac.uk/europepmc" in aurl
                    ):
                        cand_epmc_url = aurl
                        break
                if cand_epmc_url:
                    epmc_info = try_existing_by_url(cand_epmc_url, "europepmc_xml")
                if epmc_info is None:
                    res = ts_fetch_url(root=root, route="europepmc", doi=doi, has_doi=True)
                    epmc_info = handle_fetched_entry(res, "europepmc_xml", f"doi:{doi}")
            else:
                copies_log.append({
                    "kind": "europepmc_xml",
                    "tried": True,
                    "found": False,
                    "used_for_tables": False,
                    "target": None,
                    "status": "not_found",
                    "reason": "no_doi",
                })
            if epmc_info is not None:
                main_found = True
                acquired.append(epmc_info)
                study_key_value = epmc_info["study_key"]

            # 2. Publisher or preprint server HTML
            is_direct_pdf = bool(in_url and urllib.parse.urlparse(in_url).path.lower().endswith(".pdf"))
            deferred_html: dict[str, Any] | None = None
            if main_found:
                copies_log.append({
                    "kind": "html",
                    "tried": False,
                    "found": False,
                    "used_for_tables": False,
                    "target": None,
                    "status": "skipped",
                    "reason": "higher_priority_copy_found",
                })
            elif is_direct_pdf:
                copies_log.append({
                    "kind": "html",
                    "tried": False,
                    "found": False,
                    "used_for_tables": False,
                    "target": in_url,
                    "status": "skipped",
                    "reason": "direct_pdf_input",
                })
                pdf_candidates.append(in_url)
            else:
                html_target = in_url or (f"https://doi.org/{doi}" if doi else "")
                if doi and doi.startswith("10.48550/arxiv.") and not in_url:
                    ax_id = doi.split("10.48550/arxiv.", 1)[1].split("@")[0]
                    html_target = f"https://arxiv.org/html/{ax_id}"
                html_info = try_existing_by_url(html_target, "html") if html_target else None
                if html_info is not None:
                    acquired.append(html_info)
                    if not study_key_value:
                        study_key_value = html_info["study_key"]
                    main_found = True
                elif html_target:
                    res = ts_fetch_url(root=root, route="direct", url=html_target, doi=doi, has_doi=bool(doi))
                    if res.get("temp_file"):
                        temp_files.append(Path(res["temp_file"]))
                    has_tables = False
                    if res.get("outcome") != "failed" and res.get("reason") not in ("interstitial_body", "text_below_threshold") and res.get("layer_class") == "html":
                        raw_html = Path(res["temp_file"]).read_bytes()
                        has_tables = b"<table" in raw_html.lower()
                        if not has_tables:
                            # Extract supplements/pdf_url/doi first; defer archiving abstract-only HTML until PDF is checked.
                            meta, html_supps = extract_html_metadata(raw_html, res.get("final_url") or res.get("requested_url"))
                            supp_urls.extend(html_supps)
                            if "pdf_url" in meta:
                                pdf_candidates.append(meta["pdf_url"])
                            if not doi and meta.get("doi"):
                                doi = meta["doi"]
                            deferred_html = res
                            copies_log.append({
                                "kind": "html",
                                "tried": True,
                                "found": True,
                                "used_for_tables": False,
                                "target": res.get("final_url") or res.get("requested_url"),
                                "status": "no_tables",
                                "reason": "no_tables_in_html",
                            })
                    if deferred_html is None:
                        html_info = handle_fetched_entry(res, "html", html_target)
                        if html_info is not None:
                            acquired.append(html_info)
                            if not study_key_value:
                                study_key_value = html_info["study_key"]
                            if html_info["obtained_via"] != "pdf":
                                main_found = True

            # 3. Supplementary spreadsheets and CSVs linked by XML or HTML
            unique_supps = sorted(set(supp_urls))
            if not unique_supps:
                copies_log.append({
                    "kind": "supplement",
                    "tried": False,
                    "found": False,
                    "used_for_tables": False,
                    "target": None,
                    "status": "not_found",
                    "reason": "no_linked_spreadsheets_or_csv",
                })
            for s_url in unique_supps:
                s_info = try_existing_by_url(s_url, "supplement")
                if s_info is None:
                    res = ts_fetch_url(root=root, route="direct", url=s_url, doi=doi, has_doi=bool(doi))
                    s_info = handle_fetched_entry(res, "supplement", s_url)
                if s_info is not None:
                    acquired.append(s_info)
                    if not study_key_value:
                        study_key_value = s_info["study_key"]

            # 4. PDF last (only when no XML/HTML structured main copy succeeded, or direct PDF URL)
            already_pdf = any(a["obtained_via"] == "pdf" for a in acquired)
            if already_pdf:
                pass
            elif main_found:
                copies_log.append({
                    "kind": "pdf",
                    "tried": False,
                    "found": False,
                    "used_for_tables": False,
                    "target": None,
                    "status": "skipped",
                    "reason": "higher_priority_copy_found",
                })
            else:
                saw_pdf = True
                pdf_info: dict[str, Any] | None = None
                # Check if store already has a PDF source for this study_key.
                if doi or in_url:
                    st_probe = identity.study_key({"attributes": {"doi": doi or "", "url": in_url or (f"https://doi.org/{doi}" if doi else "")}})
                    for rec in existing_sources:
                        attrs = rec.get("attributes") or {}
                        mt = str(attrs.get("media_type") or "")
                        aurl = str(attrs.get("artifact_url") or attrs.get("url") or "")
                        rec_sk = identity.study_key(rec)
                        if (rec_sk == st_probe or rec_sk.startswith(st_probe + "@")) and ("pdf" in mt or aurl.lower().endswith(".pdf")):
                            if aurl:
                                pdf_info = try_existing_by_url(aurl, "pdf")
                                if pdf_info is not None:
                                    break
                if pdf_info is None:
                    for p_url in pdf_candidates:
                        res = ts_fetch_url(root=root, route="direct", url=p_url, doi=doi, has_doi=bool(doi))
                        pdf_info = handle_fetched_entry(res, "pdf", p_url)
                        if pdf_info is not None:
                            break
                if pdf_info is None and doi:
                    if re.match(r"^10\.(?:1101|64898)/", doi):
                        res = ts_fetch_url(root=root, route="preprint", doi=doi, has_doi=True)
                        pdf_info = handle_fetched_entry(res, "pdf", f"doi:{doi}")
                    elif doi.startswith("10.48550/arxiv."):
                        ax_id = doi.split("10.48550/arxiv.", 1)[1].split("@")[0]
                        ax_pdf = f"https://arxiv.org/pdf/{ax_id}"
                        res = ts_fetch_url(root=root, route="direct", url=ax_pdf, doi=doi, has_doi=True)
                        pdf_info = handle_fetched_entry(res, "pdf", ax_pdf)
                    if pdf_info is None and os.environ.get("UNPAYWALL_EMAIL"):
                        res = ts_fetch_url(root=root, route="unpaywall", doi=doi, has_doi=True)
                        pdf_info = handle_fetched_entry(res, "pdf", f"doi:{doi}")
                if pdf_info is not None:
                    acquired.append(pdf_info)
                    study_key_value = pdf_info["study_key"]
                elif deferred_html is not None:
                    # Neither EPMC XML nor PDF worked; fall back to archiving the HTML landing page.
                    html_info = handle_fetched_entry(deferred_html, "html", deferred_html.get("requested_url") or "")
                    if html_info is not None:
                        acquired.append(html_info)
                        if not study_key_value:
                            study_key_value = html_info["study_key"]

            if not study_key_value:
                study_key_value = identity.study_key({
                    "attributes": {"doi": doi or "", "url": in_url or (f"https://doi.org/{doi}" if doi else target)}
                })

        # ---- Build layers & run table reader ----
        if use_ts and acquired:
            ts_update_layers([item["artifact_sha256"] for item in acquired], root)

        all_candidates: list[dict[str, Any]] = []
        source_summaries: list[dict[str, Any]] = []
        used_for_tables: list[dict[str, Any]] = []
        total_tables = 0

        for item in sorted(acquired, key=lambda x: x["source_key"]):
            sid = item["source_id"]
            if item["obtained_via"] == "pdf":
                saw_pdf = True
            if use_ts:
                cands, tables_count, ext_refusals = ts_extract_source(
                    sid,
                    root,
                    extract_date,
                    obj_sha=item["artifact_sha256"],
                    copy_kind=item["obtained_via"],
                )
            else:
                cands, tables_count, ext_refusals = py_extract_source(
                    source_id=sid,
                    copy_kind=item["obtained_via"],
                    raw_bytes=item["raw_bytes"],
                    obj_sha=item["artifact_sha256"],
                    root=root,
                )
            refusals.extend(ext_refusals)
            all_candidates.extend(cands)
            total_tables += tables_count
            source_summaries.append({
                "source_id": sid,
                "source_key": item["source_key"],
                "artifact_sha256": item["artifact_sha256"],
                "obtained_via": item["obtained_via"],
                "origin_url": item["origin_url"],
                "media_type": item["media_type"],
                "tables": tables_count,
                "candidate_cells": len(cands),
                "alternate_hashes": sorted(set(item["alternate_hashes"])),
            })
            if tables_count > 0 or len(cands) > 0:
                used_for_tables.append({
                    "source_id": sid,
                    "source_key": item["source_key"],
                    "copy_kind": item["obtained_via"],
                    "tables": tables_count,
                    "candidate_cells": len(cands),
                })

        # Write deterministic candidates.jsonl and ingest.json
        resolved_out = out_dir if out_dir is not None else (root / "kb" / "build" / "ingest" / slugify(study_key_value or target))
        resolved_out.mkdir(parents=True, exist_ok=True)
        cand_path = resolved_out / "candidates.jsonl"
        cand_text = "".join(canonical_json(c) + "\n" for c in all_candidates)
        cand_path.write_text(cand_text, encoding="utf-8")
        cand_sha = sha256_bytes(cand_text.encode("utf-8"))

        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "input": target,
            "study_key": study_key_value,
            "used_for_tables": used_for_tables,
            "copies": copies_log,
            "sources": source_summaries,
            "totals": {
                "sources": len(source_summaries),
                "tables": total_tables,
                "candidate_cells": len(all_candidates),
            },
            "refusals": refusals,
            "tool_versions": tool_versions(use_ts, saw_pdf),
            "candidates_sha256": cand_sha,
        }
        output_sha = sha256_bytes(canonical_json(payload).encode("utf-8"))
        receipt = {**payload, "output_sha256": output_sha}
        receipt_path = resolved_out / "ingest.json"
        receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        return receipt
    finally:
        for tf in temp_files:
            tf.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest one paper into archive, source store, layers, and candidate rows.")
    parser.add_argument("target", help="Address (URL), DOI, PMCID, or local file/directory.")
    parser.add_argument("--out", type=Path, default=None, help="Output directory for candidates.jsonl and ingest.json.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository store root (default: repo root).")
    parser.add_argument("--date", default=None, help="Retrieval date override (YYYY-MM-DD) for new source records.")
    parser.add_argument("--json", action="store_true", help="Print the ingest.json receipt to stdout.")
    args = parser.parse_args()

    receipt = ingest(args.target, out_dir=args.out, root=args.root, date_str=args.date)
    if args.json:
        print(json.dumps(receipt, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        totals = receipt["totals"]
        print(
            f"study={receipt['study_key']} sources={totals['sources']} "
            f"tables={totals['tables']} candidates={totals['candidate_cells']} "
            f"refusals={len(receipt['refusals'])} sha256={receipt['output_sha256']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
