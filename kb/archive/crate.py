"""Where a work lives in the archive, what its files are called, and its RO-Crate metadata.

A work (kb/works/build.py) becomes one OCFL object. Its folder comes from the work id; its files
are named by role (article.pdf, supplements/<name>); ro-crate-metadata.json beside them says what
the work and each file is, in schema.org terms plus a small rw: vocabulary (README.md).
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import unquote, urlparse

RO_CRATE = "https://w3id.org/ro/crate/1.2"
RW = "https://rewire.it/ns/archive#"
METADATA = "ro-crate-metadata.json"
MAX_SLUG = 120

KIND_FOLDER = {"paper": "papers", "repository": "repositories", "other": "pages", "unidentified": "unidentified"}
EXTENSIONS = {
    "application/pdf": "pdf", "application/xml": "xml", "text/xml": "xml", "text/html": "html",
    "application/json": "json", "text/plain": "txt", "text/csv": "csv", "text/tab-separated-values": "tsv",
    "application/zip": "zip", "application/gzip": "gz", "application/x-gzip": "gz",
    "application/atom+xml": "atom.xml", "text/markdown": "md", "application/x-yaml": "yaml",
    "text/x-python": "py", "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/msword": "doc", "image/png": "png", "image/jpeg": "jpg", "image/svg+xml": "svg",
}
ROLE_NAME = {"article-pdf": "article", "article-xml": "article", "article-html": "article",
             "landing-page": "landing-page", "abstract": "abstract", "preprint": "preprint", "unidentified": "object"}
ROLE_FOLDER = {"supplement": "supplements", "metadata": "metadata", "other": "other", "file": "files"}
TYPES = {"paper": ["Dataset", "ScholarlyArticle"], "repository": ["Dataset", "SoftwareSourceCode"],
         "other": ["Dataset", "WebPage"], "unidentified": ["Dataset"]}


def slug(text: str) -> str:
    """A safe folder or file name: unsafe characters become _, long names keep a hash suffix."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._") or "_"
    if len(s) > MAX_SLUG:
        s = s[:MAX_SLUG - 13].rstrip("._") + "-" + hashlib.sha256(text.encode()).hexdigest()[:12]
    return s


def object_path(work_id: str, kind: str) -> str:
    """doi:10.1038/x -> papers/doi/10.1038_x. The scheme is a folder; the rest is one slug."""
    scheme, _, rest = work_id.partition(":")
    return f"{KIND_FOLDER[kind]}/{slug(scheme)}/{slug(rest)}"


def extension(media_type: str) -> str:
    return EXTENSIONS.get(media_type.split(";")[0].strip().lower(), "bin")


def origin_name(origin: str) -> str:
    """The file's own name from its URL: the path after the commit for a GitHub raw file, else the
    last path segment, else the host."""
    u = urlparse(origin)
    parts = [unquote(p) for p in u.path.split("/") if p]
    if u.netloc == "raw.githubusercontent.com" and len(parts) > 3:
        return "/".join(slug(p) for p in parts[3:])
    if u.netloc == "github.com" and "blob" in parts:
        return "/".join(slug(p) for p in parts[parts.index("blob") + 2:]) or "index"
    return slug(parts[-1]) if parts else slug(u.netloc or "index")


def with_extension(name: str, media_type: str) -> str:
    ext = extension(media_type)
    base = name.rsplit("/", 1)[-1]
    return name if ("." in base or ext == "bin") else f"{name}.{ext}"


def file_names(files: list[dict], fixed: dict[str, str] | None = None) -> dict[str, str]:
    """sha256 -> logical path inside the object, unique, stable for the same files. `fixed` holds
    names already given in the archive: they are kept, and new files are named around them."""
    names: dict[str, str] = dict(fixed or {})
    taken: set[str] = {n.lower() for n in names.values()}
    for f in sorted(files, key=lambda f: (f.get("first_seen_at") or "", f["sha256"])):
        if f["sha256"] in names:
            continue
        role = f["role"]
        if role in ROLE_NAME:
            name = f"{ROLE_NAME[role]}.{extension(f['media_type'])}"
        else:
            base = f.get("name_hint") or (origin_name(f["origin"]) if f.get("origin") else f["sha256"][:12])
            name = f"{ROLE_FOLDER.get(role, 'other')}/{with_extension(base, f['media_type'])}"
        stem, dot, ext = name.rpartition(".") if "." in name.rsplit("/", 1)[-1] else (name, "", "")
        n, candidate = 1, name
        while candidate.lower() in taken or candidate == METADATA:
            n += 1
            candidate = f"{stem}-{n}{dot}{ext}"
        taken.add(candidate.lower())
        names[f["sha256"]] = candidate
    return names


CC = re.compile(r"(?:creativecommons\.org/licenses/|\bcc[- ]?)(by(?:[- ](?:nc|nd|sa))*)(?:[- /]?(\d\.\d))?", re.I)
SPDX = {"mit": "MIT", "apache-2.0": "Apache-2.0", "apache 2.0": "Apache-2.0", "bsd-3-clause": "BSD-3-Clause",
        "bsd 3-clause": "BSD-3-Clause", "bsd-2-clause": "BSD-2-Clause", "gpl-3.0": "GPL-3.0", "gpl-2.0": "GPL-2.0",
        "cc0-1.0": "CC0-1.0", "cc0": "CC0-1.0", "lgpl-3.0": "LGPL-3.0", "mpl-2.0": "MPL-2.0"}


def licence_url(text: str | None) -> str | None:
    """A licence statement as a URL when it names one licence plainly, else None (the statement
    is kept as written either way)."""
    if not text:
        return None
    t = text.strip()
    m = CC.search(t)
    if m and m.group(2) and t.lower().startswith(("cc", "http", "creative")):
        kind = m.group(1).lower().replace(" ", "-")
        return f"https://creativecommons.org/licenses/{kind}/{m.group(2)}/"
    key = re.split(r"\s*\(", t)[0].strip().lower()
    if key in SPDX:
        return f"https://spdx.org/licenses/{SPDX[key]}"
    if "arxiv.org/licenses/nonexclusive-distrib/1.0" in t:
        return "http://arxiv.org/licenses/nonexclusive-distrib/1.0/"
    return None


def crate(work: dict, names: dict[str, str]) -> dict:
    """The RO-Crate metadata document for one work."""
    files = sorted(work["files"], key=lambda f: names[f["sha256"]])
    entities = []
    for f in files:
        e = {"@id": names[f["sha256"]], "@type": "File", "name": names[f["sha256"]].rsplit("/", 1)[-1],
             "encodingFormat": f["media_type"], "contentSize": str(f["bytes"]), "sha256": f["sha256"],
             "contentUrl": f.get("origin") or None, "sdDatePublished": f.get("first_seen_at"),
             "rw:role": f["role"], "rw:tier": f.get("tier"), "rw:visibility": f.get("visibility"),
             "rw:copies": f.get("copies") or [], "rw:sourceIds": f.get("source_ids") or [],
             "rw:licenceStatement": f.get("licence"),
             "rw:licenceEvidence": f.get("licence_evidence"), "rw:identifiedBy": f.get("identified_by"),
             "rw:doiSeen": f.get("doi_seen"), "rw:checkResult": f.get("check")}
        url = licence_url(f.get("licence"))
        if url:
            e["license"] = {"@id": url}
        entities.append({k: v for k, v in e.items() if v is not None})
    licences = {licence_url(f.get("licence")) for f in files}
    root = {"@id": "./", "@type": TYPES[work["kind"]], "identifier": work["work_id"],
            "name": work.get("title") or work["work_id"], "rw:kind": work["kind"],
            "hasPart": [{"@id": names[f["sha256"]]} for f in files], "rw:flags": work.get("flags") or [],
            "rw:sourceRecords": [{k: v for k, v in r.items() if v is not None} for r in work.get("versions") or []]}
    if work.get("year"):
        root["datePublished"] = str(work["year"])
    repos = work.get("code_repositories") or []
    if repos:
        root["codeRepository"] = [r["url"] for r in repos if r.get("relation") == "own"]
        root["rw:codeRepositories"] = [{"url": r["url"], "relation": r.get("relation", "mentioned")} for r in repos]
    if len(licences) == 1 and None not in licences:
        root["license"] = {"@id": licences.pop()}
    descriptor = {"@id": METADATA, "@type": "CreativeWork", "conformsTo": {"@id": RO_CRATE}, "about": {"@id": "./"}}
    return {"@context": [f"{RO_CRATE}/context", {"rw": RW}], "@graph": [descriptor, root, *entities]}


def files_from_crate(doc: dict) -> tuple[dict, list[dict], dict[str, str]]:
    """The work, its files and their names, read back from a RO-Crate document this module wrote.
    Used to carry forward what the archive already holds, so a build never drops a file."""
    graph = doc["@graph"]
    root = next(e for e in graph if e.get("@id") == "./")
    files, names = [], {}
    for e in graph:
        if e.get("@type") != "File":
            continue
        names[e["sha256"]] = e["@id"]
        files.append({k: v for k, v in {
            "sha256": e["sha256"], "role": e.get("rw:role", "other"), "media_type": e.get("encodingFormat", ""),
            "bytes": int(e.get("contentSize", 0)), "origin": e.get("contentUrl"),
            "first_seen_at": e.get("sdDatePublished"), "licence": e.get("rw:licenceStatement"),
            "licence_evidence": e.get("rw:licenceEvidence"), "tier": e.get("rw:tier"), "visibility": e.get("rw:visibility"), "copies": e.get("rw:copies", []),
            "source_ids": e.get("rw:sourceIds", []), "identified_by": e.get("rw:identifiedBy"),
            "doi_seen": e.get("rw:doiSeen"), "check": e.get("rw:checkResult")}.items() if v is not None})
    work = {"work_id": root["identifier"], "kind": root.get("rw:kind", "other"), "title": root.get("name"),
            "year": root.get("datePublished"), "flags": root.get("rw:flags", []),
            "versions": root.get("rw:sourceRecords", []), "files": files}
    if root.get("rw:codeRepositories"):
        work["code_repositories"] = root["rw:codeRepositories"]
    return work, files, names
